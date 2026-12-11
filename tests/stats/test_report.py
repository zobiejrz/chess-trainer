import dataclasses
import uuid
from collections.abc import Sequence

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, normalize_board
from chess_trainer.stats import (
    CycleStatus,
    PuzzleFilter,
    PuzzleRow,
    RatingBand,
    Streak,
    build_report,
    cycle_detail,
    rating_band,
    set_bands,
    weakest,
)
from chess_trainer.storage import ArchiveReason, EventStore
from chess_trainer.storage.queries import Accuracy, PuzzleCycleStats

HALVING = {"kind": "halving"}
SET_ID = uuid.UUID("5e7c0de5-0000-4000-8000-000000000006")
PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    (chesscore.Move.from_uci("e7e5"),),
)


@pytest.fixture
def puzzle_set(store: EventStore) -> PuzzleSet:
    """Six puzzles: tier Easy (section "Easy 1", 0-3) and Hard ("Hard 1", 4-5); registered."""
    puzzle_set = PuzzleSet(
        SET_ID,
        "Six",
        ("Easy", "Hard"),
        (Section("Easy 1", 0, 4), Section("Hard 1", 1, 2)),
        (PUZZLE,) * 6,
    )
    store.register_set(SET_ID, bytes(32), puzzle_set.name, 6)
    return puzzle_set


def play(
    store: EventStore,
    clock: ManualClock,
    index: int,
    *,
    wrong: Sequence[str] = (),
    seconds: float = 10,
    solve: bool = True,
) -> None:
    """One presentation lasting `seconds`: the wrong moves, then (optionally) the solve."""
    shown = store.record_puzzle_shown(SET_ID, index)
    step = seconds / (len(wrong) + solve) if wrong or solve else 0
    for uci in wrong:
        clock.advance(seconds=step)
        store.record_move(shown.id, 0, uci, False)
    if solve:
        clock.advance(seconds=step)
        store.record_move(shown.id, 0, "e7e5", True, solves=True)


def stats(cycle: int, *, ms: int, wrong: int = 0, solved: bool = True) -> PuzzleCycleStats:
    return PuzzleCycleStats(
        puzzle_index=0,
        cycle=cycle,
        presentations=1,
        first_solved=Instant(0, 0) if solved else None,
        wrong_moves=("h2h3",) * wrong,
        solve_time_ms=ms,
    )


def row(index: int, *history: PuzzleCycleStats, tier: str = "Easy") -> PuzzleRow:
    return PuzzleRow(index, f"{tier} 1", tier, history)


def test_no_cycles(store: EventStore, puzzle_set: PuzzleSet) -> None:
    report = build_report(store, puzzle_set)
    assert report.cycles == () and report.puzzles == ()
    assert (report.puzzle_count, report.tiers, report.set_id) == (6, ("Easy", "Hard"), SET_ID)
    assert report.cycle(1) is None
    assert report.streak == Streak()


def test_the_streak_spans_every_run(
    store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0)
    play(store, clock, 1)
    store.record_run_archived(SET_ID, ArchiveReason.DELETED)
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, wrong=["a7a6"])
    play(store, clock, 1)
    expected = Streak(current=1, best=2, previous_best=2)
    assert build_report(store, puzzle_set).streak == expected
    assert build_report(store, puzzle_set, run=1).streak == expected  # not only the run's
    known = store.require_set(SET_ID)
    assert build_report(store, known).streak == expected  # a set no longer loaded too


