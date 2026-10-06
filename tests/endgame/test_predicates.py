"""The placement predicate vocabulary (scripts/endgames/predicates.py)."""

from typing import Any

import chess
import pytest

from endgames.material import parse_material, slots_of
from endgames.predicates import (
    Placement,
    Predicate,
    PredicateError,
    build_predicate,
    relative_rank,
)

S = chess.parse_square


def predicate(material: str, **spec: Any) -> Predicate:
    built = build_predicate(spec, slots_of(parse_material(material)))
    assert isinstance(built, Predicate)
    return built


def place(turn: chess.Color = chess.WHITE, task: chess.Color = chess.WHITE, **squares: str):  # type: ignore[no-untyped-def]
    return Placement({slot: S(sq) for slot, sq in squares.items()}, turn, task)


def test_slots_name_twins_and_single_pieces() -> None:
    assert sorted(slots_of(parse_material("KBBvK"))) == ["bK", "wB1", "wB2", "wK"]
    assert sorted(slots_of(parse_material("KRPvKR"))) == ["bK", "bR", "wK", "wP", "wR"]


@pytest.mark.parametrize("text", ["KQ", "KRvKRR+", "KQQQQvK", "KXvK"])
def test_material_must_be_syzygy_notation_of_at_most_five_pieces(text: str) -> None:
    with pytest.raises(ValueError):
        parse_material(text)


def test_material_letters_are_normalised() -> None:
    assert parse_material("KPRvKB").text == "KRPvKB"


def test_relative_rank_counts_from_the_owner() -> None:
    assert relative_rank(chess.WHITE, S("e2")) == 2
    assert relative_rank(chess.BLACK, S("e7")) == 2
    assert relative_rank(chess.BLACK, S("e1")) == 8


@pytest.mark.parametrize(
    ("side", "turn", "expected"),
    [
        ("task", chess.WHITE, True),
        ("task", chess.BLACK, False),
        ("opponent", chess.BLACK, True),
        ("white", chess.WHITE, True),
        ("black", chess.WHITE, False),
    ],
)
def test_side_to_move(side: str, turn: chess.Color, expected: bool) -> None:
    p = predicate("KPvK", name="side_to_move", side=side)
    assert p.test(place(turn=turn, wK="e1", bK="e8", wP="a2")) is expected


def test_pawn_on_rank_tests_and_narrows_the_domain() -> None:
    p = predicate("KPvK", name="pawn_on_rank", min=4, max=5)
    assert p.test(place(wK="a1", bK="h8", wP="c4"))
    assert not p.test(place(wK="a1", bK="h8", wP="c6"))
    assert {chess.square_rank(s) for s in p.restrict["wP"]} == {3, 4}


def test_pawn_on_rank_counts_black_pawns_from_their_side() -> None:
    p = predicate("KvKP", name="pawn_on_rank", piece="bP", rank=3)
    assert p.test(place(wK="a1", bK="h8", bP="c6"))
    assert {chess.square_rank(s) for s in p.restrict["bP"]} == {5}


@pytest.mark.parametrize(
    ("kind", "square", "expected"),
    [
        ("rook", "a4", True),
        ("rook", "h5", True),
        ("rook", "b4", False),
        ("not_rook", "b4", True),
        ("not_rook", "a4", False),
    ],
)
def test_pawn_file(kind: str, square: str, expected: bool) -> None:
    p = predicate("KPvK", name="pawn_file", kind=kind)
    assert p.test(place(wK="e1", bK="e8", wP=square)) is expected


@pytest.mark.parametrize(
    ("distant", "white_king", "expected"),
    [
        (False, "e4", True),  # e4 / e6: one square between
        (False, "e3", False),  # three between
        (True, "e3", True),
        (True, "e2", True),  # five between
        (True, "e4", False),
        (False, "d4", False),  # different file
    ],
)
def test_kings_in_opposition_on_a_file(distant: bool, white_king: str, expected: bool) -> None:
    p = predicate("KPvK", name="kings_in_opposition", distant=distant)
    black_king = {"e4": "e6", "d4": "e6", "e3": "e7", "e2": "e8"}[white_king]
    assert p.test(place(wK=white_king, bK=black_king, wP="a2")) is expected


def test_kings_in_opposition_on_a_rank() -> None:
    p = predicate("KPvK", name="kings_in_opposition", axis="rank")
    assert p.test(place(wK="b4", bK="d4", wP="a2"))
    assert not p.test(place(wK="b4", bK="b6", wP="a2"))


