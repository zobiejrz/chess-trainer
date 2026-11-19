"""The opening and folder libraries and the pinned cards: search, sorting, letter headers and
where a dragged card drops. See SPEC.md §14.9.

Pure functions over plain values, so the Qt pages only render what these decide: a library is a
list of `CatalogItem`s (an opening or a folder with its progress), filtered by a search text
(case- and accent-insensitive, "grunfeld" finds "Grünfeld"), by side and sorted; sorted by name
it has a header row before each initial letter. Reordering the pinned cards by drag and drop
asks `drop_spot` for the insertion index under the cursor (cards flow left to right in lines)
and `pin_move_index` turns it into the index `FolderStore.move_pin` takes.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from chess_trainer import chesscore
from chess_trainer.openings.folders import Pin

OTHER_LETTER = "#"
"""The header of names that do not start with a letter."""


class CatalogSort(StrEnum):
    NAME = "name"
    """Alphabetical, under letter headers."""
    PROGRESS = "progress"
    """Learn plus practice progress, largest first."""
    LAST_TRAINED = "last_trained"
    """Most recently trained first; never trained last."""
    COUNT = "count"
    """Most lines (an opening) or loaded openings (a folder) first."""


@dataclass(frozen=True, slots=True)
class CatalogItem:
    """An opening or a folder as a library row shows it."""

    pin: Pin
    """What it is (its kind and id), and what pinning it pins."""
    name: str
    count: int
    """An opening's lines, a folder's loaded openings."""
    learn: float = 0.0
    practice: float = 0.0
    last_trained_ms: int | None = None
    """When it was last trained (epoch ms); `None` if never."""
    side: chesscore.Color | None = None
    """The side the user plays an opening as; `None` for a folder."""


@dataclass(frozen=True, slots=True)
class LetterHeader:
    """A header row before the names starting with `letter` (sorted by name only)."""

    letter: str


CatalogRow = CatalogItem | LetterHeader


def fold(text: str) -> str:
    """`text` without accents and case-folded: "Grünfeld" → "grunfeld"."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def matches(name: str, query: str) -> bool:
    """Whether the search text `query` is part of `name`, ignoring case, accents and the white
    space around it; an empty query matches every name."""
    wanted = fold(query.strip())
    return wanted in fold(name)


def initial(name: str) -> str:
    """The letter header a name sorts under: its first letter, folded and upper-cased, or
    `OTHER_LETTER` if it does not start with a letter."""
    folded = fold(name.strip())
    return folded[0].upper() if folded and folded[0].isalpha() else OTHER_LETTER


def _name_key(item: CatalogItem) -> tuple[bool, str, str, str]:
    letter = initial(item.name)
    return (letter != OTHER_LETTER, letter, fold(item.name), str(item.pin.id))


def sort_items(items: Iterable[CatalogItem], sort: CatalogSort) -> list[CatalogItem]:
    """`items` in the order of `sort`; ties (and `NAME`) alphabetically, names that do not
    start with a letter first."""
    ordered = sorted(items, key=_name_key)
    if sort is CatalogSort.PROGRESS:
        ordered.sort(key=lambda i: -(i.learn + i.practice))
    elif sort is CatalogSort.LAST_TRAINED:
        ordered.sort(key=lambda i: (i.last_trained_ms is None, -(i.last_trained_ms or 0)))
    elif sort is CatalogSort.COUNT:
        ordered.sort(key=lambda i: -i.count)
    return ordered


def catalog_rows(
    items: Iterable[CatalogItem],
    *,
    query: str = "",
    sort: CatalogSort = CatalogSort.NAME,
    side: chesscore.Color | None = None,
) -> tuple[CatalogRow, ...]:
    """The library's rows: the items whose name matches `query` (and played as `side`, unless
    `None`), sorted; sorted by name, a `LetterHeader` comes before each letter's first item."""
    shown = [
        item for item in items if matches(item.name, query) and (side is None or item.side == side)
    ]
    rows: list[CatalogRow] = []
    letter: str | None = None
    for item in sort_items(shown, sort):
        if sort is CatalogSort.NAME and initial(item.name) != letter:
            letter = initial(item.name)
            rows.append(LetterHeader(letter))
        rows.append(item)
    return tuple(rows)


# --- dropping a dragged pinned card ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Box:
    """A card's place on the page (top-left corner and size)."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class DropSpot:
    """Where a dropped card goes: before the card at `index` (`len(boxes)`: after the last),
    and the drop marker, a vertical line centred on `x` from `y` down `height`."""

    index: int
    x: float
    y: float
    height: float


def _lines(boxes: Sequence[Box]) -> list[list[int]]:
    """The cards' indexes line by line: a card on the same top as the one before shares its
    line (the cards flow left to right and wrap)."""
    lines: list[list[int]] = []
    for index, box in enumerate(boxes):
        if lines and boxes[lines[-1][0]].y == box.y:
            lines[-1].append(index)
        else:
            lines.append([index])
    return lines


def drop_spot(boxes: Sequence[Box], x: float, y: float, gap: float = 0.0) -> DropSpot | None:
    """Where a card dropped at `(x, y)` goes among the cards at `boxes` (in order, `gap` apart):
    on the line under the cursor (the nearest one above or below them), before the first card
    whose middle is right of the cursor, else after the line's last card. `None` without
    cards."""
    if not boxes:
        return None
    lines = _lines(boxes)
    chosen = lines[-1]
    for line in lines[:-1]:
        bottom = max(boxes[i].y + boxes[i].height for i in line)
        if y < bottom + gap / 2:
            chosen = line
            break
    top = boxes[chosen[0]].y
    height = max(boxes[i].height for i in chosen)
    for index in chosen:
        box = boxes[index]
        if x < box.x + box.width / 2:
            return DropSpot(index, box.x - gap / 2, top, height)
    last = boxes[chosen[-1]]
    return DropSpot(chosen[-1] + 1, last.x + last.width + gap / 2, top, height)


def pin_move_index(source: int, insert: int) -> int:
    """The index `FolderStore.move_pin` takes (in the pins without the moved one) for the pin
    at `source` dropped before the pin at `insert` (`len(pins)`: after the last)."""
    return insert - 1 if insert > source else insert
