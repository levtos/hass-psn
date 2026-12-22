"""End-to-end behavior of version 1.0.0 in a real Home Assistant core."""

import itertools
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ACCOUNT_ID, DOMAIN, NPSSO, POWER, START, USERNAME
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from ps5_remoteplay import DeviceNotFound

from custom_components.playstation_network import console_coordinator
from custom_components.playstation_network.diagnostics import (
    async_get_config_entry_diagnostics,
)

pytestmark = pytest.mark.asyncio

GAME_1 = "TEST00001_00"
GAME_2 = "TEST00002_00"
OPTIONS = {"attributes_as_entities": True, "power_sensor": POWER}


async def start(ha, *, power=0, title=None, options=None):
    """Set up the entry with a power sensor."""
    ha.psn.title = title
    ha.hass.states.async_set(POWER, str(power))
    await ha.add_entry(options={**OPTIONS, **(options or {})})
    assert ha.entry.state is ConfigEntryState.LOADED


async def test_console_off_shows_last_game_but_player_stays_off(ha):
    ha.psn.online = "offline"
    await start(ha)
    assert ha.player.state == "off"
    assert "media_title" not in ha.player.attributes
    assert "media_content_id" not in ha.player.attributes
    assert ha.value("psn_title_name_attr") == "First test game"
    assert float(ha.value("psn_play_duration_attr")) == 57.0
    assert ha.value("psn_play_count_attr") == "19"
    assert ha.value("last_played") == (START - timedelta(days=1)).isoformat()
    assert ha.value("last_online") == (START - timedelta(days=1)).isoformat()


async def test_values_are_numbers_and_texts_readable(ha):
    await start(ha)
    duration = ha.get("psn_play_duration_attr").attributes
    assert duration["device_class"] == "duration"
    assert duration["unit_of_measurement"] == "h"
    assert duration["state_class"] == "measurement"
    assert ha.value("average_session") == "180"  # 57 h in 19 starts
    assert ha.value("psn_star_rating_attr") == "4.35"
    assert ha.value("psn_trophy_title_progress_attr") == "25"
    assert ha.value("psn_title_genre_attr") == "Third Person Shooter, Action"
    assert ha.value("psn_title_description_attr") == "A short text."
    assert [
        ha.value(f"game_trophies_{key}") for key in ("earned", "total", "open")
    ] == [
        "1",
        "4",
        "3",
    ]
    assert ha.get("game_trophies_earned").attributes["dlc"] == [
        {"name": "Test DLC", "earned": 0, "total": 1, "progress": 0}
    ]


async def test_account_and_library_values(ha):
    await start(ha)
    assert ha.value("psn_trophy_level") == "100"
    assert [ha.value(f"trophies_{kind}") for kind in ("platinum", "total")] == [
        "1",
        "10",
    ]
    assert ha.value("has_playstation_plus") == "Active"
    assert ha.value("has_playstation_plus", "binary_sensor") == "on"
    assert ha.value("games_played") == "unknown"
    await ha.advance(200)
    assert ha.value("games_played") == "2"
    assert float(ha.value("total_play_time")) == 59
    assert ha.value("games_completed") == "0"
    most = ha.get("most_played_game")
    assert most.state == "First test game"
    assert [item["hours"] for item in most.attributes["top_games"]] == [57.0, 2.0]
    assert ha.psn.count("gamelist") == 2  # last game and library
    await ha.advance(23 * 3600)
    assert ha.psn.count("gamelist") == 2
    await ha.advance(3700)
    assert ha.psn.count("gamelist") == 3


async def test_restart_without_psn_shows_stored_values(ha):
    await start(ha)
    await ha.advance(200)
    expected = {
        key: ha.value(key)
        for key in (
            "psn_title_name_attr",
            "psn_play_duration_attr",
            "psn_trophy_level",
            "games_played",
            "last_trophy",
        )
    }
    ha.psn.failures = {
        "playstation": ConnectionError("down"),
        "sony": ConnectionError(),
    }
    ha.hass.states.async_set(POWER, "0")
    await ha.restart()
    assert ha.entry.state is ConfigEntryState.LOADED
    assert {key: ha.value(key) for key in expected} == expected
    assert ha.value("psn_status") == "unavailable"
    ha.psn.failures = {}
    await ha.advance(120)
    assert ha.value("psn_status") == "Online"


