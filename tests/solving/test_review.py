import chess
import pytest

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.setfile import PuzzleSet
from chess_puzzle_trainer.solving import (
    NullRecorder,
    ReviewSession,
    SolvePhase,
    Verdict,
)
from chess_puzzle_trainer.storage import EventStore, EventType

M = chess.Move.from_uci


def test_a_review_solves_like_training_and_stores_nothing(
    store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    store.register_set(puzzle_set.set_id, bytes(32), puzzle_set.name, len(puzzle_set.puzzles))
    session = ReviewSession(puzzle_set, 0, clock)
    solver = session.new_solver()
    assert solver.phase.name == "AWAITING_SETUP"
    assert solver.expected_move == M("d7d5")
    solver.mark_shown()
    clock.advance(seconds=3)
    assert solver.try_move(M("a7a6")) is Verdict.WRONG
    assert solver.wrong_attempts == 1
    assert solver.try_move(M("d7d5")) is Verdict.CORRECT
    assert solver.play_opponent_reply() == M("e4d5")
    clock.advance(seconds=4)
    assert solver.try_move(M("d8d5")) is Verdict.SOLVED
    assert solver.phase is SolvePhase.SOLVED and solver.expected_move is None
    assert solver.elapsed_ms(clock.now()) == 7000
    assert list(store.events(puzzle_set.set_id)) == []


def test_new_solver_replays_from_the_start(puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    session = ReviewSession(puzzle_set, 2, clock)
    first = session.new_solver()
    first.mark_shown()
    assert first.try_move(M("g7g8n")) is Verdict.SOLVED
    again = session.new_solver()
    assert again.phase is SolvePhase.AWAITING_SETUP
    assert again.board() == puzzle_set.puzzles[2].position


def test_location(puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    location = ReviewSession(puzzle_set, 2, clock).locate()
    assert (location.index, location.count, location.tier) == (2, 3, "Hard")
    assert location.section.label == "Hard 1" and location.index_in_section == 0


@pytest.mark.parametrize("index", [-1, 3, True])
def test_index_out_of_range(puzzle_set: PuzzleSet, clock: ManualClock, index: int) -> None:
    with pytest.raises(IndexError):
        ReviewSession(puzzle_set, index, clock)


def test_null_recorder_returns_unstored_events(puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    recorder = NullRecorder(clock)
    shown = recorder.record_puzzle_shown(puzzle_set.set_id, 1)
    assert shown.type is EventType.PUZZLE_SHOWN and shown.puzzle_index == 1
    assert shown.at == clock.now() and shown.cycle == 0
    clock.advance(seconds=2)
    move, solved = recorder.record_move(shown.id, 0, M("g1f3"), True, solves=True)
    assert move.type is EventType.MOVE_ATTEMPTED and move.move_uci == "g1f3" and move.correct
    assert solved.type is EventType.PUZZLE_SOLVED and solved.shown_id == shown.id
    assert len({shown.id, move.id, solved.id}) == 3
    [wrong] = recorder.record_move(shown.id, 0, "a2a3", False)
    assert wrong.correct is False
