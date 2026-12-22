"""Fetch PSN data in independent stages and recover from temporary failures."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util
from psnawp_api.core.psnawp_exceptions import (
    PSNAWPForbiddenError,
    PSNAWPServerError,
    PSNAWPTooManyRequestsError,
)
from requests.exceptions import ChunkedEncodingError, SSLError, Timeout
from requests.exceptions import ConnectionError as RequestsConnectionError

from .api import AUTH_ERRORS, PsnApi, RateLimitedError
from .cache import PsnCache
from .console import ConsoleMonitor, Listenable
from .console_coordinator import Ps5ConsoleCoordinator
from .const import (
    ACCOUNT_INTERVAL,
    DOMAIN,
    FRIENDS_INTERVAL,
    GAME_END_DELAY,
    GAME_INTERVAL,
    GROUPS_INTERVAL,
    LIBRARY_INTERVAL,
    LIBRARY_START_DELAY,
    PRESENCE_INTERVAL_OFF,
    RATE_WINDOW_SECONDS,
)
from .models import (
    Account,
    ActiveTitle,
    Friends,
    Game,
    GameDetails,
    Library,
    PlayStats,
    Presence,
    Trophy,
    TrophyCounts,
    TrophyIndexEntry,
    TrophyProgress,
)

_LOGGER = logging.getLogger(__name__)
RETRY_DELAY_SECONDS = 2
LIBRARY_RETRY_SECONDS = 60 * 60
# Newest games to read with one request; the current one is always among them.
RECENT_GAMES = 10
# Stop a bulk run when PSN itself has a problem.
MAX_BULK_FAILURES = 3
FRIEND_LIST_REFRESH_SECONDS = 60 * 60
FRIENDS_PER_REQUEST = 100
TRANSIENT_ERRORS = (
    ConnectionError,
    TimeoutError,
    RequestsConnectionError,
    Timeout,
    ChunkedEncodingError,
    PSNAWPServerError,
)


@dataclass
class PsnRuntimeData:
    """Everything the platforms of one config entry need."""

    username: str
    api: PsnApi
    cache: PsnCache
    local: Ps5ConsoleCoordinator | None
    presence: PresenceCoordinator
    monitor: ConsoleMonitor
    trophies: TrophyLog
    game: GameCoordinator
    account: AccountCoordinator
    library: LibraryCoordinator
    sessions: SessionTracker
    friends: FriendsCoordinator | None = None
    groups: GroupsCoordinator | None = None


type PsnConfigEntry = ConfigEntry[PsnRuntimeData]


class PsnCoordinator[T](DataUpdateCoordinator[T]):
    """Shared retry, backoff and error handling of all PSN stages."""

    _background = False

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        *,
        config_entry: ConfigEntry | None = None,
        stage: str,
        update_interval: timedelta | None,
    ) -> None:
        """Initialize one stage."""
        super().__init__(
            hass,
            config_entry=config_entry,
            name=f"{DOMAIN} {stage}",
            logger=_LOGGER,
            update_interval=update_interval,
        )
        self.api = api
        self.cache = cache
        self._server_failures = 0
        self._retry_available = True
        self._operation = stage
        self._part_error: tuple[str, Exception] | None = None

    async def _async_fetch(self) -> T:
        """Fetch the data of this stage."""
        raise NotImplementedError

    async def _async_update_data(self) -> T:
        """Fetch data and translate failures; HA deduplicates the log."""
        self._retry_available = True
        self._part_error = None
        try:
            data = await self._async_fetch()
            if self._part_error is not None:
                self._operation, error = self._part_error
                raise error
            self._server_failures = 0
            return data
        except AUTH_ERRORS as error:
            self._server_failures = 0
            raise ConfigEntryAuthFailed(
                f"{self._operation}: PSN authentication failed ({type(error).__name__})"
            ) from error
        except PSNAWPForbiddenError as error:
            self._server_failures = 0
            # A resource/privacy denial is not evidence of expired credentials.
            raise UpdateFailed(
                f"{self._operation}: PSN access forbidden (HTTP 403)"
            ) from error
        except (RateLimitedError, PSNAWPTooManyRequestsError) as error:
            self._server_failures = 0
            raise UpdateFailed(
                f"{self._operation}: PSN rate limited (HTTP 429)",
                retry_after=getattr(error, "retry_after", RATE_WINDOW_SECONDS),
            ) from error
        except PSNAWPServerError as error:
            self._server_failures = min(self._server_failures + 1, 5)
            raise UpdateFailed(
                f"{self._operation}: PSN request failed (PSNAWPServerError)",
                retry_after=min(30 * 2 ** (self._server_failures - 1), 300),
            ) from error
        except Exception as error:
            self._server_failures = 0
            # Do not log response bodies, account identifiers or request headers.
            raise UpdateFailed(
                f"{self._operation}: PSN request failed ({type(error).__name__})"
            ) from error

    async def _async_request[R](self, operation: str, request: Callable[[], R]) -> R:
        """Allow one extra read attempt per poll, without retrying the whole refresh.

        PSNAWP and its default Requests adapters have no transport/server
        retries. All attempts still pass through PSNAWP's rate limiter.
        """
        self._operation = operation
        try:
            return await self.api.async_request(request, background=self._background)
        except TRANSIENT_ERRORS as error:
            if isinstance(error, SSLError) or not self._retry_available:
                raise
            self._retry_available = False
            _LOGGER.debug(
                "%s failed (%s); retrying once in %s seconds",
                operation,
                type(error).__name__,
                RETRY_DELAY_SECONDS,
            )
            await asyncio.sleep(RETRY_DELAY_SECONDS)
            return await self.api.async_request(request, background=self._background)

    async def _async_part[R](
        self, operation: str, request: Callable[[], R]
    ) -> R | None:
        """Fetch one part. A failure costs only this part and returns None.

        Temporary failures are remembered, so the stage still backs off after
        the other parts were published. Missing or private data is normal.
        """
        try:
            return await self._async_request(operation, request)
        except AUTH_ERRORS:
            raise
        except (RateLimitedError, *TRANSIENT_ERRORS) as error:
            self._part_error = self._part_error or (operation, error)
        except Exception as error:  # noqa: BLE001
            _LOGGER.debug("%s not available (%s)", operation, type(error).__name__)
        return None

    @callback
    def _async_publish(self, data: T) -> None:
        """Publish data independent of the success of the running refresh."""
        if data != self.data:
            self.data = data
            self.cache.async_request_save()
            self.async_update_listeners()


class PresenceCoordinator(PsnCoordinator[Presence]):
    """The only stage whose failure means that PSN is unavailable."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        *,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Start without any PSN statement."""
        super().__init__(
            hass,
            api,
            cache,
            config_entry=config_entry,
            stage="presence",
            update_interval=PRESENCE_INTERVAL_OFF,
        )
        self.data = Presence()
        self.last_success = monotonic()

    async def _async_fetch(self) -> Presence:
        presence = await self._async_request("user.get_presence", self.api.presence)
        self.last_success = monotonic()
        last_online = presence.last_online
        # PSN names no time while online: keep the start of this period.
        if (
            last_online is None
            and presence.online_status == "online"
            and (
                self.cache.data.last_online is None
                or self.data.online_status != "online"
            )
        ):
            last_online = dt_util.utcnow()
        if last_online is not None and last_online != self.cache.data.last_online:
            self.cache.data.last_online = last_online
            self.cache.async_request_save()
        return presence


