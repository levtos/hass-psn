"""Base entity of the PSN integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, NPSSO_LINK
from .coordinator import PsnRuntimeData


class PsnEntity(Entity):
    """Entity on the one PSN device, updated by one or more sources.

    A source is a coordinator or anything else with async_add_listener.
    Values are held during a PSN outage, so entities stay available unless a
    subclass says otherwise.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime: PsnRuntimeData, unique_id: str, *sources: Any) -> None:
        """Fix the identity."""
        self.runtime = runtime
        self._sources = sources
        self._attr_unique_id = f"{runtime.username.lower()}_{unique_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.username)},
            name=runtime.username,
            manufacturer="Sony",
            model="Playstation Network",
            configuration_url=NPSSO_LINK,
        )

    async def async_added_to_hass(self) -> None:
        """Follow the sources."""
        await super().async_added_to_hass()
        for source in self._sources:
            self.async_on_remove(source.async_add_listener(self._handle_update))

    def _handle_update(self) -> None:
        """Write the new state."""
        self.async_write_ha_state()
