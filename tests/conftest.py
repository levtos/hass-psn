"""Run the real integration against a synthetic PSN and a virtual clock.

Only the HTTP call, PSNAWP's rate limiter and the clock are replaced. All
names, IDs and texts are invented.
"""

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio
from homeassistant import bootstrap, loader
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.util import dt as dt_util
from requests import Response

DOMAIN = "playstation_network"
POWER = "sensor.test_power"
ACCOUNT_ID = "1000000000000000001"
USERNAME = "Test-Account"
NPSSO = "secret-npsso-code"
START = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def iso(value):
    """Return a PSN timestamp."""
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    """Time that only moves when a test says so."""

    def __init__(self):
        self.seconds = 1000.0
        self._offset = START - timedelta(seconds=self.seconds)

    def monotonic(self):
        return self.seconds

    def utcnow(self):
        return self._offset + timedelta(seconds=self.seconds)


class FakePsn:
    """Answer the HTTP requests of PSNAWP."""

    def __init__(self, clock):
        self.clock = clock
        self.requests = []
        self.failures = {}
        self.online_id = USERNAME
        self.account_id = ACCOUNT_ID
        self.npsso_valid = True
        self.online = "online"
        self.platform = "PS5"
        self.title = None
        self.last_online = START - timedelta(days=1)
        self.level = 100
        self.friends = {}
        self.friends_online = []
        self.groups = {}
        self.messages = []
        self.games = {}
        self.add_game("TEST00001_00", "First test game", hours=57, count=19, age=1)
        self.add_game("TEST00002_00", "Second test game", hours=2, count=4, age=5)

    def add_game(
        self,
        title_id,
        name,
        *,
        hours,
        count,
        age,
        trophies=4,
        category="ps5_native_game",
    ):
        """Add a played game; the last trophy is hidden and in a DLC group."""
        kinds = ["platinum", "gold", "silver", "bronze"]
        self.games[title_id] = SimpleNamespace(
            title_id=title_id,
            name=name,
            hours=hours,
            count=count,
            category=category,
            last_played=START - timedelta(days=age),
            updated=START - timedelta(days=age),
            np_id=f"NPWR{title_id[4:9]}_00" if trophies else None,
            trophies=[
                {
                    "trophyId": number,
                    "trophyHidden": number == trophies - 1,
                    "trophyType": kinds[number % 4],
                    "trophyName": f"{name} trophy {number}",
                    "trophyDetail": f"{name} detail {number}",
                    "trophyIconUrl": f"https://example.invalid/{title_id}/{number}.png",
                    "trophyGroupId": "001" if number == trophies - 1 else "default",
                    "earned": number == 1,
                    "earnedDateTime": iso(START - timedelta(days=age)),
                    "trophyRare": number % 4,
                    "trophyEarnedRate": str(10.5 * (number + 1)),
                }
                for number in range(trophies)
            ],
        )

    def earn(self, title_id, number, when=None):
        """Earn a trophy now."""
        game = self.games[title_id]
        when = when or self.clock.utcnow()
        game.trophies[number] |= {"earned": True, "earnedDateTime": iso(when)}
        game.updated = when

    def count(self, part=""):
        """Return the number of requests whose path contains a text."""
        return sum(part in url for _, url in self.requests)

    def _counts(self, game, earned_only):
        return {
            kind: sum(
                item["trophyType"] == kind and (item["earned"] or not earned_only)
                for item in game.trophies
            )
            for kind in ("bronze", "silver", "gold", "platinum")
        }

    def _summary(self, game):
        earned = sum(item["earned"] for item in game.trophies)
        return {
            "npServiceName": "trophy2",
            "npCommunicationId": game.np_id,
            "trophyTitleName": game.name,
            "trophyTitlePlatform": "PS5",
            "hasTrophyGroups": True,
            "progress": round(100 * earned / len(game.trophies)),
            "earnedTrophies": self._counts(game, True),
            "definedTrophies": self._counts(game, False),
            "lastUpdatedDateTime": iso(game.updated),
        }

    def _by_np_id(self, url):
        np_id = re.search(r"NPWR\w+", url).group()
        return next(game for game in self.games.values() if game.np_id == np_id)

    def presence(self):
        """Return the own presence."""
        game = self.games.get(self.title)
        primary = {"onlineStatus": self.online, "platform": self.platform}
        if self.online != "online":
            primary["lastOnlineDate"] = iso(self.last_online)
        return {
            "basicPresence": {
                "availability": (
                    "availableToPlay" if self.online == "online" else "unavailable"
                ),
                "primaryPlatformInfo": primary,
                "gameTitleInfoList": (
                    [
                        {
                            "npTitleId": game.title_id,
                            "titleName": game.name,
                            "format": "PS5",
                            "conceptIconUrl": f"https://example.invalid/{game.title_id}",
                        }
                    ]
                    if game
                    else []
                ),
            }
        }

    def request(self, method, url, params=None, headers=None, **kwargs):
        """Replace requests.Session.request."""
        params = params or {}
        self.requests.append((self.clock.seconds, url))
        for part, failure in self.failures.items():
            if part in url:
                if isinstance(failure, Exception):
                    raise failure
                return self._response(failure, "private-response-marker")
        if "oauth/authorize" in url:
            valid = self.npsso_valid and NPSSO in headers["Cookie"]
            query = "code=test" if valid else "error=login_required&error_code=4165"
            response = self._response(302, "")
            response.headers["location"] = f"test://redirect/?{query}"
            return response
        return self._response(200, json.dumps(self._answer(url, params, kwargs)))

    @staticmethod
    def _response(status, text):
        response = Response()
        response.status_code = status
        response._content = text.encode()
        return response

    def _answer(self, url, params, kwargs):
        if "oauth/token" in url:
            return {
                "access_token": "secret-access-token",
                "refresh_token": "secret-refresh-token",
                "expires_in": 10**8,
                "refresh_token_expires_in": 10**8,
            }
        if url.endswith("/accounts/me"):
            return {"accountId": self.account_id}
        if url.endswith("/profiles"):
            account_id = url.split("/")[-2]
            if account_id in self.friends:
                return {"onlineId": self.friends[account_id]}
            return {
                "onlineId": self.online_id,
                "aboutMe": "private about text",
                "isPlus": True,
                "avatars": [{"size": "xl", "url": "https://example.invalid/avatar"}],
            }
        if "basicPresences" in url:
            if "accountIds" not in params:
                return self.presence()
            return {
                "basicPresences": [
                    {
                        "accountId": item,
                        "primaryPlatformInfo": {
                            "onlineStatus": (
                                "online" if item in self.friends_online else "offline"
                            )
                        },
                    }
                    for item in params["accountIds"].split(",")
                ]
            }
        if url.endswith("/trophySummary"):
            return {
                "trophyLevel": self.level,
                "progress": 25,
                "tier": 3,
                "earnedTrophies": {"bronze": 4, "silver": 3, "gold": 2, "platinum": 1},
            }
        if url.endswith("/titles/trophyTitles"):
            return {
                "titles": [
                    {
                        "npTitleId": item,
                        "trophyTitles": (
                            [self._summary(self.games[item])]
                            if item in self.games and self.games[item].np_id
                            else []
                        ),
                    }
                    for item in params["npTitleIds"].split(",")
                ]
            }
        if url.endswith("/trophyTitles"):
            games = [game for game in self.games.values() if game.np_id]
            return {
                "trophyTitles": [self._summary(game) for game in games],
                "totalItemCount": len(games),
            }
        if url.endswith("/trophies"):
            trophies = self._by_np_id(url).trophies
            if "/users/" in url:
                keys = {
                    "trophyId",
                    "trophyHidden",
                    "earned",
                    "earnedDateTime",
                    "trophyType",
                    "trophyRare",
                    "trophyEarnedRate",
                }
                trophies = [
                    {
                        key: value
                        for key, value in item.items()
                        if key in keys and (key != "earnedDateTime" or item["earned"])
                    }
                    for item in trophies
                ]
            return {"trophies": trophies, "totalItemCount": len(trophies)}
        if url.endswith("/trophyGroups"):
            return {
                "trophyTitlePlatform": "PS5",
                "trophyGroups": [
                    {"trophyGroupId": "default", "trophyGroupName": "Base"},
                    {"trophyGroupId": "001", "trophyGroupName": "Test DLC"},
                ],
            }
        if "gamelist" in url:
            games = sorted(
                self.games.values(), key=lambda item: item.last_played, reverse=True
            )
            return {
                "titles": [
                    {
                        "titleId": game.title_id,
                        "name": game.name,
                        "imageUrl": f"https://example.invalid/{game.title_id}",
                        "category": game.category,
                        "playCount": game.count,
                        "firstPlayedDateTime": iso(START - timedelta(days=90)),
                        "lastPlayedDateTime": iso(game.last_played),
                        "playDuration": f"PT{game.hours}H",
                    }
                    for game in games[: int(params["limit"])]
                ],
                "totalItemCount": len(games),
            }
        if url.endswith("/concepts"):
            title_id = url.split("/")[-2]
            return [
                {
                    "id": 4711,
                    "name": self.games[title_id].name,
                    "genres": ["THIRD_PERSON_SHOOTER", "N/A"],
                    "subGenres": ["ACTION"],
                    "descriptions": [{"type": "SHORT", "desc": "A short text."}],
                    "contentRating": {"description": "USK 16"},
                    "starRating": {"score": 4.35},
                }
            ]
        if url.endswith("/me/friends"):
            return {"friends": list(self.friends)}
        if url.endswith("/members/me/groups"):
            return {"groups": [{"groupId": item} for item in self.groups]}
        if "/members/me/groups/" in url:
            return {"groupName": {"value": self.groups[url.split("/")[-1]]}}
        if url.endswith("/messages"):
            self.messages.append((url.split("/")[-2], kwargs["json"]["body"]))
            return {"messageUid": "1"}
        if url.endswith("/profile2"):
            online_id = url.split("/")[-2]
            return {"profile": {"accountId": "2", "onlineId": online_id}}
        if url.endswith("/groups"):
            return {"groupId": "new-group"}
        raise AssertionError(f"unexpected request {url}")


