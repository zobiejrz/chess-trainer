"""The native `.wpset` record codec behind `setfile` (native DESIGN §11.12): the facade's
calls, their errors, and how `setfile` reports them (adapter A0, §9.3); and the same move
indices for a `.wpgames` record's moves, one call per game (card 07c)."""

import random
import uuid

import pytest

from chess_trainer import chesscore
from chess_trainer.savefile import merge
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    SetFileError,
    compress,
    decode_payload,
    encode_payload,
    normalize_board,
)
from chess_trainer.setfile.binary import Reader
from chess_trainer.setfile.codec import encode_record
from chess_trainer.setfile.moves import decode_move, encode_move, sorted_legal_moves
from chess_trainer.storage import library

LINE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    tuple(chesscore.Move.from_uci(uci) for uci in ("e7e5", "g1f3", "b8c6", "f1b5", "a7a6")),
)
EN_PASSANT = Puzzle(
    normalize_board(chesscore.Board("4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1")),
    chesscore.Move.from_uci("d7d5"),
    (chesscore.Move.from_uci("e5d6"),),
)


def payload(*puzzles: Puzzle) -> bytes:
    pset = PuzzleSet(
        uuid.UUID(int=6), "Native", ("T",), (Section("S", 0, len(puzzles)),), puzzles, {}
    )
    return encode_payload(pset)


def records_start(data: bytes) -> int:
    """Where the records of a `payload(...)` start: after the magic, version, id and name, no
    metadata, one tier and one section."""
    reader = Reader(data, 4 + 2 + 16)
    reader.str()
    assert reader.varint() == 0
    assert reader.varint() == 1
    reader.str()
    assert reader.varint() == 1
    reader.str()
    reader.varint()
    reader.varint()
    return reader.pos


def test_decoded_records_are_raw_boards_and_packed_moves() -> None:
    data = payload(LINE, EN_PASSANT)
    records, masks = chesscore.decode_set_records(data, records_start(data), 2, 0, 0)
    assert masks == [b""]
    puzzles = decode_payload(data).puzzles
    for (raw, setup, solution, rating, mask), puzzle in zip(records, puzzles, strict=True):
        assert raw == list(puzzle.position.to_raw())
        assert setup == puzzle.setup_move.packed
        assert solution == [m.packed for m in puzzle.solution]
        assert (rating, mask) == (None, 0)


def test_record_errors_say_where_they_are() -> None:
    data = payload(LINE)
    start = records_start(data)
    with pytest.raises(chesscore.SetRecordError) as caught:
        chesscore.decode_set_records(data + b"\x00", start, 1, 0, 0)
    assert (str(caught.value), caught.value.puzzle) == ("1 trailing bytes after last record", None)
    with pytest.raises(chesscore.SetRecordError) as caught:
        chesscore.decode_set_records(data, start, 2, 0, 0)
    assert caught.value.puzzle is None  # the second record's length is missing
    corrupt = bytearray(data)
    corrupt[start + 1 + 8 + 16 + 1] = 99  # the first record's setup move index
    with pytest.raises(chesscore.SetRecordError) as caught:
        chesscore.decode_set_records(bytes(corrupt), start, 1, 0, 0)
    assert caught.value.puzzle == 0
    assert str(caught.value).startswith("move index 99 out of range (20 legal) in rnbqkbnr/")


def test_encoder_errors() -> None:
    start = list(chesscore.Board().to_raw())
    e2e4, e7e5 = (chesscore.Move.from_uci(uci).packed for uci in ("e2e4", "e7e5"))
    assert chesscore.encode_set_lines([]) == []
    with pytest.raises(chesscore.SetRecordError) as caught:
        chesscore.encode_set_lines([(start, e2e4, [e7e5]), (start, e2e4, [e2e4])])
    error = caught.value
    assert (error.puzzle, error.ply) == (1, 1)
    assert error.fen == "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    assert str(error) == f"illegal move e2e4 in {error.fen}"
    overlapping = [*start[:1], start[0], *start[2:]]  # pawns where the knights are
    with pytest.raises(chesscore.SetRecordError, match=r"^only standard chess positions"):
        chesscore.encode_set_lines([(overlapping, e2e4, [e7e5])])
    empty = list(chesscore.Board(None).to_raw())
    with pytest.raises(chesscore.SetRecordError) as caught:
        chesscore.encode_set_lines([(empty, e2e4, [e7e5])])
    assert str(caught.value) == (
        "invalid position: 8/8/8/8/8/8/8/8 w - - 0 1 "
        "(<Status.NO_WHITE_KING|NO_BLACK_KING|EMPTY: 2051>)"
    )
    with pytest.raises(chesscore.SetRecordError) as caught:
        chesscore.encode_set_lines([(start, 1 << 18, [e7e5])])  # not a move
    assert caught.value.ply == 0


