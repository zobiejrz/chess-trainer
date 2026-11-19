import contextlib
import dataclasses
import hashlib
import random
import uuid
from collections.abc import Sequence
from pathlib import Path

import pytest
import zstandard

from chess_trainer import chesscore
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    SetFileError,
    codec,
    content_digest,
    decode_payload,
    decompress,
    dumps,
    encode_payload,
    encode_position,
    lines_digest,
    loads,
    normalize_board,
    read_set,
    theme_table,
    write_set,
)
from chess_trainer.setfile.binary import write_str, write_varint
from chess_trainer.setfile.codec import encode_record

SET_ID = uuid.UUID("0b5e7d4c-6a1f-4c3e-9d2b-8f7a6e5d4c3b")


def make(fen: str, setup: str, *solution: str) -> Puzzle:
    return Puzzle(
        normalize_board(chesscore.Board(fen)),
        chesscore.Move.from_uci(setup),
        tuple(chesscore.Move.from_uci(uci) for uci in solution),
    )


def rated(puzzle: Puzzle, rating: int | None, *themes: str) -> Puzzle:
    return dataclasses.replace(puzzle, rating=rating, themes=themes)


# Each puzzle exercises a special move in the setup move or the solution line, for both
# user sides (the user plays the side *not* to move in the pre-setup position).
WHITE_CASTLES = make("4k3/8/8/8/8/8/8/4K2R b K - 0 1", "e8d8", "e1g1", "d8e8", "f1f8")
BLACK_CASTLES = make("r3k3/8/8/8/8/8/8/4K3 w q - 0 1", "e1d1", "e8c8")
WHITE_EN_PASSANT = make("4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1", "d7d5", "e5d6")
BLACK_EN_PASSANT = make("4k3/8/8/8/5p2/8/4P3/4K3 w - - 0 1", "e2e4", "f4e3")
SETUP_EN_PASSANT = make(
    "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", "e5f6", "e7f6"
)
WHITE_UNDERPROMOTES = make("8/1P5k/8/8/8/8/6K1/8 b - - 0 1", "h7h8", "b7b8n")
BLACK_CAPTURE_PROMOTES = make("8/8/8/8/k6K/8/1p6/2N5 w - - 0 1", "h4h5", "b2c1r")
SETUP_PROMOTES = make("4k3/8/8/8/8/8/4Kp2/8 b - - 0 1", "f2f1q", "e2f1")
LONG_LINE = make(chesscore.STARTING_FEN, "e2e4", "e7e5", "f1c4", "b8c6", "d1h5", "g8f6")

ALL_PUZZLES = (
    WHITE_CASTLES,
    BLACK_CASTLES,
    WHITE_EN_PASSANT,
    BLACK_EN_PASSANT,
    SETUP_EN_PASSANT,
    WHITE_UNDERPROMOTES,
    BLACK_CAPTURE_PROMOTES,
    SETUP_PROMOTES,
    LONG_LINE,
)


