"""Media player entities for the PlayStation console and the PlayStation App."""

from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .console_status import parse_power_value
from .const import (
    CONF_CONSOLE_ON_THRESHOLD,
    CONF_POWER_SENSOR,
    DEFAULT_CONSOLE_ON_THRESHOLD,
    DOMAIN,
    POWER_SENSOR_DEBOUNCE_SECONDS,
    PS5_COORDINATOR,
    PSN_COORDINATOR,
)
from .entity import PSNEntity
from .player_state import (
    MOBILE_APP,
    active_console_title,
    derive_console_on,
    derive_power_evidence,
    is_online_on,
    player_unique_id,
    select_console_platform,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create both players, regardless of what PSN currently reports."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    coordinator = entry_data[PSN_COORDINATOR]
    console_platform = select_console_platform(
        coordinator.data["username"],
        {
            entity.unique_id
            for entity in er.async_entries_for_config_entry(
                er.async_get(hass), config_entry.entry_id
            )
        },
    )

    async_add_entities(
        [
            PsnConsolePlayer(
                coordinator,
                entry_data[PS5_COORDINATOR],
                config_entry.options,
                console_platform,
            ),
            PsnAppPlayer(coordinator),
        ]
    )


class PsnConsolePlayer(PSNEntity, MediaPlayerEntity):
    """The physical console and the game running on it."""

    _attr_has_entity_name = True
    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_icon = "mdi:sony-playstation"
    _attr_media_content_type = MediaType.GAME
    _attr_media_image_remotely_accessible = True
    _attr_app_name = ""

    def __init__(
        self,
        coordinator,
        console_coordinator,
        options: Mapping[str, Any],
        console_platform: str,
    ) -> None:
        """Fix the identity and read the evidence configuration."""
        super().__init__(coordinator)
        self._attr_unique_id = player_unique_id(
            coordinator.data["username"], console_platform
        )
        self._attr_name = f"{console_platform} Console"
        self._console_coordinator = console_coordinator
        self._power_entity_id = options.get(CONF_POWER_SENSOR)
        threshold = parse_power_value(options.get(CONF_CONSOLE_ON_THRESHOLD))
        self._on_threshold = (
            threshold
            if threshold is not None and threshold > 0
            else DEFAULT_CONSOLE_ON_THRESHOLD
        )
        self._power_evidence: bool | None = None
        self._pending_power_evidence: bool | None = None
        self._cancel_power_update: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to local console and power updates."""
        await super().async_added_to_hass()
        if self._console_coordinator is not None:
            self.async_on_remove(
                self._console_coordinator.async_add_listener(self.async_write_ha_state)
            )
        if self._power_entity_id is not None:
            self._power_evidence = self._read_power_evidence()
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._power_entity_id], self._handle_power_state_change
                )
            )

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending power update before removal."""
        self._cancel_pending_power_update()
        await super().async_will_remove_from_hass()

    @callback
    def _read_power_evidence(self) -> bool | None:
        """Classify the current power sensor state."""
        state = self.hass.states.get(self._power_entity_id)
        return derive_power_evidence(
            parse_power_value(state.state if state else None), self._on_threshold
        )

    @callback
    def _cancel_pending_power_update(self) -> None:
        if self._cancel_power_update is not None:
            self._cancel_power_update()
            self._cancel_power_update = None

    @callback
    def _handle_power_state_change(self, _event) -> None:
        """Debounce changed evidence, not raw watts.

        A console in use reports new watt values continuously. Restarting the
        timer for each of them could postpone the update indefinitely.
        """
        evidence = self._read_power_evidence()
        if self._cancel_power_update is not None:
            if evidence == self._pending_power_evidence:
                return
            self._cancel_pending_power_update()
        if evidence == self._power_evidence:
            return
        self._pending_power_evidence = evidence
        self._cancel_power_update = async_call_later(
            self.hass, POWER_SENSOR_DEBOUNCE_SECONDS, self._apply_power_evidence
        )

    @callback
    def _apply_power_evidence(self, _now) -> None:
        """Apply power evidence that stayed the same for the debounce period."""
        self._cancel_power_update = None
        self._power_evidence = self._pending_power_evidence
        self.async_write_ha_state()

    @property
    def _is_console_on(self) -> bool:
        local_status = None
        if self._console_coordinator is not None:
            local_status = self._console_coordinator.data
            local_status = getattr(local_status, "value", local_status)
        return derive_console_on(
            local_status, self._power_evidence, self.coordinator.data
        )

    @property
    def _title(self) -> Mapping[str, Any] | None:
        """Return the running title, never a stale one while the console is off."""
        if not self._is_console_on:
            return None
        return active_console_title(self.coordinator.data)

    @property
    def state(self) -> MediaPlayerState:
        """Return the console state."""
        if not self._is_console_on:
            return MediaPlayerState.OFF
        return MediaPlayerState.PLAYING if self._title else MediaPlayerState.ON

    @property
    def media_title(self) -> str | None:
        """Return the running title or the menu placeholder."""
        if title := self._title:
            return title.get("titleName")
        return "Browsing the menu" if self._is_console_on else None

    @property
    def media_image_url(self) -> str | None:
        """Return the cover of the running title."""
        if not (title := self._title):
            return None
        if title["format"].upper() == "PS5":
            return title.get("conceptIconUrl")
        return title.get("npTitleIconUrl")


class PsnAppPlayer(PSNEntity, MediaPlayerEntity):
    """Presence of the PlayStation App as PSN primary device."""

    _attr_has_entity_name = True
    _attr_name = "PlayStation App"
    _attr_icon = "mdi:cellphone"

    def __init__(self, coordinator) -> None:
        """Fix the identity."""
        super().__init__(coordinator)
        self._attr_unique_id = player_unique_id(
            coordinator.data["username"], MOBILE_APP
        )

    @property
    def state(self) -> MediaPlayerState:
        """Return whether the app is the online primary device."""
        if is_online_on(self.coordinator.data, MOBILE_APP):
            return MediaPlayerState.ON
        return MediaPlayerState.OFF
