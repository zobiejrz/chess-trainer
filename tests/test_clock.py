import time
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from chess_puzzle_trainer.clock import Instant, ManualClock, SystemClock, local_day

PLUS_2 = timezone(timedelta(hours=2))
MINUS_7 = timezone(timedelta(hours=-7))


def at(year: int, month: int, day: int, hour: int, minute: int, tz: timezone = PLUS_2) -> Instant:
    return Instant.from_datetime(datetime(year, month, day, hour, minute, tzinfo=tz))


def test_from_datetime() -> None:
    moment = datetime(2026, 10, 3, 12, 0, 0, 123000, tzinfo=PLUS_2)
    instant = Instant.from_datetime(moment)
    assert instant == Instant(round(moment.timestamp() * 1000), 7200)
    with pytest.raises(ValueError, match="aware"):
        Instant.from_datetime(datetime(2026, 10, 3))


@pytest.mark.parametrize(
    ("instant", "rollover", "expected"),
    [
        (at(2026, 10, 3, 3, 59), 4, date(2026, 10, 2)),
        (at(2026, 10, 3, 4, 0), 4, date(2026, 10, 3)),
        (at(2026, 10, 3, 23, 59), 4, date(2026, 10, 3)),
        (at(2026, 10, 3, 0, 30), 0, date(2026, 10, 3)),
        (at(2026, 10, 3, 0, 30), 1, date(2026, 10, 2)),
        # Local, not UTC: 02:00 at UTC-7 is 09:00 UTC, still the previous local day.
        (at(2026, 10, 3, 2, 0, tz=MINUS_7), 4, date(2026, 10, 2)),
        (at(2026, 10, 3, 23, 0, tz=MINUS_7), 0, date(2026, 10, 3)),
    ],
)
def test_local_day(instant: Instant, rollover: int, expected: date) -> None:
    assert instant.local_day(rollover) == expected
    assert local_day(instant.ts_ms, instant.utc_offset_s, rollover) == expected


def test_local_day_before_epoch_floors() -> None:
    assert local_day(-1, 0, 0) == date(1969, 12, 31)
    assert local_day(0, 0, 0) == date(1970, 1, 1)


def test_default_rollover_is_four() -> None:
    assert at(2026, 10, 3, 3, 0).local_day() == date(2026, 10, 2)


@pytest.mark.parametrize("rollover", [-1, 24, True])
def test_invalid_rollover(rollover: int) -> None:
    with pytest.raises(ValueError, match="rollover"):
        local_day(0, 0, rollover)


def test_manual_clock() -> None:
    clock = ManualClock(datetime(2026, 10, 3, 12, 0, tzinfo=PLUS_2))
    start = clock.now()
    clock.advance(days=1, hours=2, minutes=3, seconds=4.5)
    assert clock.now().ts_ms - start.ts_ms == ((26 * 60 + 3) * 60 + 4.5) * 1000
    assert clock.now().utc_offset_s == 7200
    clock.set_utc_offset(-3600)
    assert clock.now() == Instant(start.ts_ms + 93_784_500, -3600)
    clock.set(start)
    assert clock.now() == start
    clock.set(datetime(1970, 1, 1, tzinfo=UTC))
    assert clock.now() == Instant(0, 0)


def test_system_clock() -> None:
    before = time.time_ns() // 1_000_000
    now = SystemClock().now()
    after = time.time_ns() // 1_000_000
    assert before <= now.ts_ms <= after
    expected = datetime.fromtimestamp(now.ts_ms / 1000).astimezone().utcoffset()
    assert expected is not None
    assert now.utc_offset_s == expected.total_seconds()
