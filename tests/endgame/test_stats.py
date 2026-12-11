"""The endgame statistics page's figures (SPEC §12.16; endgames DESIGN §16), from attempt rows."""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

import pytest

from chess_trainer.endgames import rating as glicko
from chess_trainer.endgames.pool import read_pool
from chess_trainer.endgames.stats import MODES, RECENT, DayRating, Figures, endgame_stats
from chess_trainer.stats import Streak
from chess_trainer.storage.endgame_attempts import EndgameAttempt, Mode, Outcome, Reason, Target

SMALL_POOL = Path(__file__).resolve().parents[1] / "data" / "endgame_pool" / "small.wpend"
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
T0 = 1_793_880_000_000  # 2026-11-05 12:00 UTC


def row(
    seq: int,
    ts_ms: int,
    *,
    mode: Mode = Mode.NORMAL,
    success: bool = True,
    target: Target = Target.WIN,
    position_rating: int = 1000,
    pid: bytes = bytes(16),
) -> EndgameAttempt:
    return EndgameAttempt(
        origin=uuid.UUID(int=1),
        origin_seq=seq,
        ord=seq,
        ts_ms=ts_ms,
        utc_offset_s=0,
        position_id=pid,
        target=target,
        orientation=0,
        seed=seq,
        mode=mode,
        rated=mode.rated,
        outcome=Outcome.SUCCESS if success else Outcome.FAILURE,
        reason=Reason.CHANCE if success else Reason.MISTAKE,
        position_rating=position_rating,
        user_rating=1000,
        user_moves=4,
        duration_ms=30_000,
        threshold=85,
    )


def test_before_any_attempt_there_is_nothing_to_show() -> None:
    stats = endgame_stats([], now_ms=T0)
    assert stats.empty and stats.peak is None and stats.over_time == ()
    assert stats.rating == glicko.Rating()
    assert list(stats.by_mode) == list(MODES)
    assert all(f == Figures() and f.success_rate is None for f in stats.by_mode.values())
    assert stats.rated.average_rating is None
    assert stats.streak == Streak()


def test_attempts_are_counted_by_mode_and_target() -> None:
    attempts = [
        row(1, T0, position_rating=1000),
        row(2, T0, success=False, position_rating=1200),
        row(3, T0, mode=Mode.HARD, target=Target.DRAW, position_rating=1300),
        row(4, T0, mode=Mode.PRACTICE, success=False, position_rating=900),
        row(5, T0, mode=Mode.RETRY, target=Target.DRAW, position_rating=1000),
    ]
    stats = endgame_stats(attempts, now_ms=T0)
    normal = stats.by_mode[Mode.NORMAL]
    assert (normal.attempts, normal.successes, normal.success_rate) == (2, 1, 0.5)
    assert normal.average_rating == 1100
    assert stats.by_mode[Mode.HARDER] == Figures()
    assert stats.by_mode[Mode.RETRY].attempts == 1
    assert stats.rated == Figures(3, 2, 3500)
    assert stats.by_target[Target.WIN] == Figures(3, 1, 3100)
    assert stats.by_target[Target.DRAW] == Figures(2, 2, 2300)
    assert not stats.empty


def test_the_streak_counts_rated_attempts_in_log_order() -> None:
    """§5.5: a rated success extends it, a rated failure breaks it; practice and retries count
    for neither."""
    attempts = [
        row(1, T0),
        row(2, T0, mode=Mode.HARD),
        row(3, T0, success=False),
        row(4, T0, mode=Mode.HARDER),
        row(5, T0, mode=Mode.PRACTICE, success=False),
        row(6, T0, mode=Mode.RETRY, success=False),
        row(7, T0),
    ]
    assert endgame_stats(attempts, now_ms=T0).streak == Streak(2, 2, 2)
    attempts.append(row(8, T0))
    streak = endgame_stats(attempts, now_ms=T0).streak
    assert streak == Streak(3, 3, 2) and streak.new_best