def make_set(puzzles: Sequence[Puzzle] = ALL_PUZZLES) -> PuzzleSet:
    n = len(puzzles)
    return PuzzleSet(
        set_id=SET_ID,
        name="Test set ♞",
        tiers=("Easy", "Hard"),
        sections=(
            Section("Easy A", 0, n - n // 2 - 1),
            Section("Easy B", 0, 1),
            Section("Hard", 1, n // 2),
        ),
        puzzles=tuple(puzzles),
        metadata={"source": "tests", "license": "CC0-1.0", "author": "Zoë"},
    )


def test_special_moves_are_covered() -> None:
    def moves(p: Puzzle) -> list[tuple[chesscore.Board, chesscore.Move]]:
        board, result = p.position.copy(), []
        for move in (p.setup_move, *p.solution):
            result.append((board.copy(), move))
            board.push(move)
        return result

    played = [pair for puzzle in ALL_PUZZLES for pair in moves(puzzle)]
    assert any(b.is_castling(m) and b.turn == chesscore.WHITE for b, m in played)
    assert any(b.is_castling(m) and b.turn == chesscore.BLACK for b, m in played)
    assert any(b.is_en_passant(m) and b.turn == chesscore.WHITE for b, m in played)
    assert any(b.is_en_passant(m) and b.turn == chesscore.BLACK for b, m in played)
    assert {m.promotion for _, m in played} >= {chesscore.KNIGHT, chesscore.ROOK, chesscore.QUEEN}
    assert {p.user_side for p in ALL_PUZZLES} == {chesscore.WHITE, chesscore.BLACK}
    assert any(p.position.ep_square is not None for p in ALL_PUZZLES)


@pytest.mark.parametrize("puzzle", ALL_PUZZLES)
def test_single_puzzle_round_trip(puzzle: Puzzle) -> None:
    pset = make_set([puzzle, puzzle, puzzle])
    decoded = loads(dumps(pset))
    assert decoded == pset
    assert decoded.puzzles[0].position == puzzle.position
    assert decoded.puzzles[0].setup_move == puzzle.setup_move
    assert decoded.puzzles[0].solution == puzzle.solution


def test_full_set_round_trip() -> None:
    pset = make_set()
    data = dumps(pset)
    decoded = loads(data)
    assert decoded == pset
    assert decoded.version_minor == 0
    assert list(decoded.metadata) == ["author", "license", "source"]
    assert dumps(decoded)  # re-encodable
    assert encode_payload(decoded) == encode_payload(pset)


def test_payload_is_deterministic_and_canonical() -> None:
    a = make_set()
    b = PuzzleSet(
        a.set_id, a.name, a.tiers, a.sections, a.puzzles, dict(reversed(list(a.metadata.items())))
    )
    payload = encode_payload(a)
    assert payload == encode_payload(b)
    assert payload.startswith(b"WPST\x01\x00" + SET_ID.bytes)
    assert decompress(dumps(a)) == payload


def test_metadata_sorted_by_utf8_bytes() -> None:
    pset = make_set()
    pset = PuzzleSet(
        pset.set_id,
        pset.name,
        pset.tiers,
        pset.sections,
        pset.puzzles,
        {"é": "1", "z": "2", "Z": "3"},
    )
    assert list(loads(dumps(pset)).metadata) == ["Z", "z", "é"]


def test_content_digest() -> None:
    payload = encode_payload(make_set())
    assert content_digest(payload) == hashlib.sha256(payload).digest()


def test_lines_digest_covers_the_records_only() -> None:
    pset = make_set()
    payload = encode_payload(pset)
    body = records(pset.puzzles)
    assert payload.endswith(body)
    assert lines_digest(pset.puzzles) == hashlib.sha256(body).digest()
    renamed = PuzzleSet(
        uuid.uuid4(), "Other", ("T",), (Section("S", 0, len(pset.puzzles)),), pset.puzzles, {}
    )
    assert lines_digest(renamed.puzzles) == lines_digest(pset.puzzles)
    assert lines_digest(pset.puzzles[:2]) != lines_digest(pset.puzzles)
    assert lines_digest(list(reversed(pset.puzzles))) != lines_digest(pset.puzzles)


def records(puzzles: Sequence[Puzzle]) -> bytes:
    out = bytearray()
    for puzzle in puzzles:
        record = encode_record(puzzle)
        write_varint(out, len(record))
        out += record
    return bytes(out)


def test_container_parameters() -> None:
    data = dumps(make_set())
    params = zstandard.get_frame_parameters(data)
    assert params.has_checksum
    assert params.content_size == len(encode_payload(make_set()))


def test_write_and_read_file(tmp_path: Path) -> None:
    path = tmp_path / "set.wpset"
    payload = write_set(path, make_set())
    assert read_set(path) == make_set()
    assert payload == encode_payload(make_set())
    assert [p.name for p in tmp_path.iterdir()] == ["set.wpset"]


def test_puzzle_helpers() -> None:
    assert WHITE_CASTLES.user_side == chesscore.WHITE
    assert BLACK_CASTLES.user_side == chesscore.BLACK
    board = WHITE_CASTLES.puzzle_board()
    assert board.turn == chesscore.WHITE
    assert board.fen().startswith("3k4/8/8/8/8/8/8/4K2R w K")
    assert not WHITE_CASTLES.position.move_stack  # unchanged
    pset = make_set()
    assert pset.section_of(0) == (pset.sections[0], 0)
    assert pset.section_of(4) == (pset.sections[1], 0)
    assert pset.section_of(8) == (pset.sections[2], 3)
    with pytest.raises(IndexError):
        pset.section_of(9)


# --- encoder rejections -------------------------------------------------------------------


@pytest.mark.parametrize(
    "puzzle",
    [
        make(chesscore.STARTING_FEN, "e2e4"),  # empty solution
        make(chesscore.STARTING_FEN, "e2e4", "e7e5", "g1f3"),  # even solution
        make(chesscore.STARTING_FEN, "e2e5", "e7e5"),  # illegal setup move
        make(chesscore.STARTING_FEN, "e2e4", "e7e4"),  # illegal solution move
        Puzzle(chesscore.Board(), chesscore.Move.from_uci("e2e4"), (chesscore.Move.null(),) * 257),
    ],
)
def test_encode_rejects_bad_puzzles(puzzle: Puzzle) -> None:
    with pytest.raises(SetFileError):
        encode_record(puzzle)
    with pytest.raises(SetFileError, match="puzzle 0"):
        encode_payload(make_set([puzzle, LONG_LINE, LONG_LINE]))


def test_encode_rejects_invalid_position() -> None:
    puzzle = Puzzle(
        chesscore.Board(None), chesscore.Move.from_uci("e2e4"), (chesscore.Move.null(),)
    )
    with pytest.raises(SetFileError, match="invalid position"):
        encode_record(puzzle)


def _variant(**changes: object) -> PuzzleSet:
    base = make_set([LONG_LINE])
    fields: dict[str, object] = {
        "set_id": base.set_id,
        "name": base.name,
        "tiers": ("T",),
        "sections": (Section("S", 0, 1),),
        "puzzles": base.puzzles,
        "metadata": {},
    }
    fields.update(changes)
    return PuzzleSet(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "pset",
    [
        _variant(name=""),
        _variant(name="Café"),
        _variant(tiers=()),
        _variant(tiers=tuple(str(i) for i in range(256))),
        _variant(sections=()),
        _variant(sections=(Section("S", 1, 1),)),
        _variant(sections=(Section("S", 0, 0), Section("S", 0, 1))),
        _variant(sections=(Section("S", 0, 2),)),
        _variant(metadata={"a\x00": "b"}),
        _variant(sections=(Section("S", 0, 0),), puzzles=()),
    ],
)
def test_encode_rejects_bad_structure(pset: PuzzleSet) -> None:
    with pytest.raises(SetFileError):
        encode_payload(pset)


# --- decoder rejections -------------------------------------------------------------------


def build_payload(
    *,
    magic: bytes = b"WPST",
    version: tuple[int, int] = (1, 0),
    name: str = "T",
    metadata: Sequence[tuple[str, str]] = (),
    tiers: Sequence[str] = ("A",),
    sections: Sequence[tuple[str, int, int]] = (("S", 0, 1),),
    records: Sequence[bytes] | None = None,
    trailing: bytes = b"",
) -> bytes:
    out = bytearray(magic)
    out += bytes(version)
    out += SET_ID.bytes
    write_str(out, name)
    write_varint(out, len(metadata))
    for key, value in metadata:
        write_str(out, key)
        write_str(out, value)
    write_varint(out, len(tiers))
    for tier in tiers:
        write_str(out, tier)
    write_varint(out, len(sections))
    for label, tier_index, count in sections:
        write_str(out, label)
        write_varint(out, tier_index)
        write_varint(out, count)
    for record in [encode_record(LONG_LINE)] if records is None else records:
        write_varint(out, len(record))
        out += record
    return bytes(out + trailing)


def test_build_payload_baseline_is_valid() -> None:
    pset = decode_payload(build_payload())
    assert pset.puzzles == (LONG_LINE,)
    assert pset.name == "T"


def test_minor_version_extensions_are_ignored() -> None:
    # 1.7: rating 1500, themes "b" of ("a", "b"), then fields that 1.1 does not know
    record = encode_record(LONG_LINE) + b"\xdd\x0b\x02\x02future"
    pset = decode_payload(
        build_payload(
            version=(1, 7),
            metadata=[("author", "x"), ("themes", "a b"), ("zz-future-key", "y")],
            sections=[("S", 0, 2)],
            records=[record, encode_record(LONG_LINE) + b"\x00\x01more"],
        )
    )
    assert pset.version_minor == 7
    assert pset.puzzles == (rated(LONG_LINE, 1500, "b"), rated(LONG_LINE, None, "a"))
    assert pset.metadata == {"author": "x", "zz-future-key": "y"}


def test_version_1_0_extensions_and_themes_key_are_ignored() -> None:
    record = encode_record(LONG_LINE) + b"\xdd\x0b\x01"
    pset = decode_payload(build_payload(metadata=[("themes", "a")], records=[record]))
    assert pset.version_minor == 0
    assert pset.puzzles == (LONG_LINE,)
    assert pset.metadata == {"themes": "a"}


# --- ratings and themes (v1.1) -------------------------------------------------------------


RATED = (
    rated(WHITE_CASTLES, 1500, "castling", "mate"),
    rated(BLACK_CASTLES, 0, "castling"),
    rated(WHITE_EN_PASSANT, None, "enPassant"),
    rated(BLACK_EN_PASSANT, 2**32 - 2),
    SETUP_EN_PASSANT,
    rated(WHITE_UNDERPROMOTES, 1800, "mate", "underPromotion"),
    rated(BLACK_CAPTURE_PROMOTES, 1800, "mate", "underPromotion"),
    SETUP_PROMOTES,
    rated(LONG_LINE, 1200, "Zugzwang", "a1", "mate", "é"),
)


def test_ratings_and_themes_round_trip() -> None:
    pset = make_set(RATED)
    payload = encode_payload(pset)
    assert payload.startswith(b"WPST\x01\x01")
    decoded = decode_payload(payload)
    assert decoded == dataclasses.replace(pset, version_minor=1)
    assert decoded.metadata == pset.metadata  # the theme list is not a metadata entry
    assert encode_payload(decoded) == payload
    # puzzles with the same themes share one tuple
    assert decoded.puzzles[5].themes is decoded.puzzles[6].themes


def test_theme_list_is_written_in_the_header() -> None:
    payload = encode_payload(make_set(RATED))
    names = "Zugzwang a1 castling enPassant mate underPromotion é".encode()
    assert bytes([len(b"themes")]) + b"themes" + bytes([len(names)]) + names in payload
    assert theme_table(RATED) == tuple(names.decode().split(" "))


def test_record_extension_test_vector() -> None:
    # §3.9: rating 1500 → varint 1501; themes ("fork", "mate") of ("fork", "mate", "pin")
    puzzle = rated(LONG_LINE, 1500, "fork", "mate")
    table = ("fork", "mate", "pin")
    assert encode_record(puzzle, table) == encode_record(LONG_LINE) + bytes.fromhex("dd0b03")
    themes_only = rated(LONG_LINE, None, "pin")
    assert encode_record(themes_only, table) == encode_record(LONG_LINE) + bytes.fromhex("0004")
    assert encode_record(rated(LONG_LINE, 1500), ()) == encode_record(LONG_LINE) + b"\xdd\x0b"


def test_sets_without_ratings_or_themes_stay_version_1_0() -> None:
    assert encode_payload(make_set()).startswith(b"WPST\x01\x00")
    rating_only = _variant(puzzles=(rated(LONG_LINE, 1),))
    themes_only = _variant(puzzles=(rated(LONG_LINE, None, "a"),))
    assert encode_payload(rating_only).startswith(b"WPST\x01\x01")
    assert encode_payload(themes_only).startswith(b"WPST\x01\x01")


def test_lines_digest_ignores_ratings_and_themes() -> None:
    assert lines_digest(RATED) == lines_digest(ALL_PUZZLES)
    assert lines_digest(ALL_PUZZLES) == hashlib.sha256(records(ALL_PUZZLES)).digest()


@pytest.mark.parametrize(
    ("puzzle", "metadata", "message"),
    [
        (rated(LONG_LINE, -1), {}, "rating out of range"),
        (rated(LONG_LINE, 2**32 - 1), {}, "rating out of range"),
        (rated(LONG_LINE, None, "b", "a"), {}, "sorted and unique"),
        (rated(LONG_LINE, None, "a", "a"), {}, "sorted and unique"),
        (rated(LONG_LINE, None, "two words"), {}, "without spaces"),
        (rated(LONG_LINE, None, ""), {}, "without spaces"),
        (rated(LONG_LINE, None, "a\x00"), {}, "U\\+0000"),
        (rated(LONG_LINE, None, "x" * 4097), {}, "longer than"),
        (LONG_LINE, {"themes": "a"}, "written from the puzzles"),
    ],
)
def test_encode_rejects_bad_ratings_and_themes(
    puzzle: Puzzle, metadata: dict[str, str], message: str
) -> None:
    with pytest.raises(SetFileError, match=message):
        encode_payload(_variant(puzzles=(puzzle,), metadata=metadata))


def test_encode_record_rejects_a_theme_missing_from_the_list() -> None:
    with pytest.raises(SetFileError, match="not in the set's theme list"):
        encode_record(rated(LONG_LINE, None, "fork"), ("mate",))


def _v11(themes: str | None, *extensions: bytes) -> bytes:
    return build_payload(
        version=(1, 1),
        metadata=[] if themes is None else [("themes", themes)],
        sections=[("S", 0, len(extensions))],
        records=[encode_record(LONG_LINE) + extension for extension in extensions],
    )


def test_v11_baseline_is_valid() -> None:
    pset = decode_payload(_v11("a b", b"\x01\x01", b"", b"\x00\x02"))
    assert [(p.rating, p.themes) for p in pset.puzzles] == [(0, ("a",)), (None, ()), (None, ("b",))]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (_v11("b a", b"\x01\x03"), "unique and sorted"),
        (_v11("a a", b"\x01\x03"), "unique and sorted"),
        (_v11("a  b", b"\x01\x03"), "single spaces"),
        (_v11(" a", b"\x01\x01"), "single spaces"),
        (_v11("a ", b"\x01\x01"), "single spaces"),
        (_v11("", b"\x01"), "single spaces"),
        (_v11("a b", b"\x01\x01"), "'b' is listed but no puzzle has it"),
        (_v11("a", b"\x01\x03"), "beyond the theme list"),
        (_v11(None, b"\x00"), "must be empty"),
        (_v11("a", b"\x00\x00", b"\x01\x01"), "must be empty"),
        (_v11("a", b"\x01"), "end of data"),
        (_v11(None, b"\x80"), "end of data"),
        (_v11(None, b"\x81\x00"), "non-minimal"),
    ],
)
def test_decode_rejects_bad_ratings_and_themes(payload: bytes, message: str) -> None:
    with pytest.raises(SetFileError, match=message):
        decode_payload(payload)


