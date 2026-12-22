"""Binary sensors of the PSN integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PsnConfigEntry, PsnRuntimeData
from .entity import PsnEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PsnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    async_add_entities([PsnPlusBinarySensor(entry.runtime_data)])


class PsnPlusBinarySensor(PsnEntity, BinarySensorEntity):
    """Whether the account has PlayStation Plus."""

    _attr_translation_key = "playstation_plus"

    def __init__(self, runtime: PsnRuntimeData) -> None:
        """Fix the identity."""
        super().__init__(runtime, "has_playstation_plus", runtime.account)

    @property
    def is_on(self) -> bool | None:
        """Return the subscription state."""
        account = self.runtime.account.data
        return account.is_plus if account else None
