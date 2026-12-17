"""The `.wpsave` save-file format: container, canonical JSON, records, portable names, and the
reading checks. See SPEC.md §16.4 to §16.7 (and DESIGN §9 of docs/sync/DESIGN.md).

Pure and Qt-free. `encode` writes a `SaveFile` deterministically (the same data gives the same
bytes for one zstd version, §16.4); `decode`, `read` and `read_manifest` check a file against
every rule of §16.6 and raise a `SaveFileError` subclass, never anything else, for one that
breaks a rule (an `OSError` opening or reading a path is the caller's "cannot read", §16.15);
`verify` is `read` without keeping the events (an export's read-back, §16.9).
Records validate themselves when constructed, and `encode` reads back the events member it
wrote, so a writer cannot build a file a reader rejects.

The events member is framed, read, cross-checked and written natively (`chesscore`'s events
codec, native DESIGN §14.7): one call per member or file. The native fast path takes the plain
event lines; every other line (one with `d`, anything unusual, every line in error) is read
here by `_parse` and `_event_fields`, which word every per-line error.

Writers write format 4 (§16.5): member 5 is `endgame_attempts.jsonl.zst`, member 6
`puzzle_attempts.jsonl.zst`, member 7 `mistakes.jsonl.zst`. Readers also read format 3
(schema 8), which has no member 7 and reads as a file without mistakes; format 2 (schema 7),
which has neither member 6 nor 7 and reads as a file without puzzle attempts or mistakes; and
format 1 (schema 6), whose member 5 `endgames.jsonl.zst` (the themed trainer's statistics) is
checked only as a member and ignored: such a file reads as one without endgame or puzzle
attempts or mistakes.
"""

from __future__ import annotations

import functools
import hashlib
import io
import itertools
import json
import math
import operator
import re
import struct
import unicodedata
import uuid
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any, BinaryIO, ClassVar, NoReturn

import zstandard

from chess_trainer import chesscore
from chess_trainer.clock import MAX_TS_MS
from chess_trainer.scheduling.strategies import strategy_from_config
from chess_trainer.settings.synced import (
    DEVICE_LOCAL_PLAYER_EVAL_SETTINGS,
    DEVICE_LOCAL_SETTINGS,
)
from chess_trainer.storage.db import SCHEMA_VERSION
from chess_trainer.storage.endgame_attempts import (
    AttemptError,
    EndgameAttempt,
    Mode,
    Outcome,
    Reason,
    Target,
)
from chess_trainer.storage.events import EventType
from chess_trainer.storage.events import TombstoneKind as TombstoneKind
from chess_trainer.storage.mistakes import Mistake, MistakeError, MistakeKind, MistakeMode
from chess_trainer.storage.puzzle_attempts import PuzzleAttempt, PuzzleReason
from chess_trainer.storage.sync_meta import DeviceNameError, check_device_name

FORMAT = 4
"""The container format this module writes, and the newest it reads (§16.16)."""
FORMAT_3 = 3
"""The format before the mistakes log, which readers still read (§16.5)."""
FORMAT_2 = 2
"""The format before rated puzzles, which readers still read (§16.5)."""
FORMAT_1 = 1
"""The format before rated endgames, which readers still read (§16.5)."""
FORMATS = (FORMAT_1, FORMAT_2, FORMAT_3, FORMAT)
FORMAT_1_SCHEMA_VERSION = 6
"""The schema a format-1 file records."""
FORMAT_2_SCHEMA_VERSION = 7
"""The schema a format-2 file records."""
FORMAT_3_SCHEMA_VERSION = 8
"""The schema a format-3 file records."""
MIN_SCHEMA_VERSION = 9
"""The oldest database schema a format-4 file records (§16.5)."""
_OLD_SCHEMA_VERSIONS = {
    FORMAT_1: FORMAT_1_SCHEMA_VERSION,
    FORMAT_2: FORMAT_2_SCHEMA_VERSION,
    FORMAT_3: FORMAT_3_SCHEMA_VERSION,
}
"""The one schema each older format records."""
SUFFIX = ".wpsave"

MANIFEST = "manifest.json"
EVENTS = "events.jsonl.zst"
KNOWN_SETS = "known_sets.jsonl.zst"
TOMBSTONES = "tombstones.jsonl.zst"
ENDGAME_ATTEMPTS = "endgame_attempts.jsonl.zst"
PUZZLE_ATTEMPTS = "puzzle_attempts.jsonl.zst"
MISTAKES = "mistakes.jsonl.zst"
FORMAT_1_ENDGAMES = "endgames.jsonl.zst"
"""Member 5 of a format-1 file: the themed trainer's statistics, read as a member and ignored."""
SETTINGS = "settings.json"
OPENINGS = "openings.json"
FILES_PREFIX = "files/"
MEMBERS = (
    MANIFEST,
    EVENTS,
    KNOWN_SETS,
    TOMBSTONES,
    ENDGAME_ATTEMPTS,
    PUZZLE_ATTEMPTS,
    MISTAKES,
    SETTINGS,
    OPENINGS,
)
"""The members of §16.5 in their order; then the `files/` members, sorted by name."""
REQUIRED_MEMBERS = MEMBERS[:-1]
FORMAT_3_MEMBERS = tuple(name for name in MEMBERS if name != MISTAKES)
"""The members of a format-3 file."""
FORMAT_2_MEMBERS = (MANIFEST, EVENTS, KNOWN_SETS, TOMBSTONES, ENDGAME_ATTEMPTS, SETTINGS, OPENINGS)
"""The members of a format-2 file."""
FORMAT_1_MEMBERS = (MANIFEST, EVENTS, KNOWN_SETS, TOMBSTONES, FORMAT_1_ENDGAMES, SETTINGS, OPENINGS)
"""The members of a format-1 file."""
DOCUMENT_MEMBERS = frozenset({MANIFEST, SETTINGS, OPENINGS})
"""The JSON members with the smaller size limit (§16.6 rule 3)."""

MAX_MEMBERS = 65_535
MAX_CONTENT_BYTES = 256 * 1024 * 1024
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_STRING_BYTES = 4096
MAX_INT = 2**53 - 1
MAX_OFFSET_S = 86_400
"""UTC offsets are in (-86400, 86400) seconds."""
MAX_APP_VERSION_CHARS = 100
MAX_PLY = 254
MAX_PUZZLE_COUNT = 1_000_000
MAX_FILE_NAME_BYTES = 255
COMPRESSION_LEVEL = 9
"""zstd level of the `.zst` members (§16.4): not `.wpset`'s 19, so export on quit stays fast."""

ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
ZIP_CREATE_SYSTEM = 3
ZIP_EXTERNAL_ATTR = 0o100644 << 16

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_ZSTD_HEADER_MAX = 18
"""The largest zstd frame header: magic, descriptor, window, dictionary id, content size."""
_FEED_BYTES = 512
"""zstd input per step, which bounds the output per step (≤ 32768:1, so 16 MiB)."""
_READ_BYTES = 64 * 1024
_ZIP_FLAG_ENCRYPTED = 0x1
_ZIP_FLAG_UTF8 = 0x800

_HEX32 = re.compile(r"[0-9a-f]{32}")

_HEX64 = re.compile(r"[0-9a-f]{64}")
_CANONICAL_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_UCI = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

NOT_PORTABLE_CHARACTERS = frozenset([chr(c) for c in range(0x20)] + ["\x7f", *'<>:"/\\|?*'])
"""Characters a portable file name never holds (§16.4)."""
_WINDOWS_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10))}
    | {f"lpt{n}" for n in range(1, 10)}
)


# --- errors ------------------------------------------------------------------------------


class SaveFileError(ValueError):
    """A save file breaks a rule of SPEC §16.6, or data cannot be written as one.

    `rule` is the §16.6 rule that failed (1 archive, 2 names, 3 sizes, 4 manifest,
    5 records); `member` and `line` say where, when known; `detail` is the message alone."""

    rule: ClassVar[int] = 0

    def __init__(self, detail: str, *, member: str | None = None, line: int | None = None):
        where = "" if member is None else member if line is None else f"{member} line {line}"
        super().__init__(f"{where}: {detail}" if where else detail)
        self.detail = detail
        self.member = member
        self.line = line

    def at(self, member: str, line: int | None = None) -> SaveFileError:
        """The same error, placed in `member` (and `line`) unless it already has a place."""
        if self.member is not None:
            return self
        return type(self)(self.detail, member=member, line=line)


class ArchiveError(SaveFileError):
    """Not a ZIP archive, a damaged one, or a member that is not plainly stored (rule 1)."""

    rule = 1


class MemberNameError(SaveFileError):
    """A member name that is unsafe, unexpected or not portable (rule 2)."""

    rule = 2


class DuplicateMemberError(MemberNameError):
    """Two member names that are the same after NFC and case folding (§16.4)."""


class MissingMemberError(MemberNameError):
    """A required member is missing."""


class LimitError(SaveFileError):
    """A member, line or the archive is above a size limit (rule 3)."""

    rule = 3


class FramingError(SaveFileError):
    """A `.zst` member that is not one checksummed frame with its content size, or a JSONL
    member that is not a sequence of `\\n`-terminated lines (rule 3)."""

    rule = 3


class ManifestError(SaveFileError):
    """The manifest is malformed or does not describe the members (rule 4)."""

    rule = 4


class MemberMismatchError(ManifestError):
    """A member's size or SHA-256 differs from the manifest's."""


class NewerVersionError(SaveFileError):
    """The file needs a newer app (§16.11): `app_version` is the writer's, when readable."""

    rule = 4

    def __init__(
        self,
        detail: str,
        *,
        member: str | None = None,
        line: int | None = None,
        app_version: str | None = None,
    ):
        super().__init__(detail, member=member, line=line)
        self.app_version = app_version

    def at(self, member: str, line: int | None = None) -> SaveFileError:
        if self.member is not None:
            return self
        return type(self)(self.detail, member=member, line=line, app_version=self.app_version)


class NewerFormatError(NewerVersionError):
    """`format` above `FORMAT`."""


class NewerSchemaError(NewerVersionError):
    """`schema_version` above this app's database schema."""


class RecordError(SaveFileError):
    """A record (or settings, openings) that is malformed or fails a cross-check (rule 5)."""

    rule = 5


class _Invalid(Exception):
    """A field-level problem, placed in its member and line by the caller."""


# --- canonical JSON ----------------------------------------------------------------------


_ENCODER = json.JSONEncoder(
    ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
)
"""The encoder `json.dumps` builds for these options on every call, built once. Each `encode`
makes its own C encoder and circular-reference markers, so calls share nothing else."""


def canonical_json(value: object) -> bytes:
    """`value` as canonical JSON (§16.4): sorted keys, compact, UTF-8, then `\\n`."""
    try:
        return _ENCODER.encode(value).encode("utf-8") + b"\n"
    except (TypeError, ValueError, RecursionError) as exc:
        raise SaveFileError(f"not representable as JSON: {exc}") from None