def test_the_rating_comes_from_the_rated_attempts_grown_to_now() -> None:
    attempts = [row(1, T0), row(2, T0 + HOUR_MS, mode=Mode.PRACTICE), row(3, T0 + 2 * HOUR_MS)]
    points = glicko.history(attempts)
    stats = endgame_stats(attempts, now_ms=T0 + 10 * DAY_MS)
    assert stats.rating == glicko.current(points, T0 + 10 * DAY_MS)
    assert stats.rating.rd > points[-1].rating.rd


def test_the_graph_has_each_local_days_last_rated_attempt() -> None:
    attempts = [
        row(1, T0),
        row(2, T0 + HOUR_MS, success=False),
        row(3, T0 + 2 * HOUR_MS, mode=Mode.PRACTICE),  # unrated: not on the graph
        row(4, T0 + DAY_MS),
        row(5, T0 - 2 * DAY_MS),  # merged from another device: an earlier day, later in the log
    ]
    points = glicko.history(attempts)
    stats = endgame_stats(attempts, now_ms=T0 + DAY_MS)
    assert stats.over_time == (
        DayRating(date(2026, 11, 3), points[3].rating.rating, points[3].rating.rd),
        DayRating(date(2026, 11, 5), points[1].rating.rating, points[1].rating.rd),
        DayRating(date(2026, 11, 6), points[2].rating.rating, points[2].rating.rd),
    )


def test_the_days_follow_the_rollover_hour() -> None:
    early = T0 - 10 * HOUR_MS  # 02:00 UTC
    stats = endgame_stats([row(1, early)], now_ms=T0)
    assert stats.over_time[0].day == date(2026, 11, 4)
    assert endgame_stats([row(1, early)], now_ms=T0, rollover_hour=0).over_time[0].day == date(
        2026, 11, 5
    )


def test_the_peak_counts_only_ratings_that_are_not_provisional() -> None:
    attempts = [row(n, T0 + n * HOUR_MS, position_rating=1400) for n in range(1, 4)]
    assert endgame_stats(attempts, now_ms=T0).peak is None  # still provisional
    many = [row(n, T0 + n * HOUR_MS, position_rating=1400) for n in range(1, 40)]
    many += [row(n, T0 + n * HOUR_MS, success=False, position_rating=900) for n in range(40, 45)]
    points = glicko.history(many)
    settled = [p.rating.shown for p in points if not p.rating.provisional]
    assert settled
    stats = endgame_stats(many, now_ms=T0)
    assert stats.peak == max(settled) and stats.peak > points[-1].rating.shown


def test_recent_attempts_are_newest_first_with_the_rating_change() -> None:
    pool = read_pool(SMALL_POOL)
    kept = pool.position_id(7)
    attempts = [row(n, T0 + n * 60_000, pid=kept) for n in range(1, RECENT + 5)]
    attempts.append(row(RECENT + 5, T0 + DAY_MS, mode=Mode.PRACTICE))
    points = glicko.history(attempts)
    stats = endgame_stats(attempts, now_ms=T0, pool=pool)
    assert len(stats.recent) == RECENT
    newest = stats.recent[0]
    assert newest.attempt is attempts[-1] and newest.change is None and newest.rating_after is None
    assert not newest.retryable  # the pool holds no such position
    assert newest.day == date(2026, 11, 6)
    second = stats.recent[1]
    assert second.attempt is attempts[-2] and second.retryable
    assert second.rating_after == points[-1].rating.shown
    assert second.change == points[-1].rating.shown - points[-2].rating.shown
    assert [r.attempt.origin_seq for r in stats.recent] == list(range(RECENT + 5, 5, -1))


def test_without_a_pool_nothing_is_retryable() -> None:
    stats = endgame_stats([row(1, T0)], now_ms=T0)
    assert not stats.recent[0].retryable
    first = stats.recent[0]
    assert first.rating_after is not None
    assert first.change == first.rating_after - round(glicko.START_RATING)


@pytest.mark.parametrize("success", [True, False])
def test_the_first_rated_attempt_changes_the_start_rating(success: bool) -> None:
    stats = endgame_stats([row(1, T0, success=success, position_rating=1000)], now_ms=T0)
    change = stats.recent[0].change
    assert change is not None and (change > 0) is success
