"""Send PSN messages: by online ID (notify service) or to a group (entity)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.notify import (
    ATTR_TARGET,
    BaseNotificationService,
    NotifyEntity,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from psnawp_api.core.psnawp_exceptions import PSNAWPError, PSNAWPNotFoundError

from .api import PsnApi, RateLimitedError
from .const import DOMAIN
from .coordinator import PsnConfigEntry, PsnRuntimeData
from .entity import PsnEntity


def get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> PsnNotificationService | None:
    """Get the PSN notification service."""
    if discovery_info is None:
        return None
    return PsnNotificationService(hass, discovery_info["entry_id"])


async def async_send(api: PsnApi, request: Any) -> None:
    """Send and translate failures without exposing the response."""
    try:
        await api.async_request(request)
    except (PSNAWPError, RateLimitedError, OSError) as error:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="send_message_failed",
            translation_placeholders={"error": type(error).__name__},
        ) from error


class PsnNotificationService(BaseNotificationService):
    """Send a message to one or more online IDs."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Remember the entry; its session changes with every reload."""
        self.hass = hass
        self._entry_id = entry_id

    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send a message."""
        users = kwargs.get(ATTR_TARGET)
        if not users:
            raise ValueError("Missing required argument: target")
        entry: PsnConfigEntry | None = self.hass.config_entries.async_get_entry(
            self._entry_id
        )
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_loaded"
            )
        api = entry.runtime_data.api

        def send() -> None:
            targets = [api.psn.user(online_id=user) for user in users]
            api.psn.group(users_list=targets).send_message(message)

        try:
            await async_send(api, send)
        except HomeAssistantError as error:
            if isinstance(error.__cause__, PSNAWPNotFoundError):
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="user_not_found"
                ) from error
            raise


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PsnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an entity for each existing group, if enabled."""
    runtime = entry.runtime_data
    groups = runtime.groups
    if groups is None:
        return
    known: set[str] = set()

    @callback
    def add_new_groups() -> None:
        new = [group_id for group_id in groups.data if group_id not in known]
        known.update(new)
        async_add_entities(PsnGroupNotify(runtime, group_id) for group_id in new)

    add_new_groups()
    entry.async_on_unload(groups.async_add_listener(add_new_groups))


class PsnGroupNotify(PsnEntity, NotifyEntity):
    """Send messages to one existing group."""

    _attr_translation_key = "group"

    def __init__(self, runtime: PsnRuntimeData, group_id: str) -> None:
        """Fix the identity."""
        super().__init__(runtime, f"group_{group_id}", runtime.groups)
        self._group_id = group_id
        self._attr_translation_placeholders = {
            "name": runtime.groups.data.get(group_id) or group_id
        }

    @property
    def available(self) -> bool:
        """Return whether the group still exists."""
        return self._group_id in self.runtime.groups.data

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send a message to the group."""
        api = self.runtime.api
        await async_send(
            api,
            lambda: api.psn.group(group_id=self._group_id).send_message(message),
        )