class Harness:
    """One Home Assistant installation that can be restarted."""

    def __init__(self, path, clock, psn):
        self.path = path
        self.clock = clock
        self.psn = psn
        self.hass = None
        self.entry = None

    async def start_hass(self):
        """Start Home Assistant with the stored registries and entries."""
        hass = self.hass = HomeAssistant(str(self.path))
        hass.config.skip_pip = True
        hass.config.country = "DE"
        hass.config.language = "en"

        def run_inline(target, *args):
            future = hass.loop.create_future()
            try:
                future.set_result(target(*args))
            except Exception as error:  # noqa: BLE001
                future.set_exception(error)
            return future

        hass.async_add_executor_job = run_inline
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await bootstrap.async_load_base_functionality(hass)
        hass.http = Mock()
        for component in ("http", "auth", "network", "websocket_api"):
            hass.config.components.add(component)
        hass.set_state(CoreState.running)
        return hass

    async def add_entry(self, *, version=4, data=None, options=None, setup=True):
        """Add a config entry and set it up."""
        self.entry = ConfigEntry(
            version=version,
            minor_version=1,
            domain=DOMAIN,
            title="Playstation Network",
            data=data
            or {"npsso": NPSSO, "username": USERNAME, "account_id": ACCOUNT_ID},
            options={"attributes_as_entities": True} if options is None else options,
            source="user",
            unique_id=USERNAME,
            discovery_keys={},
            subentries_data=None,
        )
        if setup:
            await self.drive(self.hass.config_entries.async_add(self.entry))
        else:
            self.hass.config_entries._entries[self.entry.entry_id] = self.entry
        return self.entry

    async def restart(self):
        """Stop Home Assistant and start it again from the stored files."""
        entry_id = self.entry.entry_id
        await self.stop_hass()
        await self.start_hass()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        await self.drive(self.hass.config_entries.async_setup(entry_id))

    async def stop_hass(self):
        """Unload entries and flush all stores."""
        if self.hass is None:
            return
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state.recoverable:
                await self.hass.config_entries.async_unload(entry.entry_id)
        self.hass.config_entries._async_schedule_save()
        self.hass.bus.async_fire_internal("homeassistant_final_write")
        await self.settle()
        for task in list(self.hass._background_tasks):
            task.cancel()
        self.hass.set_state(CoreState.stopped)
        await self.settle()
        self.hass = None

    async def settle(self):
        """Run everything that is ready now."""
        for _ in range(60):
            await asyncio.sleep(0)

    async def drive(self, coroutine):
        """Finish a call that waits for timers, such as the retry delay."""
        task = asyncio.ensure_future(coroutine)
        for _ in range(100):
            await self.settle()
            if task.done():
                break
            time.sleep(0.005)  # noqa: ASYNC251 - imports run in a real thread
            await self.settle()
            if not task.done():
                await self.advance(1)
        await self.settle()
        return task.result()

    async def advance(self, seconds):
        """Move the clock and fire all timers in order."""
        loop = asyncio.get_running_loop()
        target = self.clock.seconds + seconds
        while True:
            await self.settle()
            due = min(
                (item.when() for item in loop._scheduled if not item.cancelled()),
                default=None,
            )
            if due is None or due > target:
                break
            self.clock.seconds = max(self.clock.seconds, due)
        self.clock.seconds = target
        await self.settle()

    async def set_power(self, watts):
        """Change the power sensor and wait for the debounce."""
        self.hass.states.async_set(POWER, str(watts))
        await self.advance(6)

    @property
    def runtime(self):
        return self.entry.runtime_data

    def entity_id(self, unique_id, domain="sensor"):
        from homeassistant.helpers import entity_registry as er

        return er.async_get(self.hass).async_get_entity_id(
            domain, DOMAIN, f"{USERNAME.lower()}_{unique_id}"
        )

    def get(self, unique_id, domain="sensor"):
        """Return the state object of an entity."""
        return self.hass.states.get(self.entity_id(unique_id, domain))

    def value(self, unique_id, domain="sensor"):
        """Return the state of an entity."""
        return self.get(unique_id, domain).state

    @property
    def player(self):
        return self.get("ps5_console", "media_player")