async def test_game_without_trophies_keeps_everything_else(ha):
    ha.psn.add_game("TEST00003_00", "No trophies", hours=1, count=1, age=0, trophies=0)
    await start(ha, power=100, title="TEST00003_00")
    assert ha.player.state == "playing"
    assert ha.value("psn_status") == "Playing"
    assert float(ha.value("psn_play_duration_attr")) == 1
    assert ha.value("game_trophies_total") == "0"
    assert ha.value("psn_trophy_level") == "100"
    unavailable = [
        state.entity_id
        for state in ha.hass.states.async_all()
        if state.state == "unavailable" and state.entity_id != POWER
    ]
    # Without local evidence and with a running console, this was already so.
    assert unavailable == [ha.entity_id("psn_console_status")]


@pytest.mark.parametrize(
    "path, affected, unaffected",
    [
        ("trophyTitles", "game_trophies_total", "psn_play_duration_attr"),
        ("gamelist", "psn_play_duration_attr", "game_trophies_total"),
        ("concepts", "psn_title_genre_attr", "psn_play_duration_attr"),
        ("trophySummary", "psn_trophy_level", "about_me"),
    ],
)
@pytest.mark.parametrize("status", [403, 404, 500])
async def test_only_the_missing_part_is_missing(ha, path, affected, unaffected, status):
    ha.psn.failures = {path: status}
    await start(ha, power=100, title=GAME_1)
    await ha.advance(10)
    assert ha.value(affected) == "unknown"
    assert ha.value(unaffected) not in ("unknown", "unavailable")
    assert ha.value("psn_status") == "Playing"
    assert ha.player.attributes["media_title"] == "First test game"
    ha.psn.failures = {}
    await ha.advance(16 * 60)
    if status == 500 or path != "concepts":  # details are asked once per start
        assert ha.value(affected) != "unknown"


async def test_title_change_updates_all_values(ha):
    await start(ha, power=100, title=GAME_1)
    attributes = ha.player.attributes
    assert attributes["media_content_id"] == GAME_1
    assert attributes["concept_id"] == "4711"
    assert attributes["format"] == "PS5"
    assert attributes["genres"] == ["Third Person Shooter", "Action"]
    cover = ha.value("game_cover", "image")
    ha.psn.title = GAME_2
    await ha.advance(30)
    assert ha.player.attributes["media_title"] == "Second test game"
    assert ha.value("psn_title_name_attr") == "Second test game"
    assert float(ha.value("psn_play_duration_attr")) == 2
    assert ha.value("game_cover", "image") != cover
    ha.psn.title = None
    await ha.advance(30)
    assert ha.player.state == "on"
    assert ha.player.attributes["media_title"] == "Browsing the menu"
    assert ha.value("psn_title_name_attr") == "Second test game"


async def test_statistics_are_read_once_after_the_game(ha):
    await start(ha, power=100, title=GAME_1)
    ha.psn.games[GAME_1].hours = 58
    ha.psn.title = None
    await ha.advance(80)
    assert float(ha.value("psn_play_duration_attr")) == 58
    count = ha.psn.count("gamelist")
    await ha.advance(60)
    assert ha.psn.count("gamelist") == count


async def test_outage_keeps_title_for_30_minutes(ha):
    await start(ha, power=100, title=GAME_1)
    ha.psn.failures = {"basicPresences": ConnectionError("down")}
    await ha.advance(60)
    assert ha.value("psn_status") == "unavailable"
    assert ha.player.state == "playing"
    await ha.advance(28 * 60)
    assert ha.player.attributes["media_title"] == "First test game"
    await ha.advance(2 * 60)
    assert ha.player.state == "on"
    assert ha.player.attributes["media_title"] == "Browsing the menu"
    assert ha.value("psn_title_name_attr") == "First test game"
    ha.psn.failures = {}
    await ha.advance(60)
    assert ha.player.state == "playing"


async def test_title_does_not_survive_switching_off_during_outage(ha):
    await start(ha, power=100, title=GAME_1)
    ha.psn.failures = {"basicPresences": ConnectionError("down")}
    await ha.advance(60)
    await ha.set_power(0)
    assert ha.player.state == "off"
    assert "media_title" not in ha.player.attributes
    await ha.set_power(100)
    assert ha.player.attributes["media_title"] == "Browsing the menu"


async def test_player_without_physical_evidence_follows_psn(ha):
    ha.psn.title = GAME_1
    await ha.add_entry(options={})
    assert ha.player.state == "playing"
    ha.psn.failures = {"basicPresences": 503}
    await ha.advance(64)
    assert ha.player.state == "unavailable"


