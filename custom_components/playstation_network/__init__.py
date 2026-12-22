"""The PSN integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from homeassistant.const import CONF_NAME, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import discovery
from homeassistant.helpers import entity_registry as er

from .api import AUTH_ERRORS, PsnApi
from .cache import PsnCache
from .console import ConsoleMonitor
from .console_coordinator import Ps5ConsoleCoordinator
from .const import (
    CONF_ACCOUNT_ID,
    CONF_FRIENDS_ONLINE,
    CONF_NOTIFY_GROUPS,
    CONF_NPSSO,
    CONF_PS5_HOST,
    DOMAIN,
)
from .coordinator import (
    AccountCoordinator,
    FriendsCoordinator,
    GameCoordinator,
    GroupsCoordinator,
    LibraryCoordinator,
    PresenceCoordinator,
    PsnConfigEntry,
    PsnRuntimeData,
    SessionTracker,
    TrophyLog,
)
from .player_state import PS5, player_unique_id

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.MEDIA_PLAYER,
    Platform.NOTIFY,
    Platform.SENSOR,
]
NOTIFY_LOADED = f"{DOMAIN}_notify_loaded"

_LOGGER: logging.Logger = logging.getLogger(__package__)


async def async_setup_entry(hass: HomeAssistant, entry: PsnConfigEntry) -> bool:
    """Set up PSN from a config entry."""
    api = PsnApi(hass, entry.data[CONF_NPSSO], entry.data.get(CONF_ACCOUNT_ID))
    username = entry.data.get(CONF_USERNAME) or entry.unique_id
    try:
        await api.async_setup()
        if not username:
            await api.async_request(api.identify)
            username = api.online_id
    except AUTH_ERRORS as error:
        raise ConfigEntryAuthFailed(
            f"PSN authentication failed ({type(error).__name__})"
        ) from error
    except Exception as error:
        raise ConfigEntryNotReady(
            f"PSN is not reachable ({type(error).__name__})"
        ) from error

    cache = PsnCache(hass, entry.entry_id)
    await cache.async_load()

    presence = PresenceCoordinator(hass, api, cache, config_entry=entry)
    try:
        await presence.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # Stored values are better than no entities during a PSN outage.
        if cache.data.game is None and cache.data.account is None:
            raise

    local = None
    if ps5_host := (entry.options.get(CONF_PS5_HOST) or "").strip():
        local = Ps5ConsoleCoordinator(hass, ps5_host, entry)
        await local.async_refresh()

    data = {**entry.data, CONF_USERNAME: username}
    if api.account_id is not None:
        data[CONF_ACCOUNT_ID] = api.account_id
    if data != dict(entry.data) or entry.unique_id is None:
        hass.config_entries.async_update_entry(
            entry, data=data, unique_id=entry.unique_id or username
        )

    monitor = ConsoleMonitor(hass, entry, local, presence)
    trophies = TrophyLog(cache)
    account = AccountCoordinator(hass, api, cache, config_entry=entry)

    @callback
    def refresh_account() -> None:
        entry.async_create_background_task(
            hass, account.async_request_refresh(), "psn account refresh"
        )

    game = GameCoordinator(
        hass,
        api,
        cache,
        monitor,
        trophies,
        config_entry=entry,
        on_new_trophy=refresh_account,
    )
    library = LibraryCoordinator(hass, api, cache, trophies, config_entry=entry)
    sessions = SessionTracker(hass, cache, monitor)
    friends = groups = None
    if entry.options.get(CONF_FRIENDS_ONLINE):
        friends = FriendsCoordinator(hass, api, cache, config_entry=entry)
        await friends.async_refresh()
    if entry.options.get(CONF_NOTIFY_GROUPS):
        groups = GroupsCoordinator(hass, api, cache, config_entry=entry)
        await groups.async_refresh()

    entry.runtime_data = PsnRuntimeData(
        username=username,
        api=api,
        cache=cache,
        local=local,
        presence=presence,
        monitor=monitor,
        trophies=trophies,
        game=game,
        account=account,
        library=library,
        sessions=sessions,
        friends=friends,
        groups=groups,
    )
    monitor.async_start()
    entry.async_on_unload(monitor.async_stop)
    entry.async_on_unload(sessions.async_start())
    entry.async_on_unload(game.async_start())
    entry.async_on_unload(library.async_start())
    for coordinator in (presence, game, account, library, friends, groups, local):
        if coordinator is not None:
            entry.async_on_unload(coordinator.async_shutdown)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    refresh_account()
    _async_load_notify_service(hass, entry)
    return True


@callback
def _async_load_notify_service(hass: HomeAssistant, entry: PsnConfigEntry) -> None:
    """Load the notify service once; it finds the session itself after reloads."""
    loaded: set[str] = hass.data.setdefault(NOTIFY_LOADED, set())
    if entry.entry_id in loaded:
        return
    loaded.add(entry.entry_id)
    hass.async_create_task(
        discovery.async_load_platform(
            hass,
            Platform.NOTIFY,
            DOMAIN,
            {CONF_NAME: entry.title, "entry_id": entry.entry_id},
            {},
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: PsnConfigEntry) -> bool:
    """Unload a config entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.cache.async_save()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: PsnConfigEntry) -> None:
    """Delete the stored values together with the entry."""
    await PsnCache(hass, entry.entry_id).async_remove()


