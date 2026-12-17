import itertools
import random
import uuid

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import FreePlay, PuzzleSolver, SolvePhase, Verdict
from chess_trainer.storage import EventStore, MistakeKind, MistakeMode

M = chesscore.Move.from_uci


def big_set(count: int) -> PuzzleSet:
    puzzle = Puzzle(chesscore.Board(), M("e2e4"), (M("e7e5"),))
    return PuzzleSet(
        uuid.UUID("f4ee0000-0000-4000-8000-000000000000"),
        "Big",
        ("All",),
        (Section("All", 0, count),),
        (puzzle,) * count,
    )


def served(play: FreePlay) -> PuzzleSolver:
    solver = play.next_solver()
    assert solver is not None  # free play never ends
    return solver


def test_every_puzzle_once_per_round(clock: ManualClock) -> None:
    play = FreePlay(big_set(20), clock, random.Random(7))
    assert (play.round, play.played, play.count) == (0, 0, 20)
    first = [served(play).puzzle_index for _ in range(20)]
    assert sorted(first) == list(range(20))
    assert first != list(range(20))  # shuffled, not in set order
    assert (play.round, play.played) == (1, 20)
    second = [served(play).puzzle_index for _ in range(20)]
    assert sorted(second) == list(range(20))
    assert (play.round, play.played) == (2, 20)
    assert second[0] != first[-1]


@pytest.mark.parametrize("seed", range(40))
def test_a_new_round_never_repeats_the_last_puzzle(clock: ManualClock, seed: int) -> None:
    play = FreePlay(big_set(3), clock, random.Random(seed))
    indices = [served(play).puzzle_index for _ in range(30)]
    assert all(a != b for a, b in itertools.pairwise(indices))


def test_a_single_puzzle_comes_again(clock: ManualClock) -> None:
    play = FreePlay(big_set(1), clock)
    assert [served(play).puzzle_index for _ in range(3)] == [0, 0, 0]
    assert play.round == 3


def test_solving_stores_nothing(
    store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    store.register_set(puzzle_set.set_id, bytes(32), puzzle_set.name, len(puzzle_set.puzzles))
    play = FreePlay(puzzle_set, clock, random.Random(1))
    solver = served(play)
    while solver.puzzle_index != 2:
        solver = served(play)
    solver.mark_shown()
    assert solver.try_move(M("g7g8q")) is Verdict.WRONG
    assert solver.hint().level == 1
    assert solver.try_move(M("g7g8n")) is Verdict.SOLVED
    assert solver.phase is SolvePhase.SOLVED
    assert list(store.events(puzzle_set.set_id)) == []
    assert store.mistakes() == []  # without the store, not even a mistake


def test_a_failure_is_a_mistake_and_nothing_else(
    store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    store.register_set(puzzle_set.set_id, bytes(32), puzzle_set.name, len(puzzle_set.puzzles))
    play = FreePlay(puzzle_set, clock, random.Random(1), store=store)
    found = {}
    for _ in range(3):
        solver = served(play)
        found[solver.puzzle_index] = solver
    found[2].mark_shown()
    assert found[2].try_move(M("g7g8q")) is Verdict.WRONG  # the first mistake decides
    assert found[2].hint().level == 1
    assert found[2].try_move(M("g7g8n")) is Verdict.SOLVED
    found[0].mark_shown()
    assert found[0].try_move(M("d7d5")) is Verdict.CORRECT  # a success records nothing
    found[0].play_opponent_reply()
    assert found[0].try_move(M("d8d5")) is Verdict.SOLVED
    found[1].mark_shown()  # left before the decision: nothing
    [mistake] = store.mistakes()
    assert (mistake.kind, mistake.set_id, mistake.puzzle_index, mistake.mode) == (
        MistakeKind.MISSED,
        puzzle_set.set_id,
        2,
        MistakeMode.FREE_PLAY,
    )
    assert list(store.events(puzzle_set.set_id)) == []
    assert store.puzzle_attempts() == []


@pytest.mark.parametrize("before_setup", [True, False])
def test_show_solution_is_a_mistake(
    store: EventStore, clock: ManualClock, before_setup: bool
) -> None:
    play = FreePlay(big_set(1), clock, store=store)
    solver = served(play)
    if before_setup:
        play.forfeit()
        assert store.mistakes() == []  # decided as it is shown
        solver.mark_shown()
    else:
        solver.mark_shown()
        play.forfeit(3000)
    assert [m.mode for m in store.mistakes()] == [MistakeMode.FREE_PLAY]
    assert solver.try_move(M("e7e5")) is Verdict.SOLVED  # the reveal plays on
    play.forfeit(4000)  # decided already
    assert len(store.mistakes()) == 1


def test_location(puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    location = FreePlay(puzzle_set, clock).locate(2)
    assert (location.index, location.count, location.tier) == (2, 3, "Hard")


def test_an_empty_set_is_refused(clock: ManualClock) -> None:
    empty = PuzzleSet(uuid.uuid4(), "Empty", ("All",), (), ())
    with pytest.raises(ValueError):
        FreePlay(empty, clock)
