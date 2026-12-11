"""Rated puzzles (SPEC §17): the bundled pool, the picker and a run of attempts."""

import random
import uuid
from datetime import UTC, datetime

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.rated_puzzles import (
    Decision,
    Pool,
    PoolError,
    RatedPlay,
    load_pool,
    pick,
    puzzle_rating,
    target_rating,
)
from chess_trainer.rated_puzzles.picker import MAX_WIDTH
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import SolvePhase, Verdict
from chess_trainer.stats import Streak
from chess_trainer.storage import EventStore, Mode, Outcome, PuzzleReason

M = chesscore.Move.from_uci
POOL_ID = uuid.UUID("5c1f0f7e-9d0a-4b8e-a6f4-2f3c8f1d7a91")


def pool_of(ratings: list[int]) -> Pool:
    puzzles = tuple(Puzzle(chesscore.Board(), M("e2e4"), (M("e7e5"),), r) for r in ratings)
    return Pool.of(
        PuzzleSet(POOL_ID, "Pool", ("Pool",), (Section("All", 0, len(ratings)),), puzzles)
    )


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 23, 12, tzinfo=UTC))


@pytest.fixture
def store(clock: ManualClock) -> EventStore:
    return EventStore.open(":memory:", clock)


def test_the_bundled_pool_reads_and_is_sorted() -> None:
    pool = load_pool()
    assert len(pool) > 50_000
    assert list(pool.ratings) == sorted(pool.ratings)
    assert pool.ratings[0] < 700 and pool.ratings[-1] > 2500


def test_a_pool_must_be_rated_and_sorted() -> None:
    with pytest.raises(PoolError, match="sorted"):
        pool_of([1200, 1100])
    puzzle = Puzzle(chesscore.Board(), M("e2e4"), (M("e7e5"),))
    with pytest.raises(PoolError, match="rating"):
        Pool.of(PuzzleSet(POOL_ID, "P", ("P",), (Section("All", 0, 1),), (puzzle,)))


def test_modes_aim_like_rated_endgames() -> None:
    assert [target_rating(m, 1000) for m in (Mode.NORMAL, Mode.HARD, Mode.HARDER)] == [
        1000,
        1150,
        1300,
    ]
    with pytest.raises(ValueError):
        target_rating(Mode.PRACTICE, 1000)


def test_pick_prefers_near_never_served_puzzles() -> None:
    ratings = [900, 980, 1000, 1020, 1100, 1400]
    rng = random.Random(1)
    assert {pick(ratings, {}, 1000, rng) for _ in range(50)} == {1, 2, 3}
    # the window widens past served puzzles before repeating one
    assert pick(ratings, {1: 0, 2: 1, 3: 2}, 1000, rng) in (0, 4)
    # nothing fresh within MAX_WIDTH: the least recently served of the narrowest window
    assert MAX_WIDTH < 400
    assert pick(ratings, {0: 5, 1: 3, 2: 1, 3: 4, 4: 6}, 1000, rng) == 2
    # the target is clamped to the pool, and the puzzle just played is avoided
    assert pick(ratings, {}, 3000, rng) == 5
    assert pick([1000, 1000], {}, 1000, rng, exclude=0) == 1
    assert pick([1000], {}, 1000, rng, exclude=0) == 0
    assert pick([], {}, 1000, rng) is None


def test_a_solve_is_a_rated_success(store: EventStore, clock: ManualClock) -> None:
    decisions: list[Decision] = []
    play = RatedPlay(pool_of([900, 1000, 1100]), store, Mode.NORMAL, on_decided=decisions.append)
    solver = play.next_solver()
    solver.mark_shown()
    clock.advance(seconds=7)
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED
    (attempt,) = store.puzzle_attempts()
    assert attempt.outcome is Outcome.SUCCESS and attempt.reason is PuzzleReason.SOLVED
    assert attempt.rated and attempt.duration_ms == 7000 and attempt.user_rating == 1000
    assert attempt.puzzle_rating == play.pool.ratings[attempt.puzzle_index]
    (decision,) = decisions
    assert decision.change > 0 and play.rating().shown == decision.after.shown


def test_the_first_mistake_decides_a_failure_and_play_goes_on(store: EventStore) -> None:
    play = RatedPlay(pool_of([1000]), store, Mode.HARD)
    solver = play.next_solver()
    solver.mark_shown()
    assert solver.try_move(M("d7d5")) is Verdict.WRONG
    assert solver.try_move(M("c7c5")) is Verdict.WRONG
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED
    assert solver.phase is SolvePhase.SOLVED
    (attempt,) = store.puzzle_attempts()
    assert attempt.reason is PuzzleReason.MISTAKE and attempt.mode is Mode.HARD
    assert play.decision is not None and play.decision.change < 0