class TrophyLog(Listenable):
    """Newest and rarest trophies of all games, and events for new ones."""

    def __init__(self, cache: PsnCache) -> None:
        """Only trophies earned from now on are reported as events."""
        super().__init__()
        self._cache = cache
        self._started_at = dt_util.utcnow()
        self._reported: set[tuple[str, int]] = set()
        self._event_listeners: list[Callable[[Trophy], None]] = []

    @callback
    def async_add_event_listener(
        self, listener: Callable[[Trophy], None]
    ) -> CALLBACK_TYPE:
        """Call the listener once for each newly earned trophy."""
        self._event_listeners.append(listener)
        return lambda: self._event_listeners.remove(listener)

    @callback
    def async_add(self, title: TrophyProgress, trophies: tuple[Trophy, ...]) -> None:
        """Index the trophies of one game and report new ones."""
        np_id = title.np_communication_id
        if np_id is None:
            return
        earned = [item for item in trophies if item.earned]
        dated = [item for item in earned if item.earned_at is not None]
        self._cache.data.trophies[np_id] = TrophyIndexEntry(
            last_updated=title.last_updated,
            latest=max(dated, key=lambda item: item.earned_at, default=None),
            rarest=min(
                (item for item in earned if item.earn_rate is not None),
                key=lambda item: item.earn_rate,
                default=None,
            ),
        )
        self._cache.async_request_save()
        new = [
            item
            for item in sorted(dated, key=lambda item: item.earned_at)
            if item.earned_at >= self._started_at
            and (np_id, item.trophy_id) not in self._reported
        ]
        self.async_notify()
        for item in new:
            self._reported.add((np_id, item.trophy_id))
            for listener in list(self._event_listeners):
                listener(item)

    @property
    def latest(self) -> Trophy | None:
        """Return the trophy earned last."""
        return max(
            (item.latest for item in self._cache.data.trophies.values() if item.latest),
            key=lambda item: item.earned_at,
            default=None,
        )

    @property
    def rarest(self) -> Trophy | None:
        """Return the earned trophy that the fewest players have."""
        return min(
            (item.rarest for item in self._cache.data.trophies.values() if item.rarest),
            key=lambda item: item.earn_rate,
            default=None,
        )


