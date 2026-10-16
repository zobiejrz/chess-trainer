"""Learn and practice modes: attempts, the learned rule, the rolling windows, the trainer
(SPEC §14.3, §14.5)."""

import random
import uuid
from itertools import pairwise

import chess
import pytest

from chess_trainer.clock import Instant, ManualClock
from chess_trainer.openings import (
    LEARN_WINDOW,
    PRACTICE_WINDOW,
    Attempt,
    LineProgress,
    OpeningMode,
    OpeningProgress,
    OpeningTrainer,
    attempts,
    combined_progress,
    line_san,
    read_progress,
)
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import Verdict
from chess_trainer.storage import EventStore, EventType

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
BLACK_LINE = Puzzle(chess.Board(), chess.Move.from_uci("e2e4"), (chess.Move.from_uci("c7c5"),))
WHITE_LINE = Puzzle(
    chess.Board(AFTER_E4),
    chess.Move.from_uci("e7e5"),
    tuple(chess.Move.from_uci(u) for u in ("g1f3", "b8c6", "f1b5")),
)


def opening_set(count: int) -> PuzzleSet:
    return PuzzleSet(
        uuid.uuid4(),
        "Lines",
        ("Lines",),
        (Section("Lines", 0, count),),
        (BLACK_LINE,) * count,
        {"opening.side": "black"},
    )


@pytest.fixture
def pset(store: EventStore) -> PuzzleSet:
    pset = opening_set(8)
    store.register_set(pset.set_id, bytes(32), pset.name, len(pset.puzzles))
    return pset


def make_trainer(
    store: EventStore, pset: PuzzleSet, mode: OpeningMode | None = None, seed: int = 1
) -> OpeningTrainer:
    return OpeningTrainer(store, CycleManager(store), pset, mode=mode, rng=random.Random(seed))


def play(trainer: OpeningTrainer, clock: ManualClock, index: int, mistakes: int = 0) -> None:
    """Present line `index` in the trainer's mode and solve it after `mistakes` wrong moves."""
    solver = trainer.solver_for(index)
    solver.mark_shown()
    clock.advance(seconds=3)
    for _ in range(mistakes):
        assert solver.try_move(chess.Move.from_uci("a7a6")) is Verdict.WRONG
    assert solver.try_move(chess.Move.from_uci("c7c5")) is Verdict.SOLVED


# --- attempts --------------------------------------------------------------------------------


def test_presentations_carry_their_mode_and_unfinished_ones_are_no_attempts(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.LEARN)
    play(trainer, clock, 0, mistakes=2)
    trainer.set_mode(OpeningMode.PRACTICE)
    play(trainer, clock, 1)
    trainer.solver_for(2).mark_shown()  # left unfinished
    shown = store.events(pset.set_id, types=(EventType.PUZZLE_SHOWN,))
    assert [e.data for e in shown] == [
        {"mode": "learn"},
        {"mode": "practice"},
        {"mode": "practice"},
    ]
    done = attempts(store.events(pset.set_id))
    assert [(a.index, a.mode, a.mistakes, a.time_ms) for a in done] == [
        (0, OpeningMode.LEARN, 2, 3000),
        (1, OpeningMode.PRACTICE, 0, 3000),
    ]


def test_the_trainer_starts_a_hidden_run_when_there_is_none(
    store: EventStore, pset: PuzzleSet
) -> None:
    assert store.active_cycle(pset.set_id) is None
    make_trainer(store, pset).solver_for(0).mark_shown()
    assert store.active_cycle(pset.set_id) == 1