def test_a_hint_is_a_failure(store: EventStore) -> None:
    play = RatedPlay(pool_of([1000]), store, Mode.NORMAL)
    solver = play.next_solver()
    solver.mark_shown()
    solver.hint()
    solver.try_move(M("e7e5"))
    (attempt,) = store.puzzle_attempts()
    assert attempt.outcome is Outcome.FAILURE and attempt.reason is PuzzleReason.HINT


def test_leaving_before_the_decision_records_nothing(store: EventStore) -> None:
    play = RatedPlay(pool_of([1000]), store, Mode.NORMAL)
    play.next_solver().mark_shown()
    assert store.puzzle_attempts() == []


def test_practice_serves_its_rating_and_leaves_the_rating_alone(store: EventStore) -> None:
    play = RatedPlay(pool_of([800, 1500, 2200]), store, Mode.PRACTICE, practice_at=1510)
    assert play.practice_at == 1500  # on the 25 grid
    solver = play.next_solver()
    assert solver.puzzle_index == 1
    solver.mark_shown()
    solver.try_move(M("e7e5"))
    (attempt,) = store.puzzle_attempts()
    assert not attempt.rated and attempt.user_rating == 1500
    assert puzzle_rating(store.puzzle_attempts()).shown == 1000
    assert play.decision is not None and play.decision.change == 0
    with pytest.raises(ValueError):
        RatedPlay(play.pool, store, Mode.NORMAL, practice_at=1500)


def test_the_streak_counts_rated_attempts(store: EventStore) -> None:
    play = RatedPlay(pool_of([1000] * 5), store, Mode.NORMAL, rng=random.Random(3))
    practice = RatedPlay(play.pool, store, Mode.PRACTICE, practice_at=1000)
    assert play.streak() == Streak()
    for wrong in (False, False, True, False):
        solver = play.next_solver()
        solver.mark_shown()
        if wrong:
            solver.try_move(M("d7d5"))
        solver.try_move(M("e7e5"))
    solver = practice.next_solver()
    solver.mark_shown()
    solver.try_move(M("d7d5"))  # a practice failure does not break it
    assert play.streak() == practice.streak() == Streak(1, 2, 2)


def test_served_puzzles_are_not_served_again(store: EventStore) -> None:
    play = RatedPlay(pool_of([1000] * 5), store, Mode.NORMAL, rng=random.Random(3))
    seen = []
    for _ in range(5):
        solver = play.next_solver()
        solver.mark_shown()
        solver.try_move(M("e7e5"))
        seen.append(solver.puzzle_index)
    assert sorted(seen) == [0, 1, 2, 3, 4]


def test_show_solution_before_the_setup_move_is_a_failure(store: EventStore) -> None:
    play = RatedPlay(pool_of([1000]), store, Mode.NORMAL)
    solver = play.next_solver()
    play.forfeit(5000)  # the setup move is still to come
    assert store.puzzle_attempts() == []
    solver.mark_shown()  # decided as it is shown, timed 0
    [attempt] = store.puzzle_attempts()
    assert attempt.reason is PuzzleReason.HINT and attempt.duration_ms == 0
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED  # the reveal plays on: nothing more
    assert len(store.puzzle_attempts()) == 1


def test_show_solution_is_timed_by_the_solver(store: EventStore, clock: ManualClock) -> None:
    play = RatedPlay(pool_of([1000]), store, Mode.NORMAL)
    solver = play.next_solver()
    solver.mark_shown()
    clock.advance(seconds=4)
    solver.pause(clock.now())
    clock.advance(seconds=60)
    solver.resume(clock.now())
    clock.advance(seconds=2)
    play.forfeit(solver.elapsed_ms(clock.now()))
    [attempt] = store.puzzle_attempts()
    assert attempt.duration_ms == 6000  # the pause left out
    play.forfeit(99)  # decided already
    assert len(store.puzzle_attempts()) == 1


def test_a_rating_beyond_2600_is_served_as_it_is(
    store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chess_trainer.endgames import rating as glicko
    from chess_trainer.rated_puzzles import session

    monkeypatch.setattr(session, "puzzle_rating", lambda *_args: glicko.Rating(2750.0, 60.0))
    play = RatedPlay(pool_of([2500, 2600, 2750, 2900]), store, Mode.NORMAL, rng=random.Random(1))
    solver = play.next_solver()
    assert solver.puzzle_index == 2  # aimed at 2750, not at 2600
    solver.mark_shown()
    solver.try_move(M("e7e5"))
    [attempt] = store.puzzle_attempts()
    assert attempt.user_rating == 2750


def test_a_pool_that_does_not_read_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from chess_trainer.rated_puzzles import pool as pool_module

    reads: list[int] = []

    def broken() -> bytes:
        reads.append(1)
        raise OSError("gone")

    monkeypatch.setattr(pool_module, "_found", None)
    monkeypatch.setattr(pool_module, "read_pool_bytes", broken)
    for _ in range(2):
        with pytest.raises(PoolError, match="gone"):
            load_pool()
    assert reads == [1]
