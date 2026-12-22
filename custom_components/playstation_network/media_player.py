"""Media player entities for the PlayStation console and the PlayStation App."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PsnConfigEntry, PsnRuntimeData
from .entity import PsnEntity
from .player_state import MOBILE_APP, is_online_on, select_console_platform


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PsnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create both players, regardless of what PSN currently reports."""
    runtime = entry.runtime_data
    console_platform = select_console_platform(
        runtime.username,
        {
            entity.unique_id
            for entity in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
        },
    )
    async_add_entities(
        [PsnConsolePlayer(runtime, console_platform), PsnAppPlayer(runtime)]
    )


class PsnConsolePlayer(PsnEntity, MediaPlayerEntity):
    """The physical console and the game running on it.

    It never shows the last played game: consumers read a title as "running".
    """

    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_media_content_type = MediaType.GAME
    _attr_media_image_remotely_accessible = True
    _attr_app_name = ""

    def __init__(self, runtime: PsnRuntimeData, console_platform: str) -> None:
        """Fix the identity."""
        platform = console_platform.lower()
        super().__init__(runtime, f"{platform}_console", runtime.monitor, runtime.game)
        self._attr_translation_key = f"{platform}_console"

    @property
    def available(self) -> bool:
        """Physical evidence keeps the player available during a PSN outage."""
        return (
            self.runtime.presence.last_update_success
            or self.runtime.monitor.has_physical_evidence
        )

    @property
    def state(self) -> MediaPlayerState:
        """Return the console state."""
        if not self.runtime.monitor.is_on:
            return MediaPlayerState.OFF
        return (
            MediaPlayerState.PLAYING
            if self.runtime.monitor.title
            else MediaPlayerState.ON
        )

    @property
    def media_title(self) -> str | None:
        """Return the running title or the menu placeholder."""
        if title := self.runtime.monitor.title:
            return title.name
        return "Browsing the menu" if self.runtime.monitor.is_on else None

    @property
    def media_image_url(self) -> str | None:
        """Return the cover of the running title."""
        title = self.runtime.monitor.title
        return title.image_url if title else None

    @property
    def media_content_id(self) -> str | None:
        """Return the PSN title ID."""
        title = self.runtime.monitor.title
        return title.title_id if title else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the format and, once known, the store metadata."""
        title = self.runtime.monitor.title
        if title is None:
            return None
        attributes: dict[str, Any] = {"format": title.format}
        game = self.runtime.game.data
        if game and game.title_id == title.title_id and game.details:
            attributes["genres"] = list(game.details.genres)
            if game.details.concept_id is not None:
                attributes["concept_id"] = game.details.concept_id
        return attributes


class PsnAppPlayer(PsnEntity, MediaPlayerEntity):
    """Presence of the PlayStation App as PSN primary device."""

    _attr_translation_key = "playstation_app"

    def __init__(self, runtime: PsnRuntimeData) -> None:
        """Fix the identity."""
        super().__init__(runtime, f"{MOBILE_APP.lower()}_console", runtime.presence)

    @property
    def available(self) -> bool:
        """Return whether PSN answers; there is no other evidence."""
        return self.runtime.presence.last_update_success

    @property
    def state(self) -> MediaPlayerState:
        """Return whether the app is the online primary device."""
        if is_online_on(self.runtime.presence.data, MOBILE_APP):
            return MediaPlayerState.ON
        return MediaPlayerState.OFF
