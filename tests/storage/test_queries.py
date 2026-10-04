import uuid
from collections.abc import Sequence
from datetime import date

import pytest

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.storage import EventStore, NoCycleError, queries
from chess_puzzle_trainer.storage.queries import Accuracy, DayProgress

HALVING = {"kind": "halving"}


def play(
    store: EventStore,
    clock: ManualClock,
    set_id: uuid.UUID,
    index: int,
    *,
    wrong: Sequence[str] = (),
    seconds: float = 10,
    solve: bool = True,
) -> None:
    """One presentation lasting `seconds`: the wrong moves, then (optionally) the solve."""
    shown = store.record_puzzle_shown(set_id, index)
    step = seconds / (len(wrong) + solve) if wrong or solve else 0
    for uci in wrong:
        clock.advance(seconds=step)
        store.record_move(shown.id, 0, uci, False)
    if solve:
        clock.advance(seconds=step)
        store.record_move(shown.id, 0, "a2a3", True, solves=True)


@pytest.fixture
def cycle(store: EventStore, set_id: uuid.UUID) -> int:
    return store.record_cycle_started(set_id, 1, HALVING).cycle


def test_no_cycle(store: EventStore, set_id: uuid.UUID) -> None:
    assert queries.cycles(store, set_id) == []
    assert queries.cycle_summaries(store, set_id) == []
    with pytest.raises(NoCycleError):
        queries.cycle_progress(store, set_id)
    with pytest.raises(NoCycleError):
        queries.cycle_summary(store, set_id)


