"""Separate console and PlayStation App media players."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components import playstation_network as integration
from custom_components.playstation_network import config_flow, media_player
from custom_components.playstation_network import console as console_module
from custom_components.playstation_network.cache import CacheData
from custom_components.playstation_network.console import ConsoleMonitor
from custom_components.playstation_network.const import (
    CONF_CONSOLE_ON_THRESHOLD,
    CONF_POWER_SENSOR,
)
from custom_components.playstation_network.coordinator import PresenceCoordinator
from custom_components.playstation_network.models import Presence
from custom_components.playstation_network.player_state import (
    active_console_title,
    derive_console_on,
    derive_power_evidence,
    select_console_platform,
)

pytestmark = pytest.mark.asyncio

POWER = "sensor.test_power"
PS5_ID = "test-account_ps5_console"
PS4_ID = "test-account_ps4_console"
APP_ID = "test-account_mobile_app_console"


def psn_data(platform="PS5", online="online", title_format=None, primary=True):
    """Return a synthetic presence; platform=None means PSN omitted the block."""
    basic = {
        "availability": "availableToPlay" if online == "online" else "unavailable",
        "primaryPlatformInfo": (
            {"onlineStatus": online, "platform": platform}
            if platform
            else primary and {}
        ),
        "gameTitleInfoList": (
            [
                {
                    "npTitleId": "TEST00001",
                    "titleName": "Test title",
                    "format": title_format,
                    "conceptIconUrl": "https://example.invalid/ps5",
                    "npTitleIconUrl": "https://example.invalid/ps4",
                }
            ]
            if title_format
            else []
        ),
    }
    return Presence.from_api({"basicPresence": basic})


def english_name(player):
    """Return the name users see; it comes from the translation."""
    path = Path(media_player.__file__).parent / "translations" / "en.json"
    names = json.loads(path.read_text("utf-8"))["entity"]["media_player"]
    return names[player.translation_key]["name"]


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    """Set up the real platform with a controllable registry, sensor and timer."""
    hass = HomeAssistant(str(tmp_path))
    timers = []

    def call_later(_hass, delay, action):
        timer = SimpleNamespace(delay=delay, action=action, cancelled=False)
        timers.append(timer)
        return lambda: setattr(timer, "cancelled", True)

    monkeypatch.setattr(console_module, "async_call_later", call_later)
    monkeypatch.setattr(media_player.er, "async_get", Mock())

    async def setup(data, *, registered=(), local=None, power=None, options=None):
        monkeypatch.setattr(
            media_player.er,
            "async_entries_for_config_entry",
            Mock(return_value=[SimpleNamespace(unique_id=uid) for uid in registered]),
        )
        coordinator = PresenceCoordinator(hass, Mock(), Mock())
        coordinator.data = data
        local_coordinator = None
        if local is not None:
            local_coordinator = SimpleNamespace(
                data=SimpleNamespace(value=local),
                listeners=[],
            )

            def add_listener(listener):
                local_coordinator.listeners.append(listener)
                return lambda: local_coordinator.listeners.remove(listener)

            local_coordinator.async_add_listener = add_listener
        options = dict(options or {})
        if power is not None:
            hass.states.async_set(POWER, str(power))
            options[CONF_POWER_SENSOR] = POWER
        entry = SimpleNamespace(
            entry_id="test",
            options=options,
            async_create_background_task=lambda _hass, task, _name: task.close(),
        )
        monitor = ConsoleMonitor(hass, entry, local_coordinator, coordinator)
        monitor.async_start()
        entry.runtime_data = SimpleNamespace(
            username="Test-Account",
            presence=coordinator,
            monitor=monitor,
            game=SimpleNamespace(data=None, async_add_listener=lambda _: lambda: None),
            cache=SimpleNamespace(data=CacheData()),
        )
        players = []
        await media_player.async_setup_entry(hass, entry, players.extend)
        for player in players:
            player.hass = hass
            player.async_write_ha_state = Mock()
            await player.async_added_to_hass()
        console, app = players
        return SimpleNamespace(
            console=console,
            app=app,
            coordinator=coordinator,
            local=local_coordinator,
            monitor=monitor,
        )

    try:
        yield SimpleNamespace(hass=hass, setup=setup, timers=timers)
    finally:
        await hass.async_stop(force=True)


async def test_start_with_app_keeps_console_identity(env):
    result = await env.setup(psn_data("MOBILE_APP"), registered=[PS5_ID, APP_ID])
    assert (result.console.unique_id, english_name(result.console)) == (
        PS5_ID,
        "PS5 Console",
    )
    assert (result.app.unique_id, english_name(result.app)) == (
        APP_ID,
        "PlayStation App",
    )
    icons = json.loads(
        Path(media_player.__file__).with_name("icons.json").read_text("utf-8")
    )["entity"]["media_player"]
    assert icons[result.app.translation_key]["default"] == "mdi:cellphone"


@pytest.mark.parametrize("primary", [True, None])
async def test_start_without_platform_creates_both_players(env, primary):
    result = await env.setup(psn_data(None, primary=primary))
    assert result.console.unique_id == PS5_ID
    assert result.app.unique_id == APP_ID
    assert result.console.state is MediaPlayerState.OFF
    assert result.app.state is MediaPlayerState.OFF


async def test_missing_title_block_does_not_raise(env):
    presence = {
        "availability": "availableToPlay",
        "primaryPlatformInfo": {"onlineStatus": "online", "platform": "PS5"},
        "gameTitleInfoList": None,
    }
    result = await env.setup(Presence.from_api({"basicPresence": presence}))
    assert result.console.state is MediaPlayerState.ON
    assert result.console.media_image_url is None


async def test_platform_changes_never_change_identities(env):
    result = await env.setup(psn_data("PS5"))
    for platform in ("MOBILE_APP", "PS5", "PSPC", None):
        result.coordinator.data = psn_data(platform)
        assert (result.console.unique_id, english_name(result.console)) == (
            PS5_ID,
            "PS5 Console",
        )
        assert (result.app.unique_id, english_name(result.app)) == (
            APP_ID,
            "PlayStation App",
        )


async def test_psn_failure_does_not_change_identities(env):
    result = await env.setup(psn_data("PS5"))
    result.coordinator._async_update_data = AsyncMock(side_effect=UpdateFailed("test"))
    await result.coordinator.async_refresh()
    assert not result.coordinator.last_update_success
    assert not result.console.available and not result.app.available
    assert (result.console.unique_id, result.app.unique_id) == (PS5_ID, APP_ID)


async def test_ps4_only_account_stays_ps4(env):
    result = await env.setup(
        psn_data("PS4", title_format="ps4"), registered=[PS4_ID, APP_ID]
    )
    assert (result.console.unique_id, english_name(result.console)) == (
        PS4_ID,
        "PS4 Console",
    )
    assert result.console.state is MediaPlayerState.PLAYING
    assert result.console.media_image_url == "https://example.invalid/ps4"


async def test_existing_ps5_wins_over_ps4():
    assert select_console_platform("Test-Account", {PS4_ID, PS5_ID}) == "PS5"
    assert select_console_platform("Test-Account", set()) == "PS5"


async def test_app_online_with_console_without_power(env):
    result = await env.setup(psn_data("MOBILE_APP"), power=0)
    assert result.console.state is MediaPlayerState.OFF
    assert result.console.media_title is None
    assert result.app.state is MediaPlayerState.ON
    assert result.app.media_title is None


@pytest.mark.parametrize(
    "power, options, state, title",
    [
        (55, {}, MediaPlayerState.ON, "Browsing the menu"),
        (40, {}, MediaPlayerState.ON, "Browsing the menu"),
        (39, {}, MediaPlayerState.OFF, None),
        (39, {CONF_CONSOLE_ON_THRESHOLD: 30}, MediaPlayerState.ON, "Browsing the menu"),
        (39, {CONF_CONSOLE_ON_THRESHOLD: "bad"}, MediaPlayerState.OFF, None),
    ],
)
async def test_power_threshold_without_title(env, power, options, state, title):
    result = await env.setup(psn_data("PS5", "offline"), power=power, options=options)
    assert result.console.state is state
    assert result.console.media_title == title


async def test_title_plays_while_app_is_primary_device(env):
    result = await env.setup(psn_data("MOBILE_APP", title_format="PS5"), power=55)
    assert result.console.state is MediaPlayerState.PLAYING
    assert result.console.media_title == "Test title"
    assert result.console.media_image_url == "https://example.invalid/ps5"
    assert result.app.state is MediaPlayerState.ON
    assert result.app.media_title is None


async def test_stale_title_is_hidden_without_power(env):
    result = await env.setup(psn_data("PS5", title_format="PS5"), power=0)
    assert result.console.state is MediaPlayerState.OFF
    assert result.console.media_title is None
    assert result.console.media_image_url is None


async def test_local_status_beats_power(env):
    standby = await env.setup(
        psn_data("PS5", title_format="PS5"), local="STANDBY", power=100
    )
    assert standby.console.state is MediaPlayerState.OFF
    awake = await env.setup(psn_data(None), local="AWAKE", power=0)
    assert awake.console.state is MediaPlayerState.ON


@pytest.mark.parametrize(
    "platform, online, expected",
    [
        ("PS5", "online", True),
        ("PS4", "online", True),
        ("PS5", "offline", False),
        ("MOBILE_APP", "online", False),
        ("PSPC", "online", False),
        (None, "online", False),
    ],
)
async def test_psn_decides_without_physical_evidence(platform, online, expected):
    assert derive_console_on(None, None, psn_data(platform, online)) is expected


async def test_invalid_power_falls_back_to_psn(env):
    result = await env.setup(psn_data("PS5"), power="unavailable")
    assert result.console.state is MediaPlayerState.ON


async def test_only_console_titles_count():
    assert derive_power_evidence(None, 40) is None
    assert active_console_title(psn_data("PSPC", title_format="PSPC")) is None
    data = psn_data("PS5", title_format="PS5")
    without_format = replace(data, title=replace(data.title, format=None))
    assert active_console_title(without_format) is None


async def test_local_update_writes_console_state(env):
    result = await env.setup(psn_data(None), local="STANDBY")
    result.local.data = SimpleNamespace(value="AWAKE")
    for listener in list(result.local.listeners):
        listener()
    result.console.async_write_ha_state.assert_called_once()
    assert result.console.state is MediaPlayerState.ON


async def test_power_change_is_debounced_despite_continuous_updates(env):
    result = await env.setup(psn_data(None), power=0)
    for watts in (55, 61, 58):
        env.hass.states.async_set(POWER, str(watts))
        await env.hass.async_block_till_done()
    assert len(env.timers) == 1  # new watt values do not postpone the update
    assert env.timers[0].delay == 5
    assert result.console.state is MediaPlayerState.OFF
    env.timers[0].action(None)
    assert result.console.state is MediaPlayerState.ON
    result.console.async_write_ha_state.assert_called_once()


async def test_short_power_peak_is_ignored(env):
    result = await env.setup(psn_data(None), power=0)
    for watts in (55, 1):
        env.hass.states.async_set(POWER, str(watts))
        await env.hass.async_block_till_done()
    assert [timer.cancelled for timer in env.timers] == [True]
    assert result.console.state is MediaPlayerState.OFF


async def test_unload_removes_timer_and_listeners(env):
    result = await env.setup(psn_data(None), local="STANDBY", power=0)
    env.hass.states.async_set(POWER, "55")
    await env.hass.async_block_till_done()
    # Entity.async_remove needs a full platform; run its two cleanup steps.
    result.console._call_on_remove_callbacks()
    await result.console.async_will_remove_from_hass()
    result.monitor.async_stop()
    assert env.timers[0].cancelled
    assert not result.local.listeners
    env.hass.states.async_set(POWER, "0")
    env.hass.states.async_set(POWER, "60")
    await env.hass.async_block_till_done()
    assert len(env.timers) == 1


async def test_legacy_migration_uses_fixed_console_id(env, monkeypatch):
    """Run the real entry migration; it no longer depends on live PSN data."""
    monkeypatch.setattr(
        integration.dr, "async_entries_for_config_entry", Mock(return_value=[])
    )
    monkeypatch.setattr(integration.dr, "async_get", Mock())
    registry = Mock()
    registry.async_get_entity_id.return_value = None
    monkeypatch.setattr(integration.er, "async_get", Mock(return_value=registry))
    migrated = []

    async def migrate(_hass, _entry_id, migrate_entry):
        for domain, unique_id in (
            ("media_player", "PS5_console"),
            ("sensor", "psn_psn_status"),
            ("sensor", "psn_psn_trophies"),
            ("sensor", "unrelated"),
        ):
            entity = SimpleNamespace(domain=domain, unique_id=unique_id)
            migrated.append(migrate_entry(entity))

    monkeypatch.setattr(integration.er, "async_migrate_entries", migrate)
    env.hass.config_entries = Mock()
    entry = SimpleNamespace(
        entry_id="test",
        title="Test",
        unique_id="Test-Account",
        version=1,
        data={"npsso": "test-only"},
        options={},
    )
    assert await integration.async_migrate_entry(env.hass, entry)
    assert migrated == [
        {"new_unique_id": PS5_ID},
        {"new_unique_id": "test-account_psn_status"},
        {"new_unique_id": "test-account_psn_trophy_level"},
        None,
    ]
    env.hass.config_entries.async_update_entry.assert_called_once_with(
        entry, data={"npsso": "test-only", "username": "Test-Account"}, version=4
    )


async def test_options_flow_offers_threshold_with_default(monkeypatch):
    flow = config_flow.PlaystationNetworkOptionsFlowHandler()
    monkeypatch.setattr(
        type(flow), "config_entry", property(lambda _self: SimpleNamespace(options={}))
    )
    result = await flow.async_step_init()
    assert result["data_schema"]({})[CONF_CONSOLE_ON_THRESHOLD] == 40


async def test_every_language_describes_the_new_option():
    root = Path(media_player.__file__).parent
    for path in [root / "strings.json", *(root / "translations").glob("*.json")]:
        step = json.loads(path.read_text("utf-8"))["options"]["step"]["entities"]
        assert step["data"][CONF_CONSOLE_ON_THRESHOLD], path.name
        assert step["data_description"][CONF_CONSOLE_ON_THRESHOLD], path.name