async def async_migrate_entry(hass: HomeAssistant, entry: PsnConfigEntry) -> bool:
    """Migrate old entries without a PSN request."""
    if entry.version >= 4:
        return True
    username = _stored_username(hass, entry)
    if entry.version == 1:
        if username is None:
            _LOGGER.error("Cannot migrate a PSN entry without a stored account")
            return False
        await _migrate_version_1(hass, entry, username)
    if entry.version < 3 and username is not None:
        registry = er.async_get(hass)
        if entity_id := registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{username.lower()}_psn_about_me_attr"
        ):
            registry.async_remove(entity_id)

    # The NPSSO was stored twice: as "npsso" and again inside "data".
    nested = entry.data.get("data")
    npsso = entry.data.get(CONF_NPSSO) or (
        nested.get(CONF_NPSSO) if isinstance(nested, Mapping) else None
    )
    data: dict[str, Any] = {CONF_NPSSO: npsso or ""}
    if username is not None:
        data[CONF_USERNAME] = username
    hass.config_entries.async_update_entry(entry, data=data, version=4)
    return True


def _stored_username(hass: HomeAssistant, entry: PsnConfigEntry) -> str | None:
    """Return the name the existing entities and the device are based on."""
    identifiers = [
        identifier[1]
        for device in sorted(
            dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id),
            key=lambda device: device.created_at,
        )
        for identifier in device.identifiers
        if identifier[0] == DOMAIN and identifier[1] != "PSN"
    ]
    if identifiers:
        return identifiers[-1]
    return entry.data.get(CONF_USERNAME) or entry.unique_id


async def _migrate_version_1(
    hass: HomeAssistant, entry: PsnConfigEntry, username: str
) -> None:
    """Make the unique IDs and the device identifier depend on the account."""
    prefix = username.lower()
    new_unique_ids = {
        (Platform.SENSOR, "psn_psn_status"): f"{prefix}_psn_status",
        (Platform.SENSOR, "psn_psn_trophies"): f"{prefix}_psn_trophy_level",
        (Platform.MEDIA_PLAYER, "PS5_console"): player_unique_id(username, PS5),
    }

    @callback
    def migrate(entity: er.RegistryEntry) -> dict[str, Any] | None:
        new = new_unique_ids.get((entity.domain, entity.unique_id))
        return {"new_unique_id": new} if new else None

    await er.async_migrate_entries(hass, entry.entry_id, migrate)
    devices = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if (DOMAIN, "PSN") in device.identifiers:
            devices.async_update_device(device.id, new_identifiers={(DOMAIN, username)})
