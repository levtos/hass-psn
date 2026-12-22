"""Event for newly earned trophies."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PsnConfigEntry, PsnRuntimeData
from .entity import PsnEntity
from .models import Trophy

TROPHY_TYPES = ["bronze", "silver", "gold", "platinum"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PsnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the event."""
    async_add_entities([PsnTrophyEvent(entry.runtime_data)])


class PsnTrophyEvent(PsnEntity, EventEntity):
    """Fires once for each new trophy; the event type is the trophy type."""

    _attr_translation_key = "trophy_earned"
    _attr_event_types = TROPHY_TYPES

    def __init__(self, runtime: PsnRuntimeData) -> None:
        """Fix the identity."""
        super().__init__(runtime, "trophy_earned")

    async def async_added_to_hass(self) -> None:
        """Follow new trophies."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.runtime.trophies.async_add_event_listener(self._handle_trophy)
        )

    @callback
    def _handle_trophy(self, trophy: Trophy) -> None:
        """Fire the event."""
        if trophy.type not in TROPHY_TYPES:
            return
        self._trigger_event(
            trophy.type,
            {
                "trophy_name": trophy.name,
                "trophy_detail": trophy.detail,
                "game": trophy.game,
                "rarity": trophy.rarity,
                "earn_rate": trophy.earn_rate,
                "earned_at": trophy.earned_at.isoformat() if trophy.earned_at else None,
            },
        )
        self.async_write_ha_state()