class _JsonError(Exception):
    pass


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        seen: set[str] = set()
        for key, _ in pairs:
            if key in seen:
                raise _JsonError(f"repeated key {key!r}")
            seen.add(key)
    return obj


def _constant(name: str) -> NoReturn:
    raise _JsonError(f"{name} is not allowed")


def _float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _JsonError(f"number out of range: {text}")
    return value


_DECODER = json.JSONDecoder(object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_float)


def _parse(data: bytes) -> object:
    """One JSON value from UTF-8 `data`: no repeated keys, `NaN` or infinities."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Invalid(f"not UTF-8 (byte {exc.start})") from None
    try:
        return _DECODER.decode(text)
    except _JsonError as exc:
        raise _Invalid(str(exc)) from None
    except (ValueError, RecursionError) as exc:
        raise _Invalid(f"not JSON: {exc}") from None


def _check_json(value: object, what: str) -> None:
    """`value` is plain JSON (dict, list, str, int, finite float, bool, None) whose strings are
    valid Unicode, so that it encodes as canonical JSON."""
    stack = [value]
    seen: set[int] = set()  # containers already checked (and no endless walk of a cycle)
    while stack:
        item = stack.pop()
        if isinstance(item, dict | list):
            if id(item) in seen:
                continue
            seen.add(id(item))
        if isinstance(item, str):
            _utf8_size(item, what)
        elif isinstance(item, dict):
            for key in item:
                if not isinstance(key, str):
                    raise _Invalid(f"{what} has a key that is not a string: {key!r}")
                _utf8_size(key, what)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise _Invalid(f"{what} holds {item}")
        elif item is not None and not isinstance(item, int):
            raise _Invalid(f"{what} holds a value that is not JSON: {item!r}")


def _utf8_size(text: str, what: str) -> int:
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise _Invalid(f"{what} is not valid Unicode: {text!r}") from None


# --- field checks ------------------------------------------------------------------------


def _check_int(what: str, value: int, low: int = -MAX_INT, high: int = MAX_INT) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _Invalid(f"{what} must be an integer in {low}..{high}: {value!r}")


def _check_offset(what: str, value: int) -> None:
    _check_int(what, value, -MAX_OFFSET_S + 1, MAX_OFFSET_S - 1)


def _check_str(what: str, value: str, *, max_bytes: int = MAX_STRING_BYTES) -> None:
    if not isinstance(value, str) or not value:
        raise _Invalid(f"{what} must be a non-empty string: {value!r}")
    if _utf8_size(value, what) > max_bytes:
        raise _Invalid(f"{what} is longer than {max_bytes} bytes")


def _get(obj: Mapping[str, object], key: str, path: str = "") -> object:
    """`obj[key]`; `path` prefixes the key in messages (`"d."` for an event's data)."""
    if key not in obj:
        raise _Invalid(f'"{path}{key}" is missing')
    return obj[key]


def _int(obj: Mapping[str, object], key: str, path: str = "") -> int:
    value = _get(obj, key, path)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Invalid(f'"{path}{key}" must be an integer: {value!r}')
    return value


def _opt_int(obj: Mapping[str, object], key: str) -> int | None:
    return _int(obj, key) if key in obj else None


def _str(obj: Mapping[str, object], key: str) -> str:
    value = _get(obj, key)
    if not isinstance(value, str):
        raise _Invalid(f'"{key}" must be a string: {value!r}')
    return value


def _object(obj: Mapping[str, object], key: str) -> dict[str, object]:
    value = _get(obj, key)
    if not isinstance(value, dict):
        raise _Invalid(f'"{key}" must be an object: {value!r}')
    return value


@functools.lru_cache(maxsize=4096)
def _uuid_of_hex(text: str) -> uuid.UUID | None:
    """`text` as an id if it is 32 lowercase hex digits: few distinct values (origins, sets)
    on every line, each parsed once."""
    return uuid.UUID(hex=text) if _HEX32.fullmatch(text) else None


def _hex_id(text: object, what: str) -> uuid.UUID:
    """A 16-byte id written as 32 lowercase hex digits (§16)."""
    parsed = _uuid_of_hex(text) if isinstance(text, str) else None
    if parsed is None:
        raise _Invalid(f"{what} must be 32 lowercase hex digits: {text!r}")
    return parsed


def _id(obj: Mapping[str, object], key: str) -> uuid.UUID:
    return _hex_id(_get(obj, key), f'"{key}"')


def _digest(text: object, what: str) -> bytes:
    if not isinstance(text, str) or not _HEX64.fullmatch(text):
        raise _Invalid(f"{what} must be 64 lowercase hex digits: {text!r}")
    return bytes.fromhex(text)


# --- portable names ----------------------------------------------------------------------


def portable_name_problem(name: str) -> str | None:
    """Why `name` is not a portable file name (§16.4), or `None` if it is."""
    try:
        size = len(name.encode("utf-8"))
    except UnicodeEncodeError:
        return "is not valid Unicode"
    if not 1 <= size <= MAX_FILE_NAME_BYTES:
        return f"must be 1 to {MAX_FILE_NAME_BYTES} bytes of UTF-8"
    if unicodedata.normalize("NFC", name) != name:
        return "is not NFC-normalised"
    if bad := sorted(set(name) & NOT_PORTABLE_CHARACTERS):
        return f"holds a character not allowed in file names: {''.join(bad)!r}"
    if name.startswith("."):
        return "starts with a dot"
    if name.endswith((".", " ")):
        return "ends with a dot or a space"
    if name.split(".", 1)[0].lower() in _WINDOWS_DEVICE_NAMES:
        return "is a Windows device name"
    return None


def is_portable_name(name: str) -> bool:
    return portable_name_problem(name) is None


def same_name_key(name: str) -> str:
    """Names are the same (§16.4) when their keys are equal: NFC, then case folding."""
    return unicodedata.normalize("NFC", name).casefold()


class FileKind(StrEnum):
    """The user's files a save carries, by folder (§16.5)."""

    ANALYSIS = "analysis"
    OPENING_ICON = "opening_icon"
    OPENING = "opening"
    REPORT = "report"
    SET = "set"

    @property
    def folder(self) -> str:
        """The folder under `files/` (and its §4.1 source folder's role)."""
        return _FOLDERS[self]

    @classmethod
    def of_folder(cls, folder: str) -> FileKind | None:
        return next((kind for kind, name in _FOLDERS.items() if name == folder), None)

    def matches(self, name: str) -> bool:
        """`name` has this folder's form (§16.5); portability is `is_portable_name`."""
        if self in (FileKind.ANALYSIS, FileKind.OPENING, FileKind.SET):
            suffix = ".pgn" if self is FileKind.ANALYSIS else ".wpset"
            return name[-len(suffix) :].lower() == suffix
        suffix = ".png" if self is FileKind.OPENING_ICON else ".json"
        stem = name.removesuffix(suffix)
        return stem != name and bool(_CANONICAL_UUID.fullmatch(stem))


_FOLDERS = {
    FileKind.ANALYSIS: "analysis",
    FileKind.OPENING_ICON: "opening_icons",
    FileKind.OPENING: "openings",
    FileKind.REPORT: "reports",
    FileKind.SET: "sets",
}


def file_name_problem(kind: FileKind, name: str) -> str | None:
    """Why `name` cannot be a file of `kind` in a save (§16.5), or `None`."""
    if problem := portable_name_problem(name):
        return f"file name {name!r} {problem}"
    if not kind.matches(name):
        return f"file name {name!r} is not of the form of files/{kind.folder}/"
    return None


# --- records -----------------------------------------------------------------------------


_EVENT_FIELDS = ("i", "sh", "p", "m", "ok", "d")
"""The event keys only some types use (§16.5)."""
_EVENT_USES: dict[EventType, tuple[frozenset[str], frozenset[str]]] = {
    EventType.CYCLE_STARTED: (frozenset({"d"}), frozenset()),
    EventType.SCHEDULE_CHANGED: (frozenset({"d"}), frozenset()),
    EventType.PUZZLE_SHOWN: (frozenset({"i"}), frozenset({"d"})),
    EventType.MOVE_ATTEMPTED: (frozenset({"i", "sh", "p", "m", "ok"}), frozenset({"d"})),
    EventType.PUZZLE_SOLVED: (frozenset({"i", "sh"}), frozenset()),
    EventType.GOAL_REACHED: (frozenset({"d"}), frozenset()),
    EventType.RUN_ARCHIVED: (frozenset({"d"}), frozenset()),
}
"""Per event type: the keys of `_EVENT_FIELDS` it requires, and those it may have."""
_EVENT_ALLOWED = {type_: required | optional for type_, (required, optional) in _EVENT_USES.items()}
"""Per event type: the keys of `_EVENT_FIELDS` it may have at all."""


@dataclass(frozen=True, slots=True)
class EventRecord:
    """One line of `events.jsonl.zst` (§16.5): an `events` row without its local `id`.

    `shown_seq` is the presentation's `origin_seq` (its `shown_id` on the writing device);
    `data` is the event's `data` object. Fields a type does not use are `None`."""

    origin: uuid.UUID
    origin_seq: int
    ord: int
    type: EventType
    ts_ms: int
    utc_offset_s: int
    set_id: uuid.UUID
    cycle: int
    puzzle_index: int | None = None
    shown_seq: int | None = None
    ply: int | None = None
    move_uci: str | None = None
    correct: bool | None = None
    data: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        try:
            _check_event(
                self.origin_seq,
                self.ord,
                self.type,
                self.ts_ms,
                self.utc_offset_s,
                self.cycle,
                self.puzzle_index,
                self.shown_seq,
                self.ply,
                self.move_uci,
                self.correct,
                self.data,
            )
        except _Invalid as exc:
            raise RecordError(str(exc)) from None

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        """Its place in the log order (§16.1)."""
        return (self.ord, self.origin.bytes, self.origin_seq)


_new_object = object.__new__
_set_field = object.__setattr__


def _prechecked_event(
    origin: uuid.UUID,
    origin_seq: int,
    ord_: int,
    type_: EventType,
    ts_ms: int,
    utc_offset_s: int,
    set_id: uuid.UUID,
    cycle: int,
    puzzle_index: int | None,
    shown_seq: int | None,
    ply: int | None,
    move_uci: str | None,
    correct: bool | None,
    data: None,
) -> EventRecord:
    """An `EventRecord` of a line the native fast path took, which has made `_check_event`'s
    checks (and `_event_fields`') already: built without making them again."""
    record: EventRecord = _new_object(EventRecord)
    _set_field(record, "origin", origin)
    _set_field(record, "origin_seq", origin_seq)
    _set_field(record, "ord", ord_)
    _set_field(record, "type", type_)
    _set_field(record, "ts_ms", ts_ms)
    _set_field(record, "utc_offset_s", utc_offset_s)
    _set_field(record, "set_id", set_id)
    _set_field(record, "cycle", cycle)
    _set_field(record, "puzzle_index", puzzle_index)
    _set_field(record, "shown_seq", shown_seq)
    _set_field(record, "ply", ply)
    _set_field(record, "move_uci", move_uci)
    _set_field(record, "correct", correct)
    _set_field(record, "data", data)
    return record


def _check_event(
    origin_seq: int,
    ord_: int,
    type_: EventType,
    ts_ms: int,
    utc_offset_s: int,
    cycle: int,
    puzzle_index: int | None,
    shown_seq: int | None,
    ply: int | None,
    move_uci: str | None,
    correct: bool | None,
    data: Mapping[str, object] | None,
) -> None:
    """An `EventRecord`'s checks on its field values, so `verify` makes none (§16.5)."""
    _check_int('"s"', origin_seq, 1)
    _check_int('"ts"', ts_ms, 0, MAX_TS_MS)
    _check_int('"ord"', ord_, ts_ms, MAX_TS_MS)
    _check_offset('"off"', utc_offset_s)
    _check_int('"c"', cycle, 1)
    if not isinstance(type_, EventType):
        raise _Invalid(f'"t" is not an event type: {type_!r}')
    required, allowed = _EVENT_USES[type_][0], _EVENT_ALLOWED[type_]
    values = (puzzle_index, shown_seq, ply, move_uci, correct, data)
    for key, value in zip(_EVENT_FIELDS, values, strict=True):
        if value is None and key in required:
            raise _Invalid(f'"{key}" is required for {type_}')
        if value is not None and key not in allowed:
            raise _Invalid(f'"{key}" is not used by {type_}')
    if puzzle_index is not None:
        _check_int('"i"', puzzle_index, 0, MAX_PUZZLE_COUNT - 1)
    if shown_seq is not None:
        _check_int('"sh"', shown_seq, 1)
    if ply is not None:
        _check_int('"p"', ply, 0, MAX_PLY)
        if ply % 2:
            raise _Invalid(f'"p" must be even: {ply}')
    if move_uci is not None and not (isinstance(move_uci, str) and _UCI.fullmatch(move_uci)):
        raise _Invalid(f'"m" must be a UCI move: {move_uci!r}')
    if data is not None:
        _check_data(type_, data, correct)


_EventView = tuple[int, int, int, int, int, int | None, EventType, int | None]
"""What the cross-checks and tallies read of an event: `ord`, origin, `origin_seq`, set,
`cycle`, `puzzle_index`, `type`, `shown_seq`, the ids as `UUID.int`. It orders and compares like
`UUID.bytes` (the log order's, §16.1) and is read and hashed in C, where `UUID` hashes in
Python."""
_EVENT_VIEW: Callable[[EventRecord], _EventView] = operator.attrgetter(
    "ord", "origin.int", "origin_seq", "set_id.int", "cycle", "puzzle_index", "type", "shown_seq"
)


def _check_data(type_: EventType, data: Mapping[str, object], correct: bool | None) -> None:
    """`d` holds what §5.4 allows for `type_`; other keys are kept as they are (§16.5)."""
    if not isinstance(data, dict):
        raise _Invalid(f'"d" must be an object: {data!r}')
    _check_json(data, '"d"')
    match type_:
        case EventType.CYCLE_STARTED:
            program_cycle = _int(data, "program_cycle", "d.")
            _check_int('"d.program_cycle"', program_cycle, 1)
            _check_strategy(data)
            if "start_day" in data:
                _check_day(data["start_day"])
                if program_cycle != 1:
                    raise _Invalid('"d.start_day" is allowed only with "program_cycle" 1')
        case EventType.SCHEDULE_CHANGED:
            _check_strategy(data)
        case EventType.PUZZLE_SHOWN:
            if _get(data, "mode", "d.") not in ("learn", "practice"):
                raise _Invalid(f'"d.mode" must be "learn" or "practice": {data["mode"]!r}')
        case EventType.MOVE_ATTEMPTED:
            hint = _get(data, "hint", "d.")
            if isinstance(hint, bool) or hint not in (1, 2):
                raise _Invalid(f'"d.hint" must be 1 or 2: {hint!r}')
            if correct:
                raise _Invalid('a hint ("d.hint") must have "ok" 0')
        case EventType.RUN_ARCHIVED:
            if "reason" in data and data["reason"] not in ("deleted", "set_removed"):
                raise _Invalid(f'"d.reason" must be "deleted" or "set_removed": {data["reason"]!r}')
        case EventType.GOAL_REACHED:
            _check_int('"d.quota"', _int(data, "quota", "d."), 0)
            _check_int('"d.solved_today"', _int(data, "solved_today", "d."), 0)


def _check_strategy(data: Mapping[str, object]) -> None:
    strategy = _get(data, "strategy", "d.")
    if not isinstance(strategy, dict):
        raise _Invalid(f'"d.strategy" must be an object: {strategy!r}')
    try:
        strategy_from_config(strategy)
    except (ValueError, TypeError) as exc:
        raise _Invalid(f'"d.strategy" is not a valid strategy: {exc}') from None


def _check_day(value: object) -> None:
    if isinstance(value, str) and _DAY.fullmatch(value):
        try:
            date.fromisoformat(value)
            return
        except ValueError:
            pass
    raise _Invalid(f'"d.start_day" must be a date YYYY-MM-DD: {value!r}')


@dataclass(frozen=True, slots=True)
class KnownSetRecord:
    """One line of `known_sets.jsonl.zst` (§16.5): a `known_sets` row, as `storage.KnownSet`."""

    set_id: uuid.UUID
    digest: bytes
    name: str
    puzzle_count: int
    first_seen_ms: int
    lines_digest: bytes | None = None

    def __post_init__(self) -> None:
        try:
            if len(self.digest) != 32:
                raise _Invalid('"digest" must be 32 bytes')
            if self.lines_digest is not None and len(self.lines_digest) != 32:
                raise _Invalid('"lines_digest" must be 32 bytes')
            _check_str('"name"', self.name)
            _check_int('"puzzle_count"', self.puzzle_count, 1, MAX_PUZZLE_COUNT)
            _check_int('"first_seen_ms"', self.first_seen_ms, 0, MAX_TS_MS)
        except _Invalid as exc:
            raise RecordError(str(exc)) from None


@dataclass(frozen=True, slots=True)
class TombstoneRecord:
    """One line of `tombstones.jsonl.zst` (§16.5): a `sync_tombstones` row (§16.3)."""

    origin: uuid.UUID
    origin_seq: int
    ord: int
    kind: TombstoneKind
    set_id: uuid.UUID | None = None
    cycles: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        try:
            _check_int('"s"', self.origin_seq, 1)
            _check_int('"ord"', self.ord, 0, MAX_TS_MS)
            if not isinstance(self.kind, TombstoneKind):
                raise _Invalid(f'"kind" is not a tombstone kind: {self.kind!r}')
            if self.kind is TombstoneKind.ERASE_ALL:
                for key, value in (("set", self.set_id), ("cycles", self.cycles)):
                    if value is not None:
                        raise _Invalid(f'"{key}" is not used by {self.kind}')
                return
            if self.set_id is None:
                raise _Invalid(f'"set" is required for {self.kind}')
            if not self.cycles:
                raise _Invalid(f'"cycles" must be a non-empty list for {self.kind}')
            for cycle in self.cycles:
                _check_int('"cycles"', cycle, 1)
            if any(a >= b for a, b in itertools.pairwise(self.cycles)):
                raise _Invalid(f'"cycles" must be strictly ascending: {list(self.cycles)}')
        except _Invalid as exc:
            raise RecordError(str(exc)) from None

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        return (self.ord, self.origin.bytes, self.origin_seq)


@dataclass(frozen=True, slots=True)
class EndgameAttemptRecord:
    """One line of `endgame_attempts.jsonl.zst` (§16.5, format 2): an `endgame_attempts` row,
    as `storage.EndgameAttempt`, with the table's checks and those of an event's `s`, `ts`,
    `ord` and `off`."""

    attempt: EndgameAttempt

    def __post_init__(self) -> None:
        a = self.attempt
        try:
            _check_int('"s"', a.origin_seq, 1)
            _check_int('"ts"', a.ts_ms, 0, MAX_TS_MS)
            _check_int('"ord"', a.ord, a.ts_ms, MAX_TS_MS)
            _check_offset('"off"', a.utc_offset_s)
        except _Invalid as exc:
            raise RecordError(str(exc)) from None

    @property
    def origin(self) -> uuid.UUID:
        return self.attempt.origin

    @property
    def origin_seq(self) -> int:
        return self.attempt.origin_seq

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        return self.attempt.log_key


@dataclass(frozen=True, slots=True)
class PuzzleAttemptRecord:
    """One line of `puzzle_attempts.jsonl.zst` (§16.5, format 3): a `puzzle_attempts` row, as
    `storage.PuzzleAttempt`, with the table's checks and those of an event's `s`, `ts`, `ord`
    and `off`."""

    attempt: PuzzleAttempt

    def __post_init__(self) -> None:
        a = self.attempt
        try:
            _check_int('"s"', a.origin_seq, 1)
            _check_int('"ts"', a.ts_ms, 0, MAX_TS_MS)
            _check_int('"ord"', a.ord, a.ts_ms, MAX_TS_MS)
            _check_offset('"off"', a.utc_offset_s)
        except _Invalid as exc:
            raise RecordError(str(exc)) from None

    @property
    def origin(self) -> uuid.UUID:
        return self.attempt.origin

    @property
    def origin_seq(self) -> int:
        return self.attempt.origin_seq

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        return self.attempt.log_key


@dataclass(frozen=True, slots=True)
class MistakeRecord:
    """One line of `mistakes.jsonl.zst` (§16.5, format 4): a `mistakes` row, as
    `storage.Mistake`, with the table's checks and those of an event's `s`, `ts`, `ord` and
    `off`."""

    mistake: Mistake

    def __post_init__(self) -> None:
        m = self.mistake
        try:
            _check_int('"s"', m.origin_seq, 1)
            _check_int('"ts"', m.ts_ms, 0, MAX_TS_MS)
            _check_int('"ord"', m.ord, m.ts_ms, MAX_TS_MS)
            _check_offset('"off"', m.utc_offset_s)
        except _Invalid as exc:
            raise RecordError(str(exc)) from None

    @property
    def origin(self) -> uuid.UUID:
        return self.mistake.origin

    @property
    def origin_seq(self) -> int:
        return self.mistake.origin_seq

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        return self.mistake.log_key


@dataclass(frozen=True, slots=True)
class SettingsDoc:
    """`settings.json` (§16.5): the synced settings, without the device-local keys (§9.1)."""

    values: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            if not isinstance(self.values, dict):
                raise _Invalid(f"the settings must be an object: {self.values!r}")
            if local := sorted(DEVICE_LOCAL_SETTINGS & self.values.keys()):
                raise _Invalid(f"device-local settings are never saved: {local}")
            player_eval = self.values.get("player_eval")
            if isinstance(player_eval, dict) and (
                local := sorted(DEVICE_LOCAL_PLAYER_EVAL_SETTINGS & player_eval.keys())
            ):
                raise _Invalid(f"device-local player_eval settings are never saved: {local}")
            _check_json(self.values, "the settings")
        except _Invalid as exc:
            raise RecordError(str(exc)) from None

    @classmethod
    def from_settings(cls, settings: object) -> SettingsDoc:
        """The synced part of a settings file's content (§9.1): `{}` for one that is not an
        object; device-local keys dropped, unknown keys kept."""
        if not isinstance(settings, dict):
            return cls({})
        values = {k: v for k, v in settings.items() if k not in DEVICE_LOCAL_SETTINGS}
        player_eval = values.get("player_eval")
        if isinstance(player_eval, dict):
            values["player_eval"] = {
                k: v for k, v in player_eval.items() if k not in DEVICE_LOCAL_PLAYER_EVAL_SETTINGS
            }
        return cls(values)


@dataclass(frozen=True, slots=True)
class OpeningsDoc:
    """`openings.json` (§16.5): `openings/openings.json` as parsed, with its modification time."""

    modified_ms: int
    document: object

    def __post_init__(self) -> None:
        try:
            _check_int('"modified_ms"', self.modified_ms, 0, MAX_TS_MS)
            _check_json(self.document, '"document"')
        except _Invalid as exc:
            raise RecordError(str(exc)) from None


@dataclass(frozen=True, slots=True)
class FileEntry:
    """One `files/` member (§16.5): a user's file, byte for byte."""

    kind: FileKind
    name: str
    data: bytes

    def __post_init__(self) -> None:
        if problem := file_name_problem(self.kind, self.name):
            raise MemberNameError(problem, member=self.member)
        if len(self.data) > MAX_CONTENT_BYTES:
            raise LimitError(f"above {MAX_CONTENT_BYTES} bytes", member=self.member)

    @property
    def member(self) -> str:
        return f"{FILES_PREFIX}{self.kind.folder}/{self.name}"


# --- manifest ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Device:
    """The writing device (§16.1): its `device_id` and `device_name`."""

    id: uuid.UUID
    name: str


@dataclass(frozen=True, slots=True)
class Counts:
    """The manifest's record counts."""

    events: int
    tombstones: int
    known_sets: int
    endgame_attempts: int
    """The records of member 5: `endgame_attempts`, or a format-1 file's `endgame_rows`."""
    files: int
    puzzle_attempts: int = 0
    """The records of member 6 (none before format 3)."""
    mistakes: int = 0
    """The records of member 7 (none before format 4)."""


@dataclass(frozen=True, slots=True)
class SetCounts:
    """A set's events in the file, and how many are `puzzle_solved` (for previews)."""

    events: int
    solved: int


@dataclass(frozen=True, slots=True)
class MemberDigest:
    """A member's content size in bytes and SHA-256 (hex)."""

    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class Manifest:
    """`manifest.json` (§16.5). Readers ignore its unknown keys; `members` lists every member
    but the manifest."""

    format: int
    app_version: str
    created_ms: int
    utc_offset_s: int
    device: Device
    schema_version: int
    counts: Counts
    max_seq: Mapping[uuid.UUID, int]
    sets: Mapping[uuid.UUID, SetCounts]
    members: Mapping[str, MemberDigest]

    def __post_init__(self) -> None:
        try:
            self._check()
        except _Invalid as exc:
            raise ManifestError(str(exc), member=MANIFEST) from None

    def _check(self) -> None:
        if self.format not in FORMATS:
            raise _Invalid(f'"format" must be one of {FORMATS}: {self.format!r}')
        version = self.app_version
        if not isinstance(version, str) or len(version) > MAX_APP_VERSION_CHARS:
            raise _Invalid(f'"app_version" must be a string of at most 100 characters: {version!r}')
        _utf8_size(version, '"app_version"')
        _check_int('"created_ms"', self.created_ms, 0, MAX_TS_MS)
        _check_offset('"utc_offset_s"', self.utc_offset_s)
        try:
            if check_device_name(self.device.name) != self.device.name:
                raise _Invalid(f'"device.name" must be trimmed: {self.device.name!r}')
        except DeviceNameError as exc:
            raise _Invalid(f'"device.name": {exc}') from None
        if self.format != FORMAT:
            schema = _OLD_SCHEMA_VERSIONS[self.format]
            _check_int('"schema_version"', self.schema_version, schema, schema)
        else:
            _check_int('"schema_version"', self.schema_version, MIN_SCHEMA_VERSION, SCHEMA_VERSION)
        for key in _count_keys(self.format):
            name = _attempts_key(self.format) if key == "endgame_attempts" else key
            _check_int(f'"counts.{name}"', getattr(self.counts, key), 0)
        for origin, seq in self.max_seq.items():
            _check_int(f'"max_seq.{origin.hex}"', seq, 1)
        for set_id, counts in self.sets.items():
            _check_int(f'"sets.{set_id.hex}.events"', counts.events, 1)
            _check_int(f'"sets.{set_id.hex}.solved"', counts.solved, 0, counts.events)
        for name, digest in self.members.items():
            if not _HEX64.fullmatch(digest.sha256):
                raise _Invalid(f'"members.{name}.sha256" must be 64 lowercase hex digits')
            _check_int(f'"members.{name}.size"', digest.size, 0)
            limit = MAX_DOCUMENT_BYTES if name in DOCUMENT_MEMBERS else MAX_CONTENT_BYTES
            if digest.size > limit:
                raise LimitError(f"declared size {digest.size} is above {limit} bytes", member=name)


def _manifest_json(m: Manifest) -> dict[str, object]:
    return {
        "format": m.format,
        "app_version": m.app_version,
        "created_ms": m.created_ms,
        "utc_offset_s": m.utc_offset_s,
        "device": {"id": m.device.id.hex, "name": m.device.name},
        "schema_version": m.schema_version,
        "counts": {
            "events": m.counts.events,
            "tombstones": m.counts.tombstones,
            "known_sets": m.counts.known_sets,
            _attempts_key(m.format): m.counts.endgame_attempts,
            **({"puzzle_attempts": m.counts.puzzle_attempts} if m.format >= FORMAT_3 else {}),
            **({"mistakes": m.counts.mistakes} if m.format >= FORMAT else {}),
            "files": m.counts.files,
        },
        "max_seq": {origin.hex: seq for origin, seq in m.max_seq.items()},
        "sets": {s.hex: {"events": c.events, "solved": c.solved} for s, c in m.sets.items()},
        "members": {n: {"sha256": d.sha256, "size": d.size} for n, d in m.members.items()},
    }


def _count_keys(format_: int) -> tuple[str, ...]:
    """The `Counts` fields a file of `format_` lists in its manifest."""
    keys: tuple[str, ...] = ("events", "tombstones", "known_sets", "endgame_attempts", "files")
    if format_ >= FORMAT_3:
        keys += ("puzzle_attempts",)
    if format_ >= FORMAT:
        keys += ("mistakes",)
    return keys


def _attempts_key(format_: int) -> str:
    """The manifest's `counts` key of member 5's records in a file of `format_`."""
    return "endgame_rows" if format_ == FORMAT_1 else "endgame_attempts"


def _check_version(obj: Mapping[str, object]) -> None:
    """`format` and `schema_version` first, so a newer file says so (§16.6 rule 4)."""
    version = obj.get("app_version")
    app_version = version if isinstance(version, str) else None
    format_ = _int(obj, "format")
    if format_ > FORMAT:
        raise NewerFormatError(
            f"format {format_} is newer than {FORMAT}", member=MANIFEST, app_version=app_version
        )
    schema = _int(obj, "schema_version")
    if schema > SCHEMA_VERSION:
        raise NewerSchemaError(
            f"schema version {schema} is newer than {SCHEMA_VERSION}",
            member=MANIFEST,
            app_version=app_version,
        )


def _manifest_from_json(obj: Mapping[str, object]) -> Manifest:
    format_ = _int(obj, "format")
    if format_ not in FORMATS:
        raise _Invalid(f'"format" must be one of {FORMATS}: {format_!r}')
    device = _object(obj, "device")
    counts = _object(obj, "counts")
    max_seq: dict[uuid.UUID, int] = {}
    for key, seq in _object(obj, "max_seq").items():
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise _Invalid(f'"max_seq.{key}" must be an integer: {seq!r}')
        max_seq[_hex_id(key, '"max_seq" key')] = seq
    sets: dict[uuid.UUID, SetCounts] = {}
    for key, entry in _object(obj, "sets").items():
        if not isinstance(entry, dict):
            raise _Invalid(f'"sets.{key}" must be an object')
        sets[_hex_id(key, '"sets" key')] = SetCounts(_int(entry, "events"), _int(entry, "solved"))
    members: dict[str, MemberDigest] = {}
    for name, entry in _object(obj, "members").items():
        if not isinstance(entry, dict):
            raise _Invalid(f'"members.{name}" must be an object')
        sha = _get(entry, "sha256")
        if not isinstance(sha, str):
            raise _Invalid(f'"members.{name}.sha256" must be a string')
        members[name] = MemberDigest(sha, _int(entry, "size"))
    return Manifest(
        format=format_,
        app_version=_str(obj, "app_version"),
        created_ms=_int(obj, "created_ms"),
        utc_offset_s=_int(obj, "utc_offset_s"),
        device=Device(_id(device, "id"), _str(device, "name")),
        schema_version=_int(obj, "schema_version"),
        counts=Counts(
            events=_int(counts, "events"),
            tombstones=_int(counts, "tombstones"),
            known_sets=_int(counts, "known_sets"),
            endgame_attempts=_int(counts, _attempts_key(format_)),
            files=_int(counts, "files"),
            puzzle_attempts=_int(counts, "puzzle_attempts") if format_ >= FORMAT_3 else 0,
            mistakes=_int(counts, "mistakes") if format_ >= FORMAT else 0,
        ),
        max_seq=max_seq,
        sets=sets,
        members=members,
    )


# --- record JSON -------------------------------------------------------------------------


_ENCODED_FIELDS: Callable[[EventRecord], chesscore.EventFields] = operator.attrgetter(
    "origin.int",
    "origin_seq",
    "ord",
    "type",
    "ts_ms",
    "utc_offset_s",
    "set_id.int",
    "cycle",
    "puzzle_index",
    "shown_seq",
    "ply",
    "move_uci",
    "correct",
)
"""What the native encoder writes of an event: its fields but `data`, the ids as `UUID.int`."""
_DATA: Callable[[EventRecord], Mapping[str, object] | None] = operator.attrgetter("data")
_PART = 8192
"""Events per native call when the events member is written or its records built: neither the
fields of every event nor the GIL are held at once (a year is 37 parts)."""


def _events_content(events: Sequence[EventRecord]) -> bytes:
    """The events member's content (§16.4, §16.5): each event's canonical line, written
    natively from its fields, with its `d` written by Python's `json` (`_data_json`)."""
    return b"".join(
        _events_part(events[start : start + _PART], start) for start in range(0, len(events), _PART)
    )


def _events_part(events: Sequence[EventRecord], start: int) -> bytes:
    """The lines of `events`, the `start`-th event of the member and on."""
    datas = list(map(_DATA, events))
    with_data = itertools.compress(
        itertools.count(), map(operator.is_not, datas, itertools.repeat(None))
    )
    data: list[tuple[int, bytes]] = []
    for n in with_data:
        try:
            data.append((n, _data_json(datas[n])))
        except SaveFileError:
            _encode_events(events[:n], data, start)  # a line above the limit before it first
            raise
    return _encode_events(events, data, start)


def _data_json(data: object) -> bytes:
    """`d` as it is written inside its event's canonical line: Python's canonical JSON of the
    value, at the depth it has in the line (an object around it)."""
    return canonical_json({"d": data})[5:-2]


def _encode_events(
    events: Sequence[EventRecord], data: Sequence[tuple[int, bytes]], start: int
) -> bytes:
    try:
        return chesscore.encode_events(list(map(_ENCODED_FIELDS, events)), data, start + 1)
    except chesscore.EventsError as exc:
        raise _native_error(exc) from None
    except chesscore.NativePanicError as exc:
        raise _panic_error(exc, "written") from None
    except (TypeError, ValueError, OverflowError) as exc:  # not what a valid record holds
        raise SaveFileError(f"not representable as JSON: {exc}") from None


_NATIVE_ERRORS: dict[int, type[SaveFileError]] = {
    chesscore.EventsError.FRAMING: FramingError,
    chesscore.EventsError.LIMIT: LimitError,
    chesscore.EventsError.RECORD: RecordError,
}
_NATIVE_MEMBERS = {
    chesscore.EventsError.EVENTS: EVENTS,
    chesscore.EventsError.KNOWN_SETS: KNOWN_SETS,
    chesscore.EventsError.TOMBSTONES: TOMBSTONES,
    chesscore.EventsError.ENDGAME_ATTEMPTS: ENDGAME_ATTEMPTS,
    chesscore.EventsError.PUZZLE_ATTEMPTS: PUZZLE_ATTEMPTS,
    chesscore.EventsError.MISTAKES: MISTAKES,
}


def _native_error(exc: chesscore.EventsError) -> SaveFileError:
    """The events codec's error as this module's class, with its member and line."""
    return _NATIVE_ERRORS[exc.kind](exc.message, member=_NATIVE_MEMBERS[exc.member], line=exc.line)


def _panic_error(exc: chesscore.NativePanicError, done: str) -> RecordError:
    """A panic in the events codec: the member cannot be read (or written), never an exception
    that is not a `SaveFileError` (§16.6, §16.15)."""
    return RecordError(f"cannot be {done} (NativePanicError: {exc})", member=EVENTS)


_EventFields = tuple[
    uuid.UUID,
    int,
    int,
    EventType,
    int,
    int,
    uuid.UUID,
    int,
    int | None,
    int | None,
    int | None,
    str | None,
    bool | None,
    dict[str, object] | None,
]
"""An `EventRecord`'s fields, in their order."""


def _event_fields(obj: Mapping[str, object]) -> _EventFields:
    """An event line's object as `EventRecord`'s fields, with the getters' checks."""
    type_name = _str(obj, "t")
    try:
        type_ = EventType(type_name)
    except ValueError:
        raise _Invalid(f'"t" is not an event type: {type_name!r}') from None
    ok = _opt_int(obj, "ok")
    if ok not in (None, 0, 1):
        raise _Invalid(f'"ok" must be 0 or 1: {ok}')
    move = obj.get("m")
    if move is not None and not isinstance(move, str):
        raise _Invalid(f'"m" must be a string: {move!r}')
    data = _object(obj, "d") if "d" in obj else None
    return (
        _id(obj, "o"),
        _int(obj, "s"),
        _int(obj, "ord"),
        type_,
        _int(obj, "ts"),
        _int(obj, "off"),
        _id(obj, "set"),
        _int(obj, "c"),
        _opt_int(obj, "i"),
        _opt_int(obj, "sh"),
        _opt_int(obj, "p"),
        move,
        None if ok is None else ok == 1,
        data,
    )


def _event_from_json(obj: Mapping[str, object]) -> EventRecord:
    return EventRecord(*_event_fields(obj))


def _event_view_from_json(obj: Mapping[str, object]) -> _EventView:
    """An event line checked as `_event_from_json` checks it, kept only as its view."""
    origin, seq, ord_, type_, ts, off, set_id, cycle, index, shown, ply, move, ok, data = (
        _event_fields(obj)
    )
    _check_event(seq, ord_, type_, ts, off, cycle, index, shown, ply, move, ok, data)
    return (ord_, origin.int, seq, set_id.int, cycle, index, type_, shown)


def _known_set_json(k: KnownSetRecord) -> dict[str, object]:
    obj: dict[str, object] = {
        "set": k.set_id.hex,
        "digest": k.digest.hex(),
        "name": k.name,
        "puzzle_count": k.puzzle_count,
        "first_seen_ms": k.first_seen_ms,
    }
    if k.lines_digest is not None:
        obj["lines_digest"] = k.lines_digest.hex()
    return obj


def _known_set_from_json(obj: Mapping[str, object]) -> KnownSetRecord:
    lines = obj.get("lines_digest")
    return KnownSetRecord(
        set_id=_id(obj, "set"),
        digest=_digest(_get(obj, "digest"), '"digest"'),
        name=_str(obj, "name"),
        puzzle_count=_int(obj, "puzzle_count"),
        first_seen_ms=_int(obj, "first_seen_ms"),
        lines_digest=None if "lines_digest" not in obj else _digest(lines, '"lines_digest"'),
    )


def _tombstone_json(t: TombstoneRecord) -> dict[str, object]:
    obj: dict[str, object] = {
        "o": t.origin.hex,
        "s": t.origin_seq,
        "ord": t.ord,
        "kind": t.kind.value,
    }
    if t.set_id is not None:
        obj["set"] = t.set_id.hex
    if t.cycles is not None:
        obj["cycles"] = list(t.cycles)
    return obj


def _tombstone_from_json(obj: Mapping[str, object]) -> TombstoneRecord:
    kind_name = _str(obj, "kind")
    try:
        kind = TombstoneKind(kind_name)
    except ValueError:
        raise _Invalid(f'"kind" must be "erase_all" or "delete_run": {kind_name!r}') from None
    cycles: tuple[int, ...] | None = None
    if "cycles" in obj:
        values = obj["cycles"]
        if not isinstance(values, list):
            raise _Invalid(f'"cycles" must be a list: {values!r}')
        if any(isinstance(c, bool) or not isinstance(c, int) for c in values):
            raise _Invalid(f'"cycles" must hold integers: {values!r}')
        cycles = tuple(values)
    return TombstoneRecord(
        origin=_id(obj, "o"),
        origin_seq=_int(obj, "s"),
        ord=_int(obj, "ord"),
        kind=kind,
        set_id=_id(obj, "set") if "set" in obj else None,
        cycles=cycles,
    )


def _attempt_json(r: EndgameAttemptRecord) -> dict[str, object]:
    a = r.attempt
    return {
        "o": a.origin.hex,
        "s": a.origin_seq,
        "ord": a.ord,
        "ts": a.ts_ms,
        "off": a.utc_offset_s,
        "position": a.position_id.hex(),
        "target": a.target.value,
        "orientation": a.orientation,
        "seed": a.seed,
        "mode": a.mode.value,
        "rated": int(a.rated),
        "outcome": a.outcome.value,
        "reason": a.reason.value,
        "position_rating": a.position_rating,
        "user_rating": a.user_rating,
        "user_moves": a.user_moves,
        "duration_ms": a.duration_ms,
        "threshold": a.threshold,
    }


def _choice[E: StrEnum](obj: Mapping[str, object], key: str, kind: type[E]) -> E:
    value = _str(obj, key)
    try:
        return kind(value)
    except ValueError:
        allowed = ", ".join(f'"{member.value}"' for member in kind)
        raise _Invalid(f'"{key}" must be one of {allowed}: {value!r}') from None


def _attempt_from_json(obj: Mapping[str, object]) -> EndgameAttemptRecord:
    position = _get(obj, "position")
    if not isinstance(position, str) or not _HEX32.fullmatch(position):
        raise _Invalid(f'"position" must be 32 lowercase hex digits: {position!r}')
    rated = _int(obj, "rated")
    if rated not in (0, 1):
        raise _Invalid(f'"rated" must be 0 or 1: {rated}')
    try:
        attempt = EndgameAttempt(
            origin=_id(obj, "o"),
            origin_seq=_int(obj, "s"),
            ord=_int(obj, "ord"),
            ts_ms=_int(obj, "ts"),
            utc_offset_s=_int(obj, "off"),
            position_id=bytes.fromhex(position),
            target=_choice(obj, "target", Target),
            orientation=_int(obj, "orientation"),
            seed=_int(obj, "seed"),
            mode=_choice(obj, "mode", Mode),
            rated=rated == 1,
            outcome=_choice(obj, "outcome", Outcome),
            reason=_choice(obj, "reason", Reason),
            position_rating=_int(obj, "position_rating"),
            user_rating=_int(obj, "user_rating"),
            user_moves=_int(obj, "user_moves"),
            duration_ms=_int(obj, "duration_ms"),
            threshold=_int(obj, "threshold"),
        )
    except AttemptError as exc:
        raise _Invalid(str(exc)) from None
    return EndgameAttemptRecord(attempt)


def _puzzle_attempt_json(r: PuzzleAttemptRecord) -> dict[str, object]:
    a = r.attempt
    return {
        "o": a.origin.hex,
        "s": a.origin_seq,
        "ord": a.ord,
        "ts": a.ts_ms,
        "off": a.utc_offset_s,
        "pool": a.pool_id.hex,
        "i": a.puzzle_index,
        "mode": a.mode.value,
        "rated": int(a.rated),
        "outcome": a.outcome.value,
        "reason": a.reason.value,
        "puzzle_rating": a.puzzle_rating,
        "user_rating": a.user_rating,
        "duration_ms": a.duration_ms,
    }


def _puzzle_attempt_from_json(obj: Mapping[str, object]) -> PuzzleAttemptRecord:
    rated = _int(obj, "rated")
    if rated not in (0, 1):
        raise _Invalid(f'"rated" must be 0 or 1: {rated}')
    try:
        attempt = PuzzleAttempt(
            origin=_id(obj, "o"),
            origin_seq=_int(obj, "s"),
            ord=_int(obj, "ord"),
            ts_ms=_int(obj, "ts"),
            utc_offset_s=_int(obj, "off"),
            pool_id=_id(obj, "pool"),
            puzzle_index=_int(obj, "i"),
            mode=_choice(obj, "mode", Mode),
            rated=rated == 1,
            outcome=_choice(obj, "outcome", Outcome),
            reason=_choice(obj, "reason", PuzzleReason),
            puzzle_rating=_int(obj, "puzzle_rating"),
            user_rating=_int(obj, "user_rating"),
            duration_ms=_int(obj, "duration_ms"),
        )
    except AttemptError as exc:
        raise _Invalid(str(exc)) from None
    return PuzzleAttemptRecord(attempt)


def _mistake_json(r: MistakeRecord) -> dict[str, object]:
    m = r.mistake
    obj: dict[str, object] = {
        "o": m.origin.hex,
        "s": m.origin_seq,
        "ord": m.ord,
        "ts": m.ts_ms,
        "off": m.utc_offset_s,
        "kind": m.kind.value,
    }
    if m.set_id is not None:
        obj["set"] = m.set_id.hex
    if m.puzzle_index is not None:
        obj["i"] = m.puzzle_index
    if m.mode is not None:
        obj["mode"] = m.mode.value
    return obj


def _mistake_from_json(obj: Mapping[str, object]) -> MistakeRecord:
    try:
        mistake = Mistake(
            origin=_id(obj, "o"),
            origin_seq=_int(obj, "s"),
            ord=_int(obj, "ord"),
            ts_ms=_int(obj, "ts"),
            utc_offset_s=_int(obj, "off"),
            kind=_choice(obj, "kind", MistakeKind),
            set_id=_id(obj, "set") if "set" in obj else None,
            puzzle_index=_opt_int(obj, "i"),
            mode=_choice(obj, "mode", MistakeMode) if "mode" in obj else None,
        )
    except MistakeError as exc:
        raise _Invalid(str(exc)) from None
    return MistakeRecord(mistake)


def _openings_from_json(obj: object) -> OpeningsDoc:
    if not isinstance(obj, dict):
        raise _Invalid("must be an object")
    return OpeningsDoc(_int(obj, "modified_ms"), _get(obj, "document"))


# --- the save file -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SaveFile:
    """A whole save file (§16.5). Build one with `SaveFile.build`, which works out the
    manifest; `decode` returns the file's, which matches its content."""

    manifest: Manifest
    events: tuple[EventRecord, ...]
    known_sets: tuple[KnownSetRecord, ...]
    tombstones: tuple[TombstoneRecord, ...]
    endgame_attempts: tuple[EndgameAttemptRecord, ...]
    """None in a format-1 file (its endgame statistics are ignored)."""
    settings: SettingsDoc
    openings: OpeningsDoc | None = None
    files: tuple[FileEntry, ...] = ()
    """Sorted by member name (code point)."""
    puzzle_attempts: tuple[PuzzleAttemptRecord, ...] = ()
    """Empty before format 3."""
    mistakes: tuple[MistakeRecord, ...] = ()
    """Empty before format 4."""
    _encoded: _Encoded | None = field(default=None, init=False, repr=False, compare=False)
    """What `build` worked out from the records, for `encode` to reuse."""

    @classmethod
    def build(
        cls,
        *,
        app_version: str,
        created_ms: int,
        utc_offset_s: int,
        device: Device,
        schema_version: int = SCHEMA_VERSION,
        events: Iterable[EventRecord] = (),
        known_sets: Iterable[KnownSetRecord] = (),
        tombstones: Iterable[TombstoneRecord] = (),
        endgame_attempts: Iterable[EndgameAttemptRecord] = (),
        settings: SettingsDoc | None = None,
        openings: OpeningsDoc | None = None,
        files: Iterable[FileEntry] = (),
        puzzle_attempts: Iterable[PuzzleAttemptRecord] = (),
        mistakes: Iterable[MistakeRecord] = (),
    ) -> SaveFile:
        """A format-4 save of these records, with its manifest. Records must already be in the
        file's order (§16.5): `encode` checks it; files are sorted here."""
        events_ = tuple(events)
        known_sets_ = tuple(known_sets)
        tombstones_ = tuple(tombstones)
        attempts_ = tuple(endgame_attempts)
        puzzles_ = tuple(puzzle_attempts)
        mistakes_ = tuple(mistakes)
        settings_ = SettingsDoc() if settings is None else settings
        files_ = tuple(sorted(files, key=lambda f: f.member))
        contents = _contents(
            events_, known_sets_, tombstones_, attempts_, puzzles_, mistakes_, settings_, openings
        )
        max_seq, sets = _tallies(
            map(_EVENT_VIEW, events_), tombstones_, attempts_, puzzles_, mistakes_
        )
        members = _members(contents, files_)
        header = _Header(app_version, created_ms, utc_offset_s, device, schema_version)
        counts = Counts(
            len(events_),
            len(tombstones_),
            len(known_sets_),
            len(attempts_),
            len(files_),
            len(puzzles_),
            len(mistakes_),
        )
        manifest = header.manifest(counts, max_seq, sets, members)
        save = cls(
            manifest,
            events_,
            known_sets_,
            tombstones_,
            attempts_,
            settings_,
            openings,
            files_,
            puzzles_,
            mistakes_,
        )
        encoded = _Encoded(_sources(save), contents, members)
        object.__setattr__(save, "_encoded", encoded)
        return save


def _sources(save: SaveFile) -> tuple[object, ...]:
    """What a save's contents, tallies and digests are made from."""
    return (
        save.events,
        save.known_sets,
        save.tombstones,
        save.endgame_attempts,
        save.puzzle_attempts,
        save.mistakes,
        save.settings,
        save.openings,
        save.files,
    )


@dataclass(frozen=True, slots=True)
class _Encoded:
    """A save's contents (members 2 to 9) and its manifest's digests, made by `SaveFile.build`.
    `encode` reuses them while the save holds the very objects they were made from, so an export
    encodes every line once."""

    sources: tuple[object, ...]
    contents: Mapping[str, bytes]
    members: Mapping[str, MemberDigest]

    def made_from(self, save: SaveFile) -> bool:
        return all(a is b for a, b in zip(self.sources, _sources(save), strict=True))


@dataclass(frozen=True, slots=True)
class _Header:
    """The manifest's fields that the writer gives; the others follow from the content."""

    app_version: str
    created_ms: int
    utc_offset_s: int
    device: Device
    schema_version: int

    @classmethod
    def of(cls, m: Manifest) -> _Header:
        return cls(m.app_version, m.created_ms, m.utc_offset_s, m.device, m.schema_version)

    def manifest(
        self,
        counts: Counts,
        max_seq: Mapping[uuid.UUID, int],
        sets: Mapping[uuid.UUID, SetCounts],
        members: Mapping[str, MemberDigest],
    ) -> Manifest:
        return Manifest(
            format=FORMAT,
            app_version=self.app_version,
            created_ms=self.created_ms,
            utc_offset_s=self.utc_offset_s,
            device=self.device,
            schema_version=self.schema_version,
            counts=counts,
            max_seq=max_seq,
            sets=sets,
            members=members,
        )


def _tallies(
    events: Iterable[_EventView],
    tombstones: Sequence[TombstoneRecord],
    attempts: Sequence[EndgameAttemptRecord],
    puzzles: Sequence[PuzzleAttemptRecord] = (),
    mistakes: Sequence[MistakeRecord] = (),
) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, SetCounts]]:
    """The manifest's `max_seq` and `sets` of these records (the events as their views), for
    `SaveFile.build`; `encode` and the readers have the events codec's (`_check_table`)."""
    max_seq: dict[int, int] = {}
    per_set: dict[int, list[int]] = {}
    solved = EventType.PUZZLE_SOLVED
    for _, origin, seq, set_id, _, _, type_, _ in events:
        if seq > max_seq.get(origin, 0):
            max_seq[origin] = seq
        counts = per_set.get(set_id)
        if counts is None:
            counts = per_set[set_id] = [0, 0]
        counts[0] += 1
        counts[1] += type_ is solved
    identities = itertools.chain(
        ((t.origin.int, t.origin_seq) for t in tombstones),
        ((a.origin.int, a.origin_seq) for a in attempts),
        ((p.origin.int, p.origin_seq) for p in puzzles),
        ((m.origin.int, m.origin_seq) for m in mistakes),
    )
    for origin, seq in identities:
        if seq > max_seq.get(origin, 0):
            max_seq[origin] = seq
    return (
        {uuid.UUID(int=origin): seq for origin, seq in max_seq.items()},
        {uuid.UUID(int=set_id): SetCounts(n, s) for set_id, (n, s) in per_set.items()},
    )