def test_cycles(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(days=1)
    store.record_cycle_started(set_id, 1, {"kind": "fixed_days", "days": 3})
    infos = queries.cycles(store, set_id)
    assert [(i.cycle, i.program_cycle, i.strategy) for i in infos] == [
        (1, 1, HALVING),
        (2, 1, {"kind": "fixed_days", "days": 3}),
    ]
    assert infos[1].started == clock.now()


def test_cycle_progress(
    store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock
) -> None:
    progress = queries.cycle_progress(store, set_id)
    assert (progress.cycle, progress.puzzle_count, progress.solved) == (1, 10, 0)
    assert progress.next_index == 0 and not progress.complete

    play(store, clock, set_id, 0)
    play(store, clock, set_id, 1)
    play(store, clock, set_id, 3)
    play(store, clock, set_id, 2, solve=False)  # unfinished
    play(store, clock, set_id, 0)  # solved again: still counted once
    progress = queries.cycle_progress(store, set_id)
    assert (progress.solved, progress.next_index) == (3, 2)

    for index in (2, *range(4, 10)):
        play(store, clock, set_id, index)
    progress = queries.cycle_progress(store, set_id, cycle)
    assert (progress.solved, progress.next_index, progress.complete) == (10, None, True)


def test_progress_is_per_cycle(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 0)
    store.record_cycle_started(set_id, 2, HALVING)
    assert queries.cycle_progress(store, set_id).solved == 0
    assert queries.cycle_progress(store, set_id, 1).solved == 1


def test_puzzle_stats(store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock) -> None:
    play(store, clock, set_id, 5, wrong=["b2b3"], seconds=8, solve=False)  # app closed
    clock.advance(hours=1)
    play(store, clock, set_id, 5, wrong=["b2b3", "c2c4"], seconds=21)
    play(store, clock, set_id, 6, seconds=4)
    stats = queries.puzzle_stats(store, set_id)
    assert list(stats) == [5, 6]
    five = stats[5]
    assert (five.cycle, five.presentations, five.solved, five.first_try) == (1, 2, True, False)
    assert five.wrong_moves == ("b2b3", "b2b3", "c2c4")
    assert five.wrong_attempts == 3
    assert five.solve_time_ms == 29_000  # 8 s + 21 s; the hour away is not counted
    assert stats[6].first_try and stats[6].solve_time_ms == 4000


def test_solve_time_edge_cases(
    store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock
) -> None:
    store.record_puzzle_shown(set_id, 0)  # shown, never touched
    shown = store.record_puzzle_shown(set_id, 1)
    clock.advance(seconds=-30)  # wall clock jumped back
    store.record_move(shown.id, 0, "a2a3", True, solves=True)
    assert queries.solve_times(store, set_id) == {0: 0, 1: 0}


def test_accuracy(store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock) -> None:
    assert queries.accuracy(store, set_id) == Accuracy(0, 0)
    assert Accuracy(0, 0).ratio is None
    play(store, clock, set_id, 0)
    play(store, clock, set_id, 1, wrong=["h2h3"])
    play(store, clock, set_id, 2, wrong=["h2h3"], solve=False)
    play(store, clock, set_id, 2)  # first try in this presentation, not in the cycle
    play(store, clock, set_id, 3)
    play(store, clock, set_id, 4, wrong=["h2h3"], solve=False)  # not solved: not counted
    accuracy = queries.accuracy(store, set_id, cycle)
    assert accuracy == Accuracy(first_try=2, solved=4)
    assert accuracy.ratio == 0.5


def test_wrong_attempts(
    store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock
) -> None:
    play(store, clock, set_id, 0)
    play(store, clock, set_id, 1, wrong=["h2h3", "h2h3", "g2g3"])
    play(store, clock, set_id, 2, wrong=["h2h3"], solve=False)
    assert queries.wrong_attempts(store, set_id) == {1: 3, 2: 1}


def test_daily_progress(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    # Clock starts at 12:00 local on 3 October; the rollover hour is 4.
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 0, seconds=10)
    play(store, clock, set_id, 1, wrong=["h2h3"], seconds=20)
    clock.advance(hours=14)  # 02:00 on 4 October still counts for 3 October
    play(store, clock, set_id, 2, seconds=30)
    play(store, clock, set_id, 3, wrong=["h2h3"], solve=False, seconds=5)
    clock.advance(hours=3)  # 05:00 on 4 October
    play(store, clock, set_id, 3, seconds=6)
    play(store, clock, set_id, 0, wrong=["g2g3"], seconds=7)  # solved again: not "first solved"

    oct3, oct4 = date(2026, 10, 3), date(2026, 10, 4)
    # Puzzle 0's wrong attempt on 4 October spoils its first-try status for the cycle.
    assert queries.daily_progress(store, set_id) == [
        DayProgress(oct3, solved=3, first_try=1, wrong_attempts=2, solve_time_ms=65_000),
        DayProgress(oct4, solved=1, first_try=0, wrong_attempts=1, solve_time_ms=13_000),
    ]
    assert queries.daily_progress(store, set_id, 1) == queries.daily_progress(store, set_id)

    by_midnight = queries.daily_progress(store, set_id, rollover_hour=0)
    assert [(d.day, d.solved) for d in by_midnight] == [(oct3, 2), (oct4, 2)]


def test_daily_progress_across_cycles(
    store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 0)
    store.record_cycle_started(set_id, 2, HALVING)
    play(store, clock, set_id, 0)
    play(store, clock, set_id, 1)
    assert [(d.day, d.solved) for d in queries.daily_progress(store, set_id)] == [
        (date(2026, 10, 3), 3)
    ]
    assert queries.daily_progress(store, set_id, 2)[0].solved == 2


def test_puzzle_history(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 0)
    play(store, clock, set_id, 4, wrong=["h2h3"], seconds=40)
    store.record_cycle_started(set_id, 2, HALVING)
    play(store, clock, set_id, 0)
    store.record_cycle_started(set_id, 3, HALVING)
    play(store, clock, set_id, 4, seconds=12)
    store.record_cycle_started(set_id, 4, HALVING)
    play(store, clock, set_id, 4, wrong=["g2g3"], solve=False)

    history = queries.puzzle_history(store, set_id, 4)
    assert [(h.cycle, h.solved, h.first_try, h.solve_time_ms) for h in history] == [
        (1, True, False, 40_000),
        (3, True, True, 12_000),
        (4, False, False, 10_000),
    ]
    assert history[0].wrong_moves == ("h2h3",)
    assert queries.puzzle_history(store, set_id, 9) == []


def test_puzzle_histories(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    assert queries.puzzle_histories(store, set_id) == {}
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 3, wrong=["h2h3"])
    play(store, clock, set_id, 0)
    store.record_cycle_started(set_id, 2, HALVING)
    play(store, clock, set_id, 0, seconds=4)
    play(store, clock, set_id, 1, solve=False)

    histories = queries.puzzle_histories(store, set_id)
    assert list(histories) == [0, 1, 3]
    for index, history in histories.items():
        assert history == queries.puzzle_history(store, set_id, index)


def test_cycle_summaries(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    for index in range(10):
        play(store, clock, set_id, index, wrong=["h2h3"] if index < 4 else (), seconds=60)
        clock.advance(days=1)
    store.record_cycle_started(set_id, 2, HALVING)
    play(store, clock, set_id, 0, seconds=30)
    clock.advance(days=1)
    store.record_cycle_started(set_id, 1, HALVING)  # program restarted, cycle 2 abandoned
    clock.advance(hours=1)

    first, second, third = queries.cycle_summaries(store, set_id)
    assert (first.cycle, first.program_cycle, first.start_day) == (1, 1, date(2026, 10, 3))
    assert (first.solved, first.first_try, first.wrong_attempts) == (10, 6, 4)
    assert first.solve_time_ms == 600_000
    assert first.complete and not first.abandoned
    assert first.last_solved_day == date(2026, 10, 12)
    assert first.duration_days == 10
    assert first.accuracy.ratio == 0.6

    assert (second.solved, second.complete, second.abandoned) == (1, False, True)
    assert second.duration_days == 1

    assert (third.cycle, third.program_cycle, third.solved) == (3, 1, 0)
    assert not third.abandoned  # current, merely incomplete
    assert third.last_solved is None and third.duration_days is None

    assert queries.cycle_summary(store, set_id) == third
    assert queries.cycle_summary(store, set_id, 1) == first
    with pytest.raises(NoCycleError):
        queries.cycle_summary(store, set_id, 7)


def test_last_solved_follows_log_order(
    store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 5)
    clock.advance(days=2)
    play(store, clock, set_id, 0)
    summary = queries.cycle_summary(store, set_id)
    assert summary.last_solved == clock.now()
    assert summary.duration_days == 3


def test_compare_cycles(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, clock, set_id, 0, seconds=30)
    play(store, clock, set_id, 1, wrong=["h2h3"], seconds=60)
    play(store, clock, set_id, 2, seconds=10)
    play(store, clock, set_id, 3, seconds=10)
    store.record_cycle_started(set_id, 2, HALVING)
    play(store, clock, set_id, 0, seconds=10)  # faster
    play(store, clock, set_id, 1, seconds=20)  # faster, now first try
    play(store, clock, set_id, 2, wrong=["h2h3"], seconds=15)  # slower, lost first try
    play(store, clock, set_id, 3, seconds=10)  # same
    play(store, clock, set_id, 4, seconds=10)  # only in cycle 2

    comparison = queries.compare_cycles(store, set_id, 1, 2)
    assert comparison.common == 4
    assert comparison.faster == (0, 1)
    assert comparison.slower == (2,)
    assert comparison.newly_first_try == (1,)
    assert comparison.lost_first_try == (2,)
    assert comparison.solve_time_ms_common == (110_000, 55_000)
    assert comparison.solve_time_delta_ms == 65_000 - 110_000
    assert comparison.accuracy_delta == pytest.approx(4 / 5 - 3 / 4)
    assert comparison.duration_days_delta == 0
    with pytest.raises(NoCycleError):
        queries.compare_cycles(store, set_id, 1, 3)
