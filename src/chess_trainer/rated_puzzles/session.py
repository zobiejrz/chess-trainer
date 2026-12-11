"""A run of rated puzzles (or fixed-rating practice) on the solving page. See SPEC.md §17.3.

`RatedPlay` is free play (§7.3) over the bundled pool, with the next puzzle chosen by
`picker.pick` instead of a shuffle. Its solvers judge moves strictly, as in training, through
`AttemptRecorder`, which stores no events: the first wrong move or hint of a presentation
decides a failure, a solve without either a success, and that decision is one
`puzzle_attempts` row (§5.4). Play goes on after a failure until the line is solved; nothing
more is recorded. Leaving before the decision records nothing.

The puzzle rating is Glicko-2 over the rated attempts, as the endgame rating (§12.11), derived
with `endgames.rating` and never stored; so is the rated-puzzle streak (§5.5, `stats.streak`).
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.clock import Clock
from chess_trainer.endgames import rating as glicko
from chess_trainer.rated_puzzles.picker import pick, practice_rating, served, target_rating
from chess_trainer.rated_puzzles.pool import Pool
from chess_trainer.solving.free_play import FreePlay
from chess_trainer.solving.review import NullRecorder
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.stats.streak import Streak, rated_streak
from chess_trainer.storage import Event, EventStore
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


class AttemptRecorder(NullRecorder):
    """A solver's recorder for one rated puzzle: no events, one attempt row at the decision."""

    def __init__(self, clock: Clock, decide: Callable[[Outcome, PuzzleReason, int], None]) -> None:
        super().__init__(clock)
        self._decide = decide
        self._shown_ms: int | None = None
        self._forfeit_pending = False
        self.decided = False

    def forfeit(self, elapsed_ms: int) -> None:
        """The solution is shown before the decision: a failure, as a hint (§17.3), timed
        `elapsed_ms` (the solver's time, pauses left out). Before the puzzle is shown (its setup
        move still to come) the failure is decided as it is shown, timed 0."""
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
        super().__init__(pool.puzzle_set, store.clock, rng)
        self.pool = pool
        self.store = store
        self.mode = mode
        self.practice_at = None if practice_at is None else practice_rating(practice_at)
        self.on_decided = on_decided
        self.decision: Decision | None = None
        """The latest decided attempt of this run."""
        self._current: int | None = None
        self._recorder: AttemptRecorder | None = None

    @property
    def rated(self) -> bool:
        return self.mode is not Mode.PRACTICE

    def forfeit(self, elapsed_ms: int = 0) -> None:
        """Show solution on the puzzle on the board: it fails if not decided yet, also when its
        setup move is still to come (§17.3); `elapsed_ms` is the solver's time so far."""
        if self._recorder is not None:
            self._recorder.forfeit(elapsed_ms)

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
        puzzle = self.pool.puzzle(index)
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

        self._recorder = AttemptRecorder(self.clock, decide)
        return PuzzleSolver(self._recorder, self.set_id, index, puzzle)
