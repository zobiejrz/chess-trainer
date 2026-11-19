import dataclasses
import uuid
from functools import partial

import pytest

from chess_trainer import chesscore
from chess_trainer.setbuild.assemble import (
    RatingTier,
    assemble_set,
    parse_rating_tiers,
    rating_tier_index,
)
from chess_trainer.setbuild.source import SourcePuzzle
from chess_trainer.setfile import Puzzle, Section, normalize_board

SET_ID = uuid.UUID(int=1)
PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    (chesscore.Move.from_uci("e7e5"),),
)


def item(ref: str, rating: int | None = None, group: str = "g") -> SourcePuzzle:
    return SourcePuzzle(dataclasses.replace(PUZZLE, rating=rating), ref, group)


def test_parse_rating_tiers() -> None:
    assert parse_rating_tiers("Easy:1500, Intermediate:2000,Advanced") == [
        RatingTier("Easy", 1500),
        RatingTier("Intermediate", 2000),
        RatingTier("Advanced", None),
    ]
    assert parse_rating_tiers("All") == [RatingTier("All", None)]


@pytest.mark.parametrize(
    "spec",
    ["Easy:1500,Hard:2000", "Easy,Hard", "Easy:2000,Mid:1500,Hard", ":1500,Hard", "Easy:x,Hard"],
)
def test_parse_rating_tiers_rejects(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_rating_tiers(spec)


def test_rating_tiers_group_stably_and_drop_empty_tiers() -> None:
    tiers = parse_rating_tiers("Easy:1500,Mid:2000,Hard")
    items = [item("a", 1800), item("b", 1400), item("c", 2500), item("d", 1499)]
    pset = assemble_set(
        items,
        set_id=SET_ID,
        name="S",
        tiers=[t.label for t in tiers],
        tier_of=partial(rating_tier_index, tiers),
    )
    assert pset.tiers == ("Easy", "Mid", "Hard")
    assert pset.sections == (Section("Easy", 0, 2), Section("Mid", 1, 1), Section("Hard", 2, 1))

    pset = assemble_set(
        [item("b", 1400), item("c", 2500)],
        set_id=SET_ID,
        name="S",
        tiers=[t.label for t in tiers],
        tier_of=partial(rating_tier_index, tiers),
    )
    assert pset.tiers == ("Easy", "Hard")
    assert pset.sections == (Section("Easy", 0, 1), Section("Hard", 1, 1))


def test_missing_rating_is_an_error() -> None:
    with pytest.raises(ValueError, match="no rating"):
        rating_tier_index(parse_rating_tiers("A:1,B"), item("x"))


def test_section_size_chunks_each_tier() -> None:
    pset = assemble_set(
        [item(str(i)) for i in range(5)], set_id=SET_ID, name="S", tiers=["T"], section_size=2
    )
    assert pset.sections == (Section("T 1", 0, 2), Section("T 2", 0, 2), Section("T 3", 0, 1))


def test_sections_follow_group_runs() -> None:
    items = [item("1", group="A"), item("2", group="A"), item("3", group="B"), item("4", group="A")]
    pset = assemble_set(items, set_id=SET_ID, name="S", tiers=["T"])
    assert pset.sections == (Section("A", 0, 2), Section("B", 0, 1), Section("A", 0, 1))
    pset = assemble_set(items[:2], set_id=SET_ID, name="S", tiers=["T"], metadata={"k": "v"})
    assert pset.sections == (Section("T", 0, 2),)
    assert pset.metadata == {"k": "v"}
