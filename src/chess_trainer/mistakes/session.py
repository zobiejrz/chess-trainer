"""A Correct mistakes session on the solving page. See SPEC.md §7.5.

`CorrectionPlay` is free play (§7.3) over the puzzles of one set to correct (`to_correct`): a
library set's, or the rated pool's (§17.2). They come in *rounds*: a round serves the list as
the log has it when the round starts, oldest mistake first; a puzzle corrected meanwhile (by a
merge, say) or cleared is skipped. A puzzle failed again stays on the list and comes back in the
next round, never twice in a row while another is left. With nothing left, `next_solver` gives
`None`.

Its solvers judge moves strictly through `DecisionRecorder`, recording no events: at the
decision a perfect solve (no wrong move, hint or Show solution) appends the puzzle's
`corrected` row, and a failure its `missed` row, both of mode `correct` (§5.4 *Mistakes*).
Leaving before the decision records nothing. Nothing else is touched: no cycle, quota,
statistics, daily goal, streak or rating.
"""

from __future__ import annotations

from collections.abc import Callable

from chess_trainer.mistakes.outstanding import to_correct
from chess_trainer.setfile import PuzzleSet
from chess_trainer.solving import Decide, FreePlay, PuzzleSolver
from chess_trainer.storage import EventStore, Mistake, MistakeKind, MistakeMode
from chess_trainer.storage.endgame_attempts import Outcome
from chess_trainer.storage.puzzle_attempts import PuzzleReason


class CorrectionPlay(FreePlay):
    """The puzzles of `puzzle_set` to correct, round after round (§7.5); `rated_pool` marks the
    rated pool's set (§17.2), whose puzzles have no place, About or analysis to show."""

    def __init__(
        self,
        puzzle_set: PuzzleSet,
        store: EventStore,
        *,
        rated_pool: bool = False,
        on_decided: Callable[[Mistake], None] | None = None,
    ) -> None:
        super().__init__(puzzle_set, store.clock)  # its own rows, not free play's
        self.store = store
        self.rated_pool = rated_pool
        self.on_decided = on_decided
        self.decision: Mistake | None = None
        """The row of the latest decided puzzle of this session."""
        self._current: int | None = None
        """The puzzle served last."""

    def outstanding(self) -> list[int]:
        """The set's puzzles to correct now, oldest mistake first (§5.4 *Mistakes*)."""
        return to_correct(self.store.mistakes(), self.set_id, self.count)

    @property
    def remaining(self) -> int:
        """How many puzzles are left to correct, the one on the board included until it is."""
        return len(self.outstanding())

    def next_solver(self) -> PuzzleSolver | None:
        """A solver for the round's next puzzle still to correct, starting a new round after the
        last one; `None` once nothing is left."""
        outstanding = self.outstanding()
        if not outstanding:
            return None
        left = set(outstanding)
        while self._played < len(self._order) and self._order[self._played] not in left:
            self._played += 1  # corrected or cleared since the round started
        if self._played >= len(self._order):
            self._new_round(outstanding)
        index = self._order[self._played]
        self._played += 1
        self._current = index
        return self._serve(index, self._decide_for(index))

    def _new_round(self, outstanding: list[int]) -> None:
        order = list(outstanding)
        if len(order) > 1 and order[0] == self._current:  # never twice in a row
            order[0], order[1] = order[1], order[0]
        self._order = order
        self._played = 0
        self._round += 1

    def _decide_for(self, index: int) -> Decide:
        def decide(outcome: Outcome, _reason: PuzzleReason, _duration_ms: int) -> None:
            success = outcome is Outcome.SUCCESS
            kind = MistakeKind.CORRECTED if success else MistakeKind.MISSED
            self.decision = self.store.record_mistake(kind, self.set_id, index, MistakeMode.CORRECT)
            if self.on_decided is not None:
                self.on_decided(self.decision)

        return decide