def test_illegal_moves_read_as_python_chess_writes_them() -> None:
    """A0 writes the move of an illegal-move message with python-chess's `uci()`."""
    drop = chesscore.Move(chesscore.E4, chesscore.E4, drop=chesscore.KNIGHT)
    puzzle = Puzzle(LINE.position, LINE.setup_move, (drop,))
    with pytest.raises(SetFileError) as caught:
        encode_record(puzzle)
    assert str(caught.value) == (
        "illegal move N@e4 in rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    )
    with pytest.raises(SetFileError, match=r"^puzzle 1: illegal move N@e4 in "):
        payload(LINE, puzzle)


def test_checks_keep_their_order_across_puzzles() -> None:
    """A failure found in Python (here an even solution) after a puzzle the native encoder
    refuses comes second, one before it first."""
    even = Puzzle(LINE.position, LINE.setup_move, LINE.solution[:4])
    illegal = Puzzle(LINE.position, LINE.setup_move, (LINE.setup_move,))
    with pytest.raises(SetFileError, match=r"^puzzle 1: illegal move e2e4"):
        payload(LINE, illegal, even)
    with pytest.raises(SetFileError, match=r"^puzzle 1: solution must have an odd number"):
        payload(LINE, even, illegal)


def _panic(*args: object) -> object:
    chesscore._panic_for_tests("codec panic")
    raise AssertionError("unreachable")


def test_a_panic_in_the_decoder_is_a_problem_with_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SPEC §4.2: an exception the decoder did not anticipate makes the file invalid. A Rust
    panic reaches `setfile` as `NativePanicError`, an ordinary `Exception`."""
    data = payload(LINE)
    monkeypatch.setattr(chesscore, "decode_set_records", _panic)
    with pytest.raises(chesscore.NativePanicError, match=r"^codec panic$"):
        decode_payload(data)
    with pytest.raises(SetFileError) as caught:
        library._parse(compress(data))
    assert str(caught.value) == "cannot be decoded (NativePanicError: codec panic)"
    with pytest.raises(SetFileError) as caught:
        merge._decode(compress(data), False)
    assert str(caught.value) == "cannot be decoded (NativePanicError: codec panic)"


# --- a game's moves (`.wpgames`, SPEC §13.4) ---------------------------------------------------


def random_game(seed: int, plies: int) -> list[chesscore.Move]:
    rng = random.Random(seed)
    board, moves = chesscore.Board(), list[chesscore.Move]()
    while len(moves) < plies and not board.is_game_over():
        move = rng.choice(sorted_legal_moves(board))
        board.push(move)
        moves.append(move)
    return moves


def test_game_moves_are_the_set_codec_s_indices() -> None:
    for seed in range(40):
        moves = random_game(seed, 200)
        board, indices = chesscore.Board(), bytearray()
        for move in moves:
            indices.append(encode_move(board, move))
            board.push(move)
        assert chesscore.encode_game_moves([m.packed for m in moves]) == bytes(indices)
        assert chesscore.decode_game_moves(bytes(indices)) == [m.packed for m in moves]
    assert chesscore.encode_game_moves([]) == b"" and chesscore.decode_game_moves(b"") == []


def test_game_move_errors_are_setfile_s() -> None:
    moves = [chesscore.Move.from_uci(uci) for uci in ("e2e4", "e7e5", "e7e5")]
    board = chesscore.Board()
    for move in moves[:2]:
        board.push(move)
    with pytest.raises(SetFileError) as python:
        encode_move(board, moves[2])
    with pytest.raises(chesscore.SetRecordError) as native:
        chesscore.encode_game_moves([m.packed for m in moves])
    assert str(native.value) == str(python.value)
    assert (native.value.puzzle, native.value.ply) == (None, 2)
    with pytest.raises(chesscore.SetRecordError, match=r"^illegal move 0000 in "):
        chesscore.encode_game_moves([chesscore.Move.null().packed])
    board = chesscore.Board()
    board.push(chesscore.Move.from_uci("e2e4"))
    with pytest.raises(SetFileError) as python:
        decode_move(board, 20)
    with pytest.raises(chesscore.SetRecordError) as native:
        chesscore.decode_game_moves(bytes([13, 20]))
    assert str(native.value) == str(python.value)


def test_garbage_game_bytes_are_errors() -> None:
    rng = random.Random(7)
    for _ in range(2000):
        data = bytes(rng.randrange(48) for _ in range(rng.randrange(60)))
        try:
            packed = chesscore.decode_game_moves(data)
        except chesscore.SetRecordError:
            continue
        assert chesscore.encode_game_moves(packed) == data