async def test_console_start_reads_presence_immediately(ha):
    await start(ha, power=0)
    await ha.advance(20)
    count = ha.psn.count("basicPresences")
    await ha.set_power(100)
    assert ha.psn.count("basicPresences") == count + 1


async def test_new_trophy_fires_exactly_one_event(ha):
    events = []
    await start(ha, power=100, title=GAME_1)
    entity_id = ha.entity_id("trophy_earned", "event")
    ha.hass.bus.async_listen(
        "state_changed",
        lambda event: (
            events.append(event.data["new_state"])
            if event.data["entity_id"] == entity_id
            else None
        ),
    )
    await ha.advance(200)  # includes the library with old trophies
    assert ha.hass.states.get(entity_id).state == "unknown"
    assert ha.value("last_trophy") == "First test game trophy 1"
    level_requests = ha.psn.count("trophySummary")
    ha.psn.earn(GAME_1, 2)
    await ha.advance(20 * 60)
    assert len(events) == 1
    assert events[0].attributes["event_type"] == "silver"
    assert events[0].attributes["trophy_name"] == "First test game trophy 2"
    assert events[0].attributes["game"] == "First test game"
    assert events[0].attributes["rarity"] == "rare"
    assert ha.value("last_trophy") == "First test game trophy 2"
    assert ha.psn.count("trophySummary") >= level_requests + 2

    ha.hass.states.async_set(POWER, "100")
    await ha.restart()
    restored = ha.hass.states.get(entity_id).state
    await ha.advance(10 * 60)
    assert ha.hass.states.get(entity_id).state == restored


async def test_trophy_of_the_previous_game_is_not_lost(ha):
    await start(ha, power=100, title=GAME_1)
    ha.psn.earn(GAME_1, 0)
    ha.psn.title = GAME_2
    await ha.advance(30)
    event = ha.get("trophy_earned", "event")
    assert event.attributes["event_type"] == "platinum"
    assert event.attributes["rarity"] == "ultra_rare"
    assert ha.value("psn_title_name_attr") == "Second test game"
    await ha.advance(200)
    assert ha.value("rarest_trophy") == "First test game trophy 0"


async def test_hidden_open_trophy_stays_hidden(ha):
    await start(ha, power=100, title=GAME_1)
    state = ha.get("easiest_open_trophy")
    assert state.state == "Hidden trophy"
    assert state.attributes["earn_rate"] == 42.0
    dump = json.dumps(
        [item.as_dict() for item in ha.hass.states.async_all()], default=str
    )
    assert "trophy 3" not in dump
    assert "detail 3" not in dump
    ha.psn.earn(GAME_1, 3)
    await ha.advance(301)
    assert ha.value("easiest_open_trophy") == "First test game trophy 2"


async def test_session_over_midnight_and_restart(ha, berlin):
    await start(ha, power=0)
    # 23:30 in Berlin
    await ha.advance(10.5 * 3600)
    ha.psn.title = GAME_1
    await ha.set_power(100)
    begin = ha.clock.utcnow()
    await ha.advance(20 * 60)
    assert float(ha.value("play_time_today")) == 0.3
    await ha.advance(30 * 60)
    assert float(ha.value("play_time_today")) == 0.3  # 50 min, 20 after midnight
    assert float(ha.value("play_time_week")) == 0.8
    session = ha.value("session_start")
    ha.hass.states.async_set(POWER, "100")
    await ha.restart()
    assert ha.value("session_start") == session
    await ha.advance(10 * 60)
    assert int(ha.value("session_duration")) == 60
    ha.psn.title = None
    await ha.advance(20 * 60)
    assert int(ha.value("session_duration")) in (60, 61)
    assert abs(ha.runtime.sessions.started_at - begin) <= timedelta(seconds=10)
    ha.psn.title = GAME_1
    await ha.advance(5 * 60)
    assert int(ha.value("session_duration")) <= 5  # a new session


async def test_requests_in_15_minutes_of_play(ha):
    await start(ha, power=0)
    await ha.advance(3600)
    ha.psn.title = GAME_1
    before = ha.psn.count()
    await ha.set_power(100)
    await ha.advance(15 * 60 - 6)
    used = ha.psn.count() - before
    print(f"requests in 15 minutes of play: {used}")
    assert used <= 150
    assert ha.runtime.api.requests_in_window <= 150


