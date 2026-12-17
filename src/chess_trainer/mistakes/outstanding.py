"""Which puzzles are to be corrected, derived from the mistakes log. See SPEC.md §5.4 *Mistakes*
and §5.5.

Pure functions over `Mistake` rows in log order (`EventStore.mistakes()`). For a set, the rows
before its latest `cleared` row, or the latest one of every set, are ignored; of the rest, each
puzzle's latest `missed` or `corrected` row decides, and `missed` means it is to be corrected.
They come oldest first, by each puzzle's latest `missed` row. An index outside the set (a set
file that has fewer puzzles than the log knows of) is dropped.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping

from chess_trainer.storage import Mistake, MistakeKind


def _fold(rows: Iterable[Mistake], set_id: uuid.UUID | None = None) -> dict[uuid.UUID, list[int]]:
    """Each set's puzzles to correct, oldest first; with `set_id`, that set's alone."""
    sets: dict[uuid.UUID, dict[int, None]] = {}
    """Per set, the puzzles to correct as dict keys: a new `missed` moves one to the end."""
    for row in rows:
        if set_id is not None and row.set_id not in (set_id, None):
            continue
        if row.kind is MistakeKind.CLEARED:
            if row.set_id is None:
                sets.clear()
            else:
                sets.pop(row.set_id, None)
            continue
        assert row.set_id is not None and row.puzzle_index is not None  # `check_values`
        puzzles = sets.setdefault(row.set_id, {})
        puzzles.pop(row.puzzle_index, None)
        if row.kind is MistakeKind.MISSED:
            puzzles[row.puzzle_index] = None
    return {key: list(puzzles) for key, puzzles in sets.items()}


def to_correct(rows: Iterable[Mistake], set_id: uuid.UUID, puzzle_count: int) -> list[int]:
    """The puzzles of set `set_id` (of `puzzle_count` puzzles) to correct, in the order they
    are served: by each one's latest `missed` row, oldest first. `rows` in log order."""
    found = _fold(rows, set_id).get(set_id, [])
    return [index for index in found if index < puzzle_count]


def counts(rows: Iterable[Mistake], puzzle_counts: Mapping[uuid.UUID, int]) -> dict[uuid.UUID, int]:
    """How many puzzles each set of `puzzle_counts` (set id → its puzzle count) has to correct,
    in one pass over `rows` (in log order); 0 for a set without any."""
    found = _fold(rows)
    return {
        key: sum(1 for index in found.get(key, ()) if index < count)
        for key, count in puzzle_counts.items()
    }