def test_cycle_rows_compare_with_the_previous_cycle(
    store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, wrong=["h2h3"], seconds=40)
    play(store, clock, 1, seconds=20)
    play(store, clock, 2, wrong=["h2h3"], solve=False, seconds=30)  # unfinished: no average
    store.record_cycle_started(SET_ID, 2, HALVING)  # abandons cycle 1
    for index in range(6):
        play(store, clock, index, seconds=12)

    report = build_report(store, puzzle_set)
    first, second = report.cycles
    assert (first.cycle, first.status, first.completion) == (1, CycleStatus.ABANDONED, 2 / 6)
    assert first.average_time_ms == 30_000
    assert first.summary.solve_time_ms == 90_000
    assert first.accuracy_delta is None and first.average_time_delta_ms is None
    assert (second.status, second.completion, second.average_time_ms) == (
        CycleStatus.COMPLETE,
        1.0,
        12_000,
    )
    assert second.accuracy_delta == pytest.approx(0.5)
    assert second.average_time_delta_ms == -18_000
    assert report.cycle(2) is second


def test_cycle_in_progress(store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, seconds=10)
    report = build_report(store, puzzle_set)
    [current] = report.cycles
    assert current.status is CycleStatus.IN_PROGRESS
    assert current.average_time_ms == 10_000


def test_puzzle_rows(store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 4, wrong=["h2h3", "g2g3"], seconds=60)
    play(store, clock, 0, seconds=20)
    store.record_cycle_started(SET_ID, 2, HALVING)
    play(store, clock, 4, seconds=30)
    play(store, clock, 0, wrong=["h2h3"], seconds=25)

    puzzles = build_report(store, puzzle_set).puzzles
    assert [p.puzzle_index for p in puzzles] == [0, 4]
    easy, hard = puzzles
    assert (easy.section, easy.tier, hard.section, hard.tier) == (
        "Easy 1",
        "Easy",
        "Hard 1",
        "Hard",
    )
    assert (hard.attempts, hard.missed, hard.wrong_attempts) == (2, 1, 2)
    assert hard.solve_times == ((1, 60_000), (2, 30_000))
    assert (hard.average_time_ms, hard.last_time_ms, hard.trend) == (45_000, 30_000, -0.5)
    assert not hard.missed_last
    assert easy.missed_last and easy.trend == pytest.approx(0.25)


def test_puzzle_row_without_solves() -> None:
    unsolved = row(2, stats(1, ms=5_000, wrong=1, solved=False))
    assert unsolved.solve_times == ()
    assert unsolved.average_time_ms is None and unsolved.last_time_ms is None
    assert unsolved.trend is None
    assert unsolved.weakness == (1.0, 1, 0, -2)


def test_trend_needs_two_solves_and_a_nonzero_base() -> None:
    assert row(0, stats(1, ms=9_000)).trend is None
    assert row(0, stats(1, ms=0), stats(2, ms=9_000)).trend is None
    assert row(0, stats(1, ms=9_000), stats(2, ms=5, solved=False), stats(3, ms=3_000)).trend == (
        pytest.approx(-2 / 3)
    )


def test_filters() -> None:
    clean = row(0, stats(1, ms=9_000), stats(2, ms=8_000))
    slower = row(1, stats(1, ms=9_000), stats(2, ms=10_000), tier="Hard")
    missed_once = row(2, stats(1, ms=9_000, wrong=1), stats(2, ms=5_000))
    missed_last = row(3, stats(1, ms=9_000), stats(2, ms=5_000, wrong=2))
    rows = [clean, slower, missed_once, missed_last]

    def matching(kind: PuzzleFilter, tier: str | None = None) -> list[int]:
        return [r.puzzle_index for r in rows if r.matches(kind, tier)]

    assert matching(PuzzleFilter.ALL) == [0, 1, 2, 3]
    assert matching(PuzzleFilter.MISSED) == [2, 3]
    assert matching(PuzzleFilter.MISSED_LAST) == [3]
    assert matching(PuzzleFilter.SLOWER) == [1]
    assert matching(PuzzleFilter.ALL, "Hard") == [1]
    assert matching(PuzzleFilter.MISSED, "Hard") == []