def test_presentations_without_a_mode_count_as_learn(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    CycleManager(store).start_cycle(pset.set_id)
    for _ in range(2):  # as written before modes existed
        shown = store.record_puzzle_shown(pset.set_id, 0)
        store.record_move(shown.id, 0, "c7c5", True, solves=True)
    line = read_progress(store, pset.set_id, 8).lines[0]
    assert line.learn_attempts == 2 and line.learned and line.practice == ()


def test_a_hint_is_a_mistake_in_both_modes(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.LEARN)
    for mode in OpeningMode:
        trainer.set_mode(mode)
        for _ in range(2):
            solver = trainer.solver_for(0)
            solver.mark_shown()
            solver.hint()
            solver.hint()  # level 2: a second mistake
            assert solver.try_move(chess.Move.from_uci("c7c5")) is Verdict.SOLVED
    done = attempts(store.events(pset.set_id))
    assert [a.mistakes for a in done] == [2, 2, 2, 2]
    line = trainer.progress().lines[0]
    assert not line.learned and line.practice_score == 0.0


# --- learn mode ------------------------------------------------------------------------------


def test_a_line_is_learned_after_two_attempts_the_latest_clean(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.LEARN)

    def learned() -> bool:
        return trainer.progress().lines[0].learned

    play(trainer, clock, 0)
    assert not learned()  # seen once
    play(trainer, clock, 0, mistakes=1)
    assert not learned()  # the latest had a mistake
    play(trainer, clock, 0)
    assert learned()
    play(trainer, clock, 0, mistakes=1)
    assert not learned()  # unlearned again
    trainer.set_mode(OpeningMode.PRACTICE)
    play(trainer, clock, 0)
    assert not learned()  # practice does not count toward learning


def test_last_trained_is_the_latest_attempt_in_either_mode(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.LEARN)
    assert trainer.progress().last_trained is None
    play(trainer, clock, 2)
    first = trainer.progress().lines[2].last_attempt
    assert first is not None and trainer.progress().last_trained == first
    clock.advance(seconds=60)
    trainer.set_mode(OpeningMode.PRACTICE)
    play(trainer, clock, 5)
    progress = trainer.progress()
    last = progress.lines[5].last_attempt
    assert last is not None and last.ts_ms > first.ts_ms
    assert progress.last_trained == last and progress.lines[0].last_attempt is None
    trainer.solver_for(1).mark_shown()  # unfinished: no attempt
    assert trainer.progress().last_trained == last


def test_the_learn_window_rolls_over_the_unlearned_lines(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.LEARN)
    assert LEARN_WINDOW == 5
    assert trainer.progress().window() == (0, 1, 2, 3, 4)
    for _ in range(2):
        play(trainer, clock, 1)
    progress = trainer.progress()
    assert progress.window() == (0, 2, 3, 4, 5)  # line 1 learned, line 5 joins
    assert progress.learned_count == 1 and progress.learn == pytest.approx(1 / 8)


def test_learn_mode_presents_the_window_least_recently_shown_first(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.LEARN)
    order = []
    for _ in range(7):
        index = trainer.next_index()
        assert index is not None
        order.append(index)
        play(trainer, clock, index, mistakes=1)  # never learned: the window stays
    assert order == [0, 1, 2, 3, 4, 0, 1]


def test_learn_mode_is_done_when_every_line_is_learned(
    store: EventStore, clock: ManualClock
) -> None:
    pset = opening_set(2)
    store.register_set(pset.set_id, bytes(32), pset.name, 2)
    trainer = make_trainer(store, pset)
    assert trainer.mode is OpeningMode.LEARN  # an unlearned line: learn first
    for index in (0, 1, 0, 1):
        play(trainer, clock, index)
    assert trainer.next_index() is None and trainer.next_solver() is None
    assert make_trainer(store, pset).mode is OpeningMode.PRACTICE


# --- practice mode ---------------------------------------------------------------------------


def test_practice_deals_every_line_once_per_round_never_twice_in_a_row(
    store: EventStore, pset: PuzzleSet
) -> None:
    orders = set()
    for seed in range(20):
        trainer = make_trainer(store, pset, OpeningMode.PRACTICE, seed)
        dealt = [trainer.next_index() for _ in range(24)]
        for start in range(0, 24, 8):
            assert sorted(dealt[start : start + 8]) == list(range(8))  # type: ignore[type-var]
        assert all(a != b for a, b in pairwise(dealt))
        orders.add(tuple(dealt[:8]))
    assert len(orders) > 1  # random


def test_the_practice_window_keeps_the_last_30_attempts(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.PRACTICE)
    assert PRACTICE_WINDOW == 30
    for _ in range(5):
        play(trainer, clock, 0, mistakes=1)
    for _ in range(25):
        play(trainer, clock, 0)
    line = trainer.progress().lines[0]
    assert len(line.practice) == 30 and line.practice_score == pytest.approx(25 / 30)
    assert line.mistakes == 5 and line.average_ms == 3000 and line.best_ms == 3000
    play(trainer, clock, 0)  # the 31st drops the oldest
    line = trainer.progress().lines[0]
    assert len(line.practice) == 30 and line.practice_score == pytest.approx(26 / 30)
    assert line.last_practiced == line.practice[-1].at
    progress = trainer.progress()
    assert progress.practice == pytest.approx(26 / 30 / 8)  # unpractised lines count 0


# --- lines -----------------------------------------------------------------------------------


def test_line_names_start_from_the_initial_position() -> None:
    assert line_san(BLACK_LINE) == "1. e4 c5"
    assert line_san(WHITE_LINE) == "1. e4 e5 2. Nf3 Nc6 3. Bb5"


def test_combined_progress_weighs_each_opening_by_its_lines() -> None:
    """§14.7: a folder's progress is its openings' lines taken together."""
    clean = Attempt(0, OpeningMode.PRACTICE, Instant(0, 0), 0, 1000)

    def line(learned: bool, practice: tuple[Attempt, ...] = ()) -> LineProgress:
        return LineProgress(0, 2 if learned else 0, learned, practice, None)

    big = OpeningProgress((line(True), line(True), line(False)))  # 2/3 learned, no practice
    small = OpeningProgress((line(False, (clean,)),))  # nothing learned, practice 1
    combined = combined_progress([big, small])
    assert combined.learn == 2 / 4 and combined.practice == 1 / 4
    assert combined_progress([]).learn == 0 and combined_progress([]).practice == 0
