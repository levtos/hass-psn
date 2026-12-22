"""Values that survive a restart or a PSN outage."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .models import (
    Account,
    Game,
    GameDetails,
    Library,
    TrophyIndexEntry,
    from_json,
    to_json,
)
from .sessions import SessionLog

_LOGGER = logging.getLogger(__name__)
SAVE_DELAY_SECONDS = 300


@dataclass
class CacheData:
    """Content of the store."""

    game: Game | None = None
    account: Account | None = None
    library: Library | None = None
    details: dict[str, GameDetails] = field(default_factory=dict)
    trophies: dict[str, TrophyIndexEntry] = field(default_factory=dict)
    friend_names: dict[str, str] = field(default_factory=dict)
    last_online: datetime | None = None
    sessions: SessionLog = field(default_factory=SessionLog)


class PsnCache:
    """Local store of one config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize the store."""
        self.data = CacheData()
        self._store: Store[dict] = Store(
            hass, 1, f"{DOMAIN}.{entry_id}", private=True, atomic_writes=True
        )
        self._save_pending = False

    async def async_load(self) -> None:
        """Load stored values; unreadable content only costs a new download."""
        try:
            if stored := await self._store.async_load():
                self.data = from_json(CacheData, stored)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            _LOGGER.warning(
                "Ignoring unreadable stored PSN values (%s)", type(error).__name__
            )

    @callback
    def async_request_save(self) -> None:
        """Save soon. Further changes must not postpone a pending save."""
        if not self._save_pending:
            self._save_pending = True
            self._store.async_delay_save(self._content, SAVE_DELAY_SECONDS)

    def _content(self) -> dict:
        self._save_pending = False
        return to_json(self.data)

    async def async_save(self) -> None:
        """Save immediately."""
        await self._store.async_save(self._content())

    async def async_remove(self) -> None:
        """Delete the stored values."""
        await self._store.async_remove()