def _jsonl(records: Iterable[dict[str, object]], member: str) -> bytes:
    out = bytearray()
    for n, record in enumerate(records, 1):
        line = canonical_json(record)
        if len(line) - 1 > MAX_LINE_BYTES:
            raise LimitError(f"line above {MAX_LINE_BYTES} bytes", member=member, line=n)
        out += line
    return bytes(out)


def _contents(
    events: Sequence[EventRecord],
    known_sets: Sequence[KnownSetRecord],
    tombstones: Sequence[TombstoneRecord],
    attempts: Sequence[EndgameAttemptRecord],
    puzzles: Sequence[PuzzleAttemptRecord],
    mistakes: Sequence[MistakeRecord],
    settings: SettingsDoc,
    openings: OpeningsDoc | None,
) -> dict[str, bytes]:
    """The contents of members 2 to 9 (§16.5), in order; `openings.json` only when present."""
    contents = {
        EVENTS: _events_content(events),
        KNOWN_SETS: _jsonl(map(_known_set_json, known_sets), KNOWN_SETS),
        TOMBSTONES: _jsonl(map(_tombstone_json, tombstones), TOMBSTONES),
        ENDGAME_ATTEMPTS: _jsonl(map(_attempt_json, attempts), ENDGAME_ATTEMPTS),
        PUZZLE_ATTEMPTS: _jsonl(map(_puzzle_attempt_json, puzzles), PUZZLE_ATTEMPTS),
        MISTAKES: _jsonl(map(_mistake_json, mistakes), MISTAKES),
        SETTINGS: canonical_json(settings.values),
    }
    if openings is not None:
        contents[OPENINGS] = canonical_json(
            {"modified_ms": openings.modified_ms, "document": openings.document}
        )
    for name, content in contents.items():
        limit = MAX_DOCUMENT_BYTES if name in DOCUMENT_MEMBERS else MAX_CONTENT_BYTES
        if len(content) > limit:
            raise LimitError(f"above {limit} bytes", member=name)
    return contents