def _record(fen: str, *indices: int) -> bytes:
    return encode_position(chesscore.Board(fen)) + bytes(indices)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (build_payload(magic=b"WPSX"), "magic"),
        (build_payload(version=(2, 0)), "version"),
        (build_payload(version=(0, 9)), "version"),
        (build_payload(name=""), "name"),
        (build_payload(metadata=[("b", ""), ("a", "")]), "sorted"),
        (build_payload(metadata=[("a", ""), ("a", "")]), "sorted"),
        (build_payload(tiers=()), "tier count"),
        (build_payload(tiers=[str(i) for i in range(256)]), "tier count"),
        (build_payload(sections=()), "section"),
        (build_payload(sections=[("S", 1, 1)]), "tier index"),
        (build_payload(sections=[("S", 0, 0)], records=[]), "count"),
        (build_payload(sections=[("S", 0, 2)]), "end of data"),
        (build_payload(sections=[("S", 0, 1_000_000), ("S", 0, 1)]), "more than"),
        (build_payload(trailing=b"\x00"), "trailing"),
        (build_payload(records=[_record(chesscore.STARTING_FEN, 13, 2, 0, 0)]), "odd"),
        (build_payload(records=[_record(chesscore.STARTING_FEN, 13, 0)]), "odd"),
        (build_payload(records=[_record(chesscore.STARTING_FEN, 20, 1, 0)]), "out of range"),
        (build_payload(records=[_record(chesscore.STARTING_FEN, 13, 1, 20)]), "out of range"),
        (build_payload(records=[_record(chesscore.STARTING_FEN, 13, 3, 0)]), "end of data"),
        (build_payload(records=[b"\x00" * 9 + b"\x00\x01\x00"]), "invalid position"),
    ],
)
def test_decode_rejects(payload: bytes, message: str) -> None:
    with pytest.raises(SetFileError, match=message):
        decode_payload(payload)


