"""Opening training: learn and practice modes, attempts and progress. See SPEC.md §14.3, §14.5.

Everything is derived from the opening's puzzle events: a presentation (`puzzle_shown`) carries its
mode in `data`, an *attempt* is a completed presentation. Learn mode works through a rolling window
of the first unlearned lines; practice mode draws lines at random, weighted toward weak and
long-unpractised ones (`practice_weight`). The practice streak counts lines played in a row in
practice without a mistake (`practice_outcomes`; SPEC §5.5). The `OpeningTrainer` hands out
`PuzzleSolver`s whose `puzzle_shown` is tagged with the mode, and keeps the opening's one hidden run
alive (events need a current cycle, §5.4).
"""

from __future__ import annotations

import functools
import random
import uuid
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from statistics import fmean

from chess_trainer import chesscore
from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR, Clock, Instant
from chess_trainer.scheduling import CycleManager, Plan, default_strategy
from chess_trainer.setfile import Puzzle, PuzzleSet
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.solving.trainer import PuzzleLocation, locate
from chess_trainer.stats.streak import Streak, streak_of
from chess_trainer.storage import Event, EventStore, EventType
from chess_trainer.storage.events import PUZZLE_EVENT_TYPES

LEARN_WINDOW = 5
"""Unlearned lines in the rolling learn window."""
LEARN_ATTEMPTS = 2
"""Learn attempts a line needs (the latest without a mistake) to count as learned."""
PRACTICE_WINDOW = 30
"""Practice attempts kept per line."""
PRACTICE_FLOOR = 0.2
"""Practice weight of a perfect line practised today: every line keeps a chance."""
STALE_DAYS = 7
"""Days without practice that add the line's base practice weight once more."""
STALE_CAP = 28
"""Days without practice after which the practice weight stops growing."""


class OpeningMode(StrEnum):
    LEARN = "learn"
    PRACTICE = "practice"


@dataclass(frozen=True, slots=True)
class Attempt:
    """A completed presentation of a line."""

    index: int
    mode: OpeningMode
    at: Instant
    """When it was shown."""
    mistakes: int
    time_ms: int

    @property
    def clean(self) -> bool:
        return self.mistakes == 0


@dataclass(frozen=True, slots=True)
class LineProgress:
    index: int
    learn_attempts: int
    learned: bool
    practice: tuple[Attempt, ...]
    """The practice window: the latest `PRACTICE_WINDOW` practice attempts, oldest first."""
    last_shown: int | None
    """Where the line's latest presentation in learn mode (finished or not) is among the set's
    events read, in log order; larger is later (§16.1: event ids are no order)."""
    last_attempt: Instant | None = None
    """When the line's latest attempt (either mode) was shown; `None` if it has none."""

    @property
    def practice_score(self) -> float:
        """Clean attempts / attempts in the window; 0 with an empty window."""
        window = self.practice
        return sum(a.clean for a in window) / len(window) if window else 0.0

    @property
    def mistakes(self) -> int:
        return sum(a.mistakes for a in self.practice)

    @property
    def average_ms(self) -> int | None:
        times = [a.time_ms for a in self.practice]
        return round(fmean(times)) if times else None

    @property
    def best_ms(self) -> int | None:
        return min((a.time_ms for a in self.practice), default=None)

    @property
    def last_practiced(self) -> Instant | None:
        return self.practice[-1].at if self.practice else None


@dataclass(frozen=True, slots=True)
class OpeningProgress:
    lines: tuple[LineProgress, ...]
    """One per line, in set order."""
    streak: Streak = field(default_factory=Streak)
    """The opening's practice streak (`practice_outcomes`); a folder's combined progress has
    none."""

    @property
    def learned_count(self) -> int:
        return sum(line.learned for line in self.lines)

    @property
    def learn(self) -> float:
        """Learned lines / lines."""
        return self.learned_count / len(self.lines) if self.lines else 0.0

    @property
    def practice(self) -> float:
        """Mean practice score of the lines."""
        return fmean(line.practice_score for line in self.lines) if self.lines else 0.0

    @property
    def last_trained(self) -> Instant | None:
        """When the latest attempt of any line was shown; `None` if never trained."""
        moments = [line.last_attempt for line in self.lines if line.last_attempt is not None]
        return max(moments, key=lambda at: at.ts_ms, default=None)

    def window(self) -> tuple[int, ...]:
        """The rolling learn window: the first `LEARN_WINDOW` unlearned lines in set order."""
        return tuple(line.index for line in self.lines if not line.learned)[:LEARN_WINDOW]

    def next_learn(self) -> int | None:
        """The window's line presented least recently (never presented first, then set order)."""
        window = self.window()
        if not window:
            return None

        def last(i: int) -> int:
            shown = self.lines[i].last_shown
            return -1 if shown is None else shown

        return min(window, key=lambda i: (last(i), i))


