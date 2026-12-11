"""Library search, sorting and letter headers (SPEC §14.9); the opening page's sidebar rows and
where a dragged pinned row drops (§14.4)."""

import uuid

import pytest

from chess_trainer import chesscore
from chess_trainer.openings import (
    CatalogItem,
    CatalogSort,
    GroupHeader,
    LetterHeader,
    Pin,
    SidebarGroup,
    catalog_rows,
    fold,
    initial,
    matches,
    pin_drop_index,
    sidebar_rows,
    sort_items,
)


def item(
    name: str,
    *,
    count: int = 1,
    learn: float = 0.0,
    practice: float = 0.0,
    last: int | None = None,
    side: chesscore.Color | None = chesscore.WHITE,
) -> CatalogItem:
    return CatalogItem(Pin.opening(uuid.uuid4()), name, count, learn, practice, last, side)


def names(rows: object) -> list[str]:
    assert isinstance(rows, tuple | list)
    return [
        r.name
        if isinstance(r, CatalogItem)
        else f"[{r.letter}]"
        if isinstance(r, LetterHeader)
        else f"[{r.group.value}]"
        for r in rows
    ]


@pytest.mark.parametrize(
    ("name", "query", "found"),
    [
        ("Grünfeld Defence", "grunfeld", True),
        ("Grunfeld Defence", "GRÜNFELD", True),
        ("Réti Opening", "reti", True),
        ("Caro-Kann", "o-k", True),
        ("Caro-Kann", "  kann ", True),
        ("Caro-Kann", "", True),
        ("Caro-Kann", "slav", False),
        ("Straße", "strasse", True),
    ],
)
def test_search_ignores_case_and_accents(name: str, query: str, found: bool) -> None:
    assert matches(name, query) is found


def test_fold_and_initial() -> None:
    assert fold("Ångström") == "angstrom"
    assert [initial(n) for n in ("ébauche", " zz", "1. e4", "", "Ølstykke")] == [
        "E",
        "Z",
        "#",
        "#",
        "Ø",
    ]


def test_by_name_has_a_header_before_each_letter_and_others_first() -> None:
    rows = catalog_rows(
        [item("sicilian"), item("Caro"), item("Slav"), item("1. d4 misc"), item("Évans")]
    )
    assert names(rows) == [
        "[#]",
        "1. d4 misc",
        "[C]",
        "Caro",
        "[E]",
        "Évans",
        "[S]",
        "sicilian",
        "Slav",
    ]
    assert rows[0] == LetterHeader("#")


def test_filtering_by_text_and_side() -> None:
    items = [
        item("Grünfeld", side=chesscore.BLACK),
        item("Grob", side=chesscore.WHITE),
        item("Slav", side=chesscore.BLACK),
    ]
    assert names(catalog_rows(items, query="gr")) == ["[G]", "Grob", "Grünfeld"]
    assert names(catalog_rows(items, query="grun")) == ["[G]", "Grünfeld"]
    assert names(catalog_rows(items, side=chesscore.BLACK)) == ["[G]", "Grünfeld", "[S]", "Slav"]
    assert catalog_rows(items, query="xyz") == ()


def test_other_sorts_have_no_headers_and_put_the_largest_first() -> None:
    a = item("A", count=3, learn=0.5, practice=0.0, last=None)
    b = item("B", count=10, learn=1.0, practice=0.5, last=2_000)
    c = item("C", count=3, learn=0.25, practice=0.25, last=5_000)
    items = [c, a, b]
    assert names(catalog_rows(items, sort=CatalogSort.PROGRESS)) == ["B", "A", "C"]
    assert names(sort_items(items, CatalogSort.LAST_TRAINED)) == ["C", "B", "A"]
    assert names(sort_items(items, CatalogSort.COUNT)) == ["B", "A", "C"]  # ties by name


def folder_item(name: str) -> CatalogItem:
    return CatalogItem(Pin.folder(uuid.uuid4()), name, 1)