@pytest.mark.parametrize(
    ("pawn", "king", "turn", "inside"),
    [
        ("e5", "a8", chess.WHITE, False),  # 3 steps; the king is 4 from e8
        ("e5", "a8", chess.BLACK, False),
        ("e5", "b8", chess.WHITE, False),  # 3 from e8: caught only if the king moves first
        ("e5", "b8", chess.BLACK, True),
        ("e2", "a8", chess.BLACK, True),  # the double step makes it 5 steps, not 6
        ("e2", "b8", chess.WHITE, True),
    ],
)
def test_king_in_square_of_pawn(pawn: str, king: str, turn: chess.Color, inside: bool) -> None:
    placement = place(turn=turn, wK="h1", bK=king, wP=pawn)
    assert predicate("KPvK", name="king_in_square_of_pawn", inside=True).test(placement) is inside
    assert (
        predicate("KPvK", name="king_in_square_of_pawn", inside=False).test(placement) is not inside
    )


def test_defending_king_cut_off_by_the_rook() -> None:
    p = predicate("KRPvKR", name="defending_king_cut_off", files=1)
    cut = place(wK="g8", wP="g7", wR="f1", bK="d7", bR="a2")
    assert p.test(cut)
    assert not p.test(place(wK="g8", wP="g7", wR="c1", bK="d7", bR="a2"))  # rook behind the king
    assert not p.test(place(wK="g8", wP="g7", wR="g1", bK="d7", bR="a2"))  # rook on the pawn file
    assert predicate("KRPvKR", name="defending_king_cut_off", files=2).test(cut)  # d to f
    assert not predicate("KRPvKR", name="defending_king_cut_off", files=3).test(cut)


def test_rook_on_rank_uses_the_owners_ranks() -> None:
    p = predicate("KRPvKR", name="rook_on_rank", side="black", rank=3)
    assert p.test(place(wK="e1", bK="e8", wP="a2", wR="h1", bR="a6"))
    assert not p.test(place(wK="e1", bK="e8", wP="a2", wR="h1", bR="a3"))
    assert {chess.square_rank(s) for s in p.restrict["bR"]} == {5}


@pytest.mark.parametrize(
    ("op", "n", "expected"),
    [
        ("<", 3, True),
        ("<=", 2, True),
        ("==", 2, True),
        ("!=", 2, False),
        (">=", 3, False),
        (">", 1, True),
    ],
)
def test_king_distance_compares_any_two_pieces(op: str, n: int, expected: bool) -> None:
    p = predicate("KRvK", name="king_distance", a="wR", b="bK", op=op, n=n)
    assert p.test(place(wK="a1", wR="a8", bK="c6")) is expected  # a8 to c6: distance 2


@pytest.mark.parametrize(
    ("relation", "second", "expected"),
    [
        ("opposite", "c1", False),
        ("opposite", "d1", True),
        ("same", "c1", True),
    ],
)
def test_bishop_colors(relation: str, second: str, expected: bool) -> None:
    p = predicate("KBBvK", name="bishop_colors", a="wB1", b="wB2", relation=relation)
    assert p.test(place(wK="e1", bK="e8", wB1="a1", wB2=second)) is expected  # a1 is dark, c1 dark


@pytest.mark.parametrize(
    "spec",
    [
        {"name": "no_such_predicate"},
        {"name": "pawn_on_rank", "min": 1, "max": 4},
        {"name": "pawn_on_rank", "min": 2, "max": 4, "extra": 1},
        {"name": "pawn_on_rank", "min": 2},
        {"name": "pawn_on_rank", "piece": "wK", "rank": 4},
        {"name": "king_distance", "a": "wX", "b": "bK", "op": "<", "n": 2},
        {"name": "king_distance", "a": "wK", "b": "bK", "op": "~", "n": 2},
        {"name": "rook_on_rank", "side": "white", "rank": 3},
        {"name": "side_to_move", "side": "nobody"},
    ],
)
def test_bad_constraints_are_rejected_with_a_clear_error(spec: dict[str, Any]) -> None:
    with pytest.raises(PredicateError):
        build_predicate(spec, slots_of(parse_material("KPvK")))


# --- the rest of the vocabulary --------------------------------------------------------------