class AccountCoordinator(PsnCoordinator[Account | None]):
    """Profile and trophy level."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        *,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Start with the stored account data."""
        super().__init__(
            hass,
            api,
            cache,
            config_entry=config_entry,
            stage="account",
            update_interval=ACCOUNT_INTERVAL,
        )
        self.data = cache.data.account

    async def _async_fetch(self) -> Account | None:
        changes: dict[str, Any] = {}
        profile = await self._async_part("user.profile", self.api.profile)
        if profile is not None:
            changes = {
                "about_me": profile.get("aboutMe"),
                "avatar_url": next(
                    (
                        avatar.get("url")
                        for avatar in profile.get("avatars") or []
                        if avatar.get("size") == "xl"
                    ),
                    None,
                ),
                "is_plus": bool(profile.get("isPlus")),
            }
        summary = await self._async_part(
            "client.trophy_summary", self.api.trophy_summary
        )
        if summary is not None:
            earned = summary.earned_trophies
            changes |= {
                "trophy_level": summary.trophy_level,
                "level_progress": summary.progress,
                "trophies": TrophyCounts(
                    earned.bronze, earned.silver, earned.gold, earned.platinum
                ),
            }
        if changes:
            account = replace(self.data or Account(), **changes)
            self.cache.data.account = account
            self._async_publish(account)
        return self.data


