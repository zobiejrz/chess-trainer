"""The rated-endgames position pool (`.wpend` 2): reader, writer, position ids, orientations.

SPEC §12.6 (DESIGN §4). The §3.1 container (one checksummed zstd frame) around a payload of
§3.2 primitives and §3.5 positions: metadata, the rating bucket index, then one record per
position sorted by (rating, position id), so a band is a contiguous slice.

Loading checks every record's framing and fields (piece codes, state byte, task, rating band,
game id, order and uniqueness of the position ids) without building boards; a record's position
is fully validated (SPEC §3.5 validity, no castling rights, not game over) when it is served
(`Pool.position`), so the reader never decodes a position it does not serve. `Pool.validate`
decodes every record (the builder and tests use it).
"""

from __future__ import annotations

import enum
import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import chess

from chess_trainer._chess_bridge import board_from_native, board_to_native
from chess_trainer.setfile import SetFileError, compress, decompress
from chess_trainer.setfile.binary import Reader, write_str, write_varint
from chess_trainer.setfile.position import encode_position, normalize_board, read_position

MAGIC = b"WPEG"
VERSION_MAJOR = 2
VERSION_MINOR = 0
MAX_FILE_BYTES = 16 * 1024 * 1024
"""Larger files are rejected unread (SPEC §12.6); the full pool is ~2-2.5 MB."""
MAX_RECORDS = 1_000_000
MAX_BAND_COUNT = 64
ID_BYTES = 16
ID_PREFIX = b"WPEG-id"
GAME_ID_LENGTH = 8
GAME_ID_DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
"""Base-62 digit values of a Lichess game id, in this order (SPEC §12.6)."""
GAME_BYTES = 6
_GAME_ID_LIMIT = len(GAME_ID_DIGITS) ** GAME_ID_LENGTH
_DIGIT_VALUE = {c: i for i, c in enumerate(GAME_ID_DIGITS)}
_TASK_BITS = 0b11
_STATE_CASTLING = 0b11110
_STATE_EP_INVALID = 6
_VALID_CODES = frozenset(range(1, 7)) | frozenset(range(9, 15))

FLIP_FILES = 0b01
"""Orientation bit 0: mirror the board left to right (`chess.flip_horizontal`)."""
SWAP_COLOURS = 0b10
"""Orientation bit 1: python-chess `Board.mirror()`: flipped vertically, colours swapped."""
ORIENTATIONS = (0, 1, 2, 3)


class PoolFileError(SetFileError):
    """A pool file, or a pool to write, that fails a check of SPEC §12.6."""


class Target(enum.IntEnum):
    """The result the user plays for: win the position, or hold the draw."""

    WIN = 0
    DRAW = 1


@dataclass(frozen=True, slots=True)
class Task:
    """What the user does in a stored position: the target, and the colour they play."""

    target: Target
    user_color: chess.Color

    @property
    def byte(self) -> int:
        return int(self.target) | (0 if self.user_color == chess.WHITE else 2)

    @classmethod
    def from_byte(cls, value: int) -> Task:
        if value & ~_TASK_BITS:
            raise PoolFileError(f"task byte has unknown bits: {value:#04x}")
        return cls(Target(value & 1), chess.BLACK if value & 2 else chess.WHITE)


@dataclass(frozen=True, slots=True)
class PoolPosition:
    """One record: the position as played, its task, its stored rating, and where it came from
    (the Lichess game id and the plies played before it)."""

    board: chess.Board
    task: Task
    rating: int
    game_id: str
    ply: int

    @property
    def position_id(self) -> bytes:
        return position_id(self.board, self.task)

    def oriented(self, orientation: int) -> chess.Board:
        """The board as served in `orientation` (§12.6); the user plays `user_color(...)`."""
        return orient(self.board, orientation)

    def user_color(self, orientation: int) -> chess.Color:
        return oriented_color(self.task.user_color, orientation)


# --- identity, game ids, orientations ----------------------------------------------------------


def position_id(board: chess.Board, task: Task) -> bytes:
    """The first 16 bytes of SHA-256(`WPEG-id` ‖ encoded position ‖ task byte) (SPEC §12.6)."""
    native = board_to_native(board)  # bridge: removed by card 07b
    return _id_of(encode_position(normalize_board(native)), task.byte)


