"""The `.wpend` 2 pool format: SPEC §12.6 vectors, round trips, orientations, rejection."""

from __future__ import annotations

from pathlib import Path

import pytest
import zstandard

from chess_trainer import chesscore
from chess_trainer.endgames.pool import (
    MAX_FILE_BYTES,
    Pool,
    PoolFileError,
    PoolPosition,
    PoolProblem,
    Target,
    Task,
    decode_game_id,
    dumps,
    encode_game_id,
    encode_pool,
    load_pool,
    loads,
    orient,
    oriented_color,
    position_id,
    read_pool,
)
from chess_trainer.setfile import compress, encode_position
from chess_trainer.setfile.binary import write_varint

KPK = "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1"
BANDS = {"band_floor": 600, "band_width": 100, "band_count": 20}

# SPEC §12.6 test vectors.
KPK_POSITION = "10 10 00 00 10 00 00 00 16 0e 00"
KPK_WIN_WHITE_ID = "789f8da14dd13dd6f8a0b93bc82fff02"
KPK_BLACK_DRAW_ID = "41183c7a2f01ab9b1871cec069fd9973"  # same squares, Black to move, task 3
ONE_RECORD_PAYLOAD = (
    "57 50 45 47 02 00"  # WPEG 2.0
    " 01 07 6c 69 63 65 6e 73 65 07 43 43 30 2d 31 2e 30"  # 1 pair: license = CC0-1.0
    " d8 04 64 14"  # band_floor 600, band_width 100, band_count 20
    " 00 00 00 00 00 00 01 00 00 00 00 00 00 00 00 00 00 00 00 00"  # band 6 holds 1
    " 15 10 10 00 00 10 00 00 00 16 0e 00"  # length 21, position
    " 00 d2 09 c2 4a 03 3d ba 53 28"  # task 0, rating 1234, game Q8ku5wgM, ply 40
)


def entry(
    fen: str = KPK,
    rating: int = 1234,
    target: Target = Target.WIN,
    game: str = "Q8ku5wgM",
    ply: int = 40,
) -> PoolPosition:
    board = chesscore.Board(fen)
    return PoolPosition(board, Task(target, board.turn), rating, game, ply)


def sample() -> list[PoolPosition]:
    return [
        entry(KPK, 1234),
        entry("8/8/8/4k3/8/8/4P3/4K3 b - - 0 1", 650, Target.DRAW, "abcdEFGH", 3),
        entry("8/5k2/8/8/8/2K5/2R5/8 w - - 0 1", 1234, Target.WIN, "zzzzzzzz", 81),
        entry("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", 2599, Target.WIN, "00000000", 0),
        entry("8/8/4k3/8/2pP4/8/8/4K3 b - d3 0 1", 600, Target.DRAW, "aaaaaaaa", 101),
    ]


def payload_of(positions: list[PoolPosition], **metadata: str) -> bytes:
    return encode_pool(metadata, positions, **BANDS)


# --- vectors ------------------------------------------------------------------------------------


def test_spec_vectors() -> None:
    board = chesscore.Board(KPK)
    assert encode_position(chesscore.Board(KPK)) == bytes.fromhex(KPK_POSITION)
    assert position_id(board, Task(Target.WIN, chesscore.WHITE)).hex() == KPK_WIN_WHITE_ID
    black = chesscore.Board(KPK.replace(" w ", " b "))
    assert position_id(black, Task(Target.DRAW, chesscore.BLACK)).hex() == KPK_BLACK_DRAW_ID
    assert payload_of([entry()], license="CC0-1.0") == bytes.fromhex(ONE_RECORD_PAYLOAD)


@pytest.mark.parametrize(
    ("game", "packed"),
    [
        ("Q8ku5wgM", "c24a033dba53"),
        ("00000000", "000000000000"),
        ("00000001", "010000000000"),
        ("0000000A", "0a0000000000"),
        ("0000000a", "240000000000"),
        ("zzzzzzzz", "ff006f4494c6"),  # 62^8 - 1
    ],
)
def test_game_ids_are_base62_in_48_bits(game: str, packed: str) -> None:
    assert encode_game_id(game).hex() == packed
    assert decode_game_id(bytes.fromhex(packed)) == game