@pytest_asyncio.fixture
async def ha(tmp_path, monkeypatch):
    """Provide a started Home Assistant, the synthetic PSN and the clock."""
    clock = Clock()
    psn = FakePsn(clock)
    monkeypatch.setattr("requests.Session.request", psn.request)
    monkeypatch.setattr(
        "psnawp_api.core.request_builder.get_temp_db_path",
        lambda: tmp_path / "rate.db",
    )
    monkeypatch.setattr("psnawp_api.core.request_builder.Limiter", Mock())
    monkeypatch.setattr("psnawp_api.core.request_builder.SQLiteBucket", Mock())
    monkeypatch.setattr(dt_util, "utcnow", clock.utcnow)
    monkeypatch.setattr(
        dt_util,
        "now",
        lambda zone=None: clock.utcnow().astimezone(
            zone or dt_util.get_default_time_zone()
        ),
    )
    for module in ("api", "coordinator", "console", "sensor"):
        monkeypatch.setattr(
            f"custom_components.{DOMAIN}.{module}.monotonic", clock.monotonic
        )
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "time", clock.monotonic, raising=False)
    harness = Harness(tmp_path, clock, psn)
    await harness.start_hass()
    yield harness
    await harness.stop_hass()


@pytest.fixture
def berlin():
    """Use a time zone in which local midnight is not midnight UTC."""
    before = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Berlin"))
    yield
    dt_util.set_default_time_zone(before)
