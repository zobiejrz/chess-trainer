"""Free play: a set's puzzles in random order, recording nothing. See SPEC.md §7.3.

A `FreePlay` holds a puzzle set and a clock but no event store, like a review (§7.1): its
solvers judge moves as in training through `NullRecorder`, so nothing reaches the event log.
The puzzles come in *rounds*: each round is a fresh shuffle of the whole set, so no puzzle comes
twice before every other one has come once, and a new round never starts with the puzzle that
ended the last one.
"""

from __future__ import annotations

import random
import uuid

from chess_trainer.clock import Clock
from chess_trainer.setfile import PuzzleSet
from chess_trainer.solving.review import NullRecorder
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.solving.trainer import PuzzleLocation, locate


class FreePlay:
    """The puzzles of `puzzle_set`, shuffled round after round (§7.3)."""

    def __init__(
        self, puzzle_set: PuzzleSet, clock: Clock, rng: random.Random | None = None
    ) -> None:
        if not puzzle_set.puzzles:
            raise ValueError("a set without puzzles cannot be played")
        self.puzzle_set = puzzle_set
        self.clock = clock
        self._rng = rng or random.Random()
        self._order: list[int] = []
        self._played = 0
        """How many puzzles of the round have been presented."""
        self._round = 0

    @property
    def set_id(self) -> uuid.UUID:
        return self.puzzle_set.set_id

    @property
    def name(self) -> str:
        return self.puzzle_set.name

    @property
    def count(self) -> int:
        return len(self.puzzle_set.puzzles)

    @property
    def round(self) -> int:
        """The current round, from 1; 0 before the first puzzle."""
        return self._round

    @property
    def played(self) -> int:
        """Puzzles presented in the current round, the one on the board included."""
        return self._played

    def next_solver(self) -> PuzzleSolver:
        """A solver for the round's next puzzle, starting a new round after the last one."""
        if self._played >= len(self._order):
            self._shuffle()
        index = self._order[self._played]
        self._played += 1
        return PuzzleSolver(
            NullRecorder(self.clock), self.set_id, index, self.puzzle_set.puzzles[index]
        )

    def locate(self, puzzle_index: int) -> PuzzleLocation:
        return locate(self.puzzle_set, puzzle_index)

    def _shuffle(self) -> None:
        last = self._order[-1] if self._order else None
        order = list(range(self.count))
        self._rng.shuffle(order)
        if len(order) > 1 and order[0] == last:  # never the same puzzle twice in a row
            order[0], order[-1] = order[-1], order[0]
        self._order = order
        self._played = 0
        self._round += 1