def _digest_of(content: bytes) -> MemberDigest:
    return MemberDigest(hashlib.sha256(content).hexdigest(), len(content))


def _members(contents: Mapping[str, bytes], files: Iterable[FileEntry]) -> dict[str, MemberDigest]:
    """The manifest's `members`: every member's size and SHA-256 but the manifest's."""
    members = {name: _digest_of(content) for name, content in contents.items()}
    members |= {f.member: _digest_of(f.data) for f in files}
    return members


def _check_table(
    table: chesscore.EventsTable,
    known_sets: Sequence[KnownSetRecord],
    tombstones: Sequence[TombstoneRecord],
    attempts: Sequence[EndgameAttemptRecord],
    puzzles: Sequence[PuzzleAttemptRecord] = (),
    mistakes: Sequence[MistakeRecord] = (),
) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, SetCounts]]:
    """The cross-checks of §16.5 over the events member read into `table` and the other
    records, natively: the known sets sorted and unique; the events in strictly ascending log
    order, `(o, s)` unique, each set known and each index below its count, every `sh`; then the
    tombstones, the endgame and the puzzle attempts and the mistake rows in log order, their
    identities unique with the events'.
    Returns the manifest's `max_seq` and `sets` of the records."""
    try:
        max_seq, sets = table.check(
            [(k.set_id.int, k.puzzle_count) for k in known_sets],
            [(t.ord, t.origin.int, t.origin_seq) for t in tombstones],
            [(a.attempt.ord, a.attempt.origin.int, a.attempt.origin_seq) for a in attempts],
            [(p.attempt.ord, p.attempt.origin.int, p.attempt.origin_seq) for p in puzzles],
            [(m.mistake.ord, m.mistake.origin.int, m.mistake.origin_seq) for m in mistakes],
        )
    except chesscore.EventsError as exc:
        raise _native_error(exc) from None
    except chesscore.NativePanicError as exc:
        raise _panic_error(exc, "read") from None
    return (
        {uuid.UUID(int=origin): seq for origin, seq in max_seq},
        {uuid.UUID(int=set_id): SetCounts(n, solved) for set_id, n, solved in sets},
    )