def practice_weight(
    line: LineProgress, today: date, rollover_hour: int = DEFAULT_ROLLOVER_HOUR
) -> float:
    """The line's chance in practice mode, relative to the others (§14.5):
    `(PRACTICE_FLOOR + 1 - score) * (1 + min(days, STALE_CAP) / STALE_DAYS)`, `days` being the
    local days since its latest practice attempt; an unpractised line has score 0 and
    `STALE_CAP` days."""
    last = line.last_practiced
    days = STALE_CAP if last is None else (today - last.local_day(rollover_hour)).days
    days = min(max(days, 0), STALE_CAP)
    return (PRACTICE_FLOOR + 1 - line.practice_score) * (1 + days / STALE_DAYS)


def next_practice(
    progress: OpeningProgress,
    last: int | None,
    today: date,
    rng: random.Random,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
) -> int | None:
    """A line drawn by `practice_weight`, never `last` unless it is the only line; `None`
    without lines."""
    lines = [line for line in progress.lines if line.index != last] or list(progress.lines)
    if not lines:
        return None
    weights = [practice_weight(line, today, rollover_hour) for line in lines]
    return rng.choices(lines, weights)[0].index


def _mode(event: Event) -> OpeningMode:
    value = (event.data or {}).get("mode")
    return OpeningMode.PRACTICE if value == OpeningMode.PRACTICE.value else OpeningMode.LEARN


def attempts(events: Iterable[Event]) -> list[Attempt]:
    """The completed presentations among `events` (one set's puzzle events, in log order)."""
    shown: dict[int, Event] = {}
    mistakes: dict[int, int] = {}
    done = []
    for event in events:
        if event.type is EventType.PUZZLE_SHOWN:
            shown[event.id] = event
            mistakes[event.id] = 0
        elif event.shown_id in shown:
            if event.type is EventType.MOVE_ATTEMPTED and not event.correct:
                mistakes[event.shown_id] += 1
            elif event.type is EventType.PUZZLE_SOLVED:
                start = shown[event.shown_id]
                assert start.puzzle_index is not None
                done.append(
                    Attempt(
                        start.puzzle_index,
                        _mode(start),
                        start.at,
                        mistakes[event.shown_id],
                        max(0, event.at.ts_ms - start.at.ts_ms),
                    )
                )
    return done


def practice_outcomes(events: Iterable[Event]) -> Iterator[bool]:
    """The practice streak's hits and misses among `events` (one set's puzzle events, in log
    order, §5.5): each mistake of a practice presentation (a wrong move or a hint) is a miss, the
    solve of one without a mistake a hit; learn presentations count for neither."""
    clean: dict[int, bool] = {}
    """The practice presentations not yet solved: whether each is still without a mistake."""
    for event in events:
        if event.type is EventType.PUZZLE_SHOWN:
            if _mode(event) is OpeningMode.PRACTICE:
                clean[event.id] = True
        elif event.shown_id in clean:
            if event.type is EventType.MOVE_ATTEMPTED and not event.correct:
                clean[event.shown_id] = False
                yield False
            elif event.type is EventType.PUZZLE_SOLVED and clean.pop(event.shown_id):
                yield True


def opening_progress(events: Sequence[Event], line_count: int) -> OpeningProgress:
    """Every line's learn state and practice window, from one set's puzzle events in log order."""
    done = attempts(events)
    last_shown: dict[int, int] = {}
    for position, event in enumerate(events):
        if event.type is EventType.PUZZLE_SHOWN and _mode(event) is OpeningMode.LEARN:
            assert event.puzzle_index is not None
            last_shown[event.puzzle_index] = position
    by_line: dict[int, list[Attempt]] = {}
    for attempt in done:
        by_line.setdefault(attempt.index, []).append(attempt)
    lines = []
    for index in range(line_count):
        mine = by_line.get(index, [])
        learn = [a for a in mine if a.mode is OpeningMode.LEARN]
        practice = [a for a in mine if a.mode is OpeningMode.PRACTICE]
        lines.append(
            LineProgress(
                index=index,
                learn_attempts=len(learn),
                learned=len(learn) >= LEARN_ATTEMPTS and learn[-1].clean,
                practice=tuple(practice[-PRACTICE_WINDOW:]),
                last_shown=last_shown.get(index),
                last_attempt=mine[-1].at if mine else None,
            )
        )
    return OpeningProgress(tuple(lines), streak_of(practice_outcomes(events)))


def read_progress(store: EventStore, set_id: uuid.UUID, line_count: int) -> OpeningProgress:
    return opening_progress(store.events(set_id, types=PUZZLE_EVENT_TYPES), line_count)


