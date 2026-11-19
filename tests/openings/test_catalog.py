"""Library search, sorting, letter headers and the drop index of pinned cards (SPEC §14.9)."""

import uuid

import pytest

from chess_trainer import chesscore
from chess_trainer.openings import (
    Box,
    CatalogItem,
    CatalogSort,
    DropSpot,
    LetterHeader,
    Pin,
    catalog_rows,
    drop_spot,
    fold,
    initial,
    matches,
    pin_move_index,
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
    return [r.name if isinstance(r, CatalogItem) else f"[{r.letter}]" for r in rows]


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


def test_drop_spot_on_one_line() -> None:
    boxes = [Box(0, 0, 100, 200), Box(110, 0, 100, 200), Box(220, 0, 100, 200)]
    assert drop_spot([], 5, 5) is None
    assert drop_spot(boxes, 10, 50, gap=10) == DropSpot(0, -5, 0, 200)
    assert drop_spot(boxes, 60, 50, gap=10) == DropSpot(1, 105, 0, 200)
    assert drop_spot(boxes, 200, 50, gap=10) == DropSpot(2, 215, 0, 200)
    assert drop_spot(boxes, 500, 50, gap=10) == DropSpot(3, 325, 0, 200)


def test_drop_spot_finds_the_line_under_the_cursor() -> None:
    # two cards on the first line, one on the second
    boxes = [Box(0, 0, 100, 200), Box(110, 0, 100, 200), Box(0, 210, 100, 200)]
    assert drop_spot(boxes, 300, 100, gap=10).index == 2  # type: ignore[union-attr]
    assert drop_spot(boxes, 300, 204, gap=10).index == 2  # type: ignore[union-attr]
    assert drop_spot(boxes, 10, 206, gap=10).index == 2  # type: ignore[union-attr]
    assert drop_spot(boxes, 300, 260, gap=10) == DropSpot(3, 105, 210, 200)
    assert drop_spot(boxes, 10, -50, gap=10).index == 0  # type: ignore[union-attr]
    assert drop_spot(boxes, 10, 900, gap=10).index == 2  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("source", "insert", "target"),
    [(0, 0, 0), (0, 1, 0), (0, 2, 1), (0, 3, 2), (2, 0, 0), (2, 2, 2), (2, 3, 2), (1, 0, 0)],
)
def test_pin_move_index(source: int, insert: int, target: int) -> None:
    pins = ["a", "b", "c"]
    moved = pins[source]
    assert pin_move_index(source, insert) == target
    rest = [p for p in pins if p != moved]
    rest.insert(target, moved)
    before = [p for p in pins[:insert] if p != moved]  # dropped before what was at `insert`
    assert rest == [*before, moved, *[p for p in pins[insert:] if p != moved]]