def test_weakest_first() -> None:
    rows = [
        row(0, stats(1, ms=1_000)),
        row(1, stats(1, ms=1_000, wrong=1), stats(2, ms=1_000)),  # missed 1 of 2
        row(2, stats(1, ms=1_000, wrong=1)),  # missed 1 of 1
        row(3, stats(1, ms=1_000, wrong=3)),  # missed 1 of 1, more wrong moves
        row(4, stats(1, ms=9_000)),  # never missed, slow
        row(5, stats(1, ms=9_000)),  # tie with 4: lower index first
    ]
    assert [r.puzzle_index for r in weakest(rows)] == [3, 2, 1, 4, 5, 0]


def test_cycle_detail(store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, seconds=40)
    play(store, clock, 1, wrong=["h2h3"], seconds=40)
    clock.advance(days=1)
    play(store, clock, 2, seconds=40)

    first = cycle_detail(store, SET_ID, 1)
    assert first.cycle == 1 and first.comparison is None
    assert [(d.solved, d.first_try, d.wrong_attempts) for d in first.days] == [(2, 1, 1), (1, 1, 0)]

    store.record_cycle_started(SET_ID, 2, HALVING)
    play(store, clock, 0, seconds=20)
    play(store, clock, 1, seconds=50)
    second = cycle_detail(store, SET_ID, 2)
    comparison = second.comparison
    assert comparison is not None
    assert (comparison.earlier.cycle, comparison.later.cycle, comparison.common) == (1, 2, 2)
    assert (comparison.faster, comparison.slower, comparison.newly_first_try) == ((0,), (1,), (1,))
    assert len(second.days) == 1


# --- runs (§8: a restarted run stays in the statistics as a previous run) -------------------


def two_runs(store: EventStore, clock: ManualClock) -> None:
    """Run 1: cycle 1 (puzzles 0-5, puzzle 0 missed) and an unfinished cycle 2; archived.
    Run 2: cycle 1 with puzzle 1 solved."""
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, wrong=["a2a3"])
    for index in range(1, 6):
        play(store, clock, index)
    store.record_cycle_started(SET_ID, 2, HALVING)
    play(store, clock, 0)
    store.record_run_archived(SET_ID, ArchiveReason.DELETED)
    clock.advance(days=1)
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0)
    play(store, clock, 1)


def test_report_shows_the_latest_run_by_default(
    store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet
) -> None:
    two_runs(store, clock)
    report = build_report(store, puzzle_set)
    assert report.run == 2 and [run.archived for run in report.runs] == [True, False]
    [row] = report.cycles
    assert (row.cycle, row.number, row.summary.solved) == (3, 1, 2)
    assert row.accuracy_delta is None  # no comparison with the previous run's cycles
    assert {p.puzzle_index for p in report.puzzles} == {0, 1}
    assert all(p.attempts == 1 and p.missed == 0 for p in report.puzzles)


def test_report_of_a_previous_run(
    store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet
) -> None:
    two_runs(store, clock)
    report = build_report(store, puzzle_set, run=1)
    assert report.run == 1
    assert [(row.cycle, row.number) for row in report.cycles] == [(1, 1), (2, 2)]
    assert report.cycles[1].status is CycleStatus.ABANDONED  # its run was archived
    zero = next(p for p in report.puzzles if p.puzzle_index == 0)
    assert (zero.attempts, zero.missed) == (2, 1)  # only this run's cycles
    assert report.number(2) == 2
    assert build_report(store, puzzle_set, run=9).run == 2  # unknown: the latest


def test_report_of_a_set_that_is_not_loaded(
    store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet
) -> None:
    """Its file is gone: the figures come from the log, without sections, tiers or ratings."""
    two_runs(store, clock)
    known = store.require_set(SET_ID)
    report = build_report(store, known, run=1)
    loaded = build_report(store, puzzle_set, run=1)
    assert report.cycles == loaded.cycles and report.puzzle_count == loaded.puzzle_count
    assert report.tiers == () and report.bands == ()
    assert [(p.puzzle_index, p.section, p.tier, p.rating) for p in report.puzzles] == [
        (p.puzzle_index, "", "", None) for p in loaded.puzzles
    ]