def combined_progress(progresses: Iterable[OpeningProgress]) -> OpeningProgress:
    """Several openings' progress as one (a folder's, §14.7): all their lines together, so each
    opening weighs as many lines as it has."""
    return OpeningProgress(tuple(line for progress in progresses for line in progress.lines))


@functools.cache
def _first_moves() -> dict[tuple[int, ...], chesscore.Move]:
    """The pieces after each first move of the game (`to_raw()`'s eight piece and colour
    bitboards: what `board_fen()` shows) to the first legal move that leaves them."""
    start = chesscore.Board()
    found: dict[tuple[int, ...], chesscore.Move] = {}
    for first in start.legal_moves:
        start.push(first)
        found.setdefault(start.to_raw()[:8], first)
        start.pop()
    return found


def line_start(puzzle: Puzzle) -> tuple[chesscore.Board, list[chesscore.Move]]:
    """Where the line starts and its moves: from the initial position when the pre-setup position
    is one move after it (a White line, §14.1), else from the pre-setup position. The first legal
    move (in `legal_moves` order) whose position has the same pieces and side to move counts."""
    moves = [puzzle.setup_move, *puzzle.solution]
    position = puzzle.position
    raw = position.to_raw()
    if raw[9] == 0:  # Black to move, as after every first move
        first = _first_moves().get(raw[:8])
        if first is not None:
            return chesscore.Board(), [first, *moves]
    return position.copy(stack=False), moves


def line_san(puzzle: Puzzle) -> str:
    """The line in SAN with move numbers, e.g. `1. e4 c6 2. d4 d5`."""
    start, moves = line_start(puzzle)
    return start.variation_san(moves)


class _ModeRecorder:
    """The store, with the mode written into each `puzzle_shown` (§14.3)."""

    def __init__(self, store: EventStore, mode: OpeningMode) -> None:
        self._store = store
        self._mode = mode

    def record_move(
        self,
        shown_id: int,
        ply: int,
        move: chesscore.Move | str,
        correct: bool,
        *,
        solves: bool = False,
        hint: int | None = None,
        shift_ms: int = 0,
    ) -> Sequence[Event]:
        return self._store.record_move(
            shown_id, ply, move, correct, solves=solves, hint=hint, shift_ms=shift_ms
        )

    def record_puzzle_shown(self, set_id: uuid.UUID, puzzle_index: int) -> Event:
        return self._store.record_puzzle_shown(
            set_id, puzzle_index, data={"mode": self._mode.value}
        )


class OpeningTrainer:
    """Learn and practice one opening (§14.5)."""

    def __init__(
        self,
        store: EventStore,
        cycles: CycleManager,
        puzzle_set: PuzzleSet,
        *,
        mode: OpeningMode | None = None,
        rng: random.Random | None = None,
    ) -> None:
        """`mode` defaults to learn while a line is unlearned, else practice."""
        self._store = store
        self._cycles = cycles
        self.puzzle_set = puzzle_set
        self._rng = rng or random.Random()
        self._last: int | None = None
        if mode is None:
            mode = OpeningMode.LEARN if self.progress().window() else OpeningMode.PRACTICE
        self.mode = mode

    @property
    def set_id(self) -> uuid.UUID:
        return self.puzzle_set.set_id

    @property
    def clock(self) -> Clock:
        return self._store.clock

    @property
    def line_count(self) -> int:
        return len(self.puzzle_set.puzzles)

    def progress(self) -> OpeningProgress:
        return read_progress(self._store, self.set_id, self.line_count)

    def set_mode(self, mode: OpeningMode) -> None:
        self.mode = mode

    def next_index(self) -> int | None:
        """The next line of the mode; `None` in learn mode once every line is learned."""
        if self.mode is OpeningMode.LEARN:
            return self.progress().next_learn()
        self._last = next_practice(
            self.progress(),
            self._last,
            self._cycles.today(),
            self._rng,
            self._cycles.rollover_hour,
        )
        return self._last

    def next_solver(self) -> PuzzleSolver | None:
        index = self.next_index()
        return None if index is None else self.solver_for(index)

    def solver_for(self, index: int) -> PuzzleSolver:
        """A solver for line `index` in the current mode; nothing is recorded until shown."""
        if self._store.active_cycle(self.set_id) is None:  # the hidden run (§14.5)
            self._cycles.start_run(self.set_id, Plan(default_strategy(), self._cycles.today()))
        self._last = index
        recorder = _ModeRecorder(self._store, self.mode)
        return PuzzleSolver(recorder, self.set_id, index, self.puzzle_set.puzzles[index])

    def locate(self, index: int) -> PuzzleLocation:
        return locate(self.puzzle_set, index)