def _id_of(encoded: bytes, task_byte: int) -> bytes:
    return hashlib.sha256(ID_PREFIX + encoded + bytes((task_byte,))).digest()[:ID_BYTES]


def encode_game_id(game_id: str) -> bytes:
    """8 base-62 characters as a 48-bit little-endian number."""
    if len(game_id) != GAME_ID_LENGTH or any(c not in _DIGIT_VALUE for c in game_id):
        raise PoolFileError(f"not a Lichess game id: {game_id!r}")
    value = 0
    for c in game_id:
        value = value * len(GAME_ID_DIGITS) + _DIGIT_VALUE[c]
    return value.to_bytes(GAME_BYTES, "little")


def decode_game_id(data: bytes) -> str:
    value = int.from_bytes(data, "little")
    if value >= _GAME_ID_LIMIT:
        raise PoolFileError(f"game id out of range: {value}")
    digits = []
    for _ in range(GAME_ID_LENGTH):
        value, digit = divmod(value, len(GAME_ID_DIGITS))
        digits.append(GAME_ID_DIGITS[digit])
    return "".join(reversed(digits))


def _check_orientation(orientation: int) -> None:
    if orientation not in ORIENTATIONS:
        raise ValueError(f"orientation must be 0-3: {orientation}")


def orient(board: chess.Board, orientation: int) -> chess.Board:
    """A copy of `board` in `orientation`: bit 0 flips the files, bit 1 swaps the colours.

    Both keep the result of the position; pool positions have no castling rights, so every
    orientation is a valid position."""
    _check_orientation(orientation)
    result = board.copy(stack=False)
    if orientation & FLIP_FILES:
        result = result.transform(chess.flip_horizontal)
    if orientation & SWAP_COLOURS:
        result = result.mirror()
    return result


def oriented_color(color: chess.Color, orientation: int) -> chess.Color:
    """The colour that a side playing `color` in the stored position has after `orientation`."""
    _check_orientation(orientation)
    return not color if orientation & SWAP_COLOURS else color


# --- the bucket index --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Bands:
    """The rating bucket index: band k = [floor + k * width, floor + (k + 1) * width)."""

    floor: int
    width: int
    sizes: tuple[int, ...]

    @property
    def count(self) -> int:
        return len(self.sizes)

    @property
    def top(self) -> int:
        """The first rating above the last band."""
        return self.floor + self.count * self.width

    def band_of(self, rating: int) -> int | None:
        """The band holding `rating`, or None outside every band."""
        if not self.floor <= rating < self.top:
            return None
        return (rating - self.floor) // self.width

    def lower(self, band: int) -> int:
        return self.floor + band * self.width

    def records(self, band: int) -> range:
        """The record indices of `band` (records are sorted by rating)."""
        if not 0 <= band < self.count:
            raise IndexError(f"band {band} out of range")
        start = sum(self.sizes[:band])
        return range(start, start + self.sizes[band])


def _check_band_shape(floor: int, width: int, count: int) -> None:
    if width < 1:
        raise PoolFileError(f"band width must be ≥ 1: {width}")
    if not 1 <= count <= MAX_BAND_COUNT:
        raise PoolFileError(f"band count must be 1-{MAX_BAND_COUNT}: {count}")


# --- writing -----------------------------------------------------------------------------------


def _encode_record(entry: PoolPosition) -> tuple[bytes, bytes]:
    """(record body, position id), validating the record as a reader would."""
    board = normalize_board(board_to_native(entry.board))  # bridge: removed by card 07b
    if board.castling_rights:
        raise PoolFileError(f"position has castling rights: {board.fen()}")
    try:
        encoded = encode_position(board)
    except SetFileError as exc:
        raise PoolFileError(str(exc)) from None
    if board.is_game_over():
        raise PoolFileError(f"position is game over: {board.fen()}")
    if entry.rating < 0 or entry.ply < 0:
        raise PoolFileError(f"rating and ply must be ≥ 0: {entry.rating}, {entry.ply}")
    body = bytearray(encoded)
    body.append(entry.task.byte)
    write_varint(body, entry.rating)
    body += encode_game_id(entry.game_id)
    write_varint(body, entry.ply)
    return bytes(body), _id_of(encoded, entry.task.byte)


