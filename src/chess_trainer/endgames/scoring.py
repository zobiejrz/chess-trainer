"""Endgame statistics: attempt accuracy, the learned score, the aggregates. SPEC.md §12.12.

A leaf module (the storage layer uses it). Only aggregates per (endgame type, role) are kept,
never individual attempts. `apply_attempt` folds one finished position into the aggregate; it is
pure, so the maths is testable without a database, and the store only reads and writes the result.

*Attempt accuracy* is correct moves over every attempted move (retries included) plus the hints:
each hint level revealed counts as a mistake, one more wrong move (§7 rule 9). Time plays no part.
An attempt with nothing to divide by (no move played, no hint) has accuracy 0.

The *learned score* is an exponentially weighted average of the attempt accuracies:
`score + alpha * (accuracy - score)`, started from the first attempt's accuracy. In that form an
attempt as good as the score leaves it exactly unchanged, so attempts that are all perfect (and
hint-free) give exactly 1.0, with no floating-point drift. Failed attempts count with their
accuracy. Nothing here adapts the difficulty of what is offered.

Each device keeps its own aggregate per (type, role); `combine` gives what every reader sees from
the aggregates of all devices (§12.12).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace

from chess_trainer.endgames.codec import Role

LEARNED_ALPHA = 0.3
"""Weight of the latest attempt in the learned score."""


def attempt_accuracy(correct: int, attempted: int, hints_level1: int, hints_level2: int) -> float:
    """`correct / (attempted + level-1 hints + level-2 hints)`, in 0..1; 0 when the denominator
    is 0."""
    if correct < 0 or attempted < correct or hints_level1 < 0 or hints_level2 < 0:
        raise ValueError("inconsistent move or hint counts")
    denominator = attempted + hints_level1 + hints_level2
    return correct / denominator if denominator > 0 else 0.0


def learned_score(previous: float | None, accuracy: float, alpha: float = LEARNED_ALPHA) -> float:
    """The score after an attempt of `accuracy`: the accuracy itself for the first attempt."""
    if previous is None:
        return accuracy
    return previous + alpha * (accuracy - previous)


@dataclass(frozen=True, slots=True)
class Attempt:
    """What one finished position adds; nothing of it is kept besides the sums."""

    completed: bool
    """The goal was met (a failure: the budget ran out, or the user resigned)."""
    correct_moves: int
    attempted_moves: int
    """Every legal move tried, wrong ones and retries included."""
    hints_level1: int
    hints_level2: int
    elapsed_ms: int
    featured: str | None = None
    """Fingerprint of a featured position this attempt completed."""

    @property
    def accuracy(self) -> float:
        return attempt_accuracy(
            self.correct_moves, self.attempted_moves, self.hints_level1, self.hints_level2
        )


@dataclass(frozen=True, slots=True)
class EndgameAggregate:
    type_id: str
    role: Role
    attempts: int = 0
    completed: int = 0
    failed: int = 0
    total_ms: int = 0
    best_ms: int | None = None
    """The fastest completed attempt."""
    correct_moves: int = 0
    attempted_moves: int = 0
    hints_level1: int = 0
    hints_level2: int = 0
    featured_done: tuple[str, ...] = ()
    last_practiced_ms: int = 0
    last_utc_offset_s: int = 0
    learned: float = 0.0
    """The learned score, 0..1 (meaningful once there is an attempt)."""

    @property
    def hints_used(self) -> int:
        return self.hints_level1 + self.hints_level2

    @property
    def accuracy(self) -> float:
        """Accuracy over all attempts together, by the per-attempt formula."""
        return attempt_accuracy(
            self.correct_moves, self.attempted_moves, self.hints_level1, self.hints_level2
        )

    @property
    def average_ms(self) -> int | None:
        return self.total_ms // self.attempts if self.attempts else None


def apply_attempt(
    aggregate: EndgameAggregate,
    attempt: Attempt,
    now_ms: int,
    utc_offset_s: int,
    alpha: float = LEARNED_ALPHA,
    *,
    start: EndgameAggregate | None = None,
) -> EndgameAggregate:
    """The aggregate after `attempt`. The learned score is updated from `start`'s (default:
    `aggregate`'s); the store passes the combined aggregate, so a device carries on from practice
    on the others (§12.12)."""
    base = aggregate if start is None else start
    best = aggregate.best_ms
    if attempt.completed and (best is None or attempt.elapsed_ms < best):
        best = attempt.elapsed_ms
    featured = aggregate.featured_done
    if attempt.completed and attempt.featured is not None and attempt.featured not in featured:
        featured = (*featured, attempt.featured)
    return replace(
        aggregate,
        attempts=aggregate.attempts + 1,
        completed=aggregate.completed + attempt.completed,
        failed=aggregate.failed + (not attempt.completed),
        total_ms=aggregate.total_ms + max(0, attempt.elapsed_ms),
        best_ms=best,
        correct_moves=aggregate.correct_moves + attempt.correct_moves,
        attempted_moves=aggregate.attempted_moves + attempt.attempted_moves,
        hints_level1=aggregate.hints_level1 + attempt.hints_level1,
        hints_level2=aggregate.hints_level2 + attempt.hints_level2,
        featured_done=featured,
        last_practiced_ms=now_ms,
        last_utc_offset_s=utc_offset_s,
        learned=learned_score(base.learned if base.attempts else None, attempt.accuracy, alpha),
    )


def combine(aggregates: Mapping[uuid.UUID, EndgameAggregate]) -> EndgameAggregate:
    """The combined aggregate of one (type, role) from each origin's (§12.12): the counts, times,
    moves and hints summed; the best time the least of the rows'; the completed featured
    positions as a union, origins taken in ascending byte order, each where it first appears; the
    last practice (with its UTC offset) and the learned score from the most recently practised
    row, a tie going to the smaller origin. One origin gives its row unchanged."""
    if not aggregates:
        raise ValueError("nothing to combine")
    rows = [aggregates[origin] for origin in sorted(aggregates, key=lambda o: o.bytes)]
    first = rows[0]
    if any((row.type_id, row.role) != (first.type_id, first.role) for row in rows):
        raise ValueError("only the aggregates of one endgame type and role combine")
    latest = max(rows, key=lambda row: row.last_practiced_ms)  # the first of equals: smallest
    featured: dict[str, None] = {}
    for row in rows:
        featured.update(dict.fromkeys(row.featured_done))
    bests = [row.best_ms for row in rows if row.best_ms is not None]
    return EndgameAggregate(
        type_id=first.type_id,
        role=first.role,
        attempts=sum(row.attempts for row in rows),
        completed=sum(row.completed for row in rows),
        failed=sum(row.failed for row in rows),
        total_ms=sum(row.total_ms for row in rows),
        best_ms=min(bests, default=None),
        correct_moves=sum(row.correct_moves for row in rows),
        attempted_moves=sum(row.attempted_moves for row in rows),
        hints_level1=sum(row.hints_level1 for row in rows),
        hints_level2=sum(row.hints_level2 for row in rows),
        featured_done=tuple(featured),
        last_practiced_ms=latest.last_practiced_ms,
        last_utc_offset_s=latest.last_utc_offset_s,
        learned=latest.learned,
    )
