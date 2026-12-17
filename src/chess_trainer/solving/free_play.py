"""Free play: a set's puzzles in random order, recording no events. See SPEC.md §7.3.

A `FreePlay` holds a puzzle set and a clock, like a review (§7.1), and optionally the event
store, for its mistakes only: its solvers judge moves as in training through a
`DecisionRecorder`, so no event reaches the log, and a failure (the first wrong move or hint of
a presentation, or Show solution: `forfeit`) appends the puzzle's `missed` row of mode
`free_play` (§5.4 *Mistakes*); a success records nothing. The puzzles come in *rounds*: each
round is a fresh shuffle of the whole set, so no puzzle comes twice before every other one has
come once, and a new round never starts with the puzzle that ended the last one.
"""

from __future__ import annotations

import random
import uuid

from chess_trainer.clock import Clock
from chess_trainer.setfile import PuzzleSet
from chess_trainer.solving.decision import Decide, DecisionRecorder
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.solving.trainer import PuzzleLocation, locate
from chess_trainer.storage import EventStore, MistakeKind, MistakeMode
from chess_trainer.storage.endgame_attempts import Outcome
from chess_trainer.storage.puzzle_attempts import PuzzleReason


class FreePlay:
    """The puzzles of `puzzle_set`, shuffled round after round (§7.3); with `store`, each
    failure is a mistake to correct (§5.4 *Mistakes*)."""

    def __init__(
        self,
        puzzle_set: PuzzleSet,
        clock: Clock,
        rng: random.Random | None = None,
        *,
        store: EventStore | None = None,
    ) -> None:
        if not puzzle_set.puzzles:
            raise ValueError("a set without puzzles cannot be played")
        self.puzzle_set = puzzle_set
        self.clock = clock
        self._store = store
        self._rng = rng or random.Random()
        self._order: list[int] = []
        self._played = 0
        """How many puzzles of the round have been presented."""
        self._round = 0
        self._recorder: DecisionRecorder | None = None
        """The recorder of the puzzle on the board."""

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

    def next_solver(self) -> PuzzleSolver | None:
        """A solver for the round's next puzzle, starting a new round after the last one. Free
        play never ends; `None` is for a session that does (Correct mistakes, §7.5)."""
        if self._played >= len(self._order):
            self._shuffle()
        index = self._order[self._played]
        self._played += 1
        return self._serve(index, self._decide_for(index))

    def forfeit(self, elapsed_ms: int = 0) -> None:
        """Show solution on the puzzle on the board: it fails if not decided yet, also when its
        setup move is still to come (§7.3, §17.3); `elapsed_ms` is the solver's time so far."""
        if self._recorder is not None:
            self._recorder.forfeit(elapsed_ms)

    def locate(self, puzzle_index: int) -> PuzzleLocation:
        return locate(self.puzzle_set, puzzle_index)

    def _serve(self, index: int, decide: Decide) -> PuzzleSolver:
        """A solver for puzzle `index` whose decision calls `decide`."""
        self._recorder = DecisionRecorder(self.clock, decide)
        return PuzzleSolver(self._recorder, self.set_id, index, self.puzzle_set.puzzles[index])

    def _decide_for(self, index: int) -> Decide:
        def decide(outcome: Outcome, _reason: PuzzleReason, _duration_ms: int) -> None:
            if outcome is Outcome.FAILURE and self._store is not None:
                self._store.record_mistake(
                    MistakeKind.MISSED, self.set_id, index, MistakeMode.FREE_PLAY
                )

        return decide

    def _shuffle(self) -> None:
        last = self._order[-1] if self._order else None
        order = list(range(self.count))
        self._rng.shuffle(order)
        if len(order) > 1 and order[0] == last:  # never the same puzzle twice in a row
            order[0], order[-1] = order[-1], order[0]
        self._order = order
        self._played = 0
        self._round += 1
