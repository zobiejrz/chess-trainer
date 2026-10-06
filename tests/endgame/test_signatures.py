"""Tablebase signatures: conditions on what the tablebases say about a position."""

from typing import Any

import chess
import pytest

from chess_puzzle_trainer.tablebase import TablebaseService
from endgames.material import parse_material, slots_of
from endgames.predicates import PredicateError, TablebasePredicate, build_predicate


def signature(material: str, **spec: Any) -> TablebasePredicate:
    built = build_predicate(spec, slots_of(parse_material(material)))
    assert isinstance(built, TablebasePredicate)
    return built


def holds(material: str, fen: str, tb: TablebaseService, /, **spec: Any) -> bool:
    """Does the signature `spec` hold for the user (`task`, White unless given) in `fen`?"""
    task: bool = spec.pop("task", True)
    return signature(material, **spec).check(chess.Board(fen), tb, task)


# White to move, only Kf5 wins; and a position where only the pawn push a4 wins.
ONLY_KING = "8/5k2/8/8/1P3K2/8/8/8 w - - 0 1"
ONLY_PAWN = "8/6k1/8/8/6K1/8/P7/8 w - - 0 1"


def test_result_flips_with_side_to_move(tb: TablebaseService) -> None:
    flip = {"name": "result_flips_with_side_to_move"}
    # Kings in direct opposition, White to move only draws; with Black to move White wins.
    assert holds("KPvK", "8/8/8/4k3/8/4K3/4P3/8 w - - 0 1", tb, **flip)
    assert holds("KPvK", "8/8/8/4k3/8/4K3/4P3/8 b - - 0 1", tb, **flip)
    assert not holds("KPvK", "4k3/8/4K3/4P3/8/8/8/8 w - - 0 1", tb, **flip)  # won either way


def test_preserving_moves_counts_the_users_best_moves(tb: TablebaseService) -> None:
    only_one = {"name": "preserving_moves", "min": 1, "max": 1}
    two_moves = "8/4K3/8/8/8/8/4P3/4k3 w - - 0 1"  # e3 and e4 both win
    assert holds("KPvK", ONLY_KING, tb, **only_one)
    assert not holds("KPvK", two_moves, tb, **only_one)
    assert holds("KPvK", two_moves, tb, name="preserving_moves", min=2, max=2)
    assert not holds("KPvK", ONLY_KING, tb, name="preserving_moves", min=2)
    assert not holds("KPvK", ONLY_KING.replace(" w ", " b "), tb, **only_one)  # not the user's turn


def test_result_moves_counts_moves_with_a_result(tb: TablebaseService) -> None:
    stalemating = "k7/8/1K6/8/8/8/8/2Q5 w - - 0 1"  # Qc7 stalemates, mates exist too
    assert holds("KQvK", stalemating, tb, name="result_moves", result="draw", min=1)
    assert holds("KQvK", stalemating, tb, name="result_moves", result="win", min=1)
    assert not holds("KQvK", stalemating, tb, name="result_moves", result="loss", min=1)


def test_preserving_moves_by_names_the_pieces_that_may_win(tb: TablebaseService) -> None:
    king_only = {"name": "preserving_moves_by", "pieces": ["king"]}
    assert holds("KPvK", ONLY_KING, tb, **king_only)
    assert not holds("KPvK", ONLY_PAWN, tb, **king_only)
    assert holds("KPvK", ONLY_PAWN, tb, name="preserving_moves_by", pieces=["pawn"])


def test_preserving_moves_take_opposition(tb: TablebaseService) -> None:
    direct = {"name": "preserving_moves_take_opposition", "kind": "direct"}
    assert holds("KPvK", ONLY_KING, tb, **direct)  # Kf5 faces Kf7
    assert not holds("KPvK", ONLY_PAWN, tb, **direct)


def test_the_straight_approach_fails_on_a_shared_rank(tb: TablebaseService) -> None:
    straight = {"name": "straight_approach_fails"}
    assert holds("KPvK", "8/8/8/8/8/8/K2kP3/8 w - - 0 1", tb, **straight)
    assert not holds("KPvK", ONLY_KING, tb, **straight)  # the kings do not share a rank


def test_opposition_is_a_mistake_when_every_opposition_move_throws_the_win(
    tb: TablebaseService,
) -> None:
    mistake = {"name": "opposition_is_a_mistake"}
    assert holds("KPvK", "K7/8/3k4/1P6/8/8/8/8 w - - 0 1", tb, **mistake)
    assert not holds("KPvK", ONLY_KING, tb, **mistake)  # Kf5 takes the opposition and wins


def test_triangulation_needs_a_king_triangle_that_returns_with_the_move_passed(
    tb: TablebaseService,
) -> None:
    triangle = {"name": "triangulation"}
    assert holds("KPvK", "4k3/8/4K3/1P6/8/8/8/8 w - - 0 1", tb, **triangle)
    assert not holds("KPvK", ONLY_PAWN, tb, **triangle)  # the win is a pawn push, not a triangle
    assert not holds(
        "KPvK", "4k3/8/4K3/1P6/8/8/8/8 b - - 0 1", tb, **triangle
    )  # not the user's turn


def test_the_reti_signature_wants_only_diagonal_king_steps(tb: TablebaseService) -> None:
    diagonal = {"name": "preserving_moves_diagonal_king"}
    # Black draws only with the diagonal king step that serves both pawn races.
    assert holds("KPvKP", "8/3K4/p5P1/4k3/8/8/8/8 b - - 0 1", tb, task=False, **diagonal)
    assert not holds("KPvK", ONLY_KING, tb, **diagonal)  # Kf5 is a straight step


def test_bad_signature_parameters_are_rejected() -> None:
    slots = slots_of(parse_material("KPvK"))
    for spec in (
        {"name": "preserving_moves_by", "pieces": ["dragon"]},
        {"name": "preserving_moves_by", "pieces": []},
        {"name": "preserving_moves_take_opposition", "kind": "sideways"},
        {"name": "triangulation", "n": 3},
        {"name": "preserving_moves_diagonal_king", "pieces": ["king"]},
    ):
        with pytest.raises(PredicateError):
            build_predicate(spec, slots)