@pytest.mark.parametrize("game", ["Q8ku5wg", "Q8ku5wgMM", "Q8ku5wg-", "Q8ku5wgé"])
def test_bad_game_ids_are_refused(game: str) -> None:
    with pytest.raises(PoolFileError):
        encode_game_id(game)


def test_game_id_beyond_62_to_the_8_is_rejected() -> None:
    with pytest.raises(PoolFileError, match="out of range"):
        decode_game_id((62**8).to_bytes(6, "little"))


def test_task_byte() -> None:
    assert Task(Target.WIN, chesscore.WHITE).byte == 0
    assert Task(Target.DRAW, chesscore.WHITE).byte == 1
    assert Task(Target.WIN, chesscore.BLACK).byte == 2
    assert Task(Target.DRAW, chesscore.BLACK).byte == 3
    for value in range(4):
        assert Task.from_byte(value).byte == value
    with pytest.raises(PoolFileError):
        Task.from_byte(4)


# --- round trips --------------------------------------------------------------------------------


def test_round_trip_sorted_by_rating_then_id() -> None:
    positions = sample()
    pool = loads(dumps({"license": "CC0-1.0", "source": "test"}, positions, **BANDS))
    pool.validate()
    assert len(pool) == len(positions)
    assert pool.metadata == {"license": "CC0-1.0", "source": "test"}
    assert list(pool.ratings()) == sorted(pool.ratings())
    keys = [(pool.rating(i), pool.position_id(i)) for i in range(len(pool))]
    assert keys == sorted(keys)
    by_id = {p.position_id: p for p in positions}
    for i in range(len(pool)):
        got = pool.position(i)
        want = by_id[pool.position_id(i)]
        assert got.board == want.board
        assert (got.task, got.rating, got.game_id, got.ply) == (
            want.task,
            want.rating,
            want.game_id,
            want.ply,
        )
        assert pool.task(i) == want.task
        assert pool.index_of(want.position_id) == i
    assert pool.index_of(b"\x00" * 16) is None


def test_encoding_is_deterministic_and_order_free() -> None:
    positions = sample()
    a = payload_of(positions, b="2", a="1")
    b = payload_of(list(reversed(positions)), a="1", b="2")
    assert a == b


def test_bands_index_contiguous_slices() -> None:
    pool = Pool(payload_of(sample()))
    bands = pool.bands
    assert (bands.floor, bands.width, bands.count, bands.top) == (600, 100, 20, 2600)
    assert bands.sizes[0] == 2 and bands.sizes[6] == 2 and bands.sizes[19] == 1
    assert sum(bands.sizes) == len(pool)
    assert list(bands.records(0)) == [0, 1]
    assert list(bands.records(6)) == [2, 3]
    assert list(bands.records(1)) == []
    for band in range(bands.count):
        for i in bands.records(band):
            assert bands.band_of(pool.rating(i)) == band
    assert bands.band_of(599) is None and bands.band_of(2600) is None
    assert bands.lower(19) == 2500
    with pytest.raises(IndexError):
        bands.records(20)


def test_minor_versions_and_extensions_are_accepted() -> None:
    payload = bytearray(payload_of([entry()]))
    payload[5] = 7  # a later minor version
    # Grow the record by two extension bytes: its length 21 → 23.
    record_at = payload.index(bytes.fromhex("15 10 10 00 00"))
    payload[record_at] = 23
    payload += b"\xaa\xbb"
    pool = Pool(bytes(payload))
    assert pool.position(0).board == chesscore.Board(KPK)


