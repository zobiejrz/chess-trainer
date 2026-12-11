"""Streaks (SPEC §5.5 *Streak*): the training streak of a set, the rated streaks and the step
of an in-memory streak."""

import uuid

import pytest

from chess_trainer.stats import Streak, rated_streak, streak_of, training_streak
from chess_trainer.storage import (
    ArchiveReason,
    EventStore,
    Mode,
    Outcome,
    PuzzleAttemptResult,
    PuzzleReason,
)

HALVING = {"kind": "halving"}
POOL_ID = uuid.UUID("5c1f0f7e-9d0a-4b8e-a6f4-2f3c8f1d7a91")


# --- streak_of ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [
        ("", Streak(0, 0, 0)),
        ("---", Streak(0, 0, 0)),
        ("+++", Streak(3, 3, 0)),
        ("++-+", Streak(1, 2, 2)),
        ("++-", Streak(0, 2, 2)),
        ("+++-+-++", Streak(2, 3, 3)),
        ("++-+++", Streak(3, 3, 2)),
        ("++-++", Streak(2, 2, 2)),
    ],
)
def test_streak_of(outcomes: str, expected: Streak) -> None:
    assert streak_of(c == "+" for c in outcomes) == expected


def test_then_steps_a_streak_one_outcome_at_a_time() -> None:
    """A Pure Endgames card's streak (§12.19) is stepped in memory, as `streak_of` folds."""
    streak = Streak()
    seen = []
    for c in "++-+++-+":
        streak = streak.then(c == "+")
        seen.append(streak)
    assert seen == [
        Streak(1, 1, 0),
        Streak(2, 2, 0),
        Streak(0, 2, 2),
        Streak(1, 2, 2),
        Streak(2, 2, 2),
        Streak(3, 3, 2),
        Streak(0, 3, 3),
        Streak(1, 3, 3),
    ]
    assert [s.new_best for s in seen] == [False] * 5 + [True, False, False]


def test_a_new_best_beats_an_earlier_streak() -> None:
    assert streak_of([True, True, False, True, True, True]).new_best
    assert not streak_of([True, True, False, True, True]).new_best  # a tie
    assert not streak_of([True, True, True]).new_best  # the first streak ever
    assert not streak_of([False, True]).new_best  # nothing before it was a streak
    assert not streak_of([True, True, False]).new_best  # broken: no current streak
    assert not Streak().new_best


# --- training streak --------------------------------------------------------------------------


def play(
    store: EventStore, set_id: uuid.UUID, index: int, *, wrong: int = 0, hints: int = 0
) -> None:
    """One presentation of puzzle `index`: `hints` hint levels, `wrong` wrong moves, the solve."""
    shown = store.record_puzzle_shown(set_id, index)
    for level in range(1, hints + 1):
        store.record_move(shown.id, 0, "e2e4", False, hint=level)
    for _ in range(wrong):
        store.record_move(shown.id, 0, "a2a3", False)
    store.record_move(shown.id, 0, "e2e4", True, solves=True)


def test_no_events_no_streak(store: EventStore, set_id: uuid.UUID) -> None:
    assert training_streak(store, set_id) == Streak()


def test_first_try_solves_extend_the_streak(store: EventStore, set_id: uuid.UUID) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    for index in range(3):
        play(store, set_id, index)
    assert training_streak(store, set_id) == Streak(3, 3, 0)


def test_a_wrong_move_breaks_the_streak(store: EventStore, set_id: uuid.UUID) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, set_id, 0)
    play(store, set_id, 1)
    play(store, set_id, 2, wrong=1)
    assert training_streak(store, set_id) == Streak(0, 2, 2)
    play(store, set_id, 3)
    assert training_streak(store, set_id) == Streak(1, 2, 2)


def test_a_hint_breaks_the_streak(store: EventStore, set_id: uuid.UUID) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, set_id, 0)
    play(store, set_id, 1, hints=1)
    assert training_streak(store, set_id) == Streak(0, 1, 1)