def test_record_errors_name_the_puzzle() -> None:
    bad = _record(chesscore.STARTING_FEN, 13, 1, 20)
    good = encode_record(LONG_LINE)
    with pytest.raises(SetFileError, match="puzzle 1"):
        decode_payload(build_payload(sections=[("S", 0, 2)], records=[good, bad]))


def test_record_length_bounds_the_record() -> None:
    # The length prefix says 3 bytes fewer than the record needs.
    record = encode_record(LONG_LINE)
    out = bytearray(build_payload(records=[]))
    write_varint(out, len(record) - 3)
    out += record
    with pytest.raises(SetFileError):
        decode_payload(bytes(out))


# --- container rejections -----------------------------------------------------------------


def _frame(payload: bytes, *, checksum: bool = True, content_size: bool = True) -> bytes:
    cctx = zstandard.ZstdCompressor(
        level=3, write_checksum=checksum, write_content_size=content_size
    )
    return cctx.compress(payload)


def test_decompress_accepts_unknown_content_size() -> None:
    payload = encode_payload(make_set())
    assert loads(_frame(payload, content_size=False)) == make_set()


def test_decompress_rejects_missing_checksum() -> None:
    with pytest.raises(SetFileError, match="checksum"):
        loads(_frame(encode_payload(make_set()), checksum=False))