def test_read_pool_and_load_pool(tmp_path: Path) -> None:
    path = tmp_path / "pool.wpend"
    path.write_bytes(dumps({}, sample(), **BANDS))
    assert len(read_pool(path)) == 5
    loaded = load_pool(path)
    assert isinstance(loaded, Pool)
    missing = load_pool(tmp_path / "missing.wpend")
    assert isinstance(missing, PoolProblem)
    path.write_bytes(b"not a pool")
    problem = load_pool(path)
    assert isinstance(problem, PoolProblem) and "zstd" in problem.detail


def test_en_passant_survives() -> None:
    pool = Pool(payload_of(sample()))
    boards = [pool.position(i).board for i in range(len(pool))]
    assert any(b.ep_square == chesscore.D3 for b in boards)


# --- orientations -------------------------------------------------------------------------------


def test_orientations() -> None:
    board = chesscore.Board("8/5k2/8/8/8/2K5/2R5/8 w - - 0 1")
    assert orient(board, 0) == board
    assert orient(board, 1).fen() == "8/2k5/8/8/8/5K2/5R2/8 w - - 0 1"
    assert orient(board, 2).fen() == "8/2r5/2k5/8/8/8/5K2/8 b - - 0 1"
    assert orient(board, 3).fen() == "8/5r2/5k2/8/8/8/2K5/8 b - - 0 1"
    assert orient(board, 3) == orient(orient(board, 1), 2)
    for orientation in range(4):
        assert orient(orient(board, orientation), orientation) == board
    assert [oriented_color(chesscore.WHITE, o) for o in range(4)] == [True, True, False, False]
    with pytest.raises(ValueError):
        orient(board, 4)


def test_orientations_of_en_passant_and_user_colour() -> None:
    position = entry("8/8/4k3/8/2pP4/8/8/4K3 b - d3 0 1", 600, Target.DRAW)
    flipped = position.oriented(1)
    assert flipped.ep_square == chesscore.E3 and flipped.is_valid()
    swapped = position.oriented(2)
    assert (
        swapped.turn == chesscore.WHITE and swapped.ep_square == chesscore.D6 and swapped.is_valid()
    )
    assert position.user_color(0) == chesscore.BLACK
    assert position.user_color(3) == chesscore.WHITE


# --- the writer refuses -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("positions", "message"),
    [
        ([entry(rating=599)], "outside the bands"),
        ([entry(rating=2600)], "outside the bands"),
        ([entry(), entry(rating=700, game="abcdEFGH")], "duplicate"),
        ([entry("r3k3/8/8/8/8/8/8/4K3 b q - 0 1")], "castling"),
        ([entry("4k3/8/8/8/8/8/8/KK6 w - - 0 1")], "invalid position"),
        ([entry("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")], "game over"),
        ([entry("8/8/8/8/8/8/8/K6k w - - 0 1")], "game over"),
        ([entry(game="short")], "game id"),
    ],
)
def test_writer_refuses(positions: list[PoolPosition], message: str) -> None:
    with pytest.raises(PoolFileError, match=message):
        payload_of(positions)


def test_writer_refuses_bad_band_shapes() -> None:
    with pytest.raises(PoolFileError):
        encode_pool({}, [], band_floor=600, band_width=0, band_count=20)
    with pytest.raises(PoolFileError):
        encode_pool({}, [], band_floor=600, band_width=100, band_count=65)


# --- the reader rejects -------------------------------------------------------------------------


def header(sizes: list[int], floor: int = 600, width: int = 100) -> bytearray:
    out = bytearray(b"WPEG\x02\x00\x00")
    for value in (floor, width, len(sizes), *sizes):
        write_varint(out, value)
    return out


def record(
    position: str = KPK_POSITION, task: int = 0, rating: int = 1234, game: str = "c24a033dba53"
) -> bytes:
    body = bytearray(bytes.fromhex(position))
    body.append(task)
    write_varint(body, rating)
    body += bytes.fromhex(game)
    write_varint(body, 40)
    out = bytearray()
    write_varint(out, len(body))
    return bytes(out + body)


