"""Moves and board queries: UCI in and out, SAN parsing and writing, `variation_san`,
`is_legal`, board equality and copies, piece and attack queries, the board's fields (native DESIGN
§5.5 A6, A7, B10-B13), against `golden/moves.json` and `queries.json`."""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

from chesscore.golden import load, raises, ucis

MOVES: Any = load("moves.json")
QUERIES: Any = load("queries.json")


@pytest.mark.parametrize("case", MOVES["from_uci"], ids=lambda c: repr(c["in"]))
def test_move_from_uci(chess: ModuleType, case: dict[str, Any]) -> None:
    """What `Move.from_uci` accepts (e.g. `k` and `p` promotions, drops, `0000`) and each
    rejection's message (native DESIGN §5.4 row 10; wpset shows them)."""
    if "error" in case:
        raises(case["error"], lambda: chess.Move.from_uci(case["in"]), chess)
        return
    move = chess.Move.from_uci(case["in"])
    assert [move.from_square, move.to_square, move.promotion, move.drop] == case["move"]
    assert (move.uci(), str(move), bool(move)) == (case["uci"], case["str"], case["bool"])
    again = chess.Move.from_uci(move.uci())
    assert again == move and hash(again) == hash(move)


@pytest.mark.parametrize("case", MOVES["constructed"], ids=lambda c: c["uci"])
def test_constructed_moves(chess: ModuleType, case: dict[str, Any]) -> None:
    from_square, to_square, promotion, drop = case["args"]
    move = chess.Move(from_square, to_square, promotion, drop)
    assert (move.uci(), bool(move)) == (case["uci"], case["bool"])
    assert (move == chess.Move.null()) == (case["uci"] == "0000")


def test_the_null_move(chess: ModuleType) -> None:
    null = chess.Move.null()
    assert (null.uci(), bool(null), null.from_square, null.to_square) == ("0000", False, 0, 0)
    assert null == chess.Move.from_uci("0000") and null != chess.Move.from_uci("e2e4")


@pytest.mark.parametrize("case", MOVES["parse_uci"], ids=lambda c: f"{c['uci']} {c['fen']}")
def test_parse_and_push_uci(chess: ModuleType, case: dict[str, Any]) -> None:
    board = chess.Board(case["fen"])
    if "error" in case:
        raises(case["error"], lambda: board.parse_uci(case["uci"]), chess)
        raises(case["error"], lambda: board.push_uci(case["uci"]), chess)
        assert board.fen() == chess.Board(case["fen"]).fen()
        return
    assert board.parse_uci(case["uci"]).uci() == case["move"]
    assert board.push_uci(case["uci"]).uci() == case["move"]
    assert board.fen() == case["after"]


@pytest.mark.parametrize("case", MOVES["parse_san"], ids=lambda c: f"{c['san']!r} {c['fen']}")
def test_parse_and_push_san(chess: ModuleType, case: dict[str, Any]) -> None:
    """What SAN parsing accepts (castling with zeros, a missing `x`, superfluous `+`/`#`,
    promotion without `=`, over-disambiguation, UCI) and each rejection with its exception
    class and message."""
    board = chess.Board(case["fen"])
    if "error" in case:
        raises(case["error"], lambda: board.parse_san(case["san"]), chess)
        raises(case["error"], lambda: board.push_san(case["san"]), chess)
        assert board.fen() == chess.Board(case["fen"]).fen()
        return
    assert board.parse_san(case["san"]).uci() == case["move"]
    assert board.push_san(case["san"]).uci() == case["move"]
    assert board.fen() == case["after"]


@pytest.mark.parametrize("case", MOVES["variations"], ids=lambda c: " ".join(c["moves"]) or "-")
def test_variation_san_and_san_and_push(chess: ModuleType, case: dict[str, Any]) -> None:
    board = chess.Board(case["fen"])
    line = [chess.Move.from_uci(u) for u in case["moves"]]
    if "variation_san_error" in case:
        raises(case["variation_san_error"], lambda: board.variation_san(line), chess)
    else:
        assert board.variation_san(line) == case["variation_san"]
    assert board.fen() == chess.Board(case["fen"]).fen()
    assert [board.san_and_push(m) for m in line] == case["san_and_push"]
    assert board.fen() == case["after"]


@pytest.mark.parametrize("case", MOVES["is_legal"], ids=lambda c: f"{c['uci']} {c['fen']}")
def test_is_legal(chess: ModuleType, case: dict[str, Any]) -> None:
    board = chess.Board(case["fen"])
    move = chess.Move.from_uci(case["uci"])
    assert board.is_legal(move) == case["legal"]
    assert (move in board.legal_moves) == case["legal"]


