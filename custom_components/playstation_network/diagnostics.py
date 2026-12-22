"""Diagnostics without credentials or personal data."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCOUNT_ID,
    CONF_NPSSO,
    CONF_POWER_SENSOR,
    CONF_PS5_HOST,
)
from .coordinator import PsnConfigEntry, PsnCoordinator
from .models import to_json

TO_REDACT = {
    CONF_NPSSO,
    CONF_ACCOUNT_ID,
    CONF_PS5_HOST,
    CONF_POWER_SENSOR,
    "username",
    "title",
    "unique_id",
    "about_me",
    "avatar_url",
    "image_url",
    "icon_url",
    "ps4_image_url",
    "ps5_image_url",
}


def _stage(coordinator: PsnCoordinator | None) -> dict[str, Any] | None:
    if coordinator is None:
        return None
    error = coordinator.last_exception
    interval = coordinator.update_interval
    return {
        "last_update_success": coordinator.last_update_success,
        "last_error": str(error) if error else None,
        "update_interval": interval.total_seconds() if interval else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PsnConfigEntry
) -> dict[str, Any]:
    """Return an explicit selection; friends and groups only as numbers."""
    runtime = entry.runtime_data
    monitor = runtime.monitor
    game = runtime.game.data
    library = runtime.library.data
    presence = to_json(runtime.presence.data)
    return {
        "entry": {
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "requests_last_15_minutes": runtime.api.requests_in_window,
        "stages": {
            "presence": _stage(runtime.presence),
            "game": _stage(runtime.game),
            "account": _stage(runtime.account),
            "library": _stage(runtime.library),
            "friends": _stage(runtime.friends),
            "groups": _stage(runtime.groups),
        },
        "console": {
            "local_status": monitor.local_status,
            "is_on": monitor.is_on,
            "has_physical_evidence": monitor.has_physical_evidence,
            "has_title": monitor.title is not None,
        },
        "presence": {
            key: presence[key] for key in ("online_status", "platform", "available")
        },
        "game": {
            "title_id": game.title_id,
            "format": game.format,
            "has_details": game.details is not None,
            "has_stats": game.stats is not None,
            "trophies": len(game.trophies),
        }
        if game
        else None,
        "account": async_redact_data(to_json(runtime.account.data), TO_REDACT)
        if runtime.account.data
        else None,
        "library": {
            "fetched_at": library.fetched_at.isoformat(),
            "games": len(library.stats),
            "indexed_trophy_sets": len(runtime.cache.data.trophies),
        }
        if library
        else None,
        "friends": len(runtime.friends._ids) if runtime.friends else None,
        "groups": len(runtime.groups.data) if runtime.groups else None,
    }
