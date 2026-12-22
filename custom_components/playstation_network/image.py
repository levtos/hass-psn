"""Images of the PSN integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.image import ImageEntity, ImageEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import PsnConfigEntry, PsnRuntimeData
from .entity import PsnEntity


@dataclass(frozen=True, kw_only=True)
class PsnImageDescription(ImageEntityDescription):
    """Describe where an image comes from."""

    source: str
    url_fn: Callable[[PsnRuntimeData], str | None]


IMAGES = (
    PsnImageDescription(
        key="playstation_avatar",
        translation_key="avatar",
        source="account",
        url_fn=lambda data: data.account.data.avatar_url if data.account.data else None,
    ),
    PsnImageDescription(
        key="game_cover",
        translation_key="game_cover",
        source="game",
        url_fn=lambda data: data.game.data.image_url if data.game.data else None,
    ),
    PsnImageDescription(
        key="last_trophy_image",
        translation_key="last_trophy",
        source="trophies",
        url_fn=lambda data: (
            data.trophies.latest.icon_url if data.trophies.latest else None
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PsnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the images."""
    async_add_entities(
        PsnImage(hass, entry.runtime_data, description) for description in IMAGES
    )


class PsnImage(PsnEntity, ImageEntity):
    """An image PSN provides as URL."""

    entity_description: PsnImageDescription

    def __init__(
        self,
        hass: HomeAssistant,
        runtime: PsnRuntimeData,
        description: PsnImageDescription,
    ) -> None:
        """Initialize the image."""
        ImageEntity.__init__(self, hass)
        PsnEntity.__init__(
            self, runtime, description.key, getattr(runtime, description.source)
        )
        self.entity_description = description
        self._update_url()

    @callback
    def _update_url(self) -> bool:
        """Take over a new URL and drop the picture of the old one."""
        url = self.entity_description.url_fn(self.runtime)
        if url == getattr(self, "_current_url", None):
            return False
        self._current_url = url
        self._attr_image_url = url
        self._cached_image = None
        self._attr_image_last_updated = dt_util.utcnow() if url else None
        return True

    @callback
    def _handle_update(self) -> None:
        """Write a state only for a new image."""
        if self._update_url():
            self.async_write_ha_state()
