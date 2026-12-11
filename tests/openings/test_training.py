"""Learn and practice modes: attempts, the learned rule, the rolling windows, the practice
streak, the trainer (SPEC §14.3, §14.5, §5.5)."""

import random
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.openings import (
    LEARN_WINDOW,
    PRACTICE_FLOOR,
    PRACTICE_WINDOW,
    STALE_CAP,
    STALE_DAYS,
    Attempt,
    LineProgress,
    OpeningMode,
    OpeningProgress,
    OpeningTrainer,
    attempts,
    combined_progress,
    line_san,
    next_practice,
    practice_weight,
    read_progress,
)
from chess_trainer.openings.training import practice_outcomes
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import Verdict
from chess_trainer.stats import Streak
from chess_trainer.storage import EventStore, EventType

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
BLACK_LINE = Puzzle(
    chesscore.Board(), chesscore.Move.from_uci("e2e4"), (chesscore.Move.from_uci("c7c5"),)
)
WHITE_LINE = Puzzle(
    chesscore.Board(AFTER_E4),
    chesscore.Move.from_uci("e7e5"),
    tuple(chesscore.Move.from_uci(u) for u in ("g1f3", "b8c6", "f1b5")),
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
        assert solver.try_move(chesscore.Move.from_uci("a7a6")) is Verdict.WRONG
    assert solver.try_move(chesscore.Move.from_uci("c7c5")) is Verdict.SOLVED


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
            assert solver.try_move(chesscore.Move.from_uci("c7c5")) is Verdict.SOLVED
    done = attempts(store.events(pset.set_id))
    assert [a.mistakes for a in done] == [2, 2, 2, 2]
    line = trainer.progress().lines[0]
    assert not line.learned and line.practice_score == 0.0


# --- the practice streak ----------------------------------------------------------------------


def test_the_practice_streak_counts_clean_practice_lines_only(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    """§5.5: a clean practice line extends it, a practice mistake breaks it; learn mode counts
    for neither, a mistake or not."""
    trainer = make_trainer(store, pset, OpeningMode.PRACTICE)
    assert trainer.progress().streak == Streak()
    play(trainer, clock, 0)
    play(trainer, clock, 1)
    assert trainer.progress().streak == Streak(2, 2, 0)
    trainer.set_mode(OpeningMode.LEARN)
    play(trainer, clock, 2, mistakes=1)
    play(trainer, clock, 3)
    assert trainer.progress().streak == Streak(2, 2, 0)
    trainer.set_mode(OpeningMode.PRACTICE)
    play(trainer, clock, 4, mistakes=1)  # broken; the solve after the mistake does not count
    assert trainer.progress().streak == Streak(0, 2, 2)
    for index in (5, 6, 7):
        play(trainer, clock, index)
    streak = trainer.progress().streak
    assert streak == Streak(3, 3, 2) and streak.new_best


def test_a_practice_hint_or_an_unfinished_mistake_breaks_the_streak(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.PRACTICE)
    play(trainer, clock, 0)
    solver = trainer.solver_for(1)
    solver.mark_shown()
    solver.hint()  # a recorded mistake (§7 rule 9)
    assert trainer.progress().streak == Streak(0, 1, 1)
    play(trainer, clock, 2)
    solver = trainer.solver_for(3)
    solver.mark_shown()
    assert solver.try_move(chesscore.Move.from_uci("a7a6")) is Verdict.WRONG  # left unfinished
    assert trainer.progress().streak == Streak(0, 1, 1)
    trainer.solver_for(4).mark_shown()  # unfinished without a mistake: neither
    play(trainer, clock, 5)
    assert trainer.progress().streak == Streak(1, 1, 1)


def test_practice_outcomes_follow_the_log_order(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    trainer = make_trainer(store, pset, OpeningMode.PRACTICE)
    play(trainer, clock, 0)
    play(trainer, clock, 1, mistakes=2)
    play(trainer, clock, 2)
    events = store.events(pset.set_id)
    assert list(practice_outcomes(events)) == [True, False, False, True]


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


class RecordingRandom(random.Random):
    """A seeded random source that records each weighted draw as (line, weight) pairs."""

    def __init__(self, seed: int = 1) -> None:
        super().__init__(seed)
        self.draws: list[dict[int, float]] = []

    def choices(self, population, weights=None, *, cum_weights=None, k=1):  # type: ignore[no-untyped-def]
        assert weights is not None
        self.draws.append({line.index: w for line, w in zip(population, weights, strict=True)})
        return super().choices(population, weights, cum_weights=cum_weights, k=k)


DAY = date(2026, 10, 3)


def practised(index: int, *results: tuple[int, int]) -> LineProgress:
    """Line `index` with practice attempts `(days ago, mistakes)`, oldest first, at noon UTC."""
    noon = datetime(2026, 10, 3, 12, tzinfo=UTC)
    at = [Instant.from_datetime(noon - timedelta(days=ago)) for ago, _ in results]
    window = tuple(
        Attempt(index, OpeningMode.PRACTICE, when, m, 1)
        for when, (_, m) in zip(at, results, strict=True)
    )
    return LineProgress(index, 0, False, window, None, window[-1].at if window else None)


def test_the_practice_weight_grows_with_weakness_and_days_since_practice() -> None:
    assert (PRACTICE_FLOOR, STALE_DAYS, STALE_CAP) == (0.2, 7, 28)

    def weight(*results: tuple[int, int]) -> float:
        return practice_weight(practised(0, *results), DAY)

    assert weight() == pytest.approx(6.0)  # unpractised: the highest weight
    assert weight((0, 0)) == pytest.approx(0.2)  # perfect today: the floor
    assert weight((7, 0)) == pytest.approx(0.4)
    assert weight((28, 0)) == pytest.approx(1.0)
    assert weight((90, 0)) == pytest.approx(1.0)  # capped at 28 days
    assert weight((0, 0), (0, 1)) == pytest.approx(0.7)  # score 0.5
    assert weight((0, 2)) == pytest.approx(1.2)  # score 0
    assert weight((40, 2)) == pytest.approx(6.0)  # weakest and stalest equals unpractised
    assert weight((0, 0), (14, 1)) == pytest.approx(0.7 * 3)  # days count from the latest
    assert weight((-3, 0)) == pytest.approx(0.2)  # the clock went back: 0 days


def test_the_practice_weight_counts_local_days_with_the_rollover_hour() -> None:
    late = Instant.from_datetime(datetime(2026, 10, 2, 2, 30, tzinfo=UTC))  # 02:30 on the 2nd
    line = LineProgress(0, 0, False, (Attempt(0, OpeningMode.PRACTICE, late, 0, 1),), None, late)
    assert practice_weight(line, DAY, rollover_hour=4) == pytest.approx(0.2 * (1 + 2 / 7))
    assert practice_weight(line, DAY, rollover_hour=0) == pytest.approx(0.2 * (1 + 1 / 7))


def test_next_practice_draws_by_weight_and_never_repeats_the_last_line() -> None:
    progress = OpeningProgress((practised(0, (0, 0)), practised(1, (0, 1)), practised(2)))
    rng = RecordingRandom()
    for last in (None, 0, 1, 2):
        drawn = next_practice(progress, last, DAY, rng)
        assert drawn != last
    assert rng.draws == [
        {0: pytest.approx(0.2), 1: pytest.approx(1.2), 2: pytest.approx(6.0)},
        {1: pytest.approx(1.2), 2: pytest.approx(6.0)},
        {0: pytest.approx(0.2), 2: pytest.approx(6.0)},
        {0: pytest.approx(0.2), 1: pytest.approx(1.2)},
    ]
    counts = Counter(next_practice(progress, None, DAY, random.Random(seed)) for seed in range(600))
    assert counts[2] > counts[1] > counts[0] > 0  # every line keeps a chance


def test_next_practice_edge_cases() -> None:
    one = OpeningProgress((practised(0, (0, 0)),))
    assert next_practice(one, 0, DAY, random.Random()) == 0  # the only line, every time
    assert next_practice(OpeningProgress(()), None, DAY, random.Random()) is None
    perfect = OpeningProgress(tuple(practised(i, (0, 0)) for i in range(4)))
    rng = RecordingRandom()
    drawn = {next_practice(perfect, 3, DAY, rng) for _ in range(100)}
    assert drawn == {0, 1, 2}  # equal weights: any line but the last
    assert all(w == pytest.approx(0.2) for d in rng.draws for w in d.values())


def test_practice_mode_draws_weak_and_stale_lines_from_the_log(
    store: EventStore, clock: ManualClock
) -> None:
    pset = opening_set(3)
    store.register_set(pset.set_id, bytes(32), pset.name, 3)
    rng = RecordingRandom()
    trainer = OpeningTrainer(store, CycleManager(store), pset, mode=OpeningMode.PRACTICE, rng=rng)
    trainer.next_index()
    assert rng.draws[-1] == {i: pytest.approx(6.0) for i in range(3)}  # nothing practised yet
    for index in range(3):
        play(trainer, clock, index)
    trainer.next_index()  # read again from the log: last shown was line 2
    assert rng.draws[-1] == {0: pytest.approx(0.2), 1: pytest.approx(0.2)}
    play(trainer, clock, 1, mistakes=1)  # a mistake raises the line's chance right away
    trainer.next_index()
    assert rng.draws[-1] == {0: pytest.approx(0.2), 2: pytest.approx(0.2)}
    play(trainer, clock, 0)
    trainer.next_index()
    assert rng.draws[-1] == {1: pytest.approx(0.7), 2: pytest.approx(0.2)}
    clock.advance(days=14)  # staleness through the injected clock
    play(trainer, clock, 2)
    trainer.next_index()
    assert rng.draws[-1] == {0: pytest.approx(0.6), 1: pytest.approx(2.1)}


def test_practice_never_repeats_a_line_chosen_from_the_selector(
    store: EventStore, clock: ManualClock, pset: PuzzleSet
) -> None:
    for seed in range(10):
        trainer = make_trainer(store, pset, OpeningMode.PRACTICE, seed)
        dealt = [trainer.next_index() for _ in range(30)]
        assert all(a != b for a, b in pairwise(dealt))
        trainer.solver_for(5)  # chosen in the line selector
        assert trainer.next_index() != 5


def test_a_one_line_opening_practises_its_line_every_time(
    store: EventStore, clock: ManualClock
) -> None:
    pset = opening_set(1)
    store.register_set(pset.set_id, bytes(32), pset.name, 1)
    trainer = make_trainer(store, pset, OpeningMode.PRACTICE)
    for _ in range(3):
        assert trainer.next_index() == 0
        play(trainer, clock, 0)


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
    assert combined.streak == Streak()  # a streak is an opening's own (§14.3)