def test_a_wrong_move_breaks_the_streak_at_once(store: EventStore, set_id: uuid.UUID) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, set_id, 0)
    shown = store.record_puzzle_shown(set_id, 1)
    store.record_move(shown.id, 0, "a2a3", False)  # not solved yet
    assert training_streak(store, set_id) == Streak(0, 1, 1)


def test_a_solve_after_a_miss_in_the_cycle_is_no_hit(store: EventStore, set_id: uuid.UUID) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_move(shown.id, 0, "a2a3", False)  # left unsolved
    play(store, set_id, 0)  # solved first try in a new presentation: missed in the cycle
    assert training_streak(store, set_id) == Streak(0, 0, 0)
    play(store, set_id, 1)
    play(store, set_id, 1)  # solved again in the cycle: neither extends nor breaks it
    assert training_streak(store, set_id) == Streak(1, 1, 0)


def test_the_streak_carries_across_cycles_and_runs(store: EventStore, set_id: uuid.UUID) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, set_id, 0)
    play(store, set_id, 1)
    store.record_cycle_started(set_id, 2, HALVING)
    play(store, set_id, 0)  # a new cycle: the same puzzle counts again
    store.record_run_archived(set_id, ArchiveReason.DELETED)
    store.record_cycle_started(set_id, 1, HALVING)  # a new run
    play(store, set_id, 0)
    assert training_streak(store, set_id) == Streak(4, 4, 0)


def test_a_deleted_run_no_longer_counts(store: EventStore, set_id: uuid.UUID) -> None:
    first = store.record_cycle_started(set_id, 1, HALVING).cycle
    for index in range(3):
        play(store, set_id, index)
    store.record_run_archived(set_id, ArchiveReason.DELETED)
    store.record_cycle_started(set_id, 1, HALVING)
    play(store, set_id, 0, wrong=1)
    play(store, set_id, 1)
    assert training_streak(store, set_id) == Streak(1, 3, 3)
    store.delete_run(set_id, [first])
    assert training_streak(store, set_id) == Streak(1, 1, 0)
    store.erase_history()
    assert training_streak(store, set_id) == Streak()


def test_the_streak_is_per_set(store: EventStore, set_id: uuid.UUID) -> None:
    other = uuid.uuid4()
    store.register_set(other, bytes(32), "Other", 3)
    store.record_cycle_started(set_id, 1, HALVING)
    store.record_cycle_started(other, 1, HALVING)
    play(store, set_id, 0)
    play(store, other, 0, wrong=1)
    play(store, set_id, 1)
    assert training_streak(store, set_id) == Streak(2, 2, 0)
    assert training_streak(store, other) == Streak(0, 0, 0)


# --- rated-puzzle streak ----------------------------------------------------------------------


def attempt(store: EventStore, mode: Mode, success: bool) -> None:
    store.record_puzzle_attempt(
        PuzzleAttemptResult(
            pool_id=POOL_ID,
            puzzle_index=0,
            mode=mode,
            outcome=Outcome.SUCCESS if success else Outcome.FAILURE,
            reason=PuzzleReason.SOLVED if success else PuzzleReason.MISTAKE,
            puzzle_rating=1000,
            user_rating=1000,
            duration_ms=1000,
        )
    )


def test_the_rated_streak_counts_rated_attempts_only(store: EventStore) -> None:
    assert rated_streak(store.puzzle_attempts()) == Streak()
    attempt(store, Mode.NORMAL, True)
    attempt(store, Mode.HARD, True)
    attempt(store, Mode.PRACTICE, False)  # practice neither breaks it …
    attempt(store, Mode.HARDER, True)
    assert rated_streak(store.puzzle_attempts()) == Streak(3, 3, 0)
    attempt(store, Mode.NORMAL, False)
    attempt(store, Mode.PRACTICE, True)  # … nor extends it
    assert rated_streak(store.puzzle_attempts()) == Streak(0, 3, 3)
    for _ in range(4):
        attempt(store, Mode.NORMAL, True)
    streak = rated_streak(store.puzzle_attempts())
    assert streak == Streak(4, 4, 3) and streak.new_best