def test_piece_on_rank_takes_any_piece_and_narrows_the_domain() -> None:
    p = predicate("KPvK", name="piece_on_rank", piece="bK", min=1, max=2)
    assert p.test(place(wK="a1", bK="e8", wP="a2"))  # Black's 1st rank
    assert p.test(place(wK="a1", bK="e7", wP="a2"))
    assert not p.test(place(wK="a1", bK="e6", wP="a2"))
    assert {chess.square_rank(s) for s in p.restrict["bK"]} == {6, 7}


@pytest.mark.parametrize(
    ("kind", "square", "expected"),
    [
        ("outside", "b3", True),
        ("outside", "g3", True),
        ("outside", "c3", False),
    ],
)
def test_pawn_file_outside(kind: str, square: str, expected: bool) -> None:
    p = predicate("KPvK", name="pawn_file", kind=kind)
    assert p.test(place(wK="e1", bK="e8", wP=square)) is expected


def test_pawn_file_by_letters_and_piece_on_file() -> None:
    p = predicate("KPvK", name="pawn_file", files="bdeg")
    assert {chess.square_file(s) for s in p.restrict["wP"]} == {1, 3, 4, 6}
    q = predicate("KPvK", name="piece_on_file", piece="wK", files="cdef")
    assert q.test(place(wK="d1", bK="e8", wP="a2"))
    assert not q.test(place(wK="b1", bK="e8", wP="a2"))


def test_on_edge_and_near_corner() -> None:
    edge = predicate("KPvK", name="on_edge", piece="bK")
    assert edge.test(place(wK="e1", bK="h5", wP="a2"))
    assert not edge.test(place(wK="e1", bK="e5", wP="a2"))
    inner = predicate("KPvK", name="on_edge", piece="bK", edge=False)
    assert inner.test(place(wK="e1", bK="e5", wP="a2"))
    corner = predicate("KPvK", name="near_corner", piece="bK", n=1)
    assert {chess.square_name(s) for s in corner.restrict["bK"]} == {
        "a1",
        "b1",
        "a2",
        "b2",
        "g1",
        "h1",
        "g2",
        "h2",
        "a7",
        "b7",
        "a8",
        "b8",
        "g7",
        "h7",
        "g8",
        "h8",
    }


def test_file_and_rank_distance_and_rank_diff() -> None:
    squares: dict[str, Any] = {"wK": "a1", "bK": "d6", "wP": "a2"}
    assert predicate("KPvK", name="file_distance", a="wK", b="bK", op="==", n=3).test(
        place(**squares)
    )
    assert predicate("KPvK", name="rank_distance", a="wK", b="bK", op="==", n=5).test(
        place(**squares)
    )
    up = predicate("KPvK", name="rank_diff", a="bK", b="wK", op=">", n=4)
    assert up.test(place(**squares))
    assert predicate("KPvK", name="rank_diff", a="wK", b="bK", op=">", n=-6).test(place(**squares))
    assert not predicate("KPvK", name="rank_diff", a="wK", b="bK", op=">", n=-5).test(
        place(**squares)
    )
    assert predicate("KPvK", name="rank_diff", a="wK", b="bK", op="==", n=-5).test(place(**squares))


def test_closer_compares_two_distances() -> None:
    p = predicate("KPvK", name="closer", a="bK", b="wP", c="wK", d="wP")
    assert p.test(place(wK="h1", bK="b4", wP="a2"))
    assert not p.test(place(wK="b1", bK="h8", wP="a2"))
    assert not p.test(place(wK="c3", bK="c1", wP="a2"))  # equal is not closer


def test_promotion_distance_counts_to_the_queening_square() -> None:
    p = predicate("KQvKP", name="promotion_distance", piece="bK", pawn="bP", op="<=", n=1)
    assert p.test(place(wK="h8", wQ="h1", bP="b2", bK="a1"))  # b2 queens on b1
    assert not p.test(place(wK="h8", wQ="h1", bP="b2", bK="d1"))
    white = predicate("KPvK", name="promotion_distance", piece="bK", pawn="wP", op="==", n=0)
    assert white.test(place(wK="a1", wP="e5", bK="e8"))


