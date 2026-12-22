"""Sensors of the PSN integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import StateType

from .console import PowerEvidence
from .console_status import (
    CONSOLE_STATUS_TRANSITION_GRACE_SECONDS,
    derive_console_status,
    parse_power_value,
)
from .const import (
    CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES,
    CONF_POWER_SENSOR,
    CONF_REST_MODE_THRESHOLD,
    DEFAULT_REST_MODE_THRESHOLD,
)
from .coordinator import PsnConfigEntry, PsnRuntimeData
from .entity import PsnEntity
from .models import Account, Game, Library, Presence, Trophy, TrophyCounts
from .status import derive_status

MAX_STATE_LENGTH = 255
TROPHY_TYPES = ("platinum", "gold", "silver", "bronze")

type Value = StateType | datetime


@dataclass(frozen=True, kw_only=True)
class PsnSensorDescription(SensorEntityDescription):
    """Describe a sensor: its value and the stage that updates it."""

    source: str
    value_fn: Callable[[PsnRuntimeData], Value]
    attributes_fn: Callable[[PsnRuntimeData], dict[str, Any] | None] | None = None
    unique_id: str | None = None


def _game(value: Callable[[Game], Value]) -> Callable[[PsnRuntimeData], Value]:
    return lambda data: value(data.game.data) if data.game.data else None


def _account(value: Callable[[Account], Value]) -> Callable[[PsnRuntimeData], Value]:
    return lambda data: value(data.account.data) if data.account.data else None


def _library(value: Callable[[Library], Value]) -> Callable[[PsnRuntimeData], Value]:
    return lambda data: value(data.library.data) if data.library.data else None


def _hours(seconds: float | None) -> float | None:
    return round(seconds / 3600, 1) if seconds is not None else None


def _text(value: str | None) -> str | None:
    """Shorten a text to the length Home Assistant accepts as state."""
    if value and len(value) > MAX_STATE_LENGTH:
        return f"{value[: MAX_STATE_LENGTH - 3]}..."
    return value


def _counts(counts: TrophyCounts | None) -> dict[str, int | None]:
    return {
        key: getattr(counts, key) if counts is not None else None
        for key in TROPHY_TYPES
    }


def has_active_title(presence: Presence) -> bool:
    """Return whether PSN reports a running title on any device."""
    return (
        presence.online_status == "online"
        and presence.available
        and presence.title is not None
    )


def get_status(data: PsnRuntimeData) -> str:
    """Return the PSN status."""
    presence = data.presence.data
    return derive_status(presence.online_status, has_active_title(presence))


def format_duration(seconds: float) -> str:
    """Return a duration as text for the status attributes."""
    minutes = int(seconds // 60)
    days, hours = divmod(minutes // 60, 24)
    if days:
        return f"{days} Day{'s' if days > 1 else ''} {hours}h"
    return f"{hours}h {minutes % 60}m"


def get_status_attributes(data: PsnRuntimeData) -> dict[str, Any] | None:
    """Return details of the running title."""
    title = data.presence.data.title
    if title is None:
        return None
    game = data.game.data
    if game is None or game.title_id != title.title_id:
        game = Game(title.title_id, name=title.name)
    details, stats, progress = game.details, game.stats, game.trophy_progress
    account = data.account.data
    attributes = {
        "name": game.name,
        "description": _text(details.description) if details else None,
        "platform": title.format,
        "genres": list(details.genres) if details else None,
        "content_rating": details.content_rating if details else None,
        "play_count": stats.play_count if stats else None,
        "play_duration": format_duration(stats.seconds) if stats else None,
        "star_rating": details.star_rating if details else None,
        "about_me": account.about_me if account else None,
        "trophies": _counts(progress.defined if progress else None),
        "earned_trophies": _counts(progress.earned if progress else None),
        "trophy_progress": progress.progress if progress else None,
        "next_level_progress": account.level_progress if account else None,
    }
    if stats:
        minutes = int(stats.seconds // 60)
        attributes["play_duration_hours"] = f"{minutes // 60}h {minutes % 60}min"
    return attributes


def get_level_attributes(data: PsnRuntimeData) -> dict[str, Any] | None:
    """Return all earned trophies of the account."""
    account = data.account.data
    if account is None:
        return None
    return {
        **_counts(account.trophies),
        "next_level_progress": account.level_progress,
        "trophy_level": account.trophy_level,
    }


def _trophy_attributes(trophy: Trophy | None) -> dict[str, Any] | None:
    if trophy is None:
        return None
    return {
        "type": trophy.type,
        "game": trophy.game,
        "rarity": trophy.rarity,
        "earn_rate": trophy.earn_rate,
        "earned_at": trophy.earned_at,
        "detail": trophy.detail,
    }


def _easiest(data: PsnRuntimeData) -> Trophy | None:
    return data.game.data.easiest_open_trophy if data.game.data else None


def _easiest_name(data: PsnRuntimeData) -> str | None:
    german = data.game.hass.config.language.startswith("de")
    trophy = _easiest(data)
    if trophy is None:
        if data.game.data is None or data.game.data.trophy_progress is None:
            return None
        return "Keine" if german else "None"
    if trophy.hidden:
        return "Versteckte Trophäe" if german else "Hidden trophy"
    return _text(trophy.name)


def _easiest_attributes(data: PsnRuntimeData) -> dict[str, Any] | None:
    """Return the trophy without revealing the content of a hidden one."""
    trophy = _easiest(data)
    if trophy is None:
        return None
    return {
        "type": trophy.type,
        "game": trophy.game,
        "rarity": trophy.rarity,
        "earn_rate": trophy.earn_rate,
        "hidden": trophy.hidden,
        "detail": None if trophy.hidden else trophy.detail,
    }


def _dlc_attributes(data: PsnRuntimeData) -> dict[str, Any] | None:
    """Return the progress of each DLC trophy group."""
    game = data.game.data
    if game is None:
        return None
    groups: dict[str, list[Trophy]] = {}
    for trophy in game.trophies:
        if trophy.group_id not in (None, "default"):
            groups.setdefault(trophy.group_id, []).append(trophy)
    return {
        "dlc": [
            {
                "name": game.dlc_names.get(group_id, group_id),
                "earned": (earned := sum(item.earned for item in items)),
                "total": len(items),
                "progress": round(100 * earned / len(items)),
            }
            for group_id, items in sorted(groups.items())
        ]
    }


def _top_games(data: PsnRuntimeData) -> dict[str, Any] | None:
    library = data.library.data
    if library is None:
        return None
    return {
        "top_games": [
            {
                "name": item.name,
                "hours": _hours(item.seconds),
                "play_count": item.play_count,
            }
            for item in library.top_games
        ]
    }


def _progress(
    value: Callable[[Any], int | None],
) -> Callable[[PsnRuntimeData], Value]:
    return _game(
        lambda game: value(game.trophy_progress) if game.trophy_progress else None
    )


SENSORS: tuple[PsnSensorDescription, ...] = (
    PsnSensorDescription(
        key="trophy_level",
        unique_id="psn_trophy_level",
        source="account",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_account(lambda account: account.trophy_level),
        attributes_fn=get_level_attributes,
    ),
    PsnSensorDescription(
        key="playstation_plus",
        unique_id="has_playstation_plus",
        source="account",
        device_class=SensorDeviceClass.ENUM,
        options=["Active", "Inactive"],
        value_fn=_account(
            lambda account: (
                None
                if account.is_plus is None
                else ("Active" if account.is_plus else "Inactive")
            )
        ),
    ),
    PsnSensorDescription(
        key="about_me",
        source="account",
        value_fn=_account(lambda account: _text(account.about_me)),
    ),
    # Running or last played game
    PsnSensorDescription(
        key="last_played",
        source="game",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_game(lambda game: game.last_played),
    ),
    PsnSensorDescription(
        key="first_played",
        source="game",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_game(lambda game: game.stats.first_played if game.stats else None),
    ),
    PsnSensorDescription(
        key="average_session",
        source="game",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_game(
            lambda game: (
                round(game.stats.seconds / game.stats.play_count / 60)
                if game.stats and game.stats.play_count
                else None
            )
        ),
    ),
    PsnSensorDescription(
        key="game_trophies_earned",
        source="game",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_progress(lambda progress: progress.earned.total),
        attributes_fn=_dlc_attributes,
    ),
    PsnSensorDescription(
        key="game_trophies_total",
        source="game",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_progress(lambda progress: progress.defined.total),
    ),
    PsnSensorDescription(
        key="game_trophies_open",
        source="game",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_progress(
            lambda progress: progress.defined.total - progress.earned.total
        ),
    ),
    # Trophies
    PsnSensorDescription(
        key="last_trophy",
        source="trophies",
        value_fn=lambda data: _text(data.trophies.latest and data.trophies.latest.name),
        attributes_fn=lambda data: _trophy_attributes(data.trophies.latest),
    ),
    PsnSensorDescription(
        key="rarest_trophy",
        source="trophies",
        value_fn=lambda data: _text(data.trophies.rarest and data.trophies.rarest.name),
        attributes_fn=lambda data: _trophy_attributes(data.trophies.rarest),
    ),
    PsnSensorDescription(
        key="easiest_open_trophy",
        source="game",
        value_fn=_easiest_name,
        attributes_fn=_easiest_attributes,
    ),
    # Account
    *(
        PsnSensorDescription(
            key=f"trophies_{kind}",
            source="account",
            state_class=SensorStateClass.TOTAL_INCREASING,
            value_fn=_account(
                lambda account, kind=kind: (
                    getattr(account.trophies, kind) if account.trophies else None
                )
            ),
        )
        for kind in (*TROPHY_TYPES, "total")
    ),
    PsnSensorDescription(
        key="last_online",
        source="presence",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: data.cache.data.last_online,
    ),
    PsnSensorDescription(
        key="games_played",
        source="library",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_library(lambda library: len(library.stats)),
    ),
    PsnSensorDescription(
        key="games_completed",
        source="library",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_library(lambda library: library.completed),
    ),
    PsnSensorDescription(
        key="total_play_time",
        source="library",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=_library(lambda library: _hours(library.seconds)),
    ),
    PsnSensorDescription(
        key="most_played_game",
        source="library",
        value_fn=_library(
            lambda library: (
                _text(library.top_games[0].name) if library.top_games else None
            )
        ),
        attributes_fn=_top_games,
    ),
    # Session, measured locally
    PsnSensorDescription(
        key="session_start",
        source="sessions",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: data.sessions.started_at,
    ),
    PsnSensorDescription(
        key="session_duration",
        source="sessions",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: (
            int(data.sessions.seconds // 60)
            if data.sessions.seconds is not None
            else None
        ),
    ),
    PsnSensorDescription(
        key="play_time_today",
        source="sessions",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: _hours(data.sessions.played(1)),
    ),
    PsnSensorDescription(
        key="play_time_week",
        source="sessions",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _hours(data.sessions.played(7)),
    ),
)

STATUS_SENSOR = PsnSensorDescription(
    key="status",
    unique_id="psn_status",
    source="presence",
    device_class=SensorDeviceClass.ENUM,
    options=["Online", "Offline", "Playing"],
    value_fn=get_status,
    attributes_fn=get_status_attributes,
)

CONSOLE_STATUS_SENSOR = PsnSensorDescription(
    key="console_status",
    unique_id="psn_console_status",
    source="presence",
    device_class=SensorDeviceClass.ENUM,
    options=["Online", "Offline", "Playing", "Rest Mode"],
    value_fn=lambda data: None,
)

FRIENDS_SENSOR = PsnSensorDescription(
    key="friends_online",
    source="friends",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda data: data.friends.data.online_count if data.friends.data else None,
    attributes_fn=lambda data: (
        {
            "online_friends": list(data.friends.data.online),
            "friends_total": data.friends.data.total,
        }
        if data.friends.data
        else None
    ),
)

# Existing sensors behind the option "attributes_as_entities".
ADDITIONAL_SENSORS: tuple[PsnSensorDescription, ...] = (
    PsnSensorDescription(
        key="title",
        unique_id="psn_title_name_attr",
        source="game",
        value_fn=_game(lambda game: _text(game.name)),
    ),
    PsnSensorDescription(
        key="platform",
        unique_id="psn_platform_attr",
        source="game",
        value_fn=_game(lambda game: game.format),
    ),
    PsnSensorDescription(
        key="description",
        unique_id="psn_title_description_attr",
        source="game",
        value_fn=_game(
            lambda game: _text(game.details.description) if game.details else None
        ),
    ),
    PsnSensorDescription(
        key="genres",
        unique_id="psn_title_genre_attr",
        source="game",
        value_fn=_game(
            lambda game: (
                _text(", ".join(game.details.genres)) or None if game.details else None
            )
        ),
    ),
    PsnSensorDescription(
        key="content_rating",
        unique_id="psn_content_rating_attr",
        source="game",
        value_fn=_game(
            lambda game: _text(game.details.content_rating) if game.details else None
        ),
    ),
    PsnSensorDescription(
        key="star_rating",
        unique_id="psn_star_rating_attr",
        source="game",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_game(lambda game: game.details.star_rating if game.details else None),
    ),
    PsnSensorDescription(
        key="play_count",
        unique_id="psn_play_count_attr",
        source="game",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_game(lambda game: game.stats.play_count if game.stats else None),
    ),
    PsnSensorDescription(
        key="play_duration",
        unique_id="psn_play_duration_attr",
        source="game",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_game(lambda game: _hours(game.stats.seconds) if game.stats else None),
    ),
    PsnSensorDescription(
        key="trophy_title_progress",
        unique_id="psn_trophy_title_progress_attr",
        source="game",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_progress(lambda progress: progress.progress),
    ),
    PsnSensorDescription(
        key="trophy_next_level_progress",
        unique_id="psn_trophy_next_level_progress_attr",
        source="account",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_account(lambda account: account.level_progress),
    ),
    *(
        PsnSensorDescription(
            key=f"trophy_{kind}_{suffix}",
            unique_id=f"psn_trophy_{kind}_{suffix}_attr",
            source="game",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_progress(
                lambda progress, kind=kind, field=field: getattr(
                    getattr(progress, field), kind
                )
            ),
        )
        for suffix, field in (("total", "defined"), ("earned", "earned"))
        for kind in TROPHY_TYPES
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PsnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    runtime = entry.runtime_data
    entities: list[SensorEntity] = [
        PsnStatusSensor(runtime, STATUS_SENSOR),
        PsnConsoleStatusSensor(runtime, CONSOLE_STATUS_SENSOR, entry),
        *(PsnSensor(runtime, description) for description in SENSORS),
    ]
    if entry.options.get(CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES) is True:
        entities += [
            PsnSensor(runtime, description) for description in ADDITIONAL_SENSORS
        ]
    if runtime.friends is not None:
        entities.append(PsnSensor(runtime, FRIENDS_SENSOR))
    async_add_entities(entities)


class PsnSensor(PsnEntity, SensorEntity):
    """A sensor that holds its last value during a PSN outage."""

    entity_description: PsnSensorDescription
    _unrecorded_attributes = frozenset({"dlc", "online_friends", "top_games"})

    def __init__(
        self,
        runtime: PsnRuntimeData,
        description: PsnSensorDescription,
        *more_sources: Any,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(
            runtime,
            description.unique_id or description.key,
            getattr(runtime, description.source),
            *more_sources,
        )
        self.entity_description = description
        self._attr_translation_key = description.key

    @property
    def native_value(self) -> Value:
        """Return the value."""
        return self.entity_description.value_fn(self.runtime)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the attributes."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.runtime)


class PsnStatusSensor(PsnSensor):
    """PSN status; only this statement needs an answer from PSN."""

    def __init__(
        self, runtime: PsnRuntimeData, description: PsnSensorDescription
    ) -> None:
        """Follow the presence, and the game for the attributes."""
        super().__init__(runtime, description, runtime.game, runtime.account)

    @property
    def available(self) -> bool:
        """Return whether PSN answers."""
        return self.runtime.presence.last_update_success


class PsnConsoleStatusSensor(PsnSensor):
    """Physical PS5 status from local and optional power evidence."""

    def __init__(
        self,
        runtime: PsnRuntimeData,
        description: PsnSensorDescription,
        entry: PsnConfigEntry,
    ) -> None:
        """Initialize the console status sensor."""
        sources = (runtime.local,) if runtime.local is not None else ()
        super().__init__(runtime, description, *sources)
        threshold = parse_power_value(entry.options.get(CONF_REST_MODE_THRESHOLD))
        self._threshold = (
            threshold
            if threshold is not None and threshold >= 0
            else DEFAULT_REST_MODE_THRESHOLD
        )
        self._power_entity_id = entry.options.get(CONF_POWER_SENSOR)
        self._power: PowerEvidence | None = None
        self._cancel_grace: CALLBACK_TYPE | None = None
        self._last_local_status: str | None = None
        self._evidence_missing_since: float | None = None
        self._status: str | None = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to independent local-console and power updates."""
        self._power = PowerEvidence(
            self.hass,
            self._power_entity_id,
            lambda watts: watts <= self._threshold if watts is not None else None,
            self._handle_update,
        )
        self._power.async_start()
        self._update_status()
        await super().async_added_to_hass()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel pending timers before removal."""
        if self._power is not None:
            self._power.async_stop()
        self._end_grace()
        await super().async_will_remove_from_hass()

    @callback
    def _update_status(self) -> None:
        """Update physical console status from independent evidence."""
        # Use PSN only to distinguish Playing while locally awake.
        active_title = self.runtime.presence.last_update_success and has_active_title(
            self.runtime.presence.data
        )
        local_status = self.runtime.monitor.local_status
        watts = self._power.watts if self._power is not None else None
        if local_status in ("AWAKE", "STANDBY"):
            self._end_grace()
            self._status = derive_console_status(
                local_status, active_title, watts, self._threshold
            )
            self._last_local_status = self._status
            return

        missing_for = None
        if self._last_local_status is not None:
            now = monotonic()
            if self._evidence_missing_since is None:
                self._evidence_missing_since = now
                self._cancel_grace = async_call_later(
                    self.hass,
                    CONSOLE_STATUS_TRANSITION_GRACE_SECONDS,
                    self._expire_grace,
                )
            missing_for = now - self._evidence_missing_since
        self._status = derive_console_status(
            local_status,
            active_title,
            watts,
            self._threshold,
            self._last_local_status,
            missing_for,
        )

    @callback
    def _end_grace(self) -> None:
        """End any transition grace when local evidence returns."""
        if self._cancel_grace is not None:
            self._cancel_grace()
            self._cancel_grace = None
        self._evidence_missing_since = None

    @callback
    def _expire_grace(self, _now: datetime) -> None:
        """Re-evaluate fallback evidence when the transition grace expires."""
        self._cancel_grace = None
        if self._evidence_missing_since is not None:
            self._evidence_missing_since = min(
                self._evidence_missing_since,
                monotonic() - CONSOLE_STATUS_TRANSITION_GRACE_SECONDS,
            )
        if self._power is not None:
            self._power.async_read()
        self._handle_update()

    @callback
    def _handle_update(self) -> None:
        """Handle new evidence of any source."""
        self._update_status()
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return availability only when physical evidence is conclusive."""
        return self._status is not None

    @property
    def native_value(self) -> StateType:
        """Return the physical console status."""
        return self._status
