import pytest

from chess_trainer import chesscore
from chess_trainer.setfile import (
    SetFileError,
    decode_position,
    en_passant_candidates,
    encode_position,
    normalize_board,
)

# SPEC §3.9 test vectors.
INITIAL_VECTOR = bytes.fromhex(
    "ff ff 00 00 00 00 ff ff"  # occupancy
    "24 53 36 42 11 11 11 11 99 99 99 99 ac db be ca"  # pieces
    "1e"  # state
)
EP_FEN = "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3"
EP_VECTOR = bytes.fromhex(
    "ff ef 00 00 38 00 d7 ff 24 53 36 42 11 11 11 91 91 99 99 99 ac db be ca 5e"
)
FIVE_EP_FEN = "4k3/8/8/pPppPppP/8/8/8/4K3 w - g6 0 1"

ROUND_TRIP_FENS = [
    chesscore.STARTING_FEN,
    EP_FEN,
    # Black to move, en passant capturable (d3).
    "rnbqkbnr/pppp1ppp/8/8/3Pp3/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 3",
    # Five en passant candidates (a, c, d, f, g); the actual one is the 5th.
    FIVE_EP_FEN,
    # Castling: all, partial, none; both sides to move.
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R b Kq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w Qk - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R b - - 0 1",
    # Promotions pending for both sides.
    "8/P6k/8/8/8/8/6Kp/8 w - - 0 1",
    "8/P6k/8/8/8/8/6Kp/8 b - - 0 1",
    # Odd piece count (padding nibble) and a crowded middlegame.
    "8/8/8/4k3/8/8/8/4K2Q w - - 0 1",
    "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP3PPP/R2QKB1R b KQ - 3 9",
    # Side to move in check.
    "4k3/8/8/8/8/8/8/4R1K1 b - - 0 1",
]


def test_initial_position_vector() -> None:
    assert encode_position(chesscore.Board()) == INITIAL_VECTOR
    assert len(INITIAL_VECTOR) == 25
    assert decode_position(INITIAL_VECTOR) == chesscore.Board()


def test_en_passant_vector() -> None:
    board = chesscore.Board(EP_FEN)
    assert en_passant_candidates(board) == [chesscore.D6, chesscore.F6]
    assert encode_position(board) == EP_VECTOR
    decoded = decode_position(EP_VECTOR)
    assert decoded.ep_square == chesscore.F6
    assert decoded == normalize_board(board)


@pytest.mark.parametrize("fen", ROUND_TRIP_FENS)
def test_round_trip(fen: str) -> None:
    board = chesscore.Board(fen)
    data = encode_position(board)
    pieces = chesscore.popcount(board.occupied)
    assert len(data) == 9 + (pieces + 1) // 2
    decoded = decode_position(data)
    assert decoded == normalize_board(board)
    assert decoded.fen(en_passant="fen").split()[:4] == board.fen(en_passant="fen").split()[:4]
    assert (decoded.halfmove_clock, decoded.fullmove_number) == (0, 1)
    assert encode_position(decoded) == data


def test_fifth_en_passant_candidate() -> None:
    board = chesscore.Board(FIVE_EP_FEN)
    assert en_passant_candidates(board) == [
        chesscore.A6,
        chesscore.C6,
        chesscore.D6,
        chesscore.F6,
        chesscore.G6,
    ]
    assert encode_position(board)[-1] >> 5 == 5


def test_black_to_move_en_passant_state() -> None:
    board = chesscore.Board("rnbqkbnr/pppp1ppp/8/8/3Pp3/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 3")
    assert en_passant_candidates(board) == [chesscore.D3]
    assert encode_position(board)[-1] == 0b001_1111_1


def test_uncapturable_en_passant_is_not_stored() -> None:
    after_e4 = chesscore.Board("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1")
    without = chesscore.Board("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")
    assert encode_position(after_e4) == encode_position(without)
    assert decode_position(encode_position(after_e4)).ep_square is None


def test_clocks_are_not_stored() -> None:
    a = chesscore.Board("4k3/8/8/8/8/8/8/4K2Q w - - 0 1")
    b = chesscore.Board("4k3/8/8/8/8/8/8/4K2Q w - - 37 80")
    assert encode_position(a) == encode_position(b)