class GameCoordinator(PsnCoordinator[Game | None]):
    """The running game, or the last one played."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        monitor: ConsoleMonitor,
        trophies: TrophyLog,
        *,
        config_entry: ConfigEntry | None = None,
        on_new_trophy: CALLBACK_TYPE | None = None,
    ) -> None:
        """Start with the stored game."""
        super().__init__(
            hass,
            api,
            cache,
            config_entry=config_entry,
            stage="game",
            update_interval=None,
        )
        self.data = cache.data.game
        self._monitor = monitor
        self._trophies = trophies
        self._on_new_trophy = on_new_trophy
        self._title_id: str | None = None
        # A game that ended by starting another one; trophies earned in its
        # last minutes are still to be read.
        self._finished: Game | None = None
        self._details_tried: set[str] = set()
        self._cancel_end_refresh: CALLBACK_TYPE | None = None

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Follow the running title and read the current state once."""
        unsubscribe = self._monitor.async_add_listener(self._async_handle_title)
        self._async_handle_title()
        if self._title_id is None:
            self._async_refresh_soon()

        @callback
        def stop() -> None:
            unsubscribe()
            self._async_cancel_end_refresh()

        return stop

    @callback
    def _async_refresh_soon(self, _now: Any = None) -> None:
        self._cancel_end_refresh = None
        if self.config_entry is not None:
            self.config_entry.async_create_background_task(
                self.hass, self.async_request_refresh(), f"{self.name} refresh"
            )

    @callback
    def _async_cancel_end_refresh(self) -> None:
        if self._cancel_end_refresh is not None:
            self._cancel_end_refresh()
            self._cancel_end_refresh = None

    @callback
    def _async_store(self, game: Game) -> None:
        self.cache.data.game = game
        self._async_publish(game)

    @callback
    def _async_handle_title(self) -> None:
        """React to a started, changed or ended title."""
        title = self._monitor.current_title
        title_id = title.title_id if title is not None else None
        if title_id == self._title_id:
            return
        self._title_id = title_id
        self._async_cancel_end_refresh()
        now = dt_util.utcnow()
        if title is not None:
            self._async_begin(title, now)
            self._async_refresh_soon()
            return
        if self.data is not None:
            self._async_store(replace(self.data, observed_at=now))
        # PSN needs a moment to update the statistics of a finished game.
        self._cancel_end_refresh = async_call_later(
            self.hass, GAME_END_DELAY, self._async_refresh_soon
        )

    @callback
    def _async_begin(self, title: ActiveTitle, now: datetime) -> None:
        """Show the new title immediately; statistics follow."""
        same = self.data is not None and self.data.title_id == title.title_id
        if not same:
            self._finished = self.data
        game = (
            self.data
            if same
            else Game(
                title.title_id, details=self.cache.data.details.get(title.title_id)
            )
        )
        self._async_store(
            replace(
                game,
                name=title.name or game.name,
                format=title.format or game.format,
                image_url=title.image_url or game.image_url,
                observed_at=now,
            )
        )

    async def _async_fetch(self) -> Game | None:
        title_id = self._title_id
        # Without a running game a failed read must be repeated later.
        self.update_interval = GAME_INTERVAL
        stats = await self._async_part(
            "client.title_stats", lambda: self.api.play_stats(RECENT_GAMES)
        )
        if self._title_id != title_id:
            return self.data  # The title changed; its own refresh is queued.
        if title_id is None and stats:
            self._async_adopt_last_played(stats)
        game = self.data
        if game is None:
            return None
        if title_id is not None:
            game = replace(game, observed_at=dt_util.utcnow())
        game = replace(
            game,
            stats=next(
                (item for item in stats or [] if item.title_id == game.title_id),
                game.stats,
            ),
            details=await self._async_details(game.title_id) or game.details,
        )
        game = await self._async_trophies(game)

        if self.data is not None and self.data.title_id == game.title_id:
            if self._title_id != title_id:
                game = replace(game, observed_at=self.data.observed_at)
            self._async_store(game)
        if self._title_id is None and self._part_error is None:
            self.update_interval = None
        return self.data

    @callback
    def _async_adopt_last_played(self, stats: list[PlayStats]) -> None:
        """Use the newest game of the statistics, unless we saw a newer one."""
        newest = max(
            (item for item in stats if item.last_played is not None),
            key=lambda item: item.last_played,
            default=None,
        )
        if newest is None or (
            self.data is not None
            and (
                newest.title_id == self.data.title_id
                or (
                    self.data.last_played is not None
                    and newest.last_played <= self.data.last_played
                )
            )
        ):
            return
        self._async_store(
            Game(
                title_id=newest.title_id,
                name=newest.name,
                format=newest.format,
                image_url=newest.image_url,
                details=self.cache.data.details.get(newest.title_id),
                stats=newest,
            )
        )

    async def _async_details(self, title_id: str) -> GameDetails | None:
        """Return store metadata; one successful download lasts forever."""
        language = self.hass.config.language
        known = self.cache.data.details.get(title_id)
        if known is not None and known.language == language:
            return known
        if title_id in self._details_tried:
            return known
        details = await self._async_part(
            "title.get_details",
            lambda: self.api.details(title_id, self.hass.config.country, language),
        )
        if details is None:
            if self._part_error is None:
                self._details_tried.add(title_id)
            return known
        if details == GameDetails(language=language):
            # The store does not know this title. Ask again after a restart.
            self._details_tried.add(title_id)
            return known
        self.cache.data.details[title_id] = details
        self.cache.async_request_save()
        return details

    async def _async_trophies(self, game: Game) -> Game:
        """Read the summary, and the trophy list only when it changed."""
        finished = self._finished
        title_ids = [game.title_id, *([finished.title_id] if finished else [])]
        titles = await self._async_part(
            "client.trophy_titles_for_title",
            lambda: self.api.trophy_progress(title_ids),
        )
        if titles is None:
            return game
        found = {item.title_id: item for item in titles}
        if finished is not None:
            if finished.title_id in found:
                await self._async_trophy_list(finished, found[finished.title_id])
            self._finished = None
        # Games without trophies have none: that is known, not unknown.
        progress = found.get(game.title_id, TrophyProgress(title_id=game.title_id))
        trophies = await self._async_trophy_list(game, progress)
        if trophies is None:
            # Keep the old summary, so the list is read again next time.
            if game.trophy_progress is None:
                return replace(
                    game, trophy_progress=replace(progress, last_updated=None)
                )
            return game
        names = game.dlc_names
        if not names and any(item.group_id != "default" for item in trophies):
            names = (
                await self._async_part(
                    "client.trophy_groups_summary",
                    lambda: self.api.trophy_group_names(
                        progress, self.hass.config.language
                    ),
                )
                or {}
            )
        return replace(
            game, trophy_progress=progress, trophies=trophies, dlc_names=names
        )

    async def _async_trophy_list(
        self, game: Game, progress: TrophyProgress
    ) -> tuple[Trophy, ...] | None:
        """Return all trophies of a game, or None when they cannot be read."""
        if progress.np_communication_id is None:
            return ()
        if progress == game.trophy_progress and game.trophies:
            return game.trophies
        trophies = await self._async_part(
            "client.trophies",
            lambda: self.api.trophies(progress, self.hass.config.language),
        )
        if trophies is None:
            return None
        known = game.trophy_progress
        self._trophies.async_add(progress, trophies)
        if (
            self._on_new_trophy is not None
            and known is not None
            and progress.earned != known.earned
        ):
            self._on_new_trophy()
        return trophies


