"""A run of rated puzzles (or fixed-rating practice) on the solving page. See SPEC.md §17.3.

`RatedPlay` is free play (§7.3) over the bundled pool, with the next puzzle chosen by
`picker.pick` instead of a shuffle. Its solvers judge moves strictly, as in training, through
`solving.DecisionRecorder`, which stores no events: the first wrong move or hint of a
presentation (or Show solution) decides a failure, a solve without either a success, and that
decision is one `puzzle_attempts` row (§5.4), with a failure's `missed` row of the mistakes log
in the same transaction. Play goes on after a failure until the line is solved; nothing more is
recorded. Leaving before the decision records nothing.

The puzzle rating is Glicko-2 over the rated attempts, as the endgame rating (§12.11), derived
with `endgames.rating` and never stored; so is the rated-puzzle streak (§5.5, `stats.streak`).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from chess_trainer.endgames import rating as glicko
from chess_trainer.rated_puzzles.picker import pick, practice_rating, served, target_rating
from chess_trainer.rated_puzzles.pool import Pool
from chess_trainer.solving.free_play import FreePlay
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.stats.streak import Streak, rated_streak
from chess_trainer.storage import EventStore
from chess_trainer.storage.endgame_attempts import Mode, Outcome
from chess_trainer.storage.puzzle_attempts import (
    MAX_RATING,
    PuzzleAttempt,
    PuzzleAttemptResult,
    PuzzleReason,
)


def puzzle_rating(attempts: Sequence[PuzzleAttempt], now_ms: int | None = None) -> glicko.Rating:
    """The user's puzzle rating after `attempts` (in log order); with `now_ms`, grown by the
    idle time since the last rated one (§17.5)."""
    return glicko.current(glicko.history(attempts), now_ms)


@dataclass(frozen=True, slots=True)
class Decision:
    """A decided attempt, and the rating before and after it (equal in practice)."""

    attempt: PuzzleAttempt
    before: glicko.Rating
    after: glicko.Rating

    @property
    def change(self) -> int:
        """The shown rating's change (0 in practice)."""
        return self.after.shown - self.before.shown


class RatedPlay(FreePlay):
    """Rated puzzles in `mode` (Normal, Hard, Harder), or practice at `practice_at`."""

    def __init__(
        self,
        pool: Pool,
        store: EventStore,
        mode: Mode,
        *,
        practice_at: int | None = None,
        rng: random.Random | None = None,
        on_decided: Callable[[Decision], None] | None = None,
    ) -> None:
        if (mode is Mode.PRACTICE) != (practice_at is not None):
            raise ValueError("practice, and only practice, takes a rating")
        if mode not in (Mode.NORMAL, Mode.HARD, Mode.HARDER, Mode.PRACTICE):
            raise ValueError(f"no rated puzzles in mode {mode.value}")
        super().__init__(pool.puzzle_set, store.clock, rng)  # its own rows write `missed`
        self.pool = pool
        self.store = store
        self.mode = mode
        self.practice_at = None if practice_at is None else practice_rating(practice_at)
        self.on_decided = on_decided
        self.decision: Decision | None = None
        """The latest decided attempt of this run."""
        self._current: int | None = None

    @property
    def rated(self) -> bool:
        return self.mode is not Mode.PRACTICE

    def rating(self) -> glicko.Rating:
        """The user's puzzle rating now, as the next rated attempt plays it."""
        return puzzle_rating(self.store.puzzle_attempts(), self.clock.now().ts_ms)

    def streak(self) -> Streak:
        """The rated-puzzle streak over every rated attempt (§5.5); practice does not count."""
        return rated_streak(self.store.puzzle_attempts())

    def next_solver(self) -> PuzzleSolver:
        attempts = self.store.puzzle_attempts()
        rating = puzzle_rating(attempts, self.clock.now().ts_ms)
        if self.practice_at is not None:
            target, user_rating = self.practice_at, self.practice_at
        else:
            user_rating = min(MAX_RATING, max(0, rating.shown))  # no clamp to Maia's range
            target = target_rating(self.mode, user_rating)
        index = pick(
            self.pool.ratings,
            served(attempts, self.set_id),
            target,
            self._rng,
            exclude=self._current,
        )
        assert index is not None  # the pool is never empty (Pool.of)
        self._current = index
        self._played += 1
        puzzle_rating_ = self.pool.ratings[index]

        def decide(outcome: Outcome, reason: PuzzleReason, duration_ms: int) -> None:
            before = puzzle_rating(self.store.puzzle_attempts(), self.clock.now().ts_ms)
            attempt = self.store.record_puzzle_attempt(
                PuzzleAttemptResult(
                    pool_id=self.set_id,
                    puzzle_index=index,
                    mode=self.mode,
                    outcome=outcome,
                    reason=reason,
                    puzzle_rating=puzzle_rating_,
                    user_rating=user_rating,
                    duration_ms=duration_ms,
                )
            )
            after = puzzle_rating(self.store.puzzle_attempts()) if attempt.rated else before
            self.decision = Decision(attempt, before, after)
            if self.on_decided is not None:
                self.on_decided(self.decision)

        return self._serve(index, decide)