# --- writing -----------------------------------------------------------------------------


def _compress(content: bytes) -> bytes:
    compressor = zstandard.ZstdCompressor(
        level=COMPRESSION_LEVEL, write_checksum=True, write_content_size=True
    )
    data: bytes = compressor.compress(content)
    return data


def encode(save: SaveFile) -> bytes:
    """The save file's bytes (§16.4), always format 4: deterministic for one zstd version.

    Raises `SaveFileError` when the records break §16.5 or the manifest does not match them (so
    a format-1 file read is never written again)."""
    encoded = save._encoded
    if encoded is not None and encoded.made_from(save):
        contents = encoded.contents
    else:
        encoded = None
        contents = _contents(
            save.events,
            save.known_sets,
            save.tombstones,
            save.endgame_attempts,
            save.puzzle_attempts,
            save.mistakes,
            save.settings,
            save.openings,
        )
    events, tombstones, attempts = save.events, save.tombstones, save.endgame_attempts
    puzzles, mistakes = save.puzzle_attempts, save.mistakes
    table, _ = _read_events(contents[EVENTS], keep=False)  # the lines read back as a reader would
    max_seq, sets = _check_table(table, save.known_sets, tombstones, attempts, puzzles, mistakes)
    files = sorted(save.files, key=lambda f: f.member)
    digests = encoded.members if encoded is not None else _members(contents, files)
    counts = Counts(
        len(events),
        len(tombstones),
        len(save.known_sets),
        len(attempts),
        len(files),
        len(puzzles),
        len(mistakes),
    )
    expected = _Header.of(save.manifest).manifest(counts, max_seq, sets, digests)
    if expected != save.manifest:
        raise ManifestError("does not match the content (SaveFile.build makes one that does)")
    if len(contents) + 1 + len(files) > MAX_MEMBERS:
        raise LimitError(f"more than {MAX_MEMBERS} members")
    keys: dict[str, str] = {}
    for f in files:
        if (key := same_name_key(f.member)) in keys:
            raise DuplicateMemberError(f"the same name as {keys[key]!r}", member=f.member)
        keys[key] = f.member
    members = [(MANIFEST, canonical_json(_manifest_json(save.manifest)))]
    for name, content in contents.items():
        members.append((name, _compress(content) if name.endswith(".zst") else content))
    members += [(f.member, f.data) for f in files]
    stream = io.BytesIO()
    try:
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED, allowZip64=False) as archive:
            for name, data in members:
                info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
                info.compress_type = zipfile.ZIP_STORED
                info.create_system = ZIP_CREATE_SYSTEM
                info.external_attr = ZIP_EXTERNAL_ATTR
                archive.writestr(info, data)
    except zipfile.LargeZipFile as exc:
        raise LimitError(f"the file would need ZIP64: {exc}") from None
    return stream.getvalue()


