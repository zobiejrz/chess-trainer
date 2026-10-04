import chess
import pytest

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.setfile import PuzzleSet
from chess_puzzle_trainer.solving import (
    IllegalMoveError,
    PuzzleSolver,
    SolvePhase,
    SolverStateError,
    Trainer,
    Verdict,
)
from chess_puzzle_trainer.storage import EventStore, EventType, queries
from chess_puzzle_trainer.storage.events import PUZZLE_EVENT_TYPES

M = chess.Move.from_uci


@pytest.fixture
def solver(trainer: Trainer, store: EventStore, puzzle_set: PuzzleSet) -> PuzzleSolver:
    trainer.start_cycle()
    return PuzzleSolver(store, puzzle_set.set_id, 0, puzzle_set.puzzles[0])


def phase(solver: PuzzleSolver) -> SolvePhase:
    """Read the phase without mypy narrowing it across calls that change it."""
    return solver.phase


def puzzle_events(store: EventStore, puzzle_set: PuzzleSet) -> list[tuple[str, object, object]]:
    events = store.events(puzzle_set.set_id, types=PUZZLE_EVENT_TYPES)
    return [(str(e.type), e.move_uci, e.correct) for e in events]


def test_starts_at_pre_setup_position_without_recording(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    assert phase(solver) is SolvePhase.AWAITING_SETUP
    assert solver.board().fen() == chess.STARTING_FEN
    assert solver.user_side == chess.BLACK
    assert solver.shown_id is None
    assert puzzle_events(store, puzzle_set) == []


def test_mark_shown_records_presentation_and_plays_setup(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    solver.mark_shown()
    assert phase(solver) is SolvePhase.USER_TO_MOVE
    assert solver.board().peek() == M("e2e4")
    shown = store.event(solver.shown_id or -1)
    assert shown is not None and shown.type is EventType.PUZZLE_SHOWN
    assert shown.puzzle_index == 0


def test_wrong_move_is_recorded_and_position_kept(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    solver.mark_shown()
    fen = solver.board().fen()
    assert solver.try_move(M("e7e5")) is Verdict.WRONG
    assert solver.try_move(M("e7e5")) is Verdict.WRONG  # unlimited retries, each recorded
    assert phase(solver) is SolvePhase.USER_TO_MOVE
    assert solver.board().fen() == fen
    assert solver.wrong_attempts == 2
    assert puzzle_events(store, puzzle_set)[1:] == [
        ("move_attempted", "e7e5", False),
        ("move_attempted", "e7e5", False),
    ]


def test_full_line_with_retry_solves(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    solver.mark_shown()
    assert solver.try_move(M("g8f6")) is Verdict.WRONG
    assert solver.try_move(M("d7d5")) is Verdict.CORRECT
    assert phase(solver) is SolvePhase.OPPONENT_TO_MOVE
    with pytest.raises(SolverStateError):
        solver.try_move(M("d8d6"))
    assert solver.play_opponent_reply() == M("e4d5")
    assert phase(solver) is SolvePhase.USER_TO_MOVE
    assert solver.try_move(M("d8d5")) is Verdict.SOLVED
    assert phase(solver) is SolvePhase.SOLVED
    assert puzzle_events(store, puzzle_set) == [
        ("puzzle_shown", None, None),
        ("move_attempted", "g8f6", False),
        ("move_attempted", "d7d5", True),
        ("move_attempted", "d8d5", True),
        ("puzzle_solved", None, None),
    ]
    plies = [e.ply for e in store.events(puzzle_set.set_id, types=[EventType.MOVE_ATTEMPTED])]
    assert plies == [0, 0, 2]
    assert queries.cycle_progress(store, puzzle_set.set_id).next_index == 1


def test_illegal_move_raises_and_is_not_recorded(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    solver.mark_shown()
    with pytest.raises(IllegalMoveError):
        solver.try_move(M("d7d4"))
    assert puzzle_events(store, puzzle_set) == [("puzzle_shown", None, None)]


def test_methods_require_their_phase(solver: PuzzleSolver) -> None:
    with pytest.raises(SolverStateError):
        solver.try_move(M("d7d5"))
    with pytest.raises(SolverStateError):
        solver.play_opponent_reply()
    solver.mark_shown()
    with pytest.raises(SolverStateError):
        solver.mark_shown()


def test_promotion_must_match_exactly(
    trainer: Trainer, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    trainer.start_cycle()
    solver = PuzzleSolver(store, puzzle_set.set_id, 2, puzzle_set.puzzles[2])
    solver.mark_shown()
    assert solver.try_move(M("g7g8q")) is Verdict.WRONG
    assert solver.try_move(M("g7g8n")) is Verdict.SOLVED


def test_elapsed_time_runs_from_shown_and_freezes_on_solve(
    solver: PuzzleSolver, clock: ManualClock
) -> None:
    assert solver.elapsed_ms(clock.now()) == 0
    solver.mark_shown()
    clock.advance(seconds=12)
    assert solver.elapsed_ms(clock.now()) == 12_000
    solver.try_move(M("d7d5"))
    solver.play_opponent_reply()
    clock.advance(seconds=3)
    solver.try_move(M("d8d5"))
    clock.advance(minutes=5)
    assert solver.elapsed_ms(clock.now()) == 15_000
