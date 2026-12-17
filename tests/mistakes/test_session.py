"""A Correct mistakes session (SPEC §7.5)."""

import uuid

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.mistakes import CorrectionPlay
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import PuzzleSolver, SolvePhase, Verdict
from chess_trainer.storage import EventStore, Mistake, MistakeKind, MistakeMode

M = chesscore.Move.from_uci
SET_ID = uuid.UUID("c0ec0000-0000-4000-8000-000000000000")


def a_set(count: int) -> PuzzleSet:
    puzzle = Puzzle(chesscore.Board(), M("e2e4"), (M("e7e5"),))
    return PuzzleSet(SET_ID, "Mistakes", ("All",), (Section("All", 0, count),), (puzzle,) * count)


def missed(store: EventStore, *indexes: int) -> None:
    for index in indexes:
        store.record_mistake(MistakeKind.MISSED, SET_ID, index, MistakeMode.TRAINING)


def serve(play: CorrectionPlay) -> PuzzleSolver:
    solver = play.next_solver()
    assert solver is not None
    solver.mark_shown()
    return solver


def solve(play: CorrectionPlay) -> int:
    """Correct the next puzzle perfectly; its index."""
    solver = serve(play)
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED
    return solver.puzzle_index


def fail(play: CorrectionPlay) -> int:
    """Fail the next puzzle with a wrong move, then finish it; its index."""
    solver = serve(play)
    assert solver.try_move(M("d7d5")) is Verdict.WRONG
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED
    return solver.puzzle_index


def rows(store: EventStore) -> list[tuple[MistakeKind, int | None, MistakeMode | None]]:
    """The rows this session wrote (mode `correct`)."""
    return [
        (m.kind, m.puzzle_index, m.mode) for m in store.mistakes() if m.mode is MistakeMode.CORRECT
    ]


def test_nothing_to_correct(store: EventStore) -> None:
    play = CorrectionPlay(a_set(5), store)
    assert play.outstanding() == [] and play.remaining == 0
    assert play.next_solver() is None


def test_puzzles_come_oldest_first_and_a_perfect_solve_corrects(
    store: EventStore, clock: ManualClock
) -> None:
    missed(store, 3, 1, 4)
    decided: list[Mistake] = []
    play = CorrectionPlay(a_set(5), store, on_decided=decided.append)
    assert play.outstanding() == [3, 1, 4] and play.remaining == 3
    assert [solve(play), solve(play)] == [3, 1]
    assert play.remaining == 1
    assert [m.kind for m in decided] == [MistakeKind.CORRECTED] * 2
    assert play.decision == decided[-1]
    assert solve(play) == 4
    assert play.next_solver() is None
    assert rows(store) == [(MistakeKind.CORRECTED, i, MistakeMode.CORRECT) for i in (3, 1, 4)]
    assert list(store.events(SET_ID)) == []  # no events: no cycle, quota or statistics


def test_a_failed_puzzle_comes_back_in_the_next_round(store: EventStore) -> None:
    missed(store, 0, 1, 2)
    play = CorrectionPlay(a_set(3), store)
    assert [fail(play), solve(play), fail(play)] == [0, 1, 2]
    assert play.round == 1
    assert play.outstanding() == [0, 2]
    assert [solve(play), fail(play)] == [0, 2]  # round 2
    assert play.round == 2
    assert [fail(play), fail(play), solve(play)] == [2, 2, 2]  # the only one left
    assert play.next_solver() is None
    assert rows(store)[:3] == [
        (MistakeKind.MISSED, 0, MistakeMode.CORRECT),
        (MistakeKind.CORRECTED, 1, MistakeMode.CORRECT),
        (MistakeKind.MISSED, 2, MistakeMode.CORRECT),
    ]


def test_a_new_round_does_not_start_with_the_last_puzzle(store: EventStore) -> None:
    missed(store, 0, 1)
    play = CorrectionPlay(a_set(2), store)
    assert fail(play) == 0
    assert play.outstanding() == [1, 0]
    assert serve(play).puzzle_index == 1  # left undecided: still the oldest mistake
    # round 2 would start with 1, just served, while 0 is left
    assert [serve(play).puzzle_index for _ in range(3)] == [0, 1, 0]


def test_a_puzzle_corrected_or_cleared_meanwhile_is_skipped(store: EventStore) -> None:
    missed(store, 0, 1, 2)
    play = CorrectionPlay(a_set(3), store)
    assert solve(play) == 0
    store.record_mistake(MistakeKind.CORRECTED, SET_ID, 1, MistakeMode.CORRECT)  # a merge
    assert solve(play) == 2
    assert play.next_solver() is None
    missed(store, 1)
    store.clear_mistakes(SET_ID)
    assert play.next_solver() is None


def test_a_hint_fails(store: EventStore) -> None:
    missed(store, 0)
    play = CorrectionPlay(a_set(1), store)
    solver = serve(play)
    assert solver.hint().level == 1
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED
    assert rows(store) == [(MistakeKind.MISSED, 0, MistakeMode.CORRECT)]
    assert play.remaining == 1


@pytest.mark.parametrize("before_setup", [True, False])
def test_show_solution_fails(store: EventStore, before_setup: bool) -> None:
    missed(store, 0)
    play = CorrectionPlay(a_set(1), store)
    solver = play.next_solver()
    assert solver is not None
    if before_setup:
        play.forfeit(5000)  # the setup move is still to come
        assert rows(store) == []
        solver.mark_shown()  # decided as it is shown
    else:
        solver.mark_shown()
        play.forfeit(1000)
    assert rows(store) == [(MistakeKind.MISSED, 0, MistakeMode.CORRECT)]
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED  # the reveal plays on: nothing more
    assert solver.phase is SolvePhase.SOLVED
    assert len(rows(store)) == 1 and play.remaining == 1


def test_leaving_before_the_decision_writes_nothing(store: EventStore) -> None:
    missed(store, 0)
    before = store.mistakes()
    play = CorrectionPlay(a_set(1), store)
    serve(play)
    assert store.mistakes() == before


def test_the_rated_pool_is_corrected_like_a_set(store: EventStore) -> None:
    store.record_mistake(MistakeKind.MISSED, SET_ID, 0, MistakeMode.RATED)
    play = CorrectionPlay(a_set(1), store, rated_pool=True)
    assert play.rated_pool and solve(play) == 0
    assert store.puzzle_attempts() == []  # no rating, no streak
    assert play.remaining == 0