def test_normalize_board_strips_stack_and_uncapturable_en_passant() -> None:
    board = chesscore.Board()
    board.push_uci("e2e4")
    normal = normalize_board(board)
    assert not normal.move_stack
    assert normal.ep_square is None
    assert board.move_stack and board.ep_square == chesscore.E3  # original untouched


def test_normalize_board_cleans_castling_rights() -> None:
    board = chesscore.Board("4k3/8/8/8/8/8/8/4K2R w KQ - 5 20")
    assert board.castling_rights != board.clean_castling_rights()
    normal = normalize_board(board)
    assert normal.castling_rights == chesscore.BB_H1
    assert (normal.halfmove_clock, normal.fullmove_number) == (0, 1)


@pytest.mark.parametrize(
    "fen",
    [
        "8/8/8/8/8/8/8/8 w - - 0 1",  # no kings
        "4k3/8/8/8/8/8/8/4R1K1 w - - 0 1",  # side not to move in check
        "P3k3/8/8/8/8/8/8/4K3 w - - 0 1",  # pawn on back rank
    ],
)
def test_encode_rejects_invalid_positions(fen: str) -> None:
    with pytest.raises(SetFileError):
        encode_position(chesscore.Board(fen))


def test_encode_rejects_unclean_castling() -> None:
    board = chesscore.Board("4k3/8/8/8/8/8/8/4K2R w - - 0 1")
    board.castling_rights = chesscore.BB_A1 | chesscore.BB_H1
    with pytest.raises(SetFileError):
        encode_position(board)


def test_encode_rejects_a_board_that_is_not_the_cores_own() -> None:
    """Only standard chess is encoded. The core has no Chess960 board (python-chess's was the
    case here); what `encode_position` still refuses is any board but the core's `Board`."""

    class OtherBoard(chesscore.Board):
        __slots__ = ()

    with pytest.raises(SetFileError):
        encode_position(OtherBoard())


def _with(data: bytes, index: int, value: int) -> bytes:
    mutated = bytearray(data)
    mutated[index] = value
    return bytes(mutated)


@pytest.mark.parametrize("code", [0, 7, 8, 15])
def test_decode_rejects_invalid_piece_codes(code: int) -> None:
    # Low nibble of the first piece byte is the rook on a1.
    data = _with(INITIAL_VECTOR, 8, (INITIAL_VECTOR[8] & 0xF0) | code)
    with pytest.raises(SetFileError, match="piece code"):
        decode_position(data)


def test_decode_rejects_nonzero_padding_nibble() -> None:
    data = encode_position(chesscore.Board("8/8/8/4k3/8/8/8/4K2Q w - - 0 1"))
    pad = 9  # 3 pieces: two piece bytes at offsets 8 and 9; the 2nd high nibble is padding
    assert data[pad] >> 4 == 0
    with pytest.raises(SetFileError, match="padding"):
        decode_position(_with(data, pad, data[pad] | 0x10))


def test_decode_rejects_unclean_castling_bit() -> None:
    data = encode_position(chesscore.Board("4k3/8/8/8/8/8/8/4K2R w K - 0 1"))
    with pytest.raises(SetFileError, match="castling"):
        decode_position(_with(data, len(data) - 1, data[-1] | 0b100))  # white queenside


@pytest.mark.parametrize("ep_index", [3, 6, 7])
def test_decode_rejects_en_passant_index_out_of_range(ep_index: int) -> None:
    state = (EP_VECTOR[-1] & 0x1F) | (ep_index << 5)
    with pytest.raises(SetFileError, match="en passant"):
        decode_position(_with(EP_VECTOR, len(EP_VECTOR) - 1, state))


def test_decode_rejects_en_passant_without_candidates() -> None:
    with pytest.raises(SetFileError, match="en passant"):
        decode_position(_with(INITIAL_VECTOR, 24, 0x1E | (1 << 5)))


def test_decode_rejects_invalid_board() -> None:
    data = encode_position(chesscore.Board("4k3/8/8/8/8/8/8/4R1K1 b - - 0 1"))
    # Flip the side to move: now white to move while black is in check.
    with pytest.raises(SetFileError, match="invalid position"):
        decode_position(_with(data, len(data) - 1, data[-1] & ~1))


def test_decode_rejects_truncated_and_trailing() -> None:
    with pytest.raises(SetFileError):
        decode_position(INITIAL_VECTOR[:-1])
    with pytest.raises(SetFileError, match="trailing"):
        decode_position(INITIAL_VECTOR + b"\x00")
