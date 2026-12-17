"""One decision per presentation, recording no events. See SPEC.md §7.3, §7.5 and §17.3.

Free play (§7.3), rated puzzles (§17.3) and Correct mistakes (§7.5) judge moves strictly, as in
training, but write no events. What they record follows from one *decision* per presentation:
the first wrong move or hint decides a failure, Show solution too (`forfeit`), and solving the
line without any of these a success. `DecisionRecorder` is the solvers' recorder for that: it
hands back unstored events, as `NullRecorder` does, and calls `decide` once, at the decision.
Play goes on after a failure until the line is solved or shown; nothing more is decided.
Leaving before the decision decides nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from chess_trainer import chesscore
from chess_trainer.clock import Clock
from chess_trainer.solving.review import NullRecorder
from chess_trainer.storage import Event
from chess_trainer.storage.endgame_attempts import Outcome
from chess_trainer.storage.puzzle_attempts import PuzzleReason

type Decide = Callable[[Outcome, PuzzleReason, int], None]
"""Called once at the decision: the outcome, its reason and the time from the setup move to it
(ms, pauses left out)."""


class DecisionRecorder(NullRecorder):
    """A solver's recorder for one presentation: no events, one `decide` at the decision."""

    def __init__(self, clock: Clock, decide: Decide) -> None:
        super().__init__(clock)
        self._decide = decide
        self._shown_ms: int | None = None
        self._forfeit_pending = False
        self.decided = False

    def forfeit(self, elapsed_ms: int) -> None:
        """The solution is shown before the decision: a failure, as a hint, timed `elapsed_ms`
        (the solver's time, pauses left out). Before the puzzle is shown (its setup move still
        to come) the failure is decided as it is shown, timed 0."""
        if self.decided:
            return
        if self._shown_ms is None:
            self._forfeit_pending = True
            return
        self.decided = True
        self._decide(Outcome.FAILURE, PuzzleReason.HINT, max(0, elapsed_ms))

    def record_puzzle_shown(self, set_id: uuid.UUID, puzzle_index: int) -> Event:
        event = super().record_puzzle_shown(set_id, puzzle_index)
        self._shown_ms = event.at.ts_ms
        if self._forfeit_pending and not self.decided:
            self.decided = True
            self._decide(Outcome.FAILURE, PuzzleReason.HINT, 0)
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
        events = super().record_move(
            shown_id, ply, move, correct, solves=solves, hint=hint, shift_ms=shift_ms
        )
        if not self.decided and (solves or not correct):
            self.decided = True
            duration = max(0, events[-1].at.ts_ms - (self._shown_ms or events[-1].at.ts_ms))
            if correct:
                self._decide(Outcome.SUCCESS, PuzzleReason.SOLVED, duration)
            else:
                reason = PuzzleReason.MISTAKE if hint is None else PuzzleReason.HINT
                self._decide(Outcome.FAILURE, reason, duration)
        return events
