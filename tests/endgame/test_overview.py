"""The endgame page's data: types by band, trainable roles, scores (SPEC §12.13)."""

import dataclasses

import pytest

from chess_puzzle_trainer.endgames import (
    BANDS,
    EndgameAggregate,
    EndgameEntry,
    EndgameFileError,
    Role,
    bands,
    learned_scores,
    load_catalog,
    load_endgame,
    load_index,
)
from chess_puzzle_trainer.endgames.overview import EndgameType

CATALOG = load_catalog()


def entry(type_id: str, band: str = "E") -> EndgameEntry:
    return EndgameEntry(
        type_id,
        band,
        f"{type_id}.name",
        f"{type_id}.description",
        "8/8/8/4k3/8/8/2Q5/K7 w - - 0 1",
        "x",
    )


def test_the_catalog_lists_every_index_entry_with_the_roles_its_file_holds() -> None:
    index = load_index()
    assert [t.entry for t in CATALOG] == list(index)
    for kind in CATALOG:
        positions = load_endgame(kind.entry)
        assert kind.roles == tuple(r for r in Role if positions.of_role(r))
        assert kind.board.fen() == kind.entry.representative_fen


def test_bands_keep_the_band_order_and_leave_out_empty_ones() -> None:
    types = [EndgameType(entry("x", "A"), (Role.ATTACK,)), EndgameType(entry("y"), (Role.ATTACK,))]
    assert [b.band for b in bands(types)] == ["E", "A"]
    assert [b.band for b in bands(CATALOG)] == [
        b for b in BANDS if any(t.entry.band == b for t in CATALOG)
    ]
    with pytest.raises(EndgameFileError, match="unknown rating band"):
        bands([EndgameType(entry("z", "F"), (Role.ATTACK,))])


def test_a_type_scores_the_mean_of_its_practiced_roles() -> None:
    kind = EndgameType(entry("t"), (Role.ATTACK, Role.DEFEND))
    assert kind.score({}) is None
    assert kind.score({("t", Role.DEFEND): 0.4}) == 0.4
    assert kind.score({("t", Role.ATTACK): 1.0, ("t", Role.DEFEND): 0.4}) == pytest.approx(0.7)
    assert kind.score({("other", Role.ATTACK): 1.0}) is None


def test_a_band_averages_its_practiced_types_only() -> None:
    a = EndgameType(entry("a"), (Role.ATTACK, Role.DEFEND))
    b = EndgameType(entry("b"), (Role.ATTACK,))
    c = EndgameType(entry("c"), (Role.DEFEND,))
    (band,) = bands([a, b, c])
    assert band.average({}) is None
    scores = {("a", Role.ATTACK): 1.0, ("a", Role.DEFEND): 0.5, ("b", Role.ATTACK): 0.6}
    assert band.average(scores) == pytest.approx((0.75 + 0.6) / 2)


def test_only_practiced_aggregates_have_a_score() -> None:
    played = dataclasses.replace(EndgameAggregate("a", Role.ATTACK), attempts=2, learned=0.8)
    assert learned_scores([played, EndgameAggregate("b", Role.DEFEND)]) == {("a", Role.ATTACK): 0.8}


def test_a_damaged_or_missing_bundled_file_fails_the_catalog() -> None:
    def broken(e: EndgameEntry) -> object:
        raise EndgameFileError("checksum mismatch")

    def missing(e: EndgameEntry) -> object:
        raise FileNotFoundError(e.file)

    with pytest.raises(EndgameFileError, match="checksum"):
        load_catalog(endgame=broken)  # type: ignore[arg-type]
    with pytest.raises(EndgameFileError, match="cannot read"):
        load_catalog(endgame=missing)  # type: ignore[arg-type]


def test_a_bad_representative_position_or_an_empty_file_fails_the_catalog() -> None:
    real = CATALOG[0].entry
    bad = dataclasses.replace(real, representative_fen="not a fen")
    with pytest.raises(EndgameFileError, match="representative"):
        load_catalog(index=lambda: [bad])
    empty = dataclasses.replace(load_endgame(real), positions=())
    with pytest.raises(EndgameFileError, match="no position"):
        load_catalog(index=lambda: [real], endgame=lambda e: empty)