@pytest.mark.parametrize(
    ("axis", "gaps", "white", "black", "expected"),
    [
        ("file", [2], "e3", "e6", True),
        ("file", [1], "e3", "e6", False),
        ("rank", [1, 3], "b4", "f4", True),
        ("rank", [1, 3], "b4", "e4", False),
        ("diagonal", [1], "c3", "e5", True),
        ("diagonal", [1], "c3", "f5", False),
        ("file_or_rank", [1], "b4", "d4", True),
    ],
)
def test_kings_facing(axis: str, gaps: list[int], white: str, black: str, expected: bool) -> None:
    p = predicate("KPvK", name="kings_facing", axis=axis, gaps=gaps)
    assert p.test(place(wK=white, bK=black, wP="a2")) is expected


def test_distant_opposition_on_a_rank_or_file() -> None:
    p = predicate("KPvK", name="kings_in_opposition", distant=True, axis="file_or_rank")
    assert p.test(place(wK="b4", bK="f4", wP="a2"))
    assert p.test(place(wK="e2", bK="e6", wP="a2"))
    assert not p.test(place(wK="e2", bK="f6", wP="a2"))


def test_square_colors_and_bishop_color_vs_promotion() -> None:
    same = predicate("KBPvKB", name="square_colors", a="wP", b="bB", relation="same")
    assert same.test(place(wK="e1", bK="e8", wP="a2", wB="c1", bB="b1"))  # a2 and b1 are light
    assert not same.test(place(wK="e1", bK="e8", wP="a2", wB="b1", bB="c1"))
    wrong = predicate(
        "KBPvK", name="bishop_color_vs_promotion", bishop="wB", pawn="wP", relation="opposite"
    )
    # the queening square a8 is light; c1 is dark, b1 is light
    assert wrong.test(place(wK="e1", bK="e8", wP="a2", wB="c1"))
    assert not wrong.test(place(wK="e1", bK="e8", wP="a2", wB="b1"))


def test_doubled_pawns_blocked_pawns_and_the_square_in_front() -> None:
    doubled = predicate("KPPvK", name="pawns_same_file", front="wP2", rear="wP1")
    assert doubled.test(place(wK="e1", bK="e8", wP1="c2", wP2="c4"))
    assert not doubled.test(place(wK="e1", bK="e8", wP1="c4", wP2="c2"))
    assert not doubled.test(place(wK="e1", bK="e8", wP1="c2", wP2="d4"))
    blocked = predicate("KPvKP", name="pawns_blocked")
    assert blocked.test(place(wK="e1", bK="e8", wP="d4", bP="d5"))
    assert not blocked.test(place(wK="e1", bK="e8", wP="d4", bP="d6"))
    assert not blocked.test(place(wK="e1", bK="e8", wP="d5", bP="d4"))
    front = predicate("KRPvK", name="piece_in_front_of_pawn", piece="wR", pawn="wP")
    assert front.test(place(wK="e1", bK="a1", wP="b7", wR="b8"))
    assert not front.test(place(wK="e1", bK="a1", wP="b7", wR="c8"))
    behind = predicate("KPvKR", name="piece_in_front_of_pawn", piece="bR", pawn="wP")
    assert behind.test(place(wK="e1", bK="a1", wP="b4", bR="b5"))


def test_combinators() -> None:
    either = predicate(
        "KPvK",
        name="any_of",
        of=[
            {"name": "king_distance", "a": "wK", "b": "bK", "op": "<=", "n": 2},
            {"name": "rank_diff", "a": "wK", "b": "wP", "op": "<", "n": 0},
        ],
    )
    assert either.test(place(wK="e4", bK="e6", wP="a2"))
    assert either.test(place(wK="e1", bK="h8", wP="a5"))
    assert not either.test(place(wK="e4", bK="h8", wP="a2"))
    neither = predicate("KPvK", name="none_of", of=[{"name": "on_edge", "piece": "bK"}])
    assert neither.test(place(wK="e1", bK="e5", wP="a2"))
    assert not neither.test(place(wK="e1", bK="h5", wP="a2"))


def test_signatures_are_not_placement_predicates() -> None:
    slots = slots_of(parse_material("KPvK"))
    flips = build_predicate({"name": "result_flips_with_side_to_move"}, slots)
    assert not isinstance(flips, Predicate)
    with pytest.raises(PredicateError, match="signatures"):
        build_predicate({"name": "any_of", "of": [{"name": "preserving_moves"}]}, slots)
    for spec in (
        {"name": "result_moves", "result": "tie"},
        {"name": "preserving_moves", "min": 3, "max": 1},
    ):
        with pytest.raises(PredicateError):
            build_predicate(spec, slots)
