"""The rows of the endgame statistics page: grouped by band, sortable. See SPEC.md §12.12, §8.

Qt-free. The aggregates come from the store (`EventStore.endgame_stats`), the endgame types'
names and bands from the index; an aggregate whose type is not in the index any more (the
catalog changed) is kept, under no band, with its id as its name.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum

from chess_puzzle_trainer.endgames import BANDS, EndgameAggregate, EndgameEntry, Role


class EndgameColumn(Enum):
    """What the table can be sorted by."""

    NAME = "name"
    ROLE = "role"
    ATTEMPTS = "attempts"
    COMPLETED = "completed"
    FAILED = "failed"
    ACCURACY = "accuracy"
    LEARNED = "learned"
    AVERAGE_TIME = "average_time"
    BEST_TIME = "best_time"
    HINTS = "hints"
    FEATURED = "featured"
    LAST = "last"


@dataclass(frozen=True, slots=True)
class EndgameRow:
    aggregate: EndgameAggregate
    name_key: str | None
    """The `tr()` key of the endgame type's name; `None` if the type is unknown."""
    band: str | None
    catalog_position: int
    """Where the type is in the index, for a stable order."""

    @property
    def type_id(self) -> str:
        return self.aggregate.type_id

    @property
    def role(self) -> Role:
        return self.aggregate.role


@dataclass(frozen=True, slots=True)
class BandGroup:
    band: str | None
    rows: tuple[EndgameRow, ...]


def build_rows(
    aggregates: Iterable[EndgameAggregate], entries: Sequence[EndgameEntry]
) -> list[EndgameRow]:
    by_id = {entry.id: (position, entry) for position, entry in enumerate(entries)}
    rows = []
    for aggregate in aggregates:
        known = by_id.get(aggregate.type_id)
        if known is None:
            rows.append(EndgameRow(aggregate, None, None, len(entries)))
        else:
            position, entry = known
            rows.append(EndgameRow(aggregate, entry.name_key, entry.band, position))
    return rows


def _key(
    column: EndgameColumn, name: Callable[[EndgameRow], str]
) -> Callable[[EndgameRow], object]:
    """The value rows are ordered by; missing times sort as the slowest."""

    def key(row: EndgameRow) -> object:
        a = row.aggregate
        match column:
            case EndgameColumn.NAME:
                return name(row).casefold()
            case EndgameColumn.ROLE:
                return a.role.value
            case EndgameColumn.ATTEMPTS:
                return a.attempts
            case EndgameColumn.COMPLETED:
                return a.completed
            case EndgameColumn.FAILED:
                return a.failed
            case EndgameColumn.ACCURACY:
                return a.accuracy
            case EndgameColumn.LEARNED:
                return a.learned
            case EndgameColumn.AVERAGE_TIME:
                return a.average_ms if a.average_ms is not None else float("inf")
            case EndgameColumn.BEST_TIME:
                return a.best_ms if a.best_ms is not None else float("inf")
            case EndgameColumn.HINTS:
                return a.hints_used
            case EndgameColumn.FEATURED:
                return len(a.featured_done)
            case EndgameColumn.LAST:
                return a.last_practiced_ms
        raise AssertionError(column)

    return key


def group_by_band(
    rows: Iterable[EndgameRow],
    column: EndgameColumn = EndgameColumn.LEARNED,
    *,
    descending: bool = False,
    name: Callable[[EndgameRow], str] = lambda row: row.type_id,
) -> list[BandGroup]:
    """The rows in band order (unrated first, unknown types last), each band sorted by `column`.

    Ties keep catalog order, then attack before defend; `name` gives a row's display name for
    sorting by it. Bands without a row are left out.
    """
    key = _key(column, name)
    groups = []
    for band in (*BANDS, None):
        in_band = [r for r in rows if r.band == band]
        if not in_band:
            continue
        in_band.sort(key=lambda r: (r.catalog_position, r.role.value))  # the stable base order
        in_band.sort(key=key, reverse=descending)  # type: ignore[arg-type]
        groups.append(BandGroup(band, tuple(in_band)))
    return groups
