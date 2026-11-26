"""Injectable wall clock and local-day derivation. See SPEC.md §5.2 and §6.1.

Core code never reads the system time directly; it asks a `Clock`, so tests can control it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Protocol

DEFAULT_ROLLOVER_HOUR = 4
"""Default `rollover_hour` setting (§6.1): a session at 01:00 counts toward the previous day."""

MAX_TS_MS = 32_503_679_999_999
"""The last millisecond before 3000-01-01 UTC: the latest time (and `ord`) the event log and save
files hold (§16.1, §16.4). Python's dates end with the year 9999; the margin keeps every local
day, offset and deadline derived from a time far inside them."""

_MS_PER_DAY = 86_400_000
_MS_PER_HOUR = 3_600_000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_EPOCH_ORDINAL = _EPOCH.date().toordinal()


def check_rollover_hour(rollover_hour: int) -> int:
    if isinstance(rollover_hour, bool) or not 0 <= rollover_hour <= 23:
        raise ValueError(f"rollover hour must be in 0..23: {rollover_hour!r}")
    return rollover_hour


def local_day(ts_ms: int, utc_offset_s: int, rollover_hour: int = DEFAULT_ROLLOVER_HOUR) -> date:
    """The local day of an event (§6.1): the date of local time minus `rollover_hour` hours."""
    check_rollover_hour(rollover_hour)
    local_ms = ts_ms + utc_offset_s * 1000 - rollover_hour * _MS_PER_HOUR
    return date.fromordinal(_EPOCH_ORDINAL + local_ms // _MS_PER_DAY)


@dataclass(frozen=True, slots=True, order=True)
class Instant:
    """A wall-clock moment as stored in the event log: UTC epoch ms + local UTC offset."""

    ts_ms: int
    utc_offset_s: int

    @classmethod
    def from_datetime(cls, moment: datetime) -> Instant:
        """Convert a timezone-aware datetime, keeping its UTC offset."""
        offset = moment.utcoffset()
        if offset is None:
            raise ValueError("datetime must be timezone-aware")
        return cls((moment - _EPOCH) // timedelta(milliseconds=1), int(offset.total_seconds()))

    def local_day(self, rollover_hour: int = DEFAULT_ROLLOVER_HOUR) -> date:
        return local_day(self.ts_ms, self.utc_offset_s, rollover_hour)

    def local_time(self) -> datetime:
        """The moment in the local time it was recorded in (its own UTC offset)."""
        zone = timezone(timedelta(seconds=self.utc_offset_s))
        return (_EPOCH + timedelta(milliseconds=self.ts_ms)).astimezone(zone)


class Clock(Protocol):
    def now(self) -> Instant: ...


class SystemClock:
    """The real wall clock with the system's current local UTC offset."""

    def now(self) -> Instant:
        ts_ms = time.time_ns() // 1_000_000
        offset = datetime.fromtimestamp(ts_ms / 1000, UTC).astimezone().utcoffset()
        return Instant(ts_ms, int(offset.total_seconds()) if offset is not None else 0)


class ManualClock:
    """A clock that only moves when told to; for tests and deterministic tooling."""

    def __init__(self, start: Instant | datetime) -> None:
        self._now = start if isinstance(start, Instant) else Instant.from_datetime(start)

    def now(self) -> Instant:
        return self._now

    def set(self, moment: Instant | datetime) -> None:
        self._now = moment if isinstance(moment, Instant) else Instant.from_datetime(moment)

    def advance(
        self, *, days: float = 0, hours: float = 0, minutes: float = 0, seconds: float = 0
    ) -> None:
        delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        self._now = Instant(
            self._now.ts_ms + delta // timedelta(milliseconds=1), self._now.utc_offset_s
        )

    def set_utc_offset(self, utc_offset_s: int) -> None:
        """Change the local offset (travel, DST) without moving the UTC time."""
        self._now = Instant(self._now.ts_ms, utc_offset_s)
