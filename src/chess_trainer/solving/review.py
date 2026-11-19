"""Review: replaying one puzzle without recording anything. See SPEC.md §7.1.

A `ReviewSession` holds a puzzle set and a clock but no event store, so nothing it does can
reach the event log: no events, hence no statistics, quota, cycle or daily-goal change. Its
solvers judge moves exactly as in training (§7 rules 3-6) through `NullRecorder`, which hands
back events that are never stored.
"""

from __future__ import annotations

import itertools
import uuid

from chess_trainer import chesscore
from chess_trainer.clock import Clock, Instant
from chess_trainer.setfile import Puzzle, PuzzleSet
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.solving.trainer import PuzzleLocation, locate
from chess_trainer.storage import Event, EventType

REVIEW_CYCLE = 0
"""The cycle of a review's unstored events; real cycles start at 1."""


class NullRecorder:
    """A `SolveRecorder` that stores nothing: each call returns the event it would have
    written, timed by `clock`, with a private id."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._ids = itertools.count(1)
        self._shown: dict[int, Event] = {}

    def record_puzzle_shown(self, set_id: uuid.UUID, puzzle_index: int) -> Event:
        event = Event(
            next(self._ids),
            EventType.PUZZLE_SHOWN,
            self.clock.now(),
            set_id,
            REVIEW_CYCLE,
            puzzle_index=puzzle_index,
        )
        self._shown[event.id] = event
        return event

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
    ) -> tuple[Event, ...]:
        shown = self._shown[shown_id]
        now = self.clock.now()
        at = Instant(now.ts_ms - shift_ms, now.utc_offset_s)
        uci = move if isinstance(move, str) else move.uci()
        events = [
            Event(
                next(self._ids),
                EventType.MOVE_ATTEMPTED,
                at,
                shown.set_id,
                REVIEW_CYCLE,
                ply=ply,
                move_uci=uci,
                correct=correct,
                puzzle_index=shown.puzzle_index,
                shown_id=shown_id,
                data=None if hint is None else {"hint": hint},
            )
        ]
        if solves:
            events.append(
                Event(
                    next(self._ids),
                    EventType.PUZZLE_SOLVED,
                    at,
                    shown.set_id,
                    REVIEW_CYCLE,
                    puzzle_index=shown.puzzle_index,
                    shown_id=shown_id,
                )
            )
        return tuple(events)


class ReviewSession:
    """Read-only replays of puzzle `puzzle_index` of `puzzle_set` (§7.1)."""

    def __init__(self, puzzle_set: PuzzleSet, puzzle_index: int, clock: Clock) -> None:
        if isinstance(puzzle_index, bool) or not 0 <= puzzle_index < len(puzzle_set.puzzles):
            raise IndexError(f"puzzle index {puzzle_index!r} out of range")
        self.puzzle_set = puzzle_set
        self.puzzle_index = puzzle_index
        self.clock = clock

    @property
    def set_id(self) -> uuid.UUID:
        return self.puzzle_set.set_id

    @property
    def puzzle(self) -> Puzzle:
        return self.puzzle_set.puzzles[self.puzzle_index]

    def new_solver(self) -> PuzzleSolver:
        """A fresh presentation from the pre-setup position (replay from the start)."""
        return PuzzleSolver(NullRecorder(self.clock), self.set_id, self.puzzle_index, self.puzzle)

    def locate(self) -> PuzzleLocation:
        return locate(self.puzzle_set, self.puzzle_index)