class LibraryCoordinator(PsnCoordinator[Library | None]):
    """All played games, read once a day as background work."""

    _background = True

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        trophies: TrophyLog,
        *,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Start with the stored library."""
        super().__init__(
            hass,
            api,
            cache,
            config_entry=config_entry,
            stage="library",
            update_interval=LIBRARY_INTERVAL,
        )
        self.data = cache.data.library
        self._trophies = trophies

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Read the library some time after the start, at most once a day."""
        delay = float(LIBRARY_START_DELAY)
        if self.data is not None:
            age = (dt_util.utcnow() - self.data.fetched_at).total_seconds()
            delay = max(delay, LIBRARY_INTERVAL.total_seconds() - age)

        @callback
        def refresh(_now: datetime) -> None:
            if self.config_entry is not None:
                self.config_entry.async_create_background_task(
                    self.hass, self.async_refresh(), f"{self.name} refresh"
                )

        return async_call_later(self.hass, delay, refresh)

    async def _async_update_data(self) -> Library | None:
        """Retry a failed daily run after an hour, not after a day."""
        try:
            return await super()._async_update_data()
        except UpdateFailed as error:
            error.retry_after = max(error.retry_after or 0, LIBRARY_RETRY_SECONDS)
            raise

    async def _async_fetch(self) -> Library | None:
        stats = await self._async_request("client.title_stats", self.api.play_stats)
        titles = await self._async_part(
            "client.trophy_titles", self.api.all_trophy_progress
        )
        completed = (
            sum(item.progress == 100 for item in titles)
            if titles is not None
            else (self.data.completed if self.data else None)
        )
        library = Library(
            fetched_at=dt_util.utcnow(), stats=tuple(stats), completed=completed
        )
        self.cache.data.library = library
        self._async_publish(library)

        failures = 0
        for title in titles or []:
            known = self.cache.data.trophies.get(title.np_communication_id or "")
            if title.earned.total == 0 or (
                known is not None and known.last_updated == title.last_updated
            ):
                continue
            trophies = await self._async_part(
                "client.trophies",
                lambda title=title: self.api.trophies(title, self.hass.config.language),
            )
            if trophies is not None:
                self._trophies.async_add(title, trophies)
            else:
                failures += 1
                if failures >= MAX_BULK_FAILURES:
                    break
        return library


