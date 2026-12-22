"""Locally measured play time (HA-free)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo

# Two sightings of a running title count as continuous play up to this distance.
# It covers a Home Assistant restart, but not a longer blind period.
MAX_COUNTED_GAP = timedelta(minutes=5)
# A pause in the menu or a game change does not start a new session.
SESSION_BREAK = timedelta(minutes=15)
# If the title is gone afterwards, only a normal polling gap is counted.
MAX_END_GAP = timedelta(seconds=90)


@dataclass
class SessionLog:
    """Current or last session and the play time per local day."""

    started_at: datetime | None = None
    seconds: float = 0
    last_tick: datetime | None = None
    title_id: str | None = None
    days: dict[str, float] = field(default_factory=dict)

    def update(self, now: datetime, title_id: str | None, zone: tzinfo) -> None:
        """Account for the time since the last sighting of a running title."""
        now = now.astimezone(UTC)
        was_playing = self.title_id is not None
        if was_playing and self.last_tick is not None:
            gap = now - self.last_tick
            limit = MAX_COUNTED_GAP if title_id is not None else MAX_END_GAP
            if timedelta(0) < gap <= limit:
                self._add(self.last_tick, now, zone)
        if title_id is not None and (
            self.started_at is None
            or self.last_tick is None
            or now - self.last_tick > SESSION_BREAK
        ):
            self.started_at = now
            self.seconds = 0
        if title_id is not None or was_playing:
            self.last_tick = now
        self.title_id = title_id
        oldest = (now.astimezone(zone).date() - timedelta(days=7)).isoformat()
        self.days = {day: value for day, value in self.days.items() if day >= oldest}

    def _add(self, start: datetime, end: datetime, zone: tzinfo) -> None:
        """Add a period and split it at local midnight."""
        while start < end:
            day = start.astimezone(zone).date()
            midnight = datetime.combine(day + timedelta(days=1), time(), zone)
            stop = min(end, midnight.astimezone(UTC))
            seconds = (stop - start).total_seconds()
            self.seconds += seconds
            self.days[day.isoformat()] = self.days.get(day.isoformat(), 0) + seconds
            start = stop

    def played(self, today: date, days: int = 1) -> float:
        """Return the seconds played today and on the preceding days."""
        first = (today - timedelta(days=days - 1)).isoformat()
        return sum(
            value
            for day, value in self.days.items()
            if first <= day <= today.isoformat()
        )