async def test_large_library_respects_the_budget(ha):
    for number in range(100, 300):
        ha.psn.add_game(
            f"TEST00{number}_00", f"Game {number}", hours=1, count=1, age=number
        )
    await start(ha, power=100, title=GAME_1)
    peak = 0
    for minute in range(180):
        await ha.advance(60)
        peak = max(peak, ha.runtime.api.requests_in_window)
        if minute == 30:
            # Presence kept its rhythm while the bulk work was waiting.
            times = [when for when, url in ha.psn.requests if "basicPresences" in url]
            gaps = [b - a for a, b in itertools.pairwise(times)]
            assert max(gaps) <= 17
            await ha.set_power(0)
    print(f"peak requests per 15 minutes with bulk work: {peak}")
    assert peak <= 150
    assert len(ha.runtime.cache.data.trophies) == 202


async def test_rate_limit_stops_all_stages(ha):
    await start(ha, power=100, title=GAME_1)
    ha.psn.failures = {"basicPresences": 429}
    await ha.advance(20)
    count = ha.psn.count()
    await ha.advance(14 * 60)
    assert ha.psn.count() == count
    assert ha.player.state == "playing"
    ha.psn.failures = {}
    await ha.advance(2 * 60)
    assert ha.value("psn_status") == "Playing"


async def test_migration_keeps_entities_options_and_area(ha):
    """Entry as written by 0.11.0, including the doubled NPSSO."""
    options = {**OPTIONS, "rest_mode_threshold": 7.5, "console_on_threshold": 55}
    entry = await ha.add_entry(
        version=3,
        data={
            "title": "Playstation Network",
            "npsso": None,
            "username": USERNAME,
            "data": {"npsso": NPSSO},
        },
        options=options,
        setup=False,
    )
    area = ar.async_get(ha.hass).async_create("Living room")
    devices = dr.async_get(ha.hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, USERNAME)}
    )
    devices.async_update_device(device.id, area_id=area.id)
    registry = er.async_get(ha.hass)
    old = {
        ("sensor", "psn_status"): "custom_status",
        ("sensor", "psn_console_status"): "custom_console",
        ("sensor", "psn_trophy_level"): "custom_level",
        ("sensor", "has_playstation_plus"): "custom_plus",
        ("sensor", "about_me"): "custom_about",
        ("sensor", "psn_play_duration_attr"): "custom_duration",
        ("sensor", "psn_trophy_gold_earned_attr"): "custom_gold",
        ("image", "playstation_avatar"): "custom_avatar",
        ("media_player", "ps5_console"): "custom_ps5",
        ("media_player", "mobile_app_console"): "custom_app",
    }
    for (domain, suffix), object_id in old.items():
        registry.async_get_or_create(
            domain,
            DOMAIN,
            f"{USERNAME.lower()}_{suffix}",
            suggested_object_id=object_id,
            config_entry=entry,
            device_id=device.id,
        )
    ha.hass.states.async_set(POWER, "0")
    await ha.hass.config_entries.async_setup(entry.entry_id)
    await ha.settle()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 4
    assert dict(entry.data) == {
        "npsso": NPSSO,
        "username": USERNAME,
        "account_id": ACCOUNT_ID,
    }
    assert dict(entry.options) == options
    assert entry.unique_id == USERNAME
    for (domain, suffix), object_id in old.items():
        assert ha.entity_id(suffix, domain) == f"{domain}.{object_id}"
        assert ha.get(suffix, domain).state != "unavailable"
    entry_devices = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert [(item.id, item.area_id) for item in entry_devices] == [(device.id, area.id)]
    assert {
        item.device_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    } == {device.id}


async def test_renamed_account_keeps_all_ids(ha):
    await start(ha)
    before = {item.unique_id for item in er.async_get(ha.hass).entities.values()}
    ha.psn.online_id = "Renamed-Account"
    ha.hass.states.async_set(POWER, "0")
    await ha.restart()
    after = {item.unique_id for item in er.async_get(ha.hass).entities.values()}
    assert after == before