# --- reading -----------------------------------------------------------------------------

_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    EOFError,
    ValueError,
    struct.error,
    OverflowError,
    NotImplementedError,
    RuntimeError,
)
"""What `zipfile` raises for a damaged archive (`OSError` is the caller's: cannot read)."""


def decode(data: bytes) -> SaveFile:
    """Read and check a whole save file (§16.6); raises `SaveFileError` and nothing else."""
    with _open_archive(io.BytesIO(data)) as archive:
        return _read_save(archive)


def read(path: Path) -> SaveFile:
    """`decode` for the file at `path`, reading it member by member.

    Raises `SaveFileError`, or `OSError` when the file cannot be read."""
    with path.open("rb") as stream, _open_archive(stream) as archive:
        return _read_save(archive)


def verify(path: Path) -> Manifest:
    """`read` for a file whose records are not needed, as an export reads back what it wrote
    (§16.9): every check of §16.6, with the events checked as `read` checks them but not kept
    as records. Returns the manifest; raises what `read` raises."""
    with path.open("rb") as stream, _open_archive(stream) as archive:
        return _read_save(archive, keep_events=False).manifest


def read_manifest(path: Path) -> Manifest:
    """Only the manifest of the file at `path`, for previews and offers (§16.6, §16.14).

    It gets every check that needs no other member's content: rules 1 and 2 for all members,
    3 and 4 for the manifest (with the stored sizes of the members that are not compressed).
    Raises `SaveFileError`, or `OSError` when the file cannot be read."""
    with path.open("rb") as stream, _open_archive(stream) as archive:
        return _Archive(archive).manifest