def test_hand_built_payload_matches_the_writer() -> None:
    payload = header([0] * 6 + [1] + [0] * 13) + record()
    assert Pool(bytes(payload)).position(0) == entry()


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"WPST\x02\x00\x00", "magic"),
        (b"WPEG\x01\x00\x00", "version"),
        (b"WPEG\x03\x00\x00", "version"),
        (b"WPEG\x02\x00", "end of data"),
        (b"WPEG\x02\x00\x02\x01b\x00\x01a\x00", "sorted"),
        (b"WPEG\x02\x00\x02\x01a\x00\x01a\x00", "sorted"),
        (bytes(header([])), "band count"),
        (bytes(header([0] * 65)), "band count"),
        (bytes(header([0], width=0)), "band width"),
        (bytes(header([1])), "end of data"),
        (bytes(header([0, 1]) + record()), "outside its band"),
        (bytes(header([0] * 20) + b"\x00"), "trailing"),
        (bytes(header([0] * 6 + [1] + [0] * 13) + record() + b"\x00"), "trailing"),
        (bytes(header([0] * 6 + [2] + [0] * 13) + record() + record()), "sorted"),
        (bytes(header([0] * 6 + [1] + [0] * 13) + record(task=4)), "task"),
        (bytes(header([0] * 6 + [1] + [0] * 13) + record(game="00c16f4494c6")), "game id"),
        (
            bytes(header([0] * 6 + [1] + [0] * 13) + record(KPK_POSITION[:-2] + "02")),
            "castling",
        ),
        (
            bytes(header([0] * 6 + [1] + [0] * 13) + record(KPK_POSITION[:-2] + "c0")),
            "en passant",
        ),
        (
            bytes(header([0] * 6 + [1] + [0] * 13) + record("10 10 00 00 10 00 00 00 17 0e 00")),
            "piece code",
        ),
        (
            bytes(header([0] * 6 + [1] + [0] * 13) + record("10 10 00 00 10 00 00 00 16 fe 00")),
            "padding",
        ),
    ],
)
def test_reader_rejects(payload: bytes, message: str) -> None:
    with pytest.raises(PoolFileError, match=message):
        loads(compress(payload))


def test_duplicate_ids_with_different_ratings_are_rejected() -> None:
    payload = header([0] * 6 + [1, 1] + [0] * 12) + record() + record(rating=1300)
    with pytest.raises(PoolFileError, match="twice"):
        Pool(bytes(payload))


def test_records_with_invalid_positions_fail_when_served() -> None:
    # Structurally fine (valid codes, clean state), but two white kings and no black king.
    two_kings = "10 10 00 00 10 00 00 00 16 06 00"
    pool = Pool(bytes(header([0] * 6 + [1] + [0] * 13) + record(two_kings)))
    assert len(pool) == 1
    with pytest.raises(PoolFileError, match="invalid position"):
        pool.position(0)
    with pytest.raises(PoolFileError):
        pool.validate()


def test_game_over_records_fail_when_served() -> None:
    board = chesscore.Board("8/8/8/8/8/8/8/K6k w - - 0 1")  # insufficient material
    pool = Pool(bytes(header([0] * 6 + [1] + [0] * 13) + record(encode_position(board).hex())))
    with pytest.raises(PoolFileError, match="game over"):
        pool.position(0)


def test_container_checks() -> None:
    payload = payload_of(sample())
    unchecked = zstandard.ZstdCompressor(write_checksum=False).compress(payload)
    with pytest.raises(PoolFileError, match="checksum"):
        loads(unchecked)
    data = bytearray(compress(payload))
    data[-1] ^= 0xFF
    with pytest.raises(PoolFileError):
        loads(bytes(data))
    with pytest.raises(PoolFileError, match="larger"):
        loads(b"\x00" * (MAX_FILE_BYTES + 1))
    with pytest.raises(PoolFileError):
        loads(compress(payload) + b"\x00")