def pushed(chess: ModuleType, fen: str, moves: list[str]) -> Any:
    board = chess.Board(fen)
    for uci in moves:
        board.push(chess.Move.from_uci(uci))
    return board


@pytest.mark.parametrize("case", MOVES["equality"], ids=lambda c: f"{c['a'][0]} | {c['b'][0]}")
def test_board_equality(chess: ModuleType, case: dict[str, Any]) -> None:
    """`==` ignores the move stack, unclean castling rights, an en passant square nobody can
    take and promoted markers; the clocks count (native DESIGN §5.5 A7)."""
    a, b = pushed(chess, *case["a"]), pushed(chess, *case["b"])
    assert (a == b) == case["equal"]
    assert (b == a) == case["equal"]


@pytest.mark.parametrize("case", MOVES["copies"], ids=lambda c: " ".join(c["moves"]))
def test_copies_and_the_move_stack(chess: ModuleType, case: dict[str, Any]) -> None:
    board = pushed(chess, case["fen"], case["moves"])
    for copy, expected in (
        (board.copy(), case["copy"]),
        (board.copy(stack=False), case["copy_no_stack"]),
    ):
        assert ucis(copy.move_stack) == expected["stack"]
        assert (copy == board) == expected["equal"]
        assert copy.is_repetition(2) == expected["repetition2"]
        assert copy.ply() == expected["ply"]
    assert board.peek().uci() == case["peek"]
    assert [board.pop().uci() for _ in case["moves"]] == case["popped"]
    assert board.fen() == case["after_pops"]


SYMBOLS = "PNBRQKpnbrqk"


@pytest.mark.parametrize("case", QUERIES["positions"], ids=lambda c: c["in"])
def test_queries(chess: ModuleType, case: dict[str, Any]) -> None:
    """Fields (the decoded-set cache's 14 ints), `piece_map` order, `pieces`, `king`, attacks,
    castling-rights queries, `mirror` and `transform` (the pool's orientations)."""
    board = chess.Board(case["in"])
    fields = [
        board.pawns,
        board.knights,
        board.bishops,
        board.rooks,
        board.queens,
        board.kings,
        board.occupied_co[chess.WHITE],
        board.occupied_co[chess.BLACK],
        board.promoted,
        int(board.turn),
        board.castling_rights,
        -1 if board.ep_square is None else board.ep_square,
        board.halfmove_clock,
        board.fullmove_number,
    ]
    assert fields == case["fields"]
    assert board.occupied == case["occupied"]
    assert [[sq, p.symbol()] for sq, p in board.piece_map().items()] == case["piece_map"]
    on = dict(case["piece_map"])
    for square in chess.SQUARES:
        piece = board.piece_at(square)
        assert (None if piece is None else piece.symbol()) == on.get(square)
        expected = None if square not in on else chess.Piece.from_symbol(on[square])
        assert piece == expected
        assert board.piece_type_at(square) == (None if expected is None else expected.piece_type)
        assert board.color_at(square) == (None if expected is None else expected.color)
    for symbol in SYMBOLS:
        piece = chess.Piece.from_symbol(symbol)
        squares = board.pieces(piece.piece_type, piece.color)
        assert list(squares) == case["pieces"][symbol]
        assert len(squares) == len(case["pieces"][symbol])
        mask = board.pieces_mask(piece.piece_type, piece.color)
        assert list(chess.SquareSet(mask)) == case["pieces"][symbol]
    assert [board.king(chess.WHITE), board.king(chess.BLACK)] == case["kings"]
    assert [board.attacks_mask(sq) for sq in chess.SQUARES] == case["attacks"]
    for square in chess.SQUARES:
        assert list(board.attacks(square)) == list(chess.SquareSet(case["attacks"][square]))
    assert [
        board.has_kingside_castling_rights(chess.WHITE),
        board.has_queenside_castling_rights(chess.WHITE),
        board.has_kingside_castling_rights(chess.BLACK),
        board.has_queenside_castling_rights(chess.BLACK),
    ] == case["castling"]
    assert board.mirror().fen(en_passant="fen") == case["mirror"]
    assert board.transform(chess.flip_horizontal).fen(en_passant="fen") == case["flip"]
    flipped = board.mirror().transform(chess.flip_horizontal)
    assert flipped.fen(en_passant="fen") == case["mirror_flip"]
