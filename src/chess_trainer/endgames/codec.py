"""Endgame position files (`.wpend`): the payload and its decoder. See SPEC.md §12.9.

A file holds the pregenerated positions of one endgame template: raw positions (§3.5) with
their role, move budget and flags, no moves. It uses the `.wpset` container (§3.1: one
checksummed zstd frame) and primitives (§3.2), so a file is validated exactly as strictly.
The writer is a build-time script (`scripts/endgames/posfile.py`); only the reader ships.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import chess

from chess_trainer.setfile import SetFileError, decompress
from chess_trainer.setfile.binary import Reader
from chess_trainer.setfile.position import read_position

MAGIC = b"WPEG"
VERSION_MAJOR = 1
VERSION_MINOR = 0
MAX_POSITIONS = 1000
MAX_VARIANTS = 64
MAX_HOLD_MOVES = 100
FLAG_FEATURED = 0b01
FLAG_HINT = 0b10
_KNOWN_FLAGS = FLAG_FEATURED | FLAG_HINT
MAX_FILE_BYTES = 1 << 20
"""Larger files are rejected unread; a real file is a few KB."""


class EndgameFileError(SetFileError):
    """A position file that fails a check of SPEC §12.9."""


class Role(enum.IntEnum):
    """What the user does in a position: win it (White) or hold the draw (Black)."""

    ATTACK = 0
    DEFEND = 1

    @property
    def user_color(self) -> chess.Color:
        """The side the user plays in a stored (canonical) position."""
        return chess.WHITE if self is Role.ATTACK else chess.BLACK


class GoalKind(enum.IntEnum):
    MATE = 0
    PROMOTE = 1
    CONVERT = 2
    HOLD = 3


_MATERIAL = re.compile(r"K[QRBNP]*vK[QRBNP]*")
_PROMOTION_PIECES = (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)


@dataclass(frozen=True, slots=True, eq=True)
class Goal:
    """What completes the position: mate, promote to `piece`, reach `material` (canonical
    colours, White first, e.g. `KQvK` after winning the rook) or hold for `moves` moves."""

    kind: GoalKind
    moves: int = 0
    piece: int = 0
    material: str | None = None

    def swapped(self) -> Goal:
        """The same goal after a colour swap: the material is written Black side first."""
        if self.material is None:
            return self
        white, black = self.material.split("v")
        return Goal(self.kind, self.moves, self.piece, f"{black}v{white}")


@dataclass(frozen=True, slots=True, eq=True)
class Variant:
    """One way a theme is played: its role and goal. Records refer to variants by index."""

    theme: str
    role: Role
    goal: Goal


@dataclass(frozen=True, slots=True, eq=True)
class EndgamePosition:
    """One stored position. `budget` is the user's move limit, None for goals without one.

    `board` is shared, not copied; callers must not mutate it (use `.copy()`).
    """

    board: chess.Board
    theme: str
    role: Role
    goal: Goal
    optimal_length: int
    budget: int | None
    featured: bool
    hint_key: str | None


@dataclass(frozen=True, slots=True, eq=True)
class EndgameFile:
    template_id: str
    generator_version: int
    positions: tuple[EndgamePosition, ...]

    def of_role(self, role: Role) -> tuple[EndgamePosition, ...]:
        return tuple(p for p in self.positions if p.role is role)

    @property
    def themes(self) -> tuple[str, ...]:
        """The themes present, in first-appearance order."""
        return tuple(dict.fromkeys(p.theme for p in self.positions))


def _read_variant(reader: Reader) -> Variant:
    theme = reader.str()
    if not theme:
        raise EndgameFileError("empty theme id")
    role_code, kind_code = reader.u8(), reader.u8()
    try:
        role, kind = Role(role_code), GoalKind(kind_code)
    except ValueError:
        raise EndgameFileError(f"unknown role {role_code} or goal {kind_code}") from None
    if kind is GoalKind.MATE:
        goal = Goal(kind)
    elif kind is GoalKind.PROMOTE:
        piece = reader.u8()
        if piece not in _PROMOTION_PIECES:
            raise EndgameFileError(f"cannot promote to piece type {piece}")
        goal = Goal(kind, piece=piece)
    elif kind is GoalKind.CONVERT:
        material = reader.str()
        if not _MATERIAL.fullmatch(material):
            raise EndgameFileError(f"not a material: {material!r}")
        goal = Goal(kind, material=material)
    else:
        moves = reader.varint()
        if not 1 <= moves <= MAX_HOLD_MOVES:
            raise EndgameFileError(f"hold moves out of range: {moves}")
        goal = Goal(kind, moves=moves)
    return Variant(theme, role, goal)


def _read_position_record(reader: Reader, variants: Sequence[Variant]) -> EndgamePosition:
    board = read_position(reader)
    if board.castling_rights:
        raise EndgameFileError("endgame positions have no castling rights")
    index = reader.varint()
    if index >= len(variants):
        raise EndgameFileError(f"variant {index} out of range")
    variant = variants[index]
    flags = reader.u8()
    if flags & ~_KNOWN_FLAGS:
        raise EndgameFileError(f"reserved flag bits set: {flags:#04x}")
    optimal_length = reader.varint()
    budget = reader.varint()
    if optimal_length < 1:
        raise EndgameFileError("optimal length must be at least 1")
    if budget and budget < optimal_length:
        raise EndgameFileError(f"budget {budget} is below the optimal length {optimal_length}")
    hint_key = reader.str() if flags & FLAG_HINT else None
    # Remaining bytes are the record extension (§12.9); v1.x readers ignore it.
    return EndgamePosition(
        board,
        variant.theme,
        variant.role,
        variant.goal,
        optimal_length,
        budget or None,
        bool(flags & FLAG_FEATURED),
        hint_key,
    )


def _read_header(reader: Reader) -> tuple[str, int, list[Variant], int]:
    """The template id, generator version, variants and position count, validated."""
    if reader.take(4) != MAGIC:
        raise EndgameFileError("not an endgame position file (bad magic)")
    major = reader.u8()
    reader.u8()  # minor: any value is accepted
    if major != VERSION_MAJOR:
        raise EndgameFileError(f"unsupported endgame file version {major}")
    template_id = reader.str()
    if not template_id:
        raise EndgameFileError("empty template id")
    generator_version = reader.varint()
    variant_count = reader.varint()
    if not 1 <= variant_count <= MAX_VARIANTS:
        raise EndgameFileError(f"variant count out of range: {variant_count}")
    variants = [_read_variant(reader) for _ in range(variant_count)]
    if len({(v.theme, v.role) for v in variants}) != len(variants):
        raise EndgameFileError("duplicate variant")
    count = reader.varint()
    if not 1 <= count <= MAX_POSITIONS:
        raise EndgameFileError(f"position count out of range: {count}")
    return template_id, generator_version, variants, count


def decode_payload(payload: bytes) -> EndgameFile:
    """Parse and validate a decompressed payload."""
    reader = Reader(payload)
    template_id, generator_version, variants, count = _read_header(reader)
    positions = []
    for _ in range(count):
        record = reader.sub(reader.varint())
        positions.append(_read_position_record(record, variants))
    if reader.remaining:
        raise EndgameFileError("trailing bytes after the last record")
    return EndgameFile(template_id, generator_version, tuple(positions))


def payload_roles(payload: bytes) -> tuple[str, frozenset[Role]]:
    """The template id and the roles the payload holds positions for, without building the
    positions: the header, the variants and every record's framing and variant are checked,
    the positions' squares are skipped (`decode_payload` checks those when they are played).
    Much cheaper than a full decode: what the endgame page needs of every file (§12.13)."""
    reader = Reader(payload)
    template_id, _version, variants, count = _read_header(reader)
    roles: set[Role] = set()
    for _ in range(count):
        record = reader.sub(reader.varint())
        occupancy = record.u64le()
        record.take((occupancy.bit_count() + 1) // 2)  # a nibble per piece (§3.5)
        record.u8()  # the state byte
        index = record.varint()
        if index >= len(variants):
            raise EndgameFileError(f"variant {index} out of range")
        roles.add(variants[index].role)
    if reader.remaining:
        raise EndgameFileError("trailing bytes after the last record")
    return template_id, frozenset(roles)


def loads(data: bytes) -> EndgameFile:
    """Parse and fully validate the bytes of a `.wpend` file."""
    if len(data) > MAX_FILE_BYTES:
        raise EndgameFileError(f"file larger than {MAX_FILE_BYTES:,} bytes")
    return decode_payload(decompress(data))


def roles_of(data: bytes) -> tuple[str, frozenset[Role]]:
    """`payload_roles` of the bytes of a `.wpend` file (its checksum is verified)."""
    if len(data) > MAX_FILE_BYTES:
        raise EndgameFileError(f"file larger than {MAX_FILE_BYTES:,} bytes")
    return payload_roles(decompress(data))


def read_file(path: Path) -> EndgameFile:
    """Read a file; `OSError` propagates, any format problem is an `EndgameFileError`."""
    with path.open("rb") as f:
        data = f.read(MAX_FILE_BYTES + 1)
    return loads(data)
