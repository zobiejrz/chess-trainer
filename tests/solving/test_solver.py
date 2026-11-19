import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.setfile import PuzzleSet
from chess_trainer.solving import (
    Hint,
    IllegalMoveError,
    PuzzleSolver,
    SolvePhase,
    SolverStateError,
    Trainer,
    Verdict,
)
from chess_trainer.storage import EventStore, EventType, queries
from chess_trainer.storage.events import PUZZLE_EVENT_TYPES

M = chesscore.Move.from_uci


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
    assert solver.board().fen() == chesscore.STARTING_FEN
    assert solver.user_side == chesscore.BLACK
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


def test_hints_show_the_piece_then_the_move_and_each_level_is_a_mistake(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    solver.mark_shown()
    first = solver.hint()
    assert (first.level, first.square, first.move) == (1, chesscore.D7, M("d7d5"))
    second = solver.hint()
    assert (second.level, second.move) == (2, M("d7d5"))
    assert solver.hint() == second  # asking again repeats level 2 and records nothing
    assert solver.hints_used == 2 and phase(solver) is SolvePhase.USER_TO_MOVE
    assert solver.try_move(M("d7d5")) is Verdict.CORRECT
    solver.play_opponent_reply()
    assert solver.hint() == Hint(1, M("d8d5"))  # a new move starts again at level 1
    assert solver.try_move(M("d8d5")) is Verdict.SOLVED
    hints = [
        (e.ply, e.move_uci, e.correct, e.data)
        for e in store.events(puzzle_set.set_id, types=[EventType.MOVE_ATTEMPTED])
        if e.data
    ]
    assert hints == [
        (0, "d7d5", False, {"hint": 1}),
        (0, "d7d5", False, {"hint": 2}),
        (2, "d8d5", False, {"hint": 1}),
    ]
    stats = queries.puzzle_stats(store, puzzle_set.set_id)[0]
    assert stats.wrong_attempts == 3 and not stats.first_try  # hints count as mistakes


def test_a_hint_needs_the_users_turn(solver: PuzzleSolver) -> None:
    with pytest.raises(SolverStateError):
        solver.hint()
    solver.mark_shown()
    solver.try_move(M("d7d5"))
    with pytest.raises(SolverStateError):
        solver.hint()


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


def test_a_pause_is_left_out_of_the_time_and_not_recorded(
    solver: PuzzleSolver, store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    solver.pause(clock.now())  # before puzzle_shown: nothing to stop
    clock.advance(seconds=30)
    solver.resume(clock.now())
    assert not solver.paused
    solver.mark_shown()
    shown_ms = clock.now().ts_ms
    clock.advance(seconds=2)
    solver.pause(clock.now())
    assert solver.paused
    clock.advance(minutes=10)
    assert solver.elapsed_ms(clock.now()) == 2_000
    solver.resume(clock.now())
    clock.advance(seconds=3)
    assert solver.elapsed_ms(clock.now()) == 5_000
    solver.try_move(M("d7d5"))
    solver.play_opponent_reply()
    clock.advance(seconds=1)
    assert solver.try_move(M("d8d5")) is Verdict.SOLVED
    events = store.events(puzzle_set.set_id, types=PUZZLE_EVENT_TYPES)
    assert [e.at.ts_ms - shown_ms for e in events] == [0, 5_000, 6_000, 6_000]
    assert all(e.data is None for e in events[1:])
    assert solver.elapsed_ms(clock.now()) == 6_000
    assert queries.solve_times(store, puzzle_set.set_id) == {0: 6_000}
    solver.pause(clock.now())  # solved: nothing to stop
    assert not solver.paused
