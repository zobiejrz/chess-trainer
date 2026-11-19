"""Names, constants, square functions, bitboard tables and `Status` (native DESIGN §5.5 A4, B10,
G21), against `golden/names.json`."""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

from chesscore.golden import load, raises

NAMES: Any = load("names.json")


def test_colors_and_piece_types(chess: ModuleType) -> None:
    colors = NAMES["colors"]
    assert (chess.WHITE, chess.BLACK, list(chess.COLORS)) == (
        colors["WHITE"],
        colors["BLACK"],
        colors["COLORS"],
    )
    types = NAMES["piece_types"]
    assert list(chess.PIECE_TYPES) == types["PIECE_TYPES"]
    assert {name: getattr(chess, name) for name in types["names"]} == types["names"]
    assert [chess.piece_name(t) for t in chess.PIECE_TYPES] == types["piece_name"]
    assert [chess.piece_symbol(t) for t in chess.PIECE_TYPES] == types["piece_symbol"]
    assert list(chess.FILE_NAMES) == NAMES["FILE_NAMES"]
    assert list(chess.RANK_NAMES) == NAMES["RANK_NAMES"]
    starting: str = chess.STARTING_FEN
    assert starting == NAMES["STARTING_FEN"]


def test_squares(chess: ModuleType) -> None:
    squares = NAMES["squares"]
    assert list(chess.SQUARES) == squares["SQUARES"]
    assert {name: getattr(chess, name) for name in squares["constants"]} == squares["constants"]
    assert [chess.square_name(s) for s in chess.SQUARES] == squares["square_name"]
    assert [chess.square_file(s) for s in chess.SQUARES] == squares["square_file"]
    assert [chess.square_rank(s) for s in chess.SQUARES] == squares["square_rank"]
    assert [[chess.square(f, r) for r in range(8)] for f in range(8)] == squares["square"]
    distances = [
        "".join(str(chess.square_distance(a, b)) for b in chess.SQUARES) for a in chess.SQUARES
    ]
    assert distances == squares["distance"]


@pytest.mark.parametrize("case", NAMES["parse_square"], ids=lambda c: repr(c["in"]))
def test_parse_square(chess: ModuleType, case: dict[str, Any]) -> None:
    if "error" in case:
        raises(case["error"], lambda: chess.parse_square(case["in"]), chess)
    else:
        assert chess.parse_square(case["in"]) == case["square"]


@pytest.mark.parametrize("case", NAMES["pieces"], ids=lambda c: repr(c["in"]))
def test_pieces(chess: ModuleType, case: dict[str, Any]) -> None:
    if "error" in case:
        raises(case["error"], lambda: chess.Piece.from_symbol(case["in"]), chess)
        return
    piece = chess.Piece.from_symbol(case["in"])
    assert (piece.piece_type, piece.color, piece.symbol()) == (
        case["piece_type"],
        case["color"],
        case["symbol"],
    )
    same = chess.Piece(case["piece_type"], case["color"])
    assert piece == same and hash(piece) == hash(same)
    assert piece != chess.Piece(case["piece_type"], not case["color"])


def test_status_names_values_and_repr(chess: ModuleType) -> None:
    """The names, values and repr reach the UI (native DESIGN §5.4 row 13)."""
    status = NAMES["status"]
    assert [[m.name, m.value] for m in chess.Status] == status["members"]
    assert int(chess.STATUS_VALID) == status["STATUS_VALID"]
    for case in status["repr"]:
        value = chess.Status(case["value"])
        assert repr(value) == case["repr"]
        assert [str(flag.name) for flag in value] == case["flags"]


def test_bitboards_and_attack_tables(chess: ModuleType) -> None:
    bitboards = NAMES["bitboards"]
    for name in ("BB_EMPTY", "BB_RANK_1", "BB_RANK_8", "BB_A1", "BB_H1"):
        assert getattr(chess, name) == bitboards[name], name
    assert list(chess.BB_SQUARES) == bitboards["BB_SQUARES"]
    assert list(chess.BB_KNIGHT_ATTACKS) == bitboards["BB_KNIGHT_ATTACKS"]
    assert list(chess.BB_KING_ATTACKS) == bitboards["BB_KING_ATTACKS"]
    assert [list(chess.BB_PAWN_ATTACKS[c]) for c in (0, 1)] == bitboards["BB_PAWN_ATTACKS"]


def test_empty_board_rays(chess: ModuleType) -> None:
    """The app reads `BB_DIAG/RANK/FILE_ATTACKS[square][0]` only (`solving/premove.py`); card 05
    may offer another API for these rays (native DESIGN §9.4) and point this test at it."""
    rays = NAMES["bitboards"]["empty_board_rays"]
    assert [chess.BB_DIAG_ATTACKS[s][0] for s in chess.SQUARES] == rays["diag"]
    assert [chess.BB_RANK_ATTACKS[s][0] for s in chess.SQUARES] == rays["rank"]
    assert [chess.BB_FILE_ATTACKS[s][0] for s in chess.SQUARES] == rays["file"]


@pytest.mark.parametrize("case", NAMES["masks"], ids=lambda c: hex(c["mask"]))
def test_masks(chess: ModuleType, case: dict[str, Any]) -> None:
    mask = case["mask"]
    assert chess.popcount(mask) == case["popcount"]
    assert list(chess.scan_forward(mask)) == case["scan_forward"]
    assert list(chess.SquareSet(mask)) == case["square_set"]
    assert len(chess.SquareSet(mask)) == case["len"]
    assert chess.flip_horizontal(mask) == case["flip_horizontal"]
