"""Shared access to PSN: one session, one limiter, typed results."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from time import monotonic, time
from typing import Any

from homeassistant.core import HomeAssistant
from psnawp_api.core.psnawp_exceptions import (
    PSNAWPAuthenticationError,
    PSNAWPInvalidTokenError,
    PSNAWPTooManyRequestsError,
    PSNAWPUnauthorizedError,
)
from psnawp_api.models.client import Client
from psnawp_api.models.trophies import PlatformType
from psnawp_api.models.user import User
from psnawp_api.psnawp import PSNAWP
from psnawp_api.utils.endpoints import API_PATH, BASE_PATH
from pyrate_limiter import Duration, Rate

from .const import (
    BACKGROUND_REQUEST_BUDGET,
    RATE_LIMIT_REQUESTS,
    RATE_WINDOW_SECONDS,
    REQUEST_TIMEOUT,
)
from .models import (
    GameDetails,
    PlayStats,
    Presence,
    Trophy,
    TrophyCounts,
    TrophyProgress,
)

AUTH_ERRORS = (
    PSNAWPAuthenticationError,
    PSNAWPInvalidTokenError,
    PSNAWPUnauthorizedError,
)
BUDGET_CHECK_SECONDS = 5


class RateLimitedError(Exception):
    """PSN answered HTTP 429 and the pause has not passed yet."""

    def __init__(self, retry_after: float) -> None:
        """Remember how long to wait."""
        super().__init__("PSN rate limited (HTTP 429)")
        self.retry_after = retry_after


class _LocalizedAuthenticator:
    """Request trophy texts in the Home Assistant language only.

    The language is not set globally, because PSN might then rename the title
    that consumers of the media player rely on.
    """

    def __init__(self, authenticator: Any, language: str) -> None:
        self._authenticator = authenticator
        self._language = language

    def get(self, **kwargs: Any) -> Any:
        headers = {**(kwargs.pop("headers", None) or {})}
        headers["Accept-Language"] = self._language
        return self._authenticator.get(headers=headers, **kwargs)


class PsnApi:
    """Serialize all PSN requests of one account."""

    def __init__(
        self, hass: HomeAssistant, npsso: str, account_id: str | None = None
    ) -> None:
        """Initialize without network access."""
        self.hass = hass
        self.account_id = account_id
        self.online_id: str | None = None
        self.psn: Any = None
        self._npsso = npsso
        self._client: Any = None
        self._lock = asyncio.Lock()
        self._requests: deque[float] = deque()
        self._blocked_until = 0.0

    async def async_setup(self) -> None:
        """Create the client in the executor; PSNAWP opens a SQLite file."""
        await self.hass.async_add_executor_job(self._create)

    def _create(self) -> None:
        self.psn = PSNAWP(
            self._npsso,
            rate_limit=Rate(RATE_LIMIT_REQUESTS, Duration.MINUTE * 15),
        )
        session = self.psn.authenticator.request_builder.session
        send = session.request

        def counted(*args: Any, **kwargs: Any) -> Any:
            self._requests.append(monotonic())
            kwargs.setdefault("timeout", REQUEST_TIMEOUT)
            return send(*args, **kwargs)

        session.request = counted
        self._client = self.psn.me()

    @property
    def requests_in_window(self) -> int:
        """Return the number of HTTP requests in the last 15 minutes."""
        oldest = monotonic() - RATE_WINDOW_SECONDS
        while self._requests and self._requests[0] < oldest:
            self._requests.popleft()
        return len(self._requests)

    async def async_request[T](
        self, request: Callable[[], T], *, background: bool = False
    ) -> T:
        """Run one blocking PSN call.

        Calls run one after the other, so a token refresh never happens twice.
        Bulk work waits for free budget before it queues; a presence request
        therefore waits for one running call at most.
        """
        while background and self.requests_in_window >= BACKGROUND_REQUEST_BUDGET:
            await asyncio.sleep(BUDGET_CHECK_SECONDS)
        async with self._lock:
            if (remaining := self._blocked_until - monotonic()) > 0:
                raise RateLimitedError(remaining)
            try:
                return await self.hass.async_add_executor_job(self._run, request)
            except PSNAWPTooManyRequestsError as error:
                # PSNAWP discards Retry-After; use the full rate window.
                self._blocked_until = monotonic() + RATE_WINDOW_SECONDS
                raise RateLimitedError(RATE_WINDOW_SECONDS) from error

    def _run[T](self, request: Callable[[], T]) -> T:
        authenticator = self.psn.authenticator
        if (
            authenticator.token_response is not None
            and authenticator.refresh_token_expiration_time <= time()
        ):
            # PSNAWP would send the expired token; sign in with the NPSSO again.
            authenticator.token_response = None
        return request()

    # The methods below block and run through async_request.

    def identify(self) -> None:
        """Read the identity of the signed-in account."""
        self.online_id = self._client.online_id
        self.account_id = self._client.account_id

    def _own_user(self) -> User:
        if self.account_id is None:
            self.identify()
        return User(self.psn.authenticator, "me", self.account_id)

    def presence(self) -> Presence:
        """Return the current presence."""
        return Presence.from_api(self._own_user().get_presence())

    def profile(self) -> dict[str, Any]:
        """Return the raw profile."""
        return self._own_user().profile()

    def trophy_summary(self) -> Any:
        """Return the account trophy summary."""
        return self._client.trophy_summary()

    def play_stats(self, limit: int | None = None) -> list[PlayStats]:
        """Return play statistics, newest games first."""
        page_size = min(limit or 200, 200)
        formats = {"ps5_native_game": "PS5", "ps4_game": "PS4"}
        return [
            PlayStats(
                title_id=item.title_id,
                name=item.name,
                image_url=item.image_url,
                format=formats.get(item.category.value) if item.category else None,
                play_count=item.play_count or 0,
                seconds=item.play_duration.total_seconds() if item.play_duration else 0,
                first_played=item.first_played_date_time,
                last_played=item.last_played_date_time,
            )
            for item in self._client.title_stats(limit=limit, page_size=page_size)
            if item.title_id
        ]

    def details(self, title_id: str, country: str | None, language: str) -> GameDetails:
        """Return store metadata, falling back to the default locale.

        The communication ID is not needed here. Passing one avoids the lookup
        that fails for games without trophies.
        """
        title = self.psn.game_title(
            title_id=title_id,
            platform=PlatformType.PS5,
            np_communication_id=title_id,
        )
        concepts = title.get_details(country, language)
        if not concepts or concepts[0].get("errorCode") is not None:
            concepts = title.get_details()
        if not concepts or concepts[0].get("errorCode") is not None:
            return GameDetails(language=language)
        return GameDetails.from_api(concepts[0], language)

    def trophy_progress(self, title_ids: list[str]) -> list[TrophyProgress]:
        """Return the trophy summary of up to five games with one request."""
        return [
            _progress(item)
            for item in self._client.trophy_titles_for_title(title_ids=title_ids)
        ]

    def all_trophy_progress(self) -> list[TrophyProgress]:
        """Return the trophy summary of all games, last updated first."""
        return [_progress(item) for item in self._client.trophy_titles(page_size=500)]

    def trophies(self, title: TrophyProgress, language: str) -> tuple[Trophy, ...]:
        """Return all trophies of a game including DLC."""
        client = Client(_LocalizedAuthenticator(self.psn.authenticator, language))
        return tuple(
            Trophy(
                trophy_id=item.trophy_id,
                name=item.trophy_name,
                detail=item.trophy_detail,
                type=item.trophy_type.value if item.trophy_type else None,
                rarity=_rarity(item.trophy_rarity),
                earn_rate=(
                    float(item.trophy_earn_rate)
                    if item.trophy_earn_rate is not None
                    else None
                ),
                icon_url=item.trophy_icon_url,
                group_id=item.trophy_group_id,
                hidden=bool(item.trophy_hidden),
                earned=bool(item.earned),
                earned_at=item.earned_date_time,
                game=title.name,
            )
            for item in client.trophies(
                np_communication_id=title.np_communication_id,
                platform=_platform(title),
                include_progress=True,
                trophy_group_id="all",
            )
        )

    def trophy_group_names(
        self, title: TrophyProgress, language: str
    ) -> dict[str, str]:
        """Return the names of the trophy groups (base game and DLC)."""
        client = Client(_LocalizedAuthenticator(self.psn.authenticator, language))
        summary = client.trophy_groups_summary(
            np_communication_id=title.np_communication_id,
            platform=_platform(title),
        )
        return {
            item.trophy_group_id: item.trophy_group_name
            for item in summary.trophy_groups
            if item.trophy_group_id and item.trophy_group_name
        }

    def friend_ids(self) -> list[str]:
        """Return friend account IDs without resolving each profile."""
        path = API_PATH["friends_list"].format(account_id="me")
        response = self.psn.authenticator.get(
            url=f"{BASE_PATH['profile_uri']}{path}", params={"limit": 1000}
        ).json()
        return list(response.get("friends") or [])

    def online_friend_ids(self, account_ids: list[str]) -> list[str]:
        """Return which of the accounts are online, with one bundled request."""
        response = self._client.get_presences(account_ids)
        return [
            item["accountId"]
            for item in response.get("basicPresences") or []
            if (item.get("primaryPlatformInfo") or {}).get("onlineStatus") == "online"
        ]

    def friend_name(self, account_id: str) -> str:
        """Return the online ID of one friend."""
        return User.from_account_id(self.psn.authenticator, account_id).online_id

    def groups(self) -> dict[str, str | None]:
        """Return existing chat groups with their names."""
        groups = {}
        for group in self._client.get_groups():
            info = group.get_group_information()
            members = ", ".join(
                member.get("onlineId") or ""
                for member in info.get("members") or []
                if member.get("accountId") != self.account_id
            )
            name = (info.get("groupName") or {}).get("value")
            groups[group.group_id] = name or members or None
        return groups


def _platform(title: TrophyProgress) -> PlatformType:
    return PlatformType.PS5 if title.service == "trophy2" else PlatformType.PS4


def _rarity(value: Any) -> str | None:
    # ULTRA_RARE has the value 0, so truthiness would lose it.
    return value.name.lower() if value is not None else None


def _counts(value: Any) -> TrophyCounts:
    """Read counts; PSNAWP returns a dict or a dataclass, depending on the call."""
    if isinstance(value, dict):
        return TrophyCounts(
            **{key: value.get(key) or 0 for key in TrophyCounts.__dataclass_fields__}
        )
    return TrophyCounts(value.bronze, value.silver, value.gold, value.platinum)


def _progress(item: Any) -> TrophyProgress:
    return TrophyProgress(
        np_communication_id=item.np_communication_id,
        service=item.np_service_name,
        title_id=item.np_title_id,
        name=item.title_name,
        progress=item.progress or 0,
        earned=_counts(item.earned_trophies),
        defined=_counts(item.defined_trophies),
        last_updated=item.last_updated_datetime,
    )
