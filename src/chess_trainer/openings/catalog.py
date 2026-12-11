"""The opening and folder libraries and the opening page's sidebar: search, sorting, headers and
where a dragged pinned row drops. See SPEC.md §14.4 and §14.9.

Pure functions over plain values, so the Qt pages only render what these decide: a library is a
list of `CatalogItem`s (an opening or a folder with its progress), filtered by a search text
(case- and accent-insensitive, "grunfeld" finds "Grünfeld"), by side and sorted; sorted by name
it has a header row before each initial letter. The opening page's sidebar (`sidebar_rows`)
shows the pinned items, the folders and the openings that reach the board's position, under a
header each; a pinned row dropped among the others moves its pin to `pin_drop_index`.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from chess_trainer import chesscore
from chess_trainer.openings.folders import Pin, PinKind
from chess_trainer.stats.streak import Streak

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
    streak: Streak | None = None
    """An opening's practice streak (§14.3); `None` for a folder."""


@dataclass(frozen=True, slots=True)
class LetterHeader:
    """A header row before the names starting with `letter` (sorted by name only)."""

    letter: str


class SidebarGroup(StrEnum):
    PINNED = "pinned"
    FOLDERS = "folders"
    OPENINGS = "openings"


@dataclass(frozen=True, slots=True)
class GroupHeader:
    """A header row before the sidebar's pinned items, folders or openings."""

    group: SidebarGroup


CatalogRow = CatalogItem | LetterHeader | GroupHeader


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


# --- the opening page's sidebar (§14.4) -------------------------------------------------------


def sidebar_rows(
    items: Iterable[CatalogItem],
    pins: Sequence[Pin],
    *,
    side: chesscore.Color,
    reaching: Collection[uuid.UUID] | None,
    folder_openings: Mapping[uuid.UUID, Collection[uuid.UUID]],
) -> tuple[CatalogRow, ...]:
    """The opening page's rows: the openings played as `side` that reach the board's position
    (the set ids in `reaching`; `None` at the initial position, where every opening does) and the
    folders holding such an opening (`folder_openings`: each folder's loaded openings). The
    pinned ones come first in the order of `pins`, then the other folders, then the other
    openings, both by name; a header stands before each group that has an item."""
    items = list(items)
    sides = {i.pin.id: i.side for i in items if i.pin.kind is PinKind.OPENING}

    def applies(set_id: uuid.UUID) -> bool:
        return sides.get(set_id) == side and (reaching is None or set_id in reaching)

    shown = {
        item.pin: item
        for item in items
        if (
            applies(item.pin.id)
            if item.pin.kind is PinKind.OPENING
            else any(applies(i) for i in folder_openings.get(item.pin.id, ()))
        )
    }
    pinned = [shown[pin] for pin in pins if pin in shown]
    rest = sort_items((i for i in shown.values() if i.pin not in pins), CatalogSort.NAME)
    groups = (
        (SidebarGroup.PINNED, pinned),
        (SidebarGroup.FOLDERS, [i for i in rest if i.pin.kind is PinKind.FOLDER]),
        (SidebarGroup.OPENINGS, [i for i in rest if i.pin.kind is PinKind.OPENING]),
    )
    rows: list[CatalogRow] = []
    for group, group_items in groups:
        if group_items:
            rows.append(GroupHeader(group))
            rows.extend(group_items)
    return tuple(rows)


def pin_drop_index(pins: Sequence[Pin], moved: Pin, before: Pin | None, last_shown: Pin) -> int:
    """The index `FolderStore.move_pin` takes (in the pins without `moved`) for the pinned row
    `moved` dropped before the pinned row of `before`, or after the last pinned row shown
    (`last_shown`) when `before` is `None`. The sidebar may show only some of the pins: the pin
    goes next to the one it was dropped by. Its own index if it does not move."""
    own = pins.index(moved)
    others = [p for p in pins if p != moved]
    if before is not None:
        return others.index(before) if before in others else own
    return others.index(last_shown) + 1 if last_shown in others else own