def test_sidebar_rows_pinned_first_then_folders_then_openings() -> None:
    """§14.4: the pins in their order, then the other folders and the other openings by name;
    no item twice, a header before each group that has an item."""
    ruy, italian, london = item("Ruy"), item("Italian"), item("London")
    caro = item("Caro", side=chesscore.BLACK)
    weekend, blitz = folder_item("Weekend"), folder_item("Blitz")
    holds = {weekend.pin.id: {ruy.pin.id}, blitz.pin.id: {london.pin.id, caro.pin.id}}
    items = [ruy, italian, london, caro, weekend, blitz]
    rows = sidebar_rows(
        items, [london.pin, weekend.pin], side=chesscore.WHITE, reaching=None, folder_openings=holds
    )
    assert names(rows) == [
        "[pinned]",
        "London",
        "Weekend",
        "[folders]",
        "Blitz",
        "[openings]",
        "Italian",
        "Ruy",
    ]
    assert rows[0] == GroupHeader(SidebarGroup.PINNED)
    rows = sidebar_rows(items, [], side=chesscore.WHITE, reaching=None, folder_openings=holds)
    assert names(rows)[:3] == ["[folders]", "Blitz", "Weekend"]  # no pins: no pinned header


def test_sidebar_rows_keep_the_side_and_the_openings_reaching_the_position() -> None:
    ruy, italian = item("Ruy"), item("Italian")
    caro = item("Caro", side=chesscore.BLACK)
    weekend, blitz, black = folder_item("Weekend"), folder_item("Blitz"), folder_item("Black")
    holds = {
        weekend.pin.id: {ruy.pin.id, caro.pin.id},
        blitz.pin.id: {italian.pin.id},
        black.pin.id: {caro.pin.id},
    }
    items = [ruy, italian, caro, weekend, blitz, black]

    def shown(side: chesscore.Color, reaching: set[uuid.UUID] | None) -> list[str]:
        rows = sidebar_rows(items, [], side=side, reaching=reaching, folder_openings=holds)
        return names(rows)

    assert shown(chesscore.WHITE, None) == [
        "[folders]",
        "Blitz",
        "Weekend",
        "[openings]",
        "Italian",
        "Ruy",
    ]
    assert shown(chesscore.BLACK, None) == ["[folders]", "Black", "Weekend", "[openings]", "Caro"]
    assert shown(chesscore.WHITE, {ruy.pin.id, caro.pin.id}) == [
        "[folders]",
        "Weekend",
        "[openings]",
        "Ruy",
    ]
    # Caro reaches the position but is Black's: neither it nor a folder for it is White's
    assert shown(chesscore.WHITE, {caro.pin.id}) == []
    assert shown(chesscore.BLACK, {caro.pin.id}) == [
        "[folders]",
        "Black",
        "Weekend",
        "[openings]",
        "Caro",
    ]
    assert shown(chesscore.WHITE, set()) == []
    empty = folder_item("Empty")  # holds no loaded opening: never shown
    rows = sidebar_rows(
        [empty], [empty.pin], side=chesscore.WHITE, reaching=None, folder_openings={}
    )
    assert rows == ()


PINS = [Pin.opening(uuid.UUID(int=i)) for i in range(5)]


@pytest.mark.parametrize(
    ("moved", "before", "last", "target"),
    [
        (0, 3, 4, 2),  # forward: before the fourth, which is then third of the others
        (3, 1, 4, 1),  # backward
        (1, None, 4, 4),  # after the last
        (4, None, 4, 4),  # the last after itself: stays
        (2, 2, 4, 2),  # before itself: stays
        (2, 3, 4, 2),  # before the next one: stays
        (0, None, 2, 2),  # only 0..2 shown: after the last shown, 2
        (4, 1, 2, 1),  # a pin shown among a filtered few goes next to the one it was dropped by
    ],
)
def test_pin_drop_index(moved: int, before: int | None, last: int, target: int) -> None:
    pin = PINS[moved]
    index = pin_drop_index(PINS, pin, None if before is None else PINS[before], PINS[last])
    assert index == target
    rest = [p for p in PINS if p != pin]
    rest.insert(index, pin)
    if before is not None and before != moved:
        assert rest.index(pin) + 1 == rest.index(PINS[before])  # right before it
    elif before is None and last != moved:
        assert rest.index(pin) == rest.index(PINS[last]) + 1  # right after it