def test_cycle_detail_compares_only_within_a_run(
    store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet
) -> None:
    two_runs(store, clock)
    assert cycle_detail(store, SET_ID, 3, previous=None).comparison is None
    detail = cycle_detail(store, SET_ID, 2, previous=1)
    assert detail.comparison is not None and detail.comparison.earlier.cycle == 1


@pytest.mark.parametrize(
    ("rating", "band"),
    [
        (None, RatingBand.UNRATED),
        (0, RatingBand.E),
        (600, RatingBand.E),
        (1199, RatingBand.E),
        (1200, RatingBand.D),
        (1399, RatingBand.D),
        (1400, RatingBand.C),
        (1600, RatingBand.B),
        (1800, RatingBand.A),
        (1999, RatingBand.A),
        (2000, RatingBand.EXPERT),
        (2199, RatingBand.EXPERT),
        (2200, RatingBand.MASTER),
        (3100, RatingBand.MASTER),
    ],
)
def test_rating_band(rating: int | None, band: RatingBand) -> None:
    assert rating_band(rating) is band


def rated(puzzle_set: PuzzleSet, *ratings: int | None) -> PuzzleSet:
    puzzles = tuple(dataclasses.replace(PUZZLE, rating=rating) for rating in ratings)
    return dataclasses.replace(puzzle_set, puzzles=puzzles)


def test_set_bands(puzzle_set: PuzzleSet) -> None:
    assert set_bands(puzzle_set) == ()  # no ratings: no bands, not even "unrated"
    mixed = rated(puzzle_set, 2300, None, 1250, 1100, 1250, 1850)
    assert set_bands(mixed) == (
        RatingBand.E,
        RatingBand.D,
        RatingBand.A,
        RatingBand.MASTER,
        RatingBand.UNRATED,
    )
    assert set_bands(rated(puzzle_set, *[1500] * 6)) == (RatingBand.C,)


def test_band_accuracy(store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    puzzle_set = rated(puzzle_set, 1100, 1250, 1250, 2300, None, 1850)
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0)
    play(store, clock, 1, wrong=["h2h3"])
    play(store, clock, 2)
    play(store, clock, 3, wrong=["h2h3"], solve=False)  # presented, not solved: not counted
    play(store, clock, 4)
    store.record_cycle_started(SET_ID, 2, HALVING)
    play(store, clock, 1)

    report = build_report(store, puzzle_set)
    assert report.bands == set_bands(puzzle_set)
    assert [row.band for row in report.puzzles] == [
        RatingBand.E,
        RatingBand.D,
        RatingBand.D,
        RatingBand.MASTER,
        RatingBand.UNRATED,
    ]
    assert report.band_accuracy(1) == {
        RatingBand.E: Accuracy(1, 1),
        RatingBand.D: Accuracy(1, 2),
        RatingBand.A: Accuracy(0, 0),
        RatingBand.MASTER: Accuracy(0, 0),
        RatingBand.UNRATED: Accuracy(1, 1),
    }
    assert report.band_accuracy(2)[RatingBand.D] == Accuracy(1, 1)
    assert report.band_accuracy(2)[RatingBand.E] == Accuracy(0, 0)
    # The bands add up to the cycle's accuracy (§5.5).
    accuracy = report.cycles[0].summary.accuracy
    by_band = report.band_accuracy(1).values()
    assert sum(a.first_try for a in by_band) == accuracy.first_try
    assert sum(a.solved for a in by_band) == accuracy.solved


def test_band_accuracy_without_ratings(store: EventStore, puzzle_set: PuzzleSet) -> None:
    store.record_cycle_started(SET_ID, 1, HALVING)
    report = build_report(store, puzzle_set)
    assert report.bands == () and report.band_accuracy(1) == {}