@pytest.mark.parametrize(
    "npsso, failures, expected",
    [
        ("wrong-code", {}, "invalid_auth"),
        ('{"npsso": ', {}, "invalid_auth"),
        (NPSSO, {"sony": ConnectionError("down")}, "cannot_connect"),
        (NPSSO, {"sony": 503}, "cannot_connect"),
        (NPSSO, {"accounts/me": 418}, "unknown"),
    ],
)
async def test_config_flow_errors_and_recovery(ha, npsso, failures, expected):
    flow = ha.hass.config_entries.flow
    ha.psn.failures = failures
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    assert result["description_placeholders"]["npsso_link"].startswith("https://")
    result = await flow.async_configure(result["flow_id"], {"npsso": npsso})
    assert result["errors"] == {"base": expected}
    ha.psn.failures = {}
    result = await flow.async_configure(
        result["flow_id"], {"npsso": json.dumps({"npsso": NPSSO})}
    )
    await ha.settle()
    assert result["type"] == "create_entry"
    assert result["data"] == {
        "npsso": NPSSO,
        "username": USERNAME,
        "account_id": ACCOUNT_ID,
    }
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"npsso": NPSSO})
    assert result["reason"] == "already_configured"
    ha.entry = ha.hass.config_entries.async_entries(DOMAIN)[0]


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_new_code_must_belong_to_the_same_account(ha, source):
    await start(ha)
    ha.hass.config_entries.async_update_entry(
        ha.entry, data={**ha.entry.data, "npsso": "old-code"}
    )
    flow = ha.hass.config_entries.flow

    async def submit():
        result = await flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": ha.entry.entry_id},
            data=dict(ha.entry.data) if source == "reauth" else None,
        )
        assert result["type"] == "form"
        result = await flow.async_configure(result["flow_id"], {"npsso": NPSSO})
        await ha.settle()
        return result["reason"]

    ha.psn.account_id = "2"
    assert await submit() == "unique_id_mismatch"
    assert ha.entry.data["npsso"] == "old-code"
    ha.psn.account_id = ACCOUNT_ID
    assert await submit() == f"{source}_successful"
    assert ha.entry.data["npsso"] == NPSSO
    assert ha.entry.state is ConfigEntryState.LOADED


async def test_expired_code_starts_reauth(ha):
    ha.psn.npsso_valid = False
    await ha.add_entry()
    assert ha.entry.state is ConfigEntryState.SETUP_ERROR
    flows = ha.hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [item["context"]["source"] for item in flows] == ["reauth"]


async def test_diagnostics_contain_no_secrets(ha):
    ha.psn.friends = {"3000": "Secret-Friend"}
    ha.psn.friends_online = ["3000"]
    ha.psn.groups = {"secret-group-id": "Secret group"}
    await start(
        ha,
        power=100,
        title=GAME_1,
        options={"friends_online": True, "notify_groups": True},
    )
    await ha.advance(200)
    ha.psn.failures = {"basicPresences": 500}
    await ha.advance(60)
    result = await async_get_config_entry_diagnostics(ha.hass, ha.entry)
    text = json.dumps(result).lower()
    assert result["requests_last_15_minutes"] > 0
    assert result["friends"] == 1
    for secret in (
        NPSSO,
        "secret",
        "token",
        ACCOUNT_ID,
        USERNAME,
        "3000",
        POWER,
        "example.invalid",
        "private",
    ):
        assert secret.lower() not in text


async def test_friends_and_groups_are_optional(ha):
    ha.psn.friends = {"3000": "Friend-A", "3001": "Friend-B", "3002": "Friend-C"}
    ha.psn.friends_online = ["3002", "3000"]
    ha.psn.groups = {"group-1": "Test group"}
    await start(ha)
    assert ha.entity_id("friends_online") is None
    assert ha.psn.count("friends") == 0
    ha.hass.config_entries.async_update_entry(
        ha.entry,
        options={**ha.entry.options, "friends_online": True, "notify_groups": True},
    )
    await ha.hass.config_entries.async_reload(ha.entry.entry_id)
    await ha.settle()
    friends = ha.get("friends_online")
    assert friends.state == "2"
    assert friends.attributes["online_friends"] == ["Friend-A", "Friend-C"]
    names = ha.psn.count("/profiles")
    await ha.advance(600)
    assert ha.psn.count("/profiles") == names  # names are asked only once
    await ha.hass.services.async_call(
        "notify",
        "send_message",
        {
            "entity_id": ha.entity_id("group_group-1", "notify"),
            "message": "Hello",
        },
        blocking=True,
    )
    assert ha.psn.messages == [("group-1", "Hello")]


async def test_existing_notify_service_still_works_after_reload(ha):
    await start(ha)
    await ha.hass.config_entries.async_reload(ha.entry.entry_id)
    await ha.settle()
    await ha.hass.services.async_call(
        "notify",
        "playstation_network",
        {"message": "Hello", "target": ["Friend-A"]},
        blocking=True,
    )
    assert ha.psn.messages == [("new-group", "Hello")]


