import chess
import pytest

from chess_puzzle_trainer.setfile import (
    SetFileError,
    decode_move,
    encode_move,
    sorted_legal_moves,
)

EP_FEN = "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3"
# A known position with the maximum of 218 legal moves.
MAX_MOVES_FEN = "R6R/3Q4/1Q4Q1/4Q3/2Q4Q/Q4Q2/pp1Q4/kBNN1KB1 w - - 0 1"


def test_initial_position_vector() -> None:
    moves = [move.uci() for move in sorted_legal_moves(chess.Board())]
    assert len(moves) == 20
    assert moves[:5] == ["b1a3", "b1c3", "g1f3", "g1h3", "a2a3"]
    assert moves[13] == "e2e4"
    assert moves[19] == "h2h4"


def test_en_passant_vector() -> None:
    board = chess.Board(EP_FEN)
    assert len(sorted_legal_moves(board)) == 31
    ep = chess.Move.from_uci("e5f6")
    assert board.is_en_passant(ep)
    assert encode_move(board, ep) == 30
    assert decode_move(board, 30) == ep


def test_castling_is_the_king_two_square_move() -> None:
    board = chess.Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
    ucis = {move.uci() for move in sorted_legal_moves(board)}
    assert {"e1g1", "e1c1"} <= ucis
    assert not {"e1h1", "e1a1"} & ucis
    board.turn = chess.BLACK
    ucis = {move.uci() for move in sorted_legal_moves(board)}
    assert {"e8g8", "e8c8"} <= ucis


def test_promotions_sort_by_piece_type() -> None:
    board = chess.Board("1n5k/P7/8/8/8/8/8/6K1 w - - 0 1")
    promotions = [m.uci() for m in sorted_legal_moves(board) if m.from_square == chess.A7]
    assert promotions == ["a7a8n", "a7a8b", "a7a8r", "a7a8q", "a7b8n", "a7b8b", "a7b8r", "a7b8q"]


def test_maximum_move_count_fits_a_byte() -> None:
    board = chess.Board(MAX_MOVES_FEN)
    moves = sorted_legal_moves(board)
    assert len(moves) == 218
    assert encode_move(board, moves[-1]) == 217
    assert decode_move(board, 217) == moves[-1]


@pytest.mark.parametrize(
    "fen",
    [
        chess.STARTING_FEN,
        EP_FEN,
        "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1",
        "1n5k/P7/8/8/8/8/8/6K1 w - - 0 1",
        "8/8/8/8/8/8/1p5K/k1N5 b - - 0 1",
        MAX_MOVES_FEN,
    ],
)
def test_every_legal_move_round_trips(fen: str) -> None:
    board = chess.Board(fen)
    for index, move in enumerate(sorted_legal_moves(board)):
        assert encode_move(board, move) == index
        assert decode_move(board, index) == move


def test_encode_rejects_illegal_move() -> None:
    with pytest.raises(SetFileError, match="illegal move"):
        encode_move(chess.Board(), chess.Move.from_uci("e2e5"))
    with pytest.raises(SetFileError):
        encode_move(chess.Board(), chess.Move.null())


@pytest.mark.parametrize("index", [-1, 20, 255])
def test_decode_rejects_out_of_range(index: int) -> None:
    with pytest.raises(SetFileError, match="out of range"):
        decode_move(chess.Board(), index)