def test_decompress_rejects_bad_checksum() -> None:
    data = bytearray(dumps(make_set()))
    data[-1] ^= 0xFF
    with pytest.raises(SetFileError, match="corrupt"):
        loads(bytes(data))


def test_decompress_rejects_corrupt_block() -> None:
    data = bytearray(dumps(make_set()))
    data[len(data) // 2] ^= 0x55
    with pytest.raises(SetFileError):
        loads(bytes(data))


def test_decompress_rejects_multiple_frames() -> None:
    data = dumps(make_set())
    with pytest.raises(SetFileError, match="after the zstd frame"):
        loads(data + data)
    with pytest.raises(SetFileError, match="after the zstd frame"):
        loads(data + b"\x00")


def test_decompress_rejects_truncated_and_foreign_data() -> None:
    data = dumps(make_set())
    with pytest.raises(SetFileError):
        loads(data[:-5])
    with pytest.raises(SetFileError, match="no zstd frame"):
        loads(b"WPST" + data)
    with pytest.raises(SetFileError, match="no zstd frame"):
        loads(b"")
    skippable = b"\x50\x2a\x4d\x18" + (4).to_bytes(4, "little") + b"skip"
    with pytest.raises(SetFileError):
        loads(skippable + data)


@pytest.mark.parametrize("content_size", [True, False])
def test_decompress_rejects_oversize_payload(
    monkeypatch: pytest.MonkeyPatch, content_size: bool
) -> None:
    monkeypatch.setattr(codec, "MAX_PAYLOAD_BYTES", 4096)
    data = _frame(bytes(5000), content_size=content_size)
    with pytest.raises(SetFileError, match="larger than"):
        decompress(data)
    assert len(decompress(_frame(bytes(4096), content_size=content_size))) == 4096


def test_read_file_rejects_oversize_files_without_reading_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "huge.wpset"
    path.write_bytes(b"\0" * 101)
    monkeypatch.setattr(codec, "MAX_FILE_BYTES", 100)
    with pytest.raises(SetFileError, match="larger than"):
        codec.read_file(path)
    path.write_bytes(b"\0" * 100)
    assert codec.read_file(path) == b"\0" * 100


def test_max_file_bytes_fits_the_largest_payload() -> None:
    bound = codec.MAX_PAYLOAD_BYTES + (codec.MAX_PAYLOAD_BYTES >> 8)  # ZSTD_compressBound
    assert bound < codec.MAX_FILE_BYTES


def _mutations(data: bytes, seed: int, count: int) -> list[bytes]:
    """Deterministic corruptions: flipped, dropped and inserted bytes, plus truncations."""
    rng = random.Random(seed)
    out = [data[:n] for n in range(0, len(data), max(1, len(data) // 25))]
    for _ in range(count):
        mutated = bytearray(data)
        for _ in range(rng.randint(1, 3)):
            pos = rng.randrange(len(mutated))
            match rng.randrange(3):
                case 0:
                    mutated[pos] = rng.randrange(256)
                case 1:
                    del mutated[pos]
                case _:
                    mutated.insert(pos, rng.randrange(256))
        out.append(bytes(mutated))
    return out


def test_corrupt_data_only_ever_raises_set_file_error() -> None:
    """Graceful handling of damaged files: decoding fails with `SetFileError` or succeeds."""
    pset = PuzzleSet(
        SET_ID,
        "Fuzz",
        ("Easy", "Hard"),
        (Section("Easy 1", 0, 2), Section("Hard 1", 1, 1)),
        (
            make(chesscore.STARTING_FEN, "e2e4", "d7d5", "e4d5", "d8d5"),
            make("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", "e5f6", "e7f6"),
            rated(make("k7/6P1/8/8/8/8/8/2K5 b - - 0 1", "a8b7", "g7g8n"), 1650, "mate", "pin"),
        ),
        {"license": "CC0-1.0"},
    )
    payload = encode_payload(pset)
    for data in _mutations(payload, seed=1, count=1500):
        with contextlib.suppress(SetFileError):
            decode_payload(data)
    for data in _mutations(dumps(pset), seed=2, count=500):
        with contextlib.suppress(SetFileError):
            loads(data)