class FriendsCoordinator(PsnCoordinator[Friends | None]):
    """Friends that are online; the presence of all friends is one request."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        *,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize without friends."""
        super().__init__(
            hass,
            api,
            cache,
            config_entry=config_entry,
            stage="friends",
            update_interval=FRIENDS_INTERVAL,
        )
        self.data = None
        self._ids: list[str] = []
        self._ids_until = 0.0

    async def _async_fetch(self) -> Friends:
        if monotonic() >= self._ids_until:
            self._ids = await self._async_request(
                "client.friends_list", self.api.friend_ids
            )
            self._ids_until = monotonic() + FRIEND_LIST_REFRESH_SECONDS
        online: list[str] = []
        for start in range(0, len(self._ids), FRIENDS_PER_REQUEST):
            batch = self._ids[start : start + FRIENDS_PER_REQUEST]
            online += await self._async_request(
                "client.get_presences",
                lambda batch=batch: self.api.online_friend_ids(batch),
            )
        names = self.cache.data.friend_names
        for account_id in online:
            if account_id not in names:
                name = await self._async_part(
                    "friend.profile",
                    lambda account_id=account_id: self.api.friend_name(account_id),
                )
                if name:
                    names[account_id] = name
                    self.cache.async_request_save()
        return Friends(
            total=len(self._ids),
            online_count=len(online),
            online=tuple(
                sorted((names[item] for item in online if item in names), key=str.lower)
            ),
        )


class GroupsCoordinator(PsnCoordinator[dict[str, str | None]]):
    """Existing chat groups."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: PsnApi,
        cache: PsnCache,
        *,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize without groups."""
        super().__init__(
            hass,
            api,
            cache,
            config_entry=config_entry,
            stage="groups",
            update_interval=GROUPS_INTERVAL,
        )
        self.data = {}

    async def _async_fetch(self) -> dict[str, str | None]:
        return await self._async_request("client.get_groups", self.api.groups)


class SessionTracker(Listenable):
    """Measure play time locally while a title is running."""

    def __init__(
        self, hass: HomeAssistant, cache: PsnCache, monitor: ConsoleMonitor
    ) -> None:
        """Continue the stored log."""
        super().__init__()
        self._hass = hass
        self._cache = cache
        self._monitor = monitor

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Update on every change and once a minute."""
        self._async_update()
        unsubscribe = [
            self._monitor.async_add_listener(self._async_update),
            async_track_time_interval(
                self._hass, self._async_update, timedelta(minutes=1)
            ),
        ]

        @callback
        def stop() -> None:
            self._async_update()
            for remove in unsubscribe:
                remove()

        return stop

    @callback
    def _async_update(self, _now: datetime | None = None) -> None:
        log = self._cache.data.sessions
        title = self._monitor.current_title
        was_playing = log.title_id is not None
        log.update(
            dt_util.utcnow(),
            title.title_id if title is not None else None,
            dt_util.get_default_time_zone(),
        )
        if was_playing or title is not None:
            self._cache.async_request_save()
        # Also without a game: "today" ends at midnight.
        self.async_notify()

    @property
    def started_at(self) -> datetime | None:
        """Return the start of the current or last session."""
        return self._cache.data.sessions.started_at

    @property
    def seconds(self) -> float | None:
        """Return the play time of the current or last session."""
        log = self._cache.data.sessions
        return log.seconds if log.started_at is not None else None

    def played(self, days: int) -> float:
        """Return the play time of today and the preceding days."""
        return self._cache.data.sessions.played(dt_util.now().date(), days)