async def test_status_values_are_those_of_0_11_0(ha):
    await start(ha, power=0)
    cases = [
        ("online", GAME_1, "Playing"),
        ("online", None, "Online"),
        ("offline", None, "Offline"),
        ("offline", GAME_1, "Offline"),
    ]
    for online, title, expected in cases:
        ha.psn.online, ha.psn.title = online, title
        await ha.advance(61)
        assert ha.value("psn_status") == expected
    assert ha.get("psn_status").attributes["options"] == [
        "Online",
        "Offline",
        "Playing",
    ]


async def test_all_new_entities_are_enabled_and_translated(ha):
    await start(ha)
    root = Path(__file__).parents[1] / "custom_components" / DOMAIN
    names = {
        lang: json.loads((root / "translations" / f"{lang}.json").read_text("utf-8"))[
            "entity"
        ]
        for lang in ("en", "de")
    }
    icons = json.loads((root / "icons.json").read_text("utf-8"))["entity"]
    entities = er.async_entries_for_config_entry(
        er.async_get(ha.hass), ha.entry.entry_id
    )
    assert len(entities) > 50
    for entity in entities:
        assert entity.disabled_by is None
        for table in (names["en"], names["de"], icons):
            assert table[entity.domain][entity.translation_key], entity.unique_id


@pytest.fixture
def local(monkeypatch):
    """Answer the local PS5 query."""
    device = SimpleNamespace(status=None)

    async def get_device(_host, timeout):
        if device.status is None:
            raise DeviceNotFound
        return SimpleNamespace(status=SimpleNamespace(value=device.status))

    monkeypatch.setattr(console_coordinator, "get_device", get_device)
    return device


async def test_console_status_values_are_those_of_0_11_0(ha, local):
    local.status = "AWAKE"
    await start(ha, power=100, title=GAME_1, options={"ps5_host": "test-host"})
    assert ha.value("psn_console_status") == "Playing"
    ha.psn.title = None
    await ha.advance(17)
    assert ha.value("psn_console_status") == "Online"
    local.status = "STANDBY"
    await ha.advance(31)
    assert ha.value("psn_console_status") == "Rest Mode"
    assert ha.player.state == "off"
    local.status = None
    await ha.set_power(1)
    await ha.advance(31)
    assert ha.value("psn_console_status") == "Rest Mode"  # 45 s transition grace
    await ha.advance(60)
    assert ha.value("psn_console_status") == "Offline"
    await ha.set_power(60)
    assert ha.value("psn_console_status") == "unavailable"


async def test_console_status_is_not_postponed_by_new_watt_values(ha):
    await start(ha, power=1)
    assert ha.value("psn_console_status") == "Offline"
    for watts in (60, 61, 62, 63):
        ha.hass.states.async_set(POWER, str(watts))
        await ha.advance(2)
    assert ha.value("psn_console_status") == "unavailable"
    ha.hass.states.async_set(POWER, "2")
    await ha.advance(2)
    ha.hass.states.async_set(POWER, "64")
    await ha.advance(10)
    assert ha.value("psn_console_status") == "unavailable"


async def test_local_answer_keeps_player_available_during_outage(ha, local):
    local.status = "AWAKE"
    ha.psn.title = GAME_1
    await ha.add_entry(options={"ps5_host": "test-host"})
    ha.psn.failures = {"basicPresences": ConnectionError("down")}
    await ha.advance(120)
    assert ha.player.state == "playing"


async def test_unreadable_store_is_ignored(ha):
    await start(ha)
    ha.runtime.cache._content = lambda: {"game": {"unknown": 1}, "library": "broken"}
    ha.hass.states.async_set(POWER, "0")
    await ha.restart()
    assert ha.value("psn_title_name_attr") == "First test game"


async def test_removing_the_entry_deletes_the_stored_values(ha):
    await start(ha)
    await ha.runtime.cache.async_save()
    path = ha.path / ".storage" / f"{DOMAIN}.{ha.entry.entry_id}"
    assert path.exists()
    await ha.hass.config_entries.async_remove(ha.entry.entry_id)
    assert not path.exists()


async def test_switched_off_option_removes_only_its_entities(ha):
    await start(ha)
    flow = ha.hass.config_entries.options
    result = await flow.async_init(ha.entry.entry_id)
    result = await flow.async_configure(
        result["flow_id"], {"attributes_as_entities": False, "power_sensor": POWER}
    )
    await ha.settle()
    assert result["type"] == "create_entry"
    assert ha.entity_id("psn_play_duration_attr") is None
    assert ha.entity_id("psn_status") is not None
    assert ha.entity_id("last_played") is not None
    assert ha.entry.options["power_sensor"] == POWER