def _open_archive(stream: BinaryIO) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(stream)
    except UnicodeDecodeError:
        raise MemberNameError("a member name is not UTF-8") from None
    except _ZIP_ERRORS as exc:
        raise ArchiveError(f"not a ZIP archive, or a damaged one: {exc}") from None


def _member_name(info: zipfile.ZipInfo) -> str:
    """The member's name as written: zipfile decodes names without the UTF-8 flag as CP437."""
    name = info.orig_filename
    if not info.flag_bits & _ZIP_FLAG_UTF8:
        try:
            name = name.encode("cp437").decode("utf-8")
        except UnicodeError:
            raise MemberNameError(f"a member name is not UTF-8: {name!r}") from None
    return name


def _check_entry(info: zipfile.ZipInfo, name: str) -> None:
    """Rule 1 for one member."""
    if name.endswith("/") or info.is_dir():
        raise ArchiveError("a directory entry", member=name)
    if info.flag_bits & _ZIP_FLAG_ENCRYPTED:
        raise ArchiveError("an encrypted member", member=name)
    if info.compress_type != zipfile.ZIP_STORED:
        raise ArchiveError(f"compression method {info.compress_type}, not stored", member=name)
    if info.compress_size != info.file_size or info.header_offset < 0:
        raise ArchiveError("damaged entry in the central directory", member=name)


def _classify(name: str, members: Sequence[str]) -> FileKind | None:
    """Rule 2 for one name: `None` for a member of §16.5's table (`members`, of the file's
    format), else its file kind."""
    if name.startswith("/") or "\\" in name or ":" in name:
        raise MemberNameError("unsafe name (absolute, or holds \\ or :)", member=name)
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise MemberNameError("unsafe name (an empty, . or .. component)", member=name)
    if name in members:
        return None
    if len(parts) == 3 and parts[0] == FILES_PREFIX[:-1]:
        kind = FileKind.of_folder(parts[1])
        if kind is not None:
            if problem := file_name_problem(kind, parts[2]):
                raise MemberNameError(problem, member=name)
            return kind
    raise MemberNameError("unexpected member", member=name)


class _Archive:
    """An opened save file after the checks that need only the manifest (rules 1 to 4)."""

    def __init__(self, archive: zipfile.ZipFile):
        self.archive = archive
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ArchiveError(f"{len(infos)} members, more than {MAX_MEMBERS}")
        entries = [(_member_name(info), info) for info in infos]
        manifests = [info for name, info in entries if name == MANIFEST]
        if not manifests:
            raise MissingMemberError("required member is missing", member=MANIFEST)
        if len(manifests) > 1:
            raise DuplicateMemberError("appears twice", member=MANIFEST)
        obj = self._manifest_object(manifests[0])
        format_ = obj.get("format")
        self.members = (
            FORMAT_1_MEMBERS
            if format_ == FORMAT_1
            else FORMAT_2_MEMBERS
            if format_ == FORMAT_2
            else FORMAT_3_MEMBERS
            if format_ == FORMAT_3
            else MEMBERS
        )
        """§16.5's members of the file's format."""

        self.entries: dict[str, zipfile.ZipInfo] = {}
        self.kinds: dict[str, FileKind] = {}
        keys: dict[str, str] = {}
        for name, info in entries:
            _check_entry(info, name)
            kind = _classify(name, self.members)
            key = same_name_key(name)
            if key in keys:
                raise DuplicateMemberError(f"the same name as {keys[key]!r}", member=name)
            keys[key] = name
            self.entries[name] = info
            if kind is not None:
                self.kinds[name] = kind
        for name in self.members[:-1]:  # all but openings.json
            if name not in self.entries:
                raise MissingMemberError("required member is missing", member=name)

        try:
            self.manifest = _manifest_from_json(obj)
        except _Invalid as exc:
            raise ManifestError(str(exc), member=MANIFEST) from None
        listed = set(self.manifest.members)
        present = set(self.entries) - {MANIFEST}
        if missing := sorted(present - listed):
            raise ManifestError(f'"members" does not list {missing[0]!r}', member=MANIFEST)
        if extra := sorted(listed - present):
            raise ManifestError(
                f'"members" lists {extra[0]!r}, which is not a member it can list', member=MANIFEST
            )
        for name, digest in self.manifest.members.items():
            stored = self.entries[name].file_size
            if not name.endswith(".zst") and stored != digest.size:
                raise MemberMismatchError(
                    f"{stored} bytes, but the manifest lists {digest.size}", member=name
                )

    def _manifest_object(self, info: zipfile.ZipInfo) -> dict[str, object]:
        _check_entry(info, MANIFEST)
        if info.file_size > MAX_DOCUMENT_BYTES:
            raise LimitError(f"above {MAX_DOCUMENT_BYTES} bytes", member=MANIFEST)
        content = b"".join(_raw_chunks(self.archive, info, MANIFEST))
        try:
            obj = _parse(content)
            if not isinstance(obj, dict):
                raise _Invalid("must be an object")
            _check_version(obj)
        except _Invalid as exc:
            raise ManifestError(str(exc), member=MANIFEST) from None
        return obj

    def content(self, name: str) -> Iterator[bytes]:
        """The member's content, checked against the manifest's size and SHA-256 (rules 3, 4)
        once the iterator is exhausted."""
        info = self.entries[name]
        digest = self.manifest.members[name]
        chunks = _raw_chunks(self.archive, info, name)
        if name.endswith(".zst"):
            chunks = _unzstd(chunks, name, digest.size)
        return _verified(chunks, name, digest)