def encode_pool(
    metadata: Mapping[str, str],
    positions: Iterable[PoolPosition],
    *,
    band_floor: int,
    band_width: int,
    band_count: int,
) -> bytes:
    """The payload of a pool holding `positions` (any order; they are sorted).

    Raises `PoolFileError` for an invalid position, a rating outside every band, or two
    records with the same position id."""
    _check_band_shape(band_floor, band_width, band_count)
    bands = Bands(band_floor, band_width, (0,) * band_count)
    keyed = []
    for entry in positions:
        if bands.band_of(entry.rating) is None:
            raise PoolFileError(f"rating {entry.rating} is outside the bands")
        body, pid = _encode_record(entry)
        keyed.append((entry.rating, pid, body))
    keyed.sort()
    if len(keyed) > MAX_RECORDS:
        raise PoolFileError(f"more than {MAX_RECORDS} records")
    sizes = [0] * band_count
    seen: set[bytes] = set()
    for rating, pid, _body in keyed:
        if pid in seen:
            raise PoolFileError(f"duplicate position id {pid.hex()}")
        seen.add(pid)
        sizes[(rating - band_floor) // band_width] += 1

    out = bytearray(MAGIC)
    out += bytes((VERSION_MAJOR, VERSION_MINOR))
    keys = sorted(metadata, key=lambda k: k.encode("utf-8"))
    write_varint(out, len(keys))
    for key in keys:
        write_str(out, key)
        write_str(out, metadata[key])
    for value in (band_floor, band_width, band_count, *sizes):
        write_varint(out, value)
    for _rating, _pid, body in keyed:
        write_varint(out, len(body))
        out += body
    return bytes(out)


def dumps(
    metadata: Mapping[str, str],
    positions: Iterable[PoolPosition],
    *,
    band_floor: int,
    band_width: int,
    band_count: int,
) -> bytes:
    """The bytes of a pool file: `encode_pool` in the §3.1 container."""
    payload = encode_pool(
        metadata, positions, band_floor=band_floor, band_width=band_width, band_count=band_count
    )
    return compress(payload)


# --- reading -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PoolProblem:
    """Why a pool could not be read: shown, never raised into the UI."""

    path: Path
    detail: str


class Pool:
    """A loaded pool. Records are indexed 0 ... len - 1 in file order: by (rating, position id).

    The cheap per-record fields (rating, task, position id) are read at load; `position(i)`
    builds and validates the board of one record."""

    __slots__ = ("_by_id", "_ids", "_payload", "_ratings", "_starts", "_tasks", "bands", "metadata")

    def __init__(self, payload: bytes) -> None:
        """Parse `payload` (decompressed); raises `PoolFileError` on any failed check."""
        reader = Reader(payload)
        if reader.take(4) != MAGIC:
            raise PoolFileError("not a pool file (bad magic)")
        major = reader.u8()
        reader.u8()  # minor: any value is accepted
        if major != VERSION_MAJOR:
            raise PoolFileError(f"unsupported pool version {major} (expected {VERSION_MAJOR})")
        self.metadata = _read_metadata(reader)
        floor, width, count = reader.varint(), reader.varint(), reader.varint()
        _check_band_shape(floor, width, count)
        sizes = tuple(reader.varint() for _ in range(count))
        if sum(sizes) > MAX_RECORDS:
            raise PoolFileError(f"more than {MAX_RECORDS} records")
        self.bands = Bands(floor, width, sizes)
        self._payload = payload
        self._starts: list[int] = []
        self._ratings: list[int] = []
        self._tasks: list[int] = []
        self._ids: list[bytes] = []
        previous: tuple[int, bytes] | None = None
        for band, size in enumerate(sizes):
            low, high = floor + band * width, floor + (band + 1) * width
            for _ in range(size):
                start, rating, task, pid = _scan_record(reader, payload)
                if not low <= rating < high:
                    raise PoolFileError(f"rating {rating} outside its band [{low}, {high})")
                if previous is not None and (rating, pid) <= previous:
                    raise PoolFileError(
                        "records are not sorted by (rating, position id) or repeat an id"
                    )
                previous = (rating, pid)
                self._starts.append(start)
                self._ratings.append(rating)
                self._tasks.append(task)
                self._ids.append(pid)
        if reader.remaining:
            raise PoolFileError("trailing bytes after the last record")
        self._by_id = {pid: i for i, pid in enumerate(self._ids)}
        if len(self._by_id) != len(self._ids):  # sorted by (rating, id): a repeat across ratings
            raise PoolFileError("a position id occurs twice")

    def __len__(self) -> int:
        return len(self._ids)

    def rating(self, index: int) -> int:
        return self._ratings[index]

    def task(self, index: int) -> Task:
        return Task.from_byte(self._tasks[index])

    def position_id(self, index: int) -> bytes:
        return self._ids[index]

    def index_of(self, pid: bytes) -> int | None:
        """The record holding position id `pid`, or None (a later pool may have dropped it)."""
        return self._by_id.get(pid)

    def ratings(self) -> Sequence[int]:
        """Every record's rating, in record order (ascending)."""
        return tuple(self._ratings)

    def position(self, index: int) -> PoolPosition:
        """Decode and fully validate record `index`; raises `PoolFileError` if it is invalid."""
        reader = Reader(self._payload, self._starts[index])
        try:
            board = board_from_native(read_position(reader))  # bridge: removed by card 07b
        except PoolFileError:
            raise
        except SetFileError as exc:
            raise PoolFileError(f"record {index}: {exc}") from None
        if board.is_game_over():
            raise PoolFileError(f"record {index}: position is game over: {board.fen()}")
        task = Task.from_byte(reader.u8())
        rating = reader.varint()
        game_id = decode_game_id(reader.take(GAME_BYTES))
        ply = reader.varint()
        return PoolPosition(board, task, rating, game_id, ply)

    def validate(self) -> None:
        """Decode every record (`PoolFileError` on the first invalid one)."""
        for index in range(len(self)):
            self.position(index)


def _read_metadata(reader: Reader) -> dict[str, str]:
    metadata: dict[str, str] = {}
    previous: bytes | None = None
    for _ in range(reader.varint()):
        key = reader.str()
        value = reader.str()
        raw = key.encode("utf-8")
        if previous is not None and raw <= previous:
            raise PoolFileError("metadata keys must be unique and sorted")
        previous = raw
        metadata[key] = value
    return metadata


def _scan_record(reader: Reader, payload: bytes) -> tuple[int, int, int, bytes]:
    """Check one record's framing and cheap fields: (position start, rating, task, id)."""
    length = reader.varint()
    record = reader.sub(length)
    start = record.pos
    occupancy = record.u64le()
    pieces = occupancy.bit_count()
    packed = record.take((pieces + 1) // 2)
    for i in range(pieces):
        code = packed[i // 2] >> (4 * (i % 2)) & 0x0F
        if code not in _VALID_CODES:
            raise PoolFileError(f"invalid piece code {code} in record at offset {start}")
    if pieces % 2 and packed[-1] >> 4:
        raise PoolFileError(f"non-zero padding nibble in record at offset {start}")
    state = record.u8()
    if state & _STATE_CASTLING:
        raise PoolFileError(f"position with castling rights in record at offset {start}")
    if state >> 5 >= _STATE_EP_INVALID:
        raise PoolFileError(f"invalid en passant index in record at offset {start}")
    position_bytes = payload[start : record.pos]
    task = record.u8()
    Task.from_byte(task)
    rating = record.varint()
    decode_game_id(record.take(GAME_BYTES))
    record.varint()  # ply
    # Remaining bytes are the extension of later minor versions (ignored).
    return start, rating, task, _id_of(position_bytes, task)


def loads(data: bytes) -> Pool:
    """Parse the bytes of a pool file; raises `PoolFileError` on any failed check."""
    if len(data) > MAX_FILE_BYTES:
        raise PoolFileError(f"file larger than {MAX_FILE_BYTES:,} bytes")
    try:
        payload = decompress(data)
    except PoolFileError:
        raise
    except SetFileError as exc:
        raise PoolFileError(str(exc)) from None
    try:
        return Pool(payload)
    except PoolFileError:
        raise
    except SetFileError as exc:  # a primitive (varint, str, EOF) failed
        raise PoolFileError(str(exc)) from None


def read_pool(path: Path) -> Pool:
    """Read a pool file; `OSError` propagates, any format problem is a `PoolFileError`."""
    with path.open("rb") as f:
        data = f.read(MAX_FILE_BYTES + 1)
    return loads(data)


def load_pool(path: Path) -> Pool | PoolProblem:
    """`read_pool`, with every failure turned into a `PoolProblem`."""
    try:
        return read_pool(path)
    except (OSError, PoolFileError) as exc:
        return PoolProblem(path, str(exc))
