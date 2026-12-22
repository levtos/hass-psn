"""Typed PSN data (HA-free), including its JSON form for the local store."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from datetime import datetime
from types import NoneType, UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints


def to_json(value: Any) -> Any:
    """Convert models to JSON types."""
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if isinstance(value, Mapping):
        return {key: to_json(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [to_json(item) for item in value]
    return value.isoformat() if isinstance(value, datetime) else value


def from_json[T](model: type[T], data: Mapping[str, Any]) -> T:
    """Rebuild a model; unknown keys are ignored, missing ones use defaults."""
    hints = get_type_hints(model)
    return model(
        **{
            item.name: _load(hints[item.name], data[item.name])
            for item in fields(model)  # type: ignore[arg-type]
            if item.name in data
        }
    )


def _load(expected: Any, value: Any) -> Any:
    if value is None:
        return None
    origin, args = get_origin(expected), get_args(expected)
    if origin in (Union, UnionType):
        return _load(next(arg for arg in args if arg is not NoneType), value)
    if origin is tuple:
        return tuple(_load(args[0], item) for item in value)
    if origin is dict:
        return {key: _load(args[1], item) for key, item in value.items()}
    if expected is datetime:
        return datetime.fromisoformat(value)
    return from_json(expected, value) if is_dataclass(expected) else value


@dataclass(frozen=True)
class ActiveTitle:
    """Title PSN currently associates with the account."""

    title_id: str
    name: str | None = None
    format: str | None = None
    ps5_image_url: str | None = None
    ps4_image_url: str | None = None

    @property
    def image_url(self) -> str | None:
        """Return the cover that belongs to the title format."""
        if (self.format or "").upper() == "PS5":
            return self.ps5_image_url
        return self.ps4_image_url


@dataclass(frozen=True)
class Presence:
    """PSN presence of the account."""

    online_status: str | None = None
    platform: str | None = None
    available: bool = False
    title: ActiveTitle | None = None
    last_online: datetime | None = None

    @classmethod
    def from_api(cls, response: Mapping[str, Any]) -> Presence:
        """Read a presence response; a missing presence block is an error."""
        basic = response["basicPresence"]
        platform = basic.get("primaryPlatformInfo") or {}
        titles = basic.get("gameTitleInfoList") or []
        title = titles[0] if titles else {}
        last_online = platform.get("lastOnlineDate") or basic.get("lastAvailableDate")
        return cls(
            online_status=platform.get("onlineStatus"),
            platform=platform.get("platform"),
            available=basic.get("availability") == "availableToPlay",
            title=(
                ActiveTitle(
                    title_id=title["npTitleId"],
                    name=title.get("titleName"),
                    format=title.get("format"),
                    ps5_image_url=title.get("conceptIconUrl"),
                    ps4_image_url=title.get("npTitleIconUrl"),
                )
                if title.get("npTitleId") is not None
                else None
            ),
            last_online=datetime.fromisoformat(last_online) if last_online else None,
        )


@dataclass(frozen=True)
class TrophyCounts:
    """Number of trophies per type."""

    bronze: int = 0
    silver: int = 0
    gold: int = 0
    platinum: int = 0

    @property
    def total(self) -> int:
        """Return the sum of all types."""
        return self.bronze + self.silver + self.gold + self.platinum


@dataclass(frozen=True)
class Trophy:
    """One trophy with the progress of the account."""

    trophy_id: int
    name: str | None = None
    detail: str | None = None
    type: str | None = None
    rarity: str | None = None
    earn_rate: float | None = None
    icon_url: str | None = None
    group_id: str | None = None
    hidden: bool = False
    earned: bool = False
    earned_at: datetime | None = None
    game: str | None = None


@dataclass(frozen=True)
class TrophyProgress:
    """Trophy summary of one game. Without a set, all counts are zero."""

    np_communication_id: str | None = None
    service: str | None = None
    title_id: str | None = None
    name: str | None = None
    progress: int = 0
    earned: TrophyCounts = field(default_factory=TrophyCounts)
    defined: TrophyCounts = field(default_factory=TrophyCounts)
    last_updated: datetime | None = None


@dataclass(frozen=True)
class PlayStats:
    """Play statistics of one game."""

    title_id: str
    name: str | None = None
    image_url: str | None = None
    format: str | None = None
    play_count: int = 0
    seconds: float = 0
    first_played: datetime | None = None
    last_played: datetime | None = None


@dataclass(frozen=True)
class GameDetails:
    """Store metadata of one game."""

    language: str | None = None
    concept_id: str | None = None
    name: str | None = None
    description: str | None = None
    genres: tuple[str, ...] = ()
    content_rating: str | None = None
    star_rating: float | None = None

    @classmethod
    def from_api(cls, concept: Mapping[str, Any], language: str) -> GameDetails:
        """Read one store concept."""
        genres = [*(concept.get("genres") or []), *(concept.get("subGenres") or [])]
        concept_id = concept.get("id")
        rating = concept.get("starRating") or {}
        return cls(
            language=language,
            concept_id=str(concept_id) if concept_id is not None else None,
            name=concept.get("name"),
            description=next(
                (
                    item.get("desc")
                    for item in concept.get("descriptions") or []
                    if isinstance(item, Mapping) and item.get("type") == "SHORT"
                ),
                None,
            ),
            genres=tuple(
                dict.fromkeys(
                    genre.replace("_", " ").title()
                    for genre in genres
                    if genre and genre != "N/A"
                )
            ),
            content_rating=(concept.get("contentRating") or {}).get("description"),
            star_rating=float(rating["score"]) if rating.get("score") else None,
        )


@dataclass(frozen=True)
class Game:
    """The running game, or the last one played."""

    title_id: str
    name: str | None = None
    format: str | None = None
    image_url: str | None = None
    observed_at: datetime | None = None
    details: GameDetails | None = None
    stats: PlayStats | None = None
    trophy_progress: TrophyProgress | None = None
    trophies: tuple[Trophy, ...] = ()
    dlc_names: dict[str, str] = field(default_factory=dict)

    @property
    def last_played(self) -> datetime | None:
        """Return the newest known time; PSN statistics lag behind."""
        times = (self.observed_at, self.stats.last_played if self.stats else None)
        return max((time for time in times if time), default=None)

    @property
    def easiest_open_trophy(self) -> Trophy | None:
        """Return the open trophy most players have earned."""
        return max(
            (item for item in self.trophies if not item.earned),
            key=lambda item: item.earn_rate or 0,
            default=None,
        )


@dataclass(frozen=True)
class Account:
    """Account data that changes rarely."""

    about_me: str | None = None
    avatar_url: str | None = None
    is_plus: bool | None = None
    trophy_level: int | None = None
    level_progress: int | None = None
    trophies: TrophyCounts | None = None


@dataclass(frozen=True)
class Library:
    """All played games."""

    fetched_at: datetime
    stats: tuple[PlayStats, ...] = ()
    completed: int | None = None

    @property
    def seconds(self) -> float:
        """Return the total play time."""
        return sum(item.seconds for item in self.stats)

    @property
    def top_games(self) -> list[PlayStats]:
        """Return the ten most played games."""
        return sorted(self.stats, key=lambda item: item.seconds, reverse=True)[:10]


@dataclass(frozen=True)
class TrophyIndexEntry:
    """Newest and rarest earned trophy of one game."""

    last_updated: datetime | None = None
    latest: Trophy | None = None
    rarest: Trophy | None = None


@dataclass(frozen=True)
class Friends:
    """Friends that are currently online."""

    total: int
    online_count: int = 0
    online: tuple[str, ...] = ()
