"""Streaks: puzzles solved in a row, the current one and the best. See SPEC.md §5.5 *Streak*.

The streaks of the log are derived from it and never stored, so Erase data, deleting a run, a
restore, a merge and Undo re-derive them:

- the **training streak** of a set, over its effective log (§5.4), every cycle and run in log
  order: a wrong move (a hint included, §7 rule 9) breaks it; the first solve of a puzzle in a
  cycle extends it if the puzzle is first-try correct in that cycle (judged over the whole
  cycle, so another device's mistake in a merged log denies it too); a later solve of a puzzle
  already missed or solved in the cycle does neither;
- the **rated-puzzle streak** and the **rated-endgame streak**, over the rated attempts
  (§17.3, §12.10) in log order: a success extends it, a failure breaks it; practice attempts
  (and an endgame's retries) do neither (`rated_streak`);
- an opening's streak, over its practice attempts (§14.3), is derived in `openings.training`.

A Pure Endgames card keeps a streak in memory only, from when it is opened (§12.19): its view
steps a `Streak` with `then`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from chess_trainer.storage import EventStore


@dataclass(frozen=True, slots=True)
class Streak:
    """Hits in a row: the current streak, the best one, and the best that ended before the
    current one began."""

    current: int = 0
    """Hits since the last miss."""
    best: int = 0
    """The longest run of hits, the current one included."""
    previous_best: int = 0
    """The longest run of hits that ended (with a miss) before the current one began."""

    @property
    def new_best(self) -> bool:
        """The current streak beats every earlier one, and there was an earlier one: neither a
        first-ever streak nor a tie is a new best."""
        return self.current > self.previous_best >= 1

    def then(self, hit: bool) -> Streak:
        """The streak after one more outcome: `True` a hit, `False` a miss."""
        if hit:
            return Streak(self.current + 1, max(self.best, self.current + 1), self.previous_best)
        return Streak(0, self.best, max(self.previous_best, self.current))


def streak_of(outcomes: Iterable[bool]) -> Streak:
    """The streak after `outcomes` in order: `True` a hit, `False` a miss."""
    streak = Streak()
    for hit in outcomes:
        streak = streak.then(hit)
    return streak


def _training_outcomes(rows: list[tuple[int, int, bool]]) -> Iterable[bool]:
    """Hits and misses of `EventStore.solves_and_mistakes` rows, in their order."""
    missed = {(cycle, index) for cycle, index, solved in rows if not solved}
    solved: set[tuple[int, int]] = set()
    for cycle, index, is_solve in rows:
        if not is_solve:
            yield False
        elif (cycle, index) not in solved:
            solved.add((cycle, index))
            if (cycle, index) not in missed:
                yield True


def training_streak(store: EventStore, set_id: uuid.UUID) -> Streak:
    """The set's training streak over every cycle and run of its effective log (§5.5)."""
    return streak_of(_training_outcomes(store.solves_and_mistakes(set_id)))


class RatedAttempt(Protocol):
    """A decided rated-puzzle or endgame attempt (`PuzzleAttempt`, `EndgameAttempt`)."""

    @property
    def rated(self) -> bool: ...

    @property
    def success(self) -> bool: ...


def rated_streak(attempts: Iterable[RatedAttempt]) -> Streak:
    """The rated-puzzle or rated-endgame streak over `attempts` in log order: only rated ones
    count (§5.5)."""
    return streak_of(attempt.success for attempt in attempts if attempt.rated)