def _raw_chunks(archive: zipfile.ZipFile, info: zipfile.ZipInfo, name: str) -> Iterator[bytes]:
    """The member's stored bytes; zipfile checks the CRC-32 at the end."""
    try:
        with archive.open(info) as raw:
            while chunk := raw.read(_READ_BYTES):
                yield chunk
    except _ZIP_ERRORS as exc:
        raise ArchiveError(f"damaged: {exc}", member=name) from None


def _unzstd(chunks: Iterator[bytes], name: str, declared: int) -> Iterator[bytes]:
    """The content of one checksummed zstd frame with its content size (§3.1, §16.4); its size
    is checked against `declared` before anything is decompressed."""
    head = b""
    for chunk in chunks:
        head += chunk
        if len(head) >= _ZSTD_HEADER_MAX:
            break
    if not head.startswith(_ZSTD_MAGIC):
        raise FramingError("not a zstd frame", member=name)
    try:
        params = zstandard.get_frame_parameters(head)
    except zstandard.ZstdError as exc:
        raise FramingError(f"bad zstd frame header: {exc}", member=name) from None
    if params.content_size == zstandard.CONTENTSIZE_UNKNOWN:
        raise FramingError("the zstd frame does not record its content size", member=name)
    if not params.has_checksum:
        raise FramingError("the zstd frame has no checksum", member=name)
    if params.content_size > MAX_CONTENT_BYTES:
        raise LimitError(
            f"the zstd frame declares {params.content_size} bytes, above {MAX_CONTENT_BYTES}",
            member=name,
        )
    if params.content_size != declared:
        raise MemberMismatchError(
            f"the zstd frame holds {params.content_size} bytes, but the manifest lists {declared}",
            member=name,
        )
    decompressor = zstandard.ZstdDecompressor().decompressobj()
    total = 0
    for chunk in itertools.chain([head], chunks):
        view = memoryview(chunk)
        for start in range(0, len(view), _FEED_BYTES):
            if decompressor.eof:
                raise FramingError("data after the zstd frame", member=name)
            try:
                out: bytes = decompressor.decompress(view[start : start + _FEED_BYTES])
            except zstandard.ZstdError as exc:
                raise FramingError(f"damaged zstd frame: {exc}", member=name) from None
            if decompressor.eof and decompressor.unused_data:
                raise FramingError("data after the zstd frame", member=name)
            total += len(out)
            if total > declared:
                raise FramingError("more content than the zstd frame declares", member=name)
            if out:
                yield out
    if not decompressor.eof:
        raise FramingError("truncated zstd frame", member=name)


def _verified(chunks: Iterator[bytes], name: str, digest: MemberDigest) -> Iterator[bytes]:
    sha = hashlib.sha256()
    size = 0
    for chunk in chunks:
        size += len(chunk)
        if size > digest.size:
            raise MemberMismatchError(
                f"more than the {digest.size} bytes the manifest lists", member=name
            )
        sha.update(chunk)
        yield chunk
    if size != digest.size:
        raise MemberMismatchError(
            f"{size} bytes, but the manifest lists {digest.size}", member=name
        )
    if sha.hexdigest() != digest.sha256:
        raise MemberMismatchError("SHA-256 does not match the manifest", member=name)


def _lines(content: bytes, name: str) -> list[bytes]:
    """The lines of a JSONL member without their `\\n` (§16.4), each checked for rule 3
    before any is parsed."""
    if not content:
        return []
    if not content.endswith(b"\n"):
        last = content.count(b"\n") + 1
        raise FramingError("does not end in a newline", member=name, line=last)
    lines = content[:-1].split(b"\n")
    for number, line in enumerate(lines, 1):
        if not line:
            raise FramingError("empty line", member=name, line=number)
        if len(line) > MAX_LINE_BYTES:
            raise LimitError(f"line above {MAX_LINE_BYTES} bytes", member=name, line=number)
    return lines


def _records[R](
    archive: _Archive, name: str, from_json: Callable[[Mapping[str, object]], R]
) -> tuple[R, ...]:
    records: list[R] = []
    content = b"".join(archive.content(name))  # size and SHA-256 hold before any line is read
    for number, line in enumerate(_lines(content, name), 1):
        try:
            obj = _parse(line)
            if not isinstance(obj, dict):
                raise _Invalid("a record must be an object")
            records.append(from_json(obj))
        except _Invalid as exc:
            raise RecordError(str(exc), member=name, line=number) from None
        except SaveFileError as exc:
            raise exc.at(name, number) from None
    return tuple(records)


def _read_events(
    content: bytes, *, keep: bool
) -> tuple[chesscore.EventsTable, list[tuple[int, EventRecord]]]:
    """The events member read (§16.6 rules 3 and 5 per line): framed and read natively; each
    line the fast path does not take is read here, as `_records` reads a line, and gives its
    record or this module's error for it. Returns the table and, with `keep`, those lines'
    records with their indexes (from 0)."""
    records: list[tuple[int, EventRecord]] = []
    try:
        table = chesscore.decode_events(content)
        for number, start, end in table.pending():
            try:
                obj = _parse(content[start:end])
                if not isinstance(obj, dict):
                    raise _Invalid("a record must be an object")
                if keep:
                    record = _event_from_json(obj)
                    records.append((number - 1, record))
                    view = _EVENT_VIEW(record)
                else:
                    view = _event_view_from_json(obj)
            except _Invalid as exc:
                raise RecordError(str(exc), member=EVENTS, line=number) from None
            except SaveFileError as exc:
                raise exc.at(EVENTS, number) from None
            table.add(view)
    except chesscore.EventsError as exc:
        raise _native_error(exc) from None
    except chesscore.NativePanicError as exc:
        raise _panic_error(exc, "read") from None
    return table, records


_EVENT_TYPES = tuple(EventType(name) for name in chesscore.EVENT_TYPES)


def _event_records(
    table: chesscore.EventsTable, records: Sequence[tuple[int, EventRecord]]
) -> tuple[EventRecord, ...]:
    """Every event of a member `_read_events` read (and `_check_table` checked), in order: the
    fast path's, built from its rows a part at a time, and the lines read here, at their
    indexes."""
    try:
        ids = [uuid.UUID(int=i) for i in table.ids()]
        parts = (
            table.rows(ids, _EVENT_TYPES, start, start + _PART)
            for start in range(0, len(table) - len(records), _PART)
        )
        fast = itertools.starmap(_prechecked_event, itertools.chain.from_iterable(parts))
        if not records:
            return tuple(fast)
        events: list[EventRecord] = []
        for index, record in records:
            events.extend(itertools.islice(fast, index - len(events)))
            events.append(record)
        events.extend(fast)
        return tuple(events)
    except chesscore.NativePanicError as exc:
        raise _panic_error(exc, "read") from None


def _document(archive: _Archive, name: str) -> object:
    content = b"".join(archive.content(name))
    try:
        return _parse(content)
    except _Invalid as exc:
        raise RecordError(str(exc), member=name) from None


def _read_save(zip_archive: zipfile.ZipFile, *, keep_events: bool = True) -> SaveFile:
    """The whole file, checked. Without `keep_events` (`verify`) every event line is checked
    the same way but kept only as its view for the cross-checks: the result holds no events."""
    archive = _Archive(zip_archive)
    manifest = archive.manifest
    content = b"".join(archive.content(EVENTS))  # size and SHA-256 hold before any line is read
    table, records = _read_events(content, keep=keep_events)
    del content
    known_sets = _records(archive, KNOWN_SETS, _known_set_from_json)
    tombstones = _records(archive, TOMBSTONES, _tombstone_from_json)
    if manifest.format == FORMAT_1:
        # checked as a member (size, digest, frame, JSONL framing), its records not parsed
        attempts: tuple[EndgameAttemptRecord, ...] = ()
        format_1_rows = len(_lines(b"".join(archive.content(FORMAT_1_ENDGAMES)), FORMAT_1_ENDGAMES))
    else:
        attempts = _records(archive, ENDGAME_ATTEMPTS, _attempt_from_json)
        format_1_rows = None
    puzzles: tuple[PuzzleAttemptRecord, ...] = ()
    if manifest.format >= FORMAT_3:
        puzzles = _records(archive, PUZZLE_ATTEMPTS, _puzzle_attempt_from_json)
    mistakes: tuple[MistakeRecord, ...] = ()
    if manifest.format >= FORMAT:
        mistakes = _records(archive, MISTAKES, _mistake_from_json)

    settings_value = _document(archive, SETTINGS)
    if not isinstance(settings_value, dict):
        raise RecordError("the settings must be an object", member=SETTINGS)
    try:
        settings = SettingsDoc.from_settings(settings_value)
    except SaveFileError as exc:
        raise exc.at(SETTINGS) from None
    openings = None
    if OPENINGS in archive.entries:
        try:
            openings = _openings_from_json(_document(archive, OPENINGS))
        except _Invalid as exc:
            raise RecordError(str(exc), member=OPENINGS) from None
        except SaveFileError as exc:
            raise exc.at(OPENINGS) from None
    files = []
    for name in sorted(archive.kinds):
        files.append(
            FileEntry(archive.kinds[name], name.rsplit("/", 1)[1], b"".join(archive.content(name)))
        )

    max_seq, sets = _check_table(table, known_sets, tombstones, attempts, puzzles, mistakes)
    found = Counts(
        len(table),
        len(tombstones),
        len(known_sets),
        len(attempts) if format_1_rows is None else format_1_rows,
        len(files),
        len(puzzles),
        len(mistakes),
    )
    _compare_manifest(manifest, found, max_seq, sets)
    events = _event_records(table, records) if keep_events else ()
    return SaveFile(
        manifest,
        events,
        known_sets,
        tombstones,
        attempts,
        settings,
        openings,
        tuple(files),
        puzzles,
        mistakes,
    )


def _compare_manifest(
    manifest: Manifest,
    found: Counts,
    max_seq: Mapping[uuid.UUID, int],
    sets: Mapping[uuid.UUID, SetCounts],
) -> None:
    """`counts` (`found`: a format-1 file's `endgame_rows` the lines of its
    `endgames.jsonl.zst`), `max_seq` and `sets` (the records', `_check_table`'s) match the
    records (rule 5)."""
    for key in _count_keys(manifest.format):
        if (listed := getattr(manifest.counts, key)) != (held := getattr(found, key)):
            name = _attempts_key(manifest.format) if key == "endgame_attempts" else key
            raise RecordError(
                f'"counts.{name}" is {listed}, but the file holds {held}', member=MANIFEST
            )
    if manifest.max_seq != max_seq:
        raise RecordError(
            '"max_seq" does not match the events, attempts, mistakes and tombstones',
            member=MANIFEST,
        )
    if manifest.sets != sets:
        raise RecordError('"sets" does not match the events', member=MANIFEST)
