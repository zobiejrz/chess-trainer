"""`.wpset` payload and zstd container. See SPEC.md §3.1, §3.3, §3.4 and §3.8."""

from __future__ import annotations

import hashlib
import itertools
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import zstandard

from chess_trainer.setfile.binary import MAX_VARINT, Reader, check_str, write_str, write_varint
from chess_trainer.setfile.errors import SetFileError
from chess_trainer.setfile.model import Puzzle, PuzzleSet, Section
from chess_trainer.setfile.moves import decode_move, encode_move
from chess_trainer.setfile.position import encode_position, read_position

MAGIC = b"WPST"
VERSION_MAJOR = 1
VERSION_MINOR = 1
"""The newest minor version; a writer emits the lowest one that holds the set (§3.8)."""
THEMES_KEY = "themes"
"""Metadata key of the theme names (§3.3), from version 1.1 on; written by the encoder."""
MAX_RATING = MAX_VARINT - 1
MAX_PUZZLES = 1_000_000
MAX_TIERS = 255
MAX_PLIES = 255
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024
COMPRESSION_LEVEL = 19
MAX_FILE_BYTES = MAX_PAYLOAD_BYTES + (MAX_PAYLOAD_BYTES >> 8) + 4096
"""Largest file that can hold a ≤ 64 MiB payload (zstd's compress bound plus framing slack).

Larger files are rejected before they are read, so a huge stray file costs no memory."""

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_FEED_BYTES = 1024  # bounds decompressed output per step (zstd ratio is ≤ ~32768:1)


# --- payload -----------------------------------------------------------------------------


def encode_line(puzzle: Puzzle) -> bytes:
    """Encode the line of one record (position, setup move, solution), validating it."""
    n = len(puzzle.solution)
    if not (1 <= n <= MAX_PLIES and n % 2 == 1):
        raise SetFileError(f"solution must have an odd number of plies in 1..{MAX_PLIES}: {n}")
    board = puzzle.position.copy(stack=False)
    body = bytearray(encode_position(board))
    body.append(encode_move(board, puzzle.setup_move))
    board.push(puzzle.setup_move)
    body.append(n)
    for move in puzzle.solution:
        body.append(encode_move(board, move))
        board.push(move)
    return bytes(body)


def theme_table(puzzles: Iterable[Puzzle]) -> tuple[str, ...]:
    """The `themes` names of a set of `puzzles` (§3.3): every theme some puzzle has, sorted.

    Raises `SetFileError` for a puzzle whose themes are not valid, sorted and unique."""
    names: set[str] = set()
    for puzzle in puzzles:
        for theme in puzzle.themes:
            if theme not in names:
                check_str(theme)
                if not theme or " " in theme:
                    raise SetFileError(f"theme name must be non-empty without spaces: {theme!r}")
                names.add(theme)
        if any(a >= b for a, b in itertools.pairwise(puzzle.themes)):
            raise SetFileError(f"themes must be sorted and unique: {puzzle.themes!r}")
    return tuple(sorted(names))


