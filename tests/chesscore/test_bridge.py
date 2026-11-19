"""The temporary python-chess ↔ native adapters (native DESIGN §9.3): boards and moves survive
the round trip both ways, the root position exactly and the move stack with it, so repetition
history survives. Over card 02's fixture positions and lines (`golden/`). Card 11 deletes this
file with the bridge."""

from __future__ import annotations

import io
from typing import Any

import chess
import chess.pgn
import pytest

from chess_trainer import _chess_bridge as bridge
from chess_trainer import chesscore
from chesscore.golden import load

FEN: Any = load("fen.json")
EDGE: Any = load("edge.json")
QUERIES: Any = load("queries.json")
MOVES: Any = load("moves.json")

ACCEPTED = [case["in"] for case in FEN["cases"] if "error" not in case]
POSITIONS = [*ACCEPTED, *(case["in"] for case in QUERIES["positions"])]
LINES = [(s["name"], s["start"], s["moves"]) for s in EDGE["scenarios"] if s["moves"]]
LINES += [(" ".join(c["moves"]), c["fen"], c["moves"]) for c in MOVES["variations"] if c["moves"]]


def raw(board: chess.Board) -> tuple[int, ...]:
    """The 14 integers of a python-chess board, as `chesscore.Board.from_raw` takes them."""
    return (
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
    )


def python_chess_line(fen: str | None, moves: list[str]) -> chess.Board:
    board = chess.Board(fen)
    for uci in moves:
        board.push(chess.Move.from_uci(uci))
    return board


def native_line(fen: str | None, moves: list[str]) -> chesscore.Board:
    board = chesscore.Board(fen)
    for uci in moves:
        board.push(chesscore.Move.from_uci(uci))
    return board


def assert_same(native: chesscore.Board, board: chess.Board) -> None:
    """The same position, move stack and history."""
    assert native.to_raw() == raw(board)
    assert native.fen(en_passant="fen") == board.fen(en_passant="fen")
    assert [m.uci() for m in native.move_stack] == [m.uci() for m in board.move_stack]
    assert [native.is_repetition(n) for n in range(1, 6)] == [
        board.is_repetition(n) for n in range(1, 6)
    ]
    assert int(native.status()) == int(board.status())


@pytest.mark.parametrize("fen", POSITIONS, ids=lambda f: repr(f)[:60])
def test_positions_without_a_stack(fen: str | None) -> None:
    """Every accepted fixture FEN (`Board(None)` included): the 14 integers survive both ways,
    unclean castling rights, promoted marks and impossible en passant squares among them."""
    board = chess.Board(fen)
    native = bridge.board_to_native(board)
    assert_same(native, board)
    assert native.move_stack == []
    back = bridge.board_from_native(native)
    assert raw(back) == raw(board) and back.move_stack == []
    assert bridge.board_from_native(chesscore.Board(fen)).fen() == board.fen()


@pytest.mark.parametrize(("fen", "moves"), [line[1:] for line in LINES], ids=[n for n, *_ in LINES])
def test_lines(fen: str, moves: list[str]) -> None:
    """Fixture lines (castling, en passant, promotions, checks, repetitions): the root
    position and every move of the stack survive both ways."""
    board = python_chess_line(fen, moves)
    native = bridge.board_to_native(board)
    assert_same(native, board)
    assert native == native_line(fen, moves)
    back = bridge.board_from_native(native_line(fen, moves))
    assert_same(native_line(fen, moves), back)
    assert back.root().fen(en_passant="fen") == chess.Board(fen).fen(en_passant="fen")
    for _ in moves:  # and both pop back to the same root
        assert bridge.move_to_native(board.pop()) == native.pop()
        assert native.to_raw() == raw(board)


def test_repetition_history_survives() -> None:
    shuffle = ["g1f3", "g8f6", "f3g1", "f6g8"] * 2
    board = python_chess_line(chess.STARTING_FEN, shuffle)
    native = bridge.board_to_native(board)
    assert board.is_repetition(3) and native.is_repetition(3)
    assert not native.copy(stack=False).is_repetition(2)
    back = bridge.board_from_native(native)
    assert back.is_repetition(3) and len(back.move_stack) == len(shuffle)


def test_the_root_position_survives_exactly() -> None:
    """A root with unclean castling rights, a promoted mark and an en passant square nobody
    can take, then moves: what FEN would lose survives."""
    board = chess.Board("4k2r/8/8/8/4Pp2/8/8/R3K1Q~1 b Kk e3 0 30")
    board.castling_rights |= chess.BB_A1  # unclean: no white king's right on a1 is usable
    board.push(chess.Move.from_uci("e8f8"))
    board.push(chess.Move.from_uci("g1g2"))
    native = bridge.board_to_native(board)
    assert_same(native, board)
    root = native.copy()
    root.pop(), root.pop()
    assert root.to_raw() == raw(board.root())
    assert root.promoted == chess.BB_G1 and root.castling_rights & chess.BB_A1
    assert_same(native, bridge.board_from_native(native))


def test_null_moves() -> None:
    assert bridge.move_to_native(chess.Move.null()) == chesscore.Move.null()
    assert bridge.move_from_native(chesscore.Move.null()) == chess.Move.null()
    assert not bridge.move_to_native(chess.Move.null())
    board = python_chess_line(chess.STARTING_FEN, ["e2e4", "0000", "d2d4"])
    native = bridge.board_to_native(board)
    assert_same(native, board)
    assert native.move_stack[1] == chesscore.Move.null()
    assert_same(native, bridge.board_from_native(native))


@pytest.mark.parametrize(
    "uci", ["e7e8q", "e7e8r", "e7e8b", "a2a1n", "e7e8k", "e7e8p", "P@e4", "q@a1", "e2e4", "e1h1"]
)
def test_moves(uci: str) -> None:
    """From, to, promotion (python-chess accepts `k` and `p`) and drop."""
    move = chess.Move.from_uci(uci)
    native = bridge.move_to_native(move)
    assert native == chesscore.Move.from_uci(uci)
    assert (native.from_square, native.to_square, native.promotion, native.drop) == (
        move.from_square,
        move.to_square,
        move.promotion,
        move.drop,
    )
    assert bridge.move_from_native(native) == move


def test_promotions_in_a_line() -> None:
    board = python_chess_line("1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1", ["a7b8n", "e8d7", "b8c6"])
    native = bridge.board_to_native(board)
    assert_same(native, board)
    assert native.promoted == chess.BB_C6
    assert native.move_stack[0].promotion == chesscore.KNIGHT


def test_sequences() -> None:
    line = [chess.Move.from_uci(u) for u in ("e2e4", "0000", "e7e8q", "P@e4")]
    native = bridge.moves_to_native(line)
    assert native == tuple(chesscore.Move.from_uci(m.uci()) for m in line)
    assert bridge.moves_from_native(native) == tuple(line)
    assert bridge.moves_to_native([]) == ()


def test_mainline() -> None:
    text = '[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 Kd7 (1... Ke7) 2. Kf2 *\n'
    game = chess.pgn.read_game(io.StringIO(text))
    assert game is not None
    start, moves = bridge.mainline_to_native(game)
    assert start.fen() == "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1" and start.move_stack == []
    assert [m.uci() for m in moves] == ["e2e4", "e8d7", "e1f2"]


def test_a_chess960_board_is_refused() -> None:
    with pytest.raises(ValueError, match="standard chess"):
        bridge.board_to_native(chess.Board(chess960=True))