def _encode_extension(puzzle: Puzzle, theme_bits: Mapping[str, int]) -> bytes:
    """The v1.1 record extension (§3.4): empty without rating and themes."""
    if puzzle.rating is None and not puzzle.themes:
        return b""
    out = bytearray()
    if puzzle.rating is None:
        write_varint(out, 0)
    elif not 0 <= puzzle.rating <= MAX_RATING:
        raise SetFileError(f"rating out of range: {puzzle.rating}")
    else:
        write_varint(out, puzzle.rating + 1)
    mask = 0
    for theme in puzzle.themes:
        if theme not in theme_bits:
            raise SetFileError(f"theme {theme!r} is not in the set's theme list")
        mask |= 1 << theme_bits[theme]
    out += mask.to_bytes((len(theme_bits) + 7) // 8, "little")
    return bytes(out)


def encode_record(puzzle: Puzzle, themes: Sequence[str] | None = None) -> bytes:
    """Encode one record body (without its length prefix), validating the whole line.

    `themes` is the set's theme list (§3.3); `None`: the puzzle's own themes."""
    table = theme_table([puzzle]) if themes is None else themes
    bits = {theme: i for i, theme in enumerate(table)}
    return encode_line(puzzle) + _encode_extension(puzzle, bits)


def _read_record(
    reader: Reader, minor: int, themes: Sequence[str], shared: dict[int, tuple[str, ...]]
) -> tuple[Puzzle, int]:
    """The puzzle and its theme mask. `shared` maps masks to theme tuples, so that puzzles
    with the same themes share one tuple."""
    position = read_position(reader)
    board = position.copy()
    setup_move = decode_move(board, reader.u8())
    board.push(setup_move)
    n = reader.u8()
    if n % 2 == 0:  # also rejects 0
        raise SetFileError(f"ply count must be odd and ≥ 1: {n}")
    solution = []
    for _ in range(n):
        move = decode_move(board, reader.u8())
        board.push(move)
        solution.append(move)
    if minor < 1 or not reader.remaining:  # a v1.0 extension is ignored (§3.8)
        return Puzzle(position, setup_move, tuple(solution)), 0
    rating = reader.varint()
    mask = int.from_bytes(reader.take((len(themes) + 7) // 8), "little")
    if mask >> len(themes):
        raise SetFileError("theme mask has bits beyond the theme list")
    if rating == 0 and mask == 0 and not reader.remaining:
        raise SetFileError("an extension without rating and themes must be empty")
    # Remaining bytes are fields of later minor versions (§3.8); v1.1 readers ignore them.
    if (names := shared.get(mask)) is None:
        names = shared[mask] = _themes_of(mask, themes)
    rated = None if rating == 0 else rating - 1
    return Puzzle(position, setup_move, tuple(solution), rated, names), mask


def _themes_of(mask: int, themes: Sequence[str]) -> tuple[str, ...]:
    return tuple(theme for i, theme in enumerate(themes) if mask >> i & 1)


def _parse_themes(value: str) -> tuple[str, ...]:
    names = tuple(value.split(" "))
    if not all(names):
        raise SetFileError("theme names must be non-empty and separated by single spaces")
    if any(a.encode() >= b.encode() for a, b in itertools.pairwise(names)):
        raise SetFileError("theme names not unique and sorted")
    return names


def _check_structure(pset: PuzzleSet) -> None:
    if not pset.name:
        raise SetFileError("set name must not be empty")
    if not 1 <= len(pset.tiers) <= MAX_TIERS:
        raise SetFileError(f"tier count must be in 1..{MAX_TIERS}: {len(pset.tiers)}")
    if not pset.sections:
        raise SetFileError("a set needs at least one section")
    for section in pset.sections:
        if not 0 <= section.tier_index < len(pset.tiers):
            raise SetFileError(f"section {section.label!r}: tier index out of range")
        if section.count < 1:
            raise SetFileError(f"section {section.label!r}: count must be ≥ 1")
    total = sum(section.count for section in pset.sections)
    if total != len(pset.puzzles):
        raise SetFileError(f"sections cover {total} puzzles but the set has {len(pset.puzzles)}")
    if not 1 <= total <= MAX_PUZZLES:
        raise SetFileError(f"puzzle count must be in 1..{MAX_PUZZLES}: {total}")


def encode_payload(pset: PuzzleSet) -> bytes:
    """Encode the canonical (deterministic) payload of `pset`: version 1.1 if a puzzle has a
    rating or themes, else 1.0 (§3.8)."""
    _check_structure(pset)
    if THEMES_KEY in pset.metadata:
        raise SetFileError(f"metadata key {THEMES_KEY!r} is written from the puzzles' themes")
    themes = theme_table(pset.puzzles)
    minor = 1 if themes or any(p.rating is not None for p in pset.puzzles) else 0
    metadata = dict(pset.metadata)
    if themes:
        metadata[THEMES_KEY] = " ".join(themes)
    out = bytearray(MAGIC)
    out += bytes((VERSION_MAJOR, minor))
    out += pset.set_id.bytes
    write_str(out, pset.name)
    write_varint(out, len(metadata))
    for key in sorted(metadata, key=lambda k: k.encode("utf-8", "surrogatepass")):
        write_str(out, key)
        write_str(out, metadata[key])
    write_varint(out, len(pset.tiers))
    for tier in pset.tiers:
        write_str(out, tier)
    write_varint(out, len(pset.sections))
    for section in pset.sections:
        write_str(out, section.label)
        write_varint(out, section.tier_index)
        write_varint(out, section.count)
    for index, puzzle in enumerate(pset.puzzles):
        try:
            record = encode_record(puzzle, themes)
        except SetFileError as exc:
            raise SetFileError(f"puzzle {index}: {exc}") from None
        write_varint(out, len(record))
        out += record
    return bytes(out)


def decode_payload(payload: bytes) -> PuzzleSet:
    """Decode and fully validate a payload; raises `SetFileError` on any violation."""
    reader = Reader(payload)
    if reader.take(4) != MAGIC:
        raise SetFileError("not a .wpset payload (bad magic)")
    major, minor = reader.u8(), reader.u8()
    if major != VERSION_MAJOR:
        raise SetFileError(f"unsupported format version {major}.{minor}")
    set_id = reader.uuid()
    name = reader.str()
    if not name:
        raise SetFileError("set name must not be empty")

    metadata: dict[str, str] = {}
    previous: bytes | None = None
    for _ in range(reader.varint()):
        key = reader.str()
        encoded = key.encode("utf-8")
        if previous is not None and encoded <= previous:
            raise SetFileError(f"metadata keys not unique and sorted at {key!r}")
        previous = encoded
        metadata[key] = reader.str()
    themes: tuple[str, ...] = ()
    if minor >= 1 and THEMES_KEY in metadata:
        themes = _parse_themes(metadata.pop(THEMES_KEY))

    tier_count = reader.varint()
    if not 1 <= tier_count <= MAX_TIERS:
        raise SetFileError(f"tier count must be in 1..{MAX_TIERS}: {tier_count}")
    tiers = tuple(reader.str() for _ in range(tier_count))

    section_count = reader.varint()
    if section_count < 1:
        raise SetFileError("a set needs at least one section")
    sections = []
    total = 0
    for _ in range(section_count):
        label = reader.str()
        tier_index = reader.varint()
        count = reader.varint()
        if tier_index >= tier_count:
            raise SetFileError(f"section {label!r}: tier index out of range")
        if count < 1:
            raise SetFileError(f"section {label!r}: count must be ≥ 1")
        total += count
        if total > MAX_PUZZLES:
            raise SetFileError(f"more than {MAX_PUZZLES} puzzles")
        sections.append(Section(label, tier_index, count))

    puzzles = []
    used = 0
    shared: dict[int, tuple[str, ...]] = {}
    for index in range(total):
        record = reader.sub(reader.varint())
        try:
            puzzle, mask = _read_record(record, minor, themes, shared)
        except SetFileError as exc:
            raise SetFileError(f"puzzle {index}: {exc}") from None
        puzzles.append(puzzle)
        used |= mask
    if reader.remaining:
        raise SetFileError(f"{reader.remaining} trailing bytes after last record")
    if used != (1 << len(themes)) - 1:
        unused = next(theme for i, theme in enumerate(themes) if not used >> i & 1)
        raise SetFileError(f"theme {unused!r} is listed but no puzzle has it")
    return PuzzleSet(set_id, name, tiers, tuple(sections), tuple(puzzles), metadata, minor)


def content_digest(payload: bytes) -> bytes:
    """SHA-256 of the decompressed payload (§3.1)."""
    return hashlib.sha256(payload).digest()


def lines_digest(puzzles: Sequence[Puzzle]) -> bytes:
    """SHA-256 of the records of `puzzles` without their extensions (§3.7): what identifies a
    set's lines independently of its header, ratings and themes. A prefix of the records gives
    the digest of a set's first lines."""
    sha = hashlib.sha256()
    for puzzle in puzzles:
        record = encode_line(puzzle)
        prefix = bytearray()
        write_varint(prefix, len(record))
        sha.update(prefix)
        sha.update(record)
    return sha.digest()


# --- container ---------------------------------------------------------------------------


def compress(payload: bytes) -> bytes:
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise SetFileError(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")
    cctx = zstandard.ZstdCompressor(
        level=COMPRESSION_LEVEL, write_checksum=True, write_content_size=True
    )
    data: bytes = cctx.compress(payload)
    return data


def decompress(data: bytes) -> bytes:
    """Unwrap the single checksummed zstd frame of a `.wpset` file."""
    if not data.startswith(_ZSTD_MAGIC):
        raise SetFileError("not a .wpset file (no zstd frame)")
    try:
        params = zstandard.get_frame_parameters(data)
    except zstandard.ZstdError as exc:
        raise SetFileError(f"bad zstd frame header: {exc}") from None
    if not params.has_checksum:
        raise SetFileError("zstd frame has no content checksum")
    if params.content_size != zstandard.CONTENTSIZE_UNKNOWN and (
        params.content_size > MAX_PAYLOAD_BYTES
    ):
        raise SetFileError(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")

    dobj = zstandard.ZstdDecompressor().decompressobj()
    out = bytearray()
    fed = 0
    try:
        while fed < len(data) and not dobj.eof:
            out += dobj.decompress(data[fed : fed + _FEED_BYTES])
            fed += _FEED_BYTES
            if len(out) > MAX_PAYLOAD_BYTES:
                raise SetFileError(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")
    except zstandard.ZstdError as exc:
        raise SetFileError(f"corrupt zstd data: {exc}") from None
    if not dobj.eof:
        raise SetFileError("truncated zstd frame")
    if dobj.unused_data or fed < len(data):
        raise SetFileError("data after the zstd frame")
    return bytes(out)


def dumps(pset: PuzzleSet) -> bytes:
    """Serialise `pset` to `.wpset` file bytes."""
    return compress(encode_payload(pset))


def loads(data: bytes) -> PuzzleSet:
    """Parse and fully validate `.wpset` file bytes."""
    return decode_payload(decompress(data))


def write_set(path: Path, pset: PuzzleSet) -> bytes:
    """Write `pset` to `path` atomically (temp file in the same directory + `os.replace`).

    Returns the payload, e.g. for `content_digest`.
    """
    payload = encode_payload(pset)
    data = compress(payload)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return payload


def read_file(path: Path) -> bytes:
    """The bytes of a `.wpset` file; raises `SetFileError` without reading a too-large file.

    `OSError` (missing, unreadable, …) propagates.
    """
    with path.open("rb") as f:
        data = f.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise SetFileError(f"file larger than {MAX_FILE_BYTES:,} bytes; not a .wpset file")
    return data


def read_set(path: Path) -> PuzzleSet:
    return loads(read_file(path))
