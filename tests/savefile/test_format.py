"""The `.wpsave` codec: SPEC §16.4 to §16.7 (vectors, round trips, determinism, every rejection
of §16.6), in format 4, and reading formats 3 (no mistakes), 2 (no puzzle attempts either) and 1
(its endgame statistics ignored)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import random
import struct
import uuid
import warnings
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import zstandard

from chess_trainer.clock import MAX_TS_MS
from chess_trainer.savefile import (
    ArchiveError,
    Device,
    DuplicateMemberError,
    EndgameAttemptRecord,
    EventRecord,
    FileEntry,
    FileKind,
    FramingError,
    KnownSetRecord,
    LimitError,
    ManifestError,
    MemberMismatchError,
    MemberNameError,
    MissingMemberError,
    MistakeRecord,
    NewerFormatError,
    NewerSchemaError,
    OpeningsDoc,
    PuzzleAttemptRecord,
    RecordError,
    SaveFile,
    SaveFileError,
    SettingsDoc,
    TombstoneKind,
    TombstoneRecord,
    canonical_json,
    decode,
    encode,
    file_name_problem,
    is_portable_name,
    read,
    read_manifest,
    same_name_key,
)
from chess_trainer.savefile import format as fmt
from chess_trainer.storage import (
    SCHEMA_VERSION,
    EndgameAttempt,
    EventType,
    Mistake,
    MistakeKind,
    MistakeMode,
    Mode,
    Outcome,
    PuzzleAttempt,
    PuzzleReason,
    Reason,
    Target,
)

O1 = uuid.UUID("00112233445566778899aabbccddeeff")
O2 = uuid.UUID("9c4e0b6f2a1d47e8b35f6a7c8d9e0f12")
SET = uuid.UUID("0f0e0d0c0b0a09080706050403020100")
SET2 = uuid.UUID("a0a1a2a3a4a5a6a7a8a9aaabacadaeaf")
T0 = 1793836800000
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
HALVING = {"program_cycle": 1, "strategy": {"kind": "halving"}}
FOLDER_ID = "6f9619ff-8b86-4011-b42d-00c04fc964ff"
REPORT_ID = "123e4567-e89b-42d3-a456-426614174000"


def ev(
    type_: EventType,
    seq: int,
    ord_: int,
    *,
    origin: uuid.UUID = O1,
    ts: int | None = None,
    set_id: uuid.UUID = SET,
    cycle: int = 1,
    **fields: Any,
) -> EventRecord:
    return EventRecord(
        origin=origin,
        origin_seq=seq,
        ord=ord_,
        type=type_,
        ts_ms=ord_ if ts is None else ts,
        utc_offset_s=3600,
        set_id=set_id,
        cycle=cycle,
        **fields,
    )


def known_set(set_id: uuid.UUID = SET, *, lines: bytes | None = b"\x22" * 32) -> KnownSetRecord:
    return KnownSetRecord(set_id, b"\x11" * 32, "Test set", 10, T0 - 1000, lines)


def attempt(
    origin: uuid.UUID, seq: int, ord_: int, *, ts: int | None = None, **fields: Any
) -> EndgameAttemptRecord:
    """An endgame attempt line; by default the one of SPEC §16.7's vector."""
    values: dict[str, Any] = {
        "utc_offset_s": 3600,
        "position_id": bytes.fromhex("8899aabbccddeeff0011223344556677"),
        "target": Target.WIN,
        "orientation": 1,
        "seed": 123456789,
        "mode": Mode.NORMAL,
        "rated": True,
        "outcome": Outcome.SUCCESS,
        "reason": Reason.CHANCE,
        "position_rating": 1450,
        "user_rating": 1000,
        "user_moves": 12,
        "duration_ms": 83000,
        "threshold": 85,
    }
    return EndgameAttemptRecord(
        EndgameAttempt(
            origin=origin,
            origin_seq=seq,
            ord=ord_,
            ts_ms=ord_ if ts is None else ts,
            **(values | fields),
        )
    )


POOL = uuid.UUID("5c1f0f7e-9d0a-4b8e-a6f4-2f3c8f1d7a91")


def puzzle(
    origin: uuid.UUID, seq: int, ord_: int, *, ts: int | None = None, **fields: Any
) -> PuzzleAttemptRecord:
    """A rated-puzzle attempt line; by default the one of SPEC §16.7's vector."""
    values: dict[str, Any] = {
        "utc_offset_s": 3600,
        "pool_id": POOL,
        "puzzle_index": 4242,
        "mode": Mode.HARD,
        "rated": True,
        "outcome": Outcome.FAILURE,
        "reason": PuzzleReason.MISTAKE,
        "puzzle_rating": 1180,
        "user_rating": 1030,
        "duration_ms": 21000,
    }
    return PuzzleAttemptRecord(
        PuzzleAttempt(
            origin=origin,
            origin_seq=seq,
            ord=ord_,
            ts_ms=ord_ if ts is None else ts,
            **(values | fields),
        )
    )


def mistake(
    origin: uuid.UUID,
    seq: int,
    ord_: int,
    *,
    ts: int | None = None,
    kind: MistakeKind = MistakeKind.MISSED,
    **fields: Any,
) -> MistakeRecord:
    """A mistakes-log line; by default a `missed` row of the rated pool's puzzle 4242."""
    values: dict[str, Any] = {"utc_offset_s": 3600}
    if kind is not MistakeKind.CLEARED:
        values |= {"set_id": POOL, "puzzle_index": 4242, "mode": MistakeMode.RATED}
    return MistakeRecord(
        Mistake(
            origin=origin,
            origin_seq=seq,
            ord=ord_,
            ts_ms=ord_ if ts is None else ts,
            kind=kind,
            **(values | fields),
        )
    )


MISSED = mistake(O1, 7, 1793836950001, ts=1793836950000)
"""SPEC §16.7's `missed` row: the one the format-3 vector's failed puzzle attempt writes."""


def tiny_save() -> SaveFile:
    """The tiny save of SPEC §16.7 in format 4."""
    return SaveFile.build(
        app_version="0.15.0",
        created_ms=1793836960000,
        utc_offset_s=3600,
        device=Device(O1, "Test"),
        schema_version=9,
        events=[ev(EventType.CYCLE_STARTED, 1, T0, data=HALVING)],
        known_sets=[known_set()],
        endgame_attempts=[attempt(O1, 5, 1793836900000)],
        puzzle_attempts=[puzzle(O1, 6, 1793836950000)],
        mistakes=[MISSED],
    )


TINY_FORMAT_1_MANIFEST = (
    b'{"app_version":"0.12.0","counts":{"endgame_rows":0,"events":1,"files":0,"known_sets":1,'
    b'"tombstones":0},"created_ms":1793836860000,'
    b'"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":1,'
    b'"max_seq":{"00112233445566778899aabbccddeeff":1},"members":{"endgames.jsonl.zst":'
    b'{"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0},'
    b'"events.jsonl.zst":{"sha256":'
    b'"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},'
    b'"known_sets.jsonl.zst":{"sha256":'
    b'"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},'
    b'"settings.json":{"sha256":'
    b'"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},'
    b'"tombstones.jsonl.zst":{"sha256":'
    b'"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},'
    b'"schema_version":6,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},'
    b'"utc_offset_s":3600}\n'
)
"""The tiny save's manifest in format 1 (SPEC §16.7), as an app before rated endgames wrote it."""
ENDGAME_ROW = (
    b'{"attempted_moves":25,"attempts":3,"completed":2,"correct_moves":20,"failed":1,'
    b'"featured_done":[],"hints_level1":1,"hints_level2":0,"last_practiced_ms":1793836800000,'
    b'"last_utc_offset_s":3600,"learned_score":0.625,"o":"00112233445566778899aabbccddeeff",'
    b'"role":"attack","total_ms":90000,"type_id":"kpk"}\n'
)
"""A line of a format-1 file's `endgames.jsonl.zst` (the themed trainer's statistics)."""


def format_1_contents(endgames: bytes = b"") -> dict[str, bytes]:
    """The tiny save's member contents in format 1, with these endgame rows."""
    contents = unpack(encode(tiny_save()))[1]
    return {
        fmt.EVENTS: contents[fmt.EVENTS],
        fmt.KNOWN_SETS: contents[fmt.KNOWN_SETS],
        fmt.TOMBSTONES: b"",
        fmt.FORMAT_1_ENDGAMES: endgames,
        fmt.SETTINGS: contents[fmt.SETTINGS],
    }


def format_1_save(endgames: bytes = b"", **changes: Any) -> bytes:
    """The tiny save as a format-1 file (§16.5), its manifest refreshed for `endgames` and
    `changes` applied to it."""
    contents = format_1_contents(endgames)
    manifest = refreshed(json.loads(TINY_FORMAT_1_MANIFEST), contents) | changes
    return pack(manifest, contents, fix=False)


def full_save() -> SaveFile:
    """Every record kind, event type and file kind, from two origins."""
    events = [
        ev(EventType.CYCLE_STARTED, 1, T0, data=HALVING | {"start_day": "2026-11-05"}),
        ev(EventType.PUZZLE_SHOWN, 2, T0 + 1000, puzzle_index=0),
        move(3, T0 + 2000, shown=2, ply=0, uci="e2e4", correct=True),
        move(4, T0 + 3000, shown=2, ply=2, uci="g1f3", correct=False, data={"hint": 2}),
        ev(EventType.PUZZLE_SOLVED, 5, T0 + 4000, puzzle_index=0, shown_seq=2),
        ev(EventType.PUZZLE_SHOWN, 1, T0 + 4500, origin=O2, puzzle_index=9, data={"mode": "learn"}),
        move(2, T0 + 4500, shown=1, ply=0, uci="e7e8q", correct=True, origin=O2, index=9, ts=T0),
        ev(EventType.GOAL_REACHED, 6, T0 + 5000, data={"quota": 3, "solved_today": 1}),
        ev(
            EventType.SCHEDULE_CHANGED,
            7,
            T0 + 6000,
            data={"strategy": {"kind": "fixed_days", "days": 2, "cycles": 3}},
        ),
        ev(EventType.RUN_ARCHIVED, 8, T0 + 7000, data={"reason": "deleted"}),
        ev(EventType.RUN_ARCHIVED, 9, T0 + 7001, data={}),
        ev(
            EventType.CYCLE_STARTED,
            10,
            T0 + 8000,
            set_id=SET2,
            data={"program_cycle": 1, "strategy": {"kind": "custom", "days": [1, 2]}, "x": [1]},
        ),
    ]
    return SaveFile.build(
        app_version="0.12.0",
        created_ms=T0 + 60_000,
        utc_offset_s=-18000,
        device=Device(O1, "Bén\u2019s Desk"),
        events=events,
        known_sets=[
            KnownSetRecord(SET, b"\x11" * 32, "Täst ♞ set", 10, T0 - 1000, b"\x22" * 32),
            KnownSetRecord(SET2, b"\x33" * 32, "Second", 1_000_000, 0),
        ],
        tombstones=[
            TombstoneRecord(O2, 3, T0 + 4600, TombstoneKind.ERASE_ALL),
            TombstoneRecord(O1, 11, T0 + 9000, TombstoneKind.DELETE_RUN, SET, (1, 2)),
        ],
        endgame_attempts=[
            attempt(
                O2,
                4,
                T0 + 4550,
                ts=T0 + 4000,
                target=Target.DRAW,
                orientation=3,
                seed=2**32 - 1,
                mode=Mode.PRACTICE,
                rated=False,
                outcome=Outcome.FAILURE,
                reason=Reason.STALL,
                utc_offset_s=-18000,
            ),
            attempt(O1, 12, T0 + 9500, mode=Mode.HARDER, reason=Reason.GAME_END, threshold=99),
            attempt(
                O1,
                13,
                T0 + 9501,
                mode=Mode.RETRY,
                rated=False,
                outcome=Outcome.FAILURE,
                reason=Reason.HINT,
                position_id=bytes(16),
                orientation=0,
                seed=0,
                position_rating=0,
                user_rating=5000,
                user_moves=0,
                duration_ms=0,
                threshold=50,
            ),
        ],
        mistakes=[
            mistake(O1, 14, T0 + 2000, ts=T0 + 1990, set_id=SET, puzzle_index=0, mode=TRAINING),
            mistake(O2, 5, T0 + 4600, mode=MistakeMode.PRACTICE, utc_offset_s=-18000),
            mistake(O2, 6, T0 + 4601, kind=MistakeKind.CLEARED),
            mistake(O1, 15, T0 + 9600, set_id=SET2, puzzle_index=999_999, mode=FREE_PLAY),
            mistake(O1, 16, T0 + 9601, set_id=SET2, puzzle_index=999_999, mode=CORRECT),
            mistake(O1, 17, T0 + 9602, set_id=SET2, kind=MistakeKind.CLEARED),
            mistake(O1, 18, T0 + 9603, kind=MistakeKind.CORRECTED, puzzle_index=0, mode=CORRECT),
            mistake(O1, 19, T0 + 9604),
        ],
        settings=SettingsDoc.from_settings(
            {
                "language": "de",
                "board": {"theme": "brown", "coordinates": True},
                "window": {"x": 1},
                "player_eval": {"players": [{"name": "zöe"}], "engine_path": "/sf"},
                "later": [1, 2.5, None, "ü"],
            }
        ),
        openings=OpeningsDoc(T0 - 5, {"folders": [{"id": FOLDER_ID, "name": "Open"}], "pins": []}),
        files=[
            FileEntry(FileKind.SET, "Endgames.wpset", b"WPST set bytes"),
            FileEntry(FileKind.OPENING, "Italian.WPSET", b"opening"),
            FileEntry(FileKind.ANALYSIS, "Partie à Paris.pgn", b"1. e4 *\n"),
            FileEntry(FileKind.OPENING_ICON, f"{FOLDER_ID}.png", b"\x89PNG\r\n\x1a\n"),
            FileEntry(FileKind.REPORT, f"{REPORT_ID}.json", b"{}\n"),
            FileEntry(FileKind.ANALYSIS, "empty.PGN", b""),
        ],
    )


TRAINING, FREE_PLAY, CORRECT = MistakeMode.TRAINING, MistakeMode.FREE_PLAY, MistakeMode.CORRECT


def move(
    seq: int,
    ord_: int,
    *,
    shown: int,
    ply: int,
    uci: str,
    correct: bool,
    origin: uuid.UUID = O1,
    index: int = 0,
    ts: int | None = None,
    data: Mapping[str, object] | None = None,
) -> EventRecord:
    return ev(
        EventType.MOVE_ATTEMPTED,
        seq,
        ord_,
        origin=origin,
        ts=ts,
        puzzle_index=index,
        shown_seq=shown,
        ply=ply,
        move_uci=uci,
        correct=correct,
        data=data,
    )


# --- raw containers ----------------------------------------------------------------------


def unpack(data: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The manifest object and every other member's content (decompressed), in order."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read(fmt.MANIFEST))
        contents = {}
        for info in archive.infolist():
            if info.filename != fmt.MANIFEST:
                raw = archive.read(info)
                if info.filename.endswith(".zst"):
                    raw = zstandard.ZstdDecompressor().decompress(raw)
                contents[info.filename] = raw
    return manifest, contents


def zst(content: bytes, **options: Any) -> bytes:
    params: dict[str, Any] = {"level": 3, "write_checksum": True, "write_content_size": True}
    data: bytes = zstandard.ZstdCompressor(**(params | options)).compress(content)
    return data


def lines(content: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in content.splitlines()]


def jsonl(records: Sequence[Mapping[str, Any]]) -> bytes:
    """Records as lines (ASCII-escaped, so a test can write a lone surrogate)."""
    return b"".join(
        json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        for record in records
    )


def refreshed(manifest: dict[str, Any], contents: Mapping[str, bytes]) -> dict[str, Any]:
    """`manifest` with its members, counts, `max_seq` and `sets` recomputed from `contents`."""
    manifest = json.loads(json.dumps(manifest))
    manifest["members"] = {
        name: {"sha256": hashlib.sha256(c).hexdigest(), "size": len(c)}
        for name, c in contents.items()
    }
    try:
        events = lines(contents[fmt.EVENTS])
        tombstones = lines(contents[fmt.TOMBSTONES])
        manifest["counts"] = {
            "events": len(events),
            "tombstones": len(tombstones),
            "known_sets": len(lines(contents[fmt.KNOWN_SETS])),
            "files": sum(name.startswith("files/") for name in contents),
        }
        for member, key in ((fmt.PUZZLE_ATTEMPTS, "puzzle_attempts"), (fmt.MISTAKES, "mistakes")):
            if member in contents:
                manifest["counts"][key] = len(contents[member].splitlines())
        attempts = []
        if fmt.FORMAT_1_ENDGAMES in contents:
            manifest["counts"]["endgame_rows"] = len(contents[fmt.FORMAT_1_ENDGAMES].splitlines())
        else:
            raw = contents[fmt.ENDGAME_ATTEMPTS]
            manifest["counts"]["endgame_attempts"] = len(raw.splitlines())
            attempts = lines(raw)
        for member in (fmt.PUZZLE_ATTEMPTS, fmt.MISTAKES):
            if member in contents:
                attempts += lines(contents[member])
        max_seq: dict[str, int] = {}
        for record in events + tombstones + attempts:
            if is_id(record.get("o")) and type(record.get("s")) is int and record["s"] >= 1:
                max_seq[record["o"]] = max(max_seq.get(record["o"], 0), record["s"])
        sets: dict[str, dict[str, int]] = {}
        for record in events:
            if not is_id(record.get("set")):
                continue
            entry = sets.setdefault(record["set"], {"events": 0, "solved": 0})
            entry["events"] += 1
            entry["solved"] += record["t"] == "puzzle_solved"
        manifest["max_seq"], manifest["sets"] = max_seq, sets
    except AttributeError, KeyError, TypeError, ValueError, RecursionError:
        pass  # broken on purpose: the test checks what the reader says
    return manifest


def is_id(value: object) -> bool:
    """Only valid ids go into a refreshed manifest, so a bad record is what the reader sees."""
    return isinstance(value, str) and len(value) == 32 and value == value.lower()


def pack(
    manifest: Mapping[str, Any],
    contents: Mapping[str, bytes],
    *,
    fix: bool = True,
    stored: Mapping[str, bytes] | None = None,
    extra: Sequence[tuple[str, bytes]] = (),
    manifest_bytes: bytes | None = None,
) -> bytes:
    """A container of these contents (`.zst` ones compressed; `stored` replaces a member's
    stored bytes; `extra` members are added as they are), with the manifest refreshed if `fix`."""
    if fix:
        manifest = refreshed(dict(manifest), contents)
    members = [(fmt.MANIFEST, manifest_bytes or canonical_json(manifest))]
    for name, content in contents.items():
        data = zst(content) if name.endswith(".zst") else content
        members.append((name, (stored or {}).get(name, data)))
    members += extra
    stream = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # duplicate names
        with zipfile.ZipFile(stream, "w") as archive:
            for name, data in members:
                archive.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data)
    return stream.getvalue()


DROP = object()


def changed(member: str, index: int, save: SaveFile | None = None, **changes: object) -> bytes:
    """`save` (default `basic_save`) with record `index` of `member` changed (`DROP` removes a
    key; a key ending in `_` is the key without it), the manifest kept consistent."""
    manifest, contents = unpack(encode(save or basic_save()))
    records = lines(contents[member])
    for key, value in changes.items():
        key = key.removesuffix("_")
        if value is DROP:
            del records[index][key]
        else:
            records[index][key] = value
    contents[member] = jsonl(records)
    return pack(manifest, contents)


def edited(transform: Callable[[list[dict[str, Any]]], list[dict[str, Any]]], member: str) -> bytes:
    manifest, contents = unpack(encode(basic_save()))
    contents[member] = jsonl(transform(lines(contents[member])))
    return pack(manifest, contents)


def basic_save() -> SaveFile:
    """One presentation solved, one tombstone, one endgame and one puzzle attempt, one mistake
    row."""
    return SaveFile.build(
        app_version="0.12.0",
        created_ms=T0 + 60_000,
        utc_offset_s=3600,
        device=Device(O1, "Test"),
        events=[
            ev(EventType.CYCLE_STARTED, 1, T0, data=HALVING),
            ev(EventType.PUZZLE_SHOWN, 2, T0 + 1000, puzzle_index=4),
            move(3, T0 + 2000, shown=2, ply=0, uci="e2e4", correct=True, index=4),
            ev(EventType.PUZZLE_SOLVED, 4, T0 + 2000, ts=T0 + 1999, puzzle_index=4, shown_seq=2),
        ],
        known_sets=[known_set()],
        tombstones=[TombstoneRecord(O2, 1, T0 + 3000, TombstoneKind.DELETE_RUN, SET, (1,))],
        endgame_attempts=[attempt(O1, 5, T0 + 4000)],
        settings=SettingsDoc({"language": "en"}),
        puzzle_attempts=[puzzle(O1, 6, T0 + 5000)],
        mistakes=[mistake(O1, 7, T0 + 6000)],
    )


def data_offset(data: bytes, info: zipfile.ZipInfo) -> int:
    """Where a member's stored bytes start (after its local header)."""
    name_len, extra_len = struct.unpack(
        "<HH", data[info.header_offset + 26 : info.header_offset + 30]
    )
    return int(info.header_offset + 30 + name_len + extra_len)


def central_entries(data: bytes) -> Mapping[bytes, int]:
    """Member name → offset of its central directory header."""
    entries = {}
    start = data.index(b"PK\x01\x02")
    while data[start : start + 4] == b"PK\x01\x02":
        name_len, extra_len, comment_len = struct.unpack("<HHH", data[start + 28 : start + 34])
        entries[data[start + 46 : start + 46 + name_len]] = start
        start += 46 + name_len + extra_len + comment_len
    return entries


# --- test vectors (§16.7) ----------------------------------------------------------------


def test_the_move_vectors() -> None:
    save = SaveFile.build(
        app_version="0.12.0",
        created_ms=T0,
        utc_offset_s=3600,
        device=Device(O1, "Test"),
        events=[
            ev(EventType.CYCLE_STARTED, 1, T0, data=HALVING),
            ev(EventType.PUZZLE_SHOWN, 2, 1793836800500, puzzle_index=0),
            move(3, 1793836805123, shown=2, ply=0, uci="e2e4", correct=True),
            move(
                4,
                1793836809000,
                ts=1793836808990,
                shown=2,
                ply=2,
                uci="g1f3",
                correct=False,
                data={"hint": 1},
            ),
        ],
        known_sets=[known_set()],
    )
    _, contents = unpack(encode(save))
    first, second = contents[fmt.EVENTS].splitlines(keepends=True)[2:]
    assert first == (
        b'{"c":1,"i":0,"m":"e2e4","o":"00112233445566778899aabbccddeeff","off":3600,"ok":1,'
        b'"ord":1793836805123,"p":0,"s":3,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,'
        b'"t":"move_attempted","ts":1793836805123}\n'
    )
    assert len(first) == 202
    assert hashlib.sha256(first).hexdigest() == (
        "f2ab1be27050ba8242bff720b2af80faef0d52ed21dc60db8714416cb2df17ee"
    )
    assert len(second) == 217
    assert hashlib.sha256(second).hexdigest() == (
        "d978a0c0f2bf34e290ac3004de5937beab5d2e328ed1c688b02333de542f02f2"
    )


def test_the_tiny_save_vector() -> None:
    data = encode(tiny_save())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = archive.read(fmt.MANIFEST)
    _, contents = unpack(data)
    assert list(contents) == list(fmt.MEMBERS[1:8])
    events = contents[fmt.EVENTS]
    assert events == (
        b'{"c":1,"d":{"program_cycle":1,"strategy":{"kind":"halving"}},'
        b'"o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836800000,"s":1,'
        b'"set":"0f0e0d0c0b0a09080706050403020100","t":"cycle_started","ts":1793836800000}\n'
    )
    assert (len(events), hashlib.sha256(events).hexdigest()) == (
        218,
        "2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16",
    )
    known = contents[fmt.KNOWN_SETS]
    assert known == (
        b'{"digest":"1111111111111111111111111111111111111111111111111111111111111111",'
        b'"first_seen_ms":1793836799000,'
        b'"lines_digest":"2222222222222222222222222222222222222222222222222222222222222222",'
        b'"name":"Test set","puzzle_count":10,"set":"0f0e0d0c0b0a09080706050403020100"}\n'
    )
    assert (len(known), hashlib.sha256(known).hexdigest()) == (
        267,
        "deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa",
    )
    attempts = contents[fmt.ENDGAME_ATTEMPTS]
    assert attempts == (
        b'{"duration_ms":83000,"mode":"normal","o":"00112233445566778899aabbccddeeff",'
        b'"off":3600,"ord":1793836900000,"orientation":1,"outcome":"success",'
        b'"position":"8899aabbccddeeff0011223344556677","position_rating":1450,"rated":1,'
        b'"reason":"chance","s":5,"seed":123456789,"target":"win","threshold":85,'
        b'"ts":1793836900000,"user_moves":12,"user_rating":1000}\n'
    )
    assert (len(attempts), hashlib.sha256(attempts).hexdigest()) == (
        348,
        "101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58",
    )
    assert contents[fmt.TOMBSTONES] == b""
    assert hashlib.sha256(b"").hexdigest() == EMPTY_SHA
    assert contents[fmt.SETTINGS] == b"{}\n"
    puzzles = contents[fmt.PUZZLE_ATTEMPTS]
    assert puzzles == (
        b'{"duration_ms":21000,"i":4242,"mode":"hard","o":"00112233445566778899aabbccddeeff",'
        b'"off":3600,"ord":1793836950000,"outcome":"failure",'
        b'"pool":"5c1f0f7e9d0a4b8ea6f42f3c8f1d7a91","puzzle_rating":1180,"rated":1,'
        b'"reason":"mistake","s":6,"ts":1793836950000,"user_rating":1030}\n'
    )
    assert (len(puzzles), hashlib.sha256(puzzles).hexdigest()) == (
        271,
        "bdb5bf928df28af0fdb88edc7483d451b2ec9395acbfc0672d9466d0f6c0f3e7",
    )
    missed = contents[fmt.MISTAKES]
    assert missed == (
        b'{"i":4242,"kind":"missed","mode":"rated","o":"00112233445566778899aabbccddeeff",'
        b'"off":3600,"ord":1793836950001,"s":7,"set":"5c1f0f7e9d0a4b8ea6f42f3c8f1d7a91",'
        b'"ts":1793836950000}\n'
    )
    assert (len(missed), hashlib.sha256(missed).hexdigest()) == (
        178,
        "d31d2638681c359d2dbd76e1de1fc445f17c8e3964557407765ad1ad18f30a36",
    )
    assert manifest == (
        b'{"app_version":"0.15.0","counts":{"endgame_attempts":1,"events":1,"files":0,'
        b'"known_sets":1,"mistakes":1,"puzzle_attempts":1,"tombstones":0},'
        b'"created_ms":1793836960000,'
        b'"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":4,'
        b'"max_seq":{"00112233445566778899aabbccddeeff":7},"members":{'
        b'"endgame_attempts.jsonl.zst":{"sha256":'
        b'"101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58","size":348},'
        b'"events.jsonl.zst":{"sha256":'
        b'"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},'
        b'"known_sets.jsonl.zst":{"sha256":'
        b'"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},'
        b'"mistakes.jsonl.zst":{"sha256":'
        b'"d31d2638681c359d2dbd76e1de1fc445f17c8e3964557407765ad1ad18f30a36","size":178},'
        b'"puzzle_attempts.jsonl.zst":{"sha256":'
        b'"bdb5bf928df28af0fdb88edc7483d451b2ec9395acbfc0672d9466d0f6c0f3e7","size":271},'
        b'"settings.json":{"sha256":'
        b'"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},'
        b'"tombstones.jsonl.zst":{"sha256":'
        b'"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},'
        b'"schema_version":9,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},'
        b'"utc_offset_s":3600}\n'
    )
    assert (len(manifest), hashlib.sha256(manifest).hexdigest()) == (
        1190,
        "1d770f0f8fd0f488ff54cc5aaf7db4187f82235294b698a28693991ab6e13d68",
    )


TINY_FORMAT_3_MANIFEST = (
    b'{"app_version":"0.14.0","counts":{"endgame_attempts":1,"events":1,"files":0,'
    b'"known_sets":1,"puzzle_attempts":1,"tombstones":0},"created_ms":1793836960000,'
    b'"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":3,'
    b'"max_seq":{"00112233445566778899aabbccddeeff":6},"members":{'
    b'"endgame_attempts.jsonl.zst":{"sha256":'
    b'"101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58","size":348},'
    b'"events.jsonl.zst":{"sha256":'
    b'"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},'
    b'"known_sets.jsonl.zst":{"sha256":'
    b'"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},'
    b'"puzzle_attempts.jsonl.zst":{"sha256":'
    b'"bdb5bf928df28af0fdb88edc7483d451b2ec9395acbfc0672d9466d0f6c0f3e7","size":271},'
    b'"settings.json":{"sha256":'
    b'"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},'
    b'"tombstones.jsonl.zst":{"sha256":'
    b'"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},'
    b'"schema_version":8,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},'
    b'"utc_offset_s":3600}\n'
)
"""The tiny save's manifest in format 3 (SPEC §16.7), as an app before the mistakes log wrote
it."""


def format_3_contents() -> dict[str, bytes]:
    """The tiny save's member contents in format 3: without its mistakes member."""
    contents = unpack(encode(tiny_save()))[1]
    del contents[fmt.MISTAKES]
    return contents


def test_the_format_3_tiny_save_is_read_without_mistakes(tmp_path: Path) -> None:
    manifest = TINY_FORMAT_3_MANIFEST
    assert (len(manifest), hashlib.sha256(manifest).hexdigest()) == (
        1067,
        "032d9b519cc2ceea6c30196c145e1ea83dbb42780d8f610b7d978328865f9f06",
    )
    contents = format_3_contents()
    data = pack(json.loads(manifest), contents, fix=False, manifest_bytes=manifest)
    save = decode(data)
    assert save.manifest.format == 3 and save.manifest.schema_version == 8
    assert save.events == tiny_save().events
    assert save.endgame_attempts == tiny_save().endgame_attempts
    assert save.puzzle_attempts == tiny_save().puzzle_attempts
    assert save.mistakes == () and save.manifest.counts.mistakes == 0
    path = tmp_path / "format-3.wpsave"
    path.write_bytes(data)
    assert read(path) == save and read_manifest(path) == save.manifest
    with pytest.raises(ManifestError):
        encode(save)  # never written again: writers write format 4
    with pytest.raises(MissingMemberError) as missing:  # a format-4 file needs member 7
        decode(pack(json.loads(manifest) | {"format": 4, "schema_version": 9}, contents))
    assert missing.value.member == fmt.MISTAKES
    with pytest.raises(MemberNameError, match="unexpected") as unexpected:  # format 3 has none
        decode(pack(json.loads(manifest), {**contents, fmt.MISTAKES: b""}))
    assert unexpected.value.member == fmt.MISTAKES


TINY_FORMAT_2_MANIFEST = (
    b'{"app_version":"0.13.0","counts":{"endgame_attempts":1,"events":1,"files":0,'
    b'"known_sets":1,"tombstones":0},"created_ms":1793836960000,'
    b'"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":2,'
    b'"max_seq":{"00112233445566778899aabbccddeeff":5},"members":{'
    b'"endgame_attempts.jsonl.zst":{"sha256":'
    b'"101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58","size":348},'
    b'"events.jsonl.zst":{"sha256":'
    b'"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},'
    b'"known_sets.jsonl.zst":{"sha256":'
    b'"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},'
    b'"settings.json":{"sha256":'
    b'"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},'
    b'"tombstones.jsonl.zst":{"sha256":'
    b'"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},'
    b'"schema_version":7,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},'
    b'"utc_offset_s":3600}\n'
)
"""The tiny save's manifest in format 2 (SPEC §16.7), as an app before rated puzzles wrote it."""


def test_the_format_2_tiny_save_is_read_without_puzzle_attempts() -> None:
    manifest = TINY_FORMAT_2_MANIFEST
    assert (len(manifest), hashlib.sha256(manifest).hexdigest()) == (
        930,
        "833ec48455a4013d5c31ffea36f0f3e926237ff41ad75a5022e71dfa76193572",
    )
    contents = format_3_contents()
    del contents[fmt.PUZZLE_ATTEMPTS]
    save = decode(pack(json.loads(manifest), contents, fix=False, manifest_bytes=manifest))
    assert save.manifest.format == 2 and save.manifest.schema_version == 7
    assert save.endgame_attempts == tiny_save().endgame_attempts
    assert save.puzzle_attempts == () and save.manifest.counts.puzzle_attempts == 0
    assert save.mistakes == () and save.manifest.counts.mistakes == 0
    with pytest.raises(ManifestError):
        encode(save)  # never written again: writers write format 4
    with pytest.raises(MissingMemberError):  # a format-3 file needs member 6
        decode(pack(json.loads(manifest) | {"format": 3, "schema_version": 8}, contents))


def test_the_format_1_tiny_save_is_read_without_its_endgame_member() -> None:
    manifest = TINY_FORMAT_1_MANIFEST
    assert (len(manifest), hashlib.sha256(manifest).hexdigest()) == (
        916,
        "e239aecdcf19901ba4a14bfbbb6b5be258a2b40f2fc9ed83885dba5eba6c4816",
    )
    data = pack(json.loads(manifest), format_1_contents(), fix=False, manifest_bytes=manifest)
    save = decode(data)
    assert save.manifest.format == 1 and save.manifest.schema_version == 6
    assert save.manifest.counts.endgame_attempts == 0  # its "endgame_rows"
    assert save.events == tiny_save().events and save.known_sets == tiny_save().known_sets
    assert save.endgame_attempts == ()
    assert save.mistakes == ()
    with pytest.raises(ManifestError):
        encode(save)  # never written again: writers write format 4


def test_a_format_1_files_endgame_rows_are_checked_as_a_member_and_ignored(
    tmp_path: Path,
) -> None:
    rows = ENDGAME_ROW + ENDGAME_ROW.replace(b'"kpk"', b'"krk"')
    save = decode(format_1_save(rows))
    assert save.manifest.counts.endgame_attempts == 2 and save.endgame_attempts == ()
    path = tmp_path / "old.wpsave"
    path.write_bytes(format_1_save(rows))
    assert read(path) == save and read_manifest(path) == save.manifest
    # rows that are not even JSON are not parsed, so they do not matter …
    assert decode(format_1_save(b"not a record\n")).endgame_attempts == ()
    # … but the member's framing, size and digest do
    with pytest.raises(FramingError, match="newline"):
        decode(format_1_save(ENDGAME_ROW[:-1]))
    with pytest.raises(FramingError, match="empty line"):
        decode(format_1_save(ENDGAME_ROW + b"\n"))
    contents = format_1_contents(ENDGAME_ROW)
    manifest = refreshed(json.loads(TINY_FORMAT_1_MANIFEST), contents)
    with pytest.raises(MemberMismatchError):
        decode(pack(manifest, {**contents, fmt.FORMAT_1_ENDGAMES: ENDGAME_ROW + b"x"}, fix=False))
    with pytest.raises(RecordError, match=r'"counts.endgame_rows" is 3, but the file holds 1'):
        decode(format_1_save(ENDGAME_ROW, counts=manifest["counts"] | {"endgame_rows": 3}))


@pytest.mark.parametrize(
    ("format_", "schema"), [(1, 7), (1, 5), (2, 8), (3, 7), (3, 9), (4, 8), (4, 6)]
)
def test_the_schema_must_suit_the_format(format_: int, schema: int) -> None:
    if format_ == 1:
        data = format_1_save(schema_version=schema)
    elif format_ == 4:
        manifest, contents = unpack(encode(basic_save()))
        data = pack(refreshed(manifest, contents) | {"schema_version": schema}, contents, fix=False)
    else:
        contents = format_3_contents()
        if format_ == 2:
            del contents[fmt.PUZZLE_ATTEMPTS]
        manifest = refreshed(json.loads(TINY_FORMAT_3_MANIFEST), contents)
        manifest |= {"format": format_, "schema_version": schema}
        data = pack(manifest, contents, fix=False)
    with pytest.raises(ManifestError, match='"schema_version"'):
        decode(data)


def test_each_format_has_its_own_member_5() -> None:
    contents = format_1_contents()
    contents[fmt.ENDGAME_ATTEMPTS] = contents.pop(fmt.FORMAT_1_ENDGAMES)
    manifest = refreshed(json.loads(TINY_FORMAT_1_MANIFEST), contents)
    with pytest.raises(MemberNameError, match="unexpected") as caught:
        decode(pack(manifest, contents, fix=False))
    assert caught.value.member == fmt.ENDGAME_ATTEMPTS
    manifest, contents = unpack(encode(basic_save()))
    contents[fmt.FORMAT_1_ENDGAMES] = contents.pop(fmt.ENDGAME_ATTEMPTS)
    with pytest.raises(MemberNameError, match="unexpected") as caught:
        decode(pack(manifest, contents))
    assert caught.value.member == fmt.FORMAT_1_ENDGAMES


# --- round trips and determinism ---------------------------------------------------------


@pytest.mark.parametrize("make", [tiny_save, basic_save, full_save])
def test_round_trip(make: Callable[[], SaveFile], tmp_path: Path) -> None:
    save = make()
    data = encode(save)
    assert decode(data) == save
    path = tmp_path / "a.wpsave"
    path.write_bytes(data)
    assert read(path) == save
    assert read_manifest(path) == save.manifest
    assert encode(decode(data)) == data


def test_every_record_and_file_kind_survives() -> None:
    save = decode(encode(full_save()))
    assert {e.type for e in save.events} == set(EventType)
    assert {t.kind for t in save.tombstones} == set(TombstoneKind)
    assert {f.kind for f in save.files} == set(FileKind)
    assert [f.member for f in save.files] == sorted(f.member for f in save.files)
    assert save.settings.values == {
        "language": "de",
        "board": {"theme": "brown", "coordinates": True},
        "player_eval": {"players": [{"name": "zöe"}]},
        "later": [1, 2.5, None, "ü"],
    }
    assert {r.attempt.mode for r in save.endgame_attempts} == {
        Mode.PRACTICE,
        Mode.HARDER,
        Mode.RETRY,
    }
    assert [r.attempt.rated for r in save.endgame_attempts] == [False, True, False]
    assert save.endgame_attempts == full_save().endgame_attempts
    assert save.known_sets[1].lines_digest is None
    assert save.manifest.max_seq == {O1: 19, O2: 6}
    assert save.manifest.counts.endgame_attempts == 3
    assert {r.mistake.kind for r in save.mistakes} == set(MistakeKind)
    assert {r.mistake.mode for r in save.mistakes} == {*MistakeMode, None}
    assert save.mistakes == full_save().mistakes and save.manifest.counts.mistakes == 8
    assert save.manifest.sets[SET].events == 11 and save.manifest.sets[SET].solved == 1
    assert save.manifest.counts.files == 6


def test_encoding_is_deterministic() -> None:
    first = encode(full_save())
    assert encode(full_save()) == first
    shuffled = full_save()
    files = list(shuffled.files)
    random.Random(1).shuffle(files)
    again = SaveFile.build(
        app_version="0.12.0",
        created_ms=T0 + 60_000,
        utc_offset_s=-18000,
        device=Device(O1, "Bén\u2019s Desk"),
        events=shuffled.events,
        known_sets=shuffled.known_sets,
        tombstones=shuffled.tombstones,
        endgame_attempts=shuffled.endgame_attempts,
        mistakes=shuffled.mistakes,
        settings=shuffled.settings,
        openings=shuffled.openings,
        files=files,
    )
    assert encode(again) == first


def test_the_zip_metadata_is_fixed() -> None:
    data = encode(full_save())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        assert archive.comment == b""
    names = [info.filename for info in infos]
    assert names[:9] == list(fmt.MEMBERS)
    assert names[9:] == sorted(names[9:]) and all(n.startswith("files/") for n in names[9:])
    for info in infos:
        assert info.compress_type == zipfile.ZIP_STORED
        assert info.date_time == (1980, 1, 1, 0, 0, 0)
        assert info.create_system == 3
        assert info.external_attr == 0o100644 << 16
        assert info.extra == b""
        assert info.flag_bits == (0 if info.filename.isascii() else 0x800)
    for info in infos:
        if info.filename.endswith(".zst"):
            raw = data[data_offset(data, info) :][: info.compress_size]
            params = zstandard.get_frame_parameters(raw)
            assert params.has_checksum
            assert params.content_size == len(zstandard.ZstdDecompressor().decompress(raw))


def test_unknown_keys_are_ignored() -> None:
    manifest, contents = unpack(encode(basic_save()))
    records = lines(contents[fmt.EVENTS])
    records[1]["later"] = {"x": [1, 2]}
    contents[fmt.EVENTS] = jsonl(records)
    contents[fmt.OPENINGS] = canonical_json({"modified_ms": 5, "document": [], "later": True})
    fixed = refreshed(manifest, contents) | {"future": {"x": 1}}
    fixed["device"]["os"] = "linux"
    fixed["counts"]["later"] = 5
    fixed["sets"][SET.hex]["later"] = 5
    fixed["members"][fmt.SETTINGS]["later"] = "x"
    save = decode(pack(fixed, contents, fix=False))
    assert save.events == basic_save().events
    assert save.openings == OpeningsDoc(5, [])


def test_device_local_settings_in_a_file_are_dropped() -> None:
    manifest, contents = unpack(encode(basic_save()))
    contents[fmt.SETTINGS] = canonical_json(
        {"language": "en", "transfer": "/x", "player_eval": {"engine_threads": 2, "players": []}}
    )
    save = decode(pack(manifest, contents))
    assert save.settings.values == {"language": "en", "player_eval": {"players": []}}


def test_settings_doc_keeps_device_local_keys_out() -> None:
    assert SettingsDoc.from_settings([1, 2]).values == {}
    assert SettingsDoc.from_settings({"window": {}, "x": 1}).values == {"x": 1}
    with pytest.raises(RecordError, match="device-local"):
        SettingsDoc({"language_picker_shown": True})
    with pytest.raises(RecordError, match="device-local"):
        SettingsDoc({"player_eval": {"engine_count": 2}})


def test_puzzle_attempt_records_hold_the_stored_attempt() -> None:
    record = puzzle(O2, 3, T0, ts=T0 - 5)
    assert record.origin == O2 and record.origin_seq == 3
    assert record.log_key == (T0, O2.bytes, 3) == record.attempt.log_key
    with pytest.raises(RecordError, match='"ord"'):
        puzzle(O1, 5, T0, ts=T0 + 1)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"mode": "retry"}, "no mode retry"),
        ({"reason": "solved"}, "failure has no reason solved"),
        ({"rated": 2}, '"rated" must be 0 or 1'),
        ({"i": -1}, "puzzle_index"),
        ({"pool": "xyz"}, '"pool"'),
        ({"mode": "practice"}, "only an attempt of a rated mode is rated"),
    ],
)
def test_bad_puzzle_attempts_are_rejected(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(RecordError, match=message) as caught:
        decode(changed(fmt.PUZZLE_ATTEMPTS, 0, **changes))
    assert (caught.value.member, caught.value.line) == (fmt.PUZZLE_ATTEMPTS, 1)


def test_puzzle_attempts_are_checked_against_the_other_records() -> None:
    with pytest.raises(RecordError, match="repeats") as caught:
        decode(changed(fmt.PUZZLE_ATTEMPTS, 0, s=5))  # the endgame attempt's identity
    assert caught.value.member == fmt.PUZZLE_ATTEMPTS
    save = basic_save()
    twice = SaveFile.build(
        app_version="0.14.0",
        created_ms=T0 + 60_000,
        utc_offset_s=3600,
        device=Device(O1, "Test"),
        known_sets=save.known_sets,
        puzzle_attempts=[puzzle(O1, 7, T0 + 6000), puzzle(O1, 6, T0 + 5000)],
    )
    with pytest.raises(RecordError, match="strictly ascending") as caught:
        encode(twice)
    assert (caught.value.member, caught.value.line) == (fmt.PUZZLE_ATTEMPTS, 2)


def test_mistake_records_hold_the_stored_row() -> None:
    record = mistake(O2, 3, T0, ts=T0 - 5, kind=MistakeKind.CLEARED)
    assert record.origin == O2 and record.origin_seq == 3
    assert record.log_key == (T0, O2.bytes, 3) == record.mistake.log_key
    assert record.mistake.set_id is None and record.mistake.mode is None
    with pytest.raises(RecordError, match='"ord"'):
        mistake(O1, 5, T0, ts=T0 + 1)
    with pytest.raises(RecordError, match='"ts"'):
        mistake(O1, 5, MAX_TS_MS + 1, ts=MAX_TS_MS + 1)
    with pytest.raises(RecordError, match='"off"'):
        mistake(O1, 5, T0, utc_offset_s=-86400)


def test_a_cleared_row_writes_only_the_keys_it_has() -> None:
    every_set = mistake(O1, 7, T0 + 6000, kind=MistakeKind.CLEARED)
    one_set = mistake(O1, 8, T0 + 6001, kind=MistakeKind.CLEARED, set_id=SET)
    save = SaveFile.build(
        app_version="0.15.0",
        created_ms=T0 + 60_000,
        utc_offset_s=3600,
        device=Device(O1, "Test"),
        mistakes=[every_set, one_set],
    )
    records = lines(unpack(encode(save))[1][fmt.MISTAKES])
    assert records == [
        {"kind": "cleared", "o": O1.hex, "off": 3600, "ord": T0 + 6000, "s": 7, "ts": T0 + 6000},
        {
            "kind": "cleared",
            "o": O1.hex,
            "off": 3600,
            "ord": T0 + 6001,
            "s": 8,
            "set": SET.hex,
            "ts": T0 + 6001,
        },
    ]
    assert decode(encode(save)) == save


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"kind": "forgotten"}, '"kind" must be one of'),
        ({"kind": DROP}, '"kind" is missing'),
        ({"kind": 1}, '"kind" must be a string'),
        ({"mode": "blitz"}, '"mode" must be one of'),
        ({"mode": None}, '"mode" must be a string'),
        ({"mode": DROP}, "a missed row needs set_id, puzzle_index and mode"),
        ({"set": DROP}, "a missed row needs set_id, puzzle_index and mode"),
        ({"i": DROP}, "a missed row needs set_id, puzzle_index and mode"),
        ({"kind": "corrected"}, "a corrected row's mode is correct, not rated"),
        ({"kind": "corrected", "set": DROP, "mode": "correct"}, "a corrected row needs"),
        ({"kind": "cleared"}, "a cleared row has no puzzle_index or mode"),
        ({"kind": "cleared", "i": DROP}, "a cleared row has no puzzle_index or mode"),
        ({"kind": "cleared", "mode": DROP}, "a cleared row has no puzzle_index or mode"),
        ({"i": -1}, "puzzle_index must be an integer in 0..999999"),
        ({"i": 1_000_000}, "puzzle_index must be an integer in 0..999999"),
        ({"i": None}, '"i" must be an integer'),
        ({"i": True}, '"i" must be an integer'),
        ({"i": 1.0}, '"i" must be an integer'),
        ({"set": None}, '"set" must be 32 lowercase hex digits'),
        ({"set": POOL.hex.upper()}, '"set" must be 32 lowercase hex digits'),
        ({"o": O1.hex[:30]}, '"o" must be 32 lowercase hex digits'),
        ({"s": 0}, "origin_seq must be at least 1"),
        ({"s": "7"}, '"s" must be an integer'),
        ({"ts": -1}, '"ts"'),
        ({"ord": T0 + 5999}, '"ord"'),
        ({"ord": MAX_TS_MS + 1}, '"ord"'),
        ({"off": 86400}, '"off"'),
        ({"off": DROP}, '"off" is missing'),
    ],
)
def test_bad_mistakes_are_rejected(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(RecordError, match=message) as caught:
        decode(changed(fmt.MISTAKES, 0, **changes))
    assert (caught.value.member, caught.value.line) == (fmt.MISTAKES, 1)


def test_good_mistake_lines_of_every_kind_are_read() -> None:
    for changes in (
        {"mode": "correct"},  # a mistake in Correct mistakes mode itself
        {"kind": "corrected", "mode": "correct"},
        {"kind": "cleared", "i": DROP, "mode": DROP},
        {"kind": "cleared", "set": DROP, "i": DROP, "mode": DROP},
        {"i": 0, "set": SET2.hex, "mode": "free_play"},  # a set this file does not know
        {"later": True},  # an unknown key
    ):
        save = decode(changed(fmt.MISTAKES, 0, **changes))
        assert len(save.mistakes) == 1


def test_the_mistakes_member_is_framed_and_limited() -> None:
    manifest, contents = unpack(encode(basic_save()))
    line = contents[fmt.MISTAKES]
    for content, error, message, number in (
        (line[:-1], FramingError, "does not end in a newline", 1),
        (line + b"\n", FramingError, "empty line", 2),
        (b"[1]\n", RecordError, "must be an object", 1),
    ):
        with pytest.raises(error, match=message) as caught:
            decode(pack(manifest, {**contents, fmt.MISTAKES: content}))
        assert (caught.value.member, caught.value.line) == (fmt.MISTAKES, number)
    with pytest.raises(LimitError, match="line above") as caught:
        decode(changed(fmt.MISTAKES, 0, later="x" * fmt.MAX_LINE_BYTES))
    assert (caught.value.member, caught.value.line) == (fmt.MISTAKES, 1)
    with pytest.raises(FramingError, match="no checksum") as caught:
        stored = {fmt.MISTAKES: zst(line, write_checksum=False)}
        decode(pack(manifest, contents, stored=stored))
    assert caught.value.member == fmt.MISTAKES


def test_a_manifest_without_counts_mistakes_is_rejected() -> None:
    manifest, contents = unpack(encode(basic_save()))
    fixed = refreshed(manifest, contents)
    del fixed["counts"]["mistakes"]
    with pytest.raises(ManifestError, match='"mistakes" is missing'):
        decode(pack(fixed, contents, fix=False))


def test_attempt_records_hold_the_stored_attempt() -> None:
    record = attempt(O2, 3, T0, ts=T0 - 5)
    assert record.origin == O2 and record.origin_seq == 3
    assert record.log_key == (T0, O2.bytes, 3) == record.attempt.log_key


# --- writing invalid data ----------------------------------------------------------------


def test_records_check_themselves() -> None:
    with pytest.raises(RecordError, match='"p" must be even'):
        move(3, T0, shown=2, ply=1, uci="e2e4", correct=True)
    with pytest.raises(RecordError, match='"sh" is required'):
        ev(EventType.PUZZLE_SOLVED, 4, T0, puzzle_index=0)
    with pytest.raises(RecordError, match='"cycles" must be strictly ascending'):
        TombstoneRecord(O1, 1, T0, TombstoneKind.DELETE_RUN, SET, (2, 2))
    with pytest.raises(RecordError, match='"puzzle_count"'):
        KnownSetRecord(SET, b"\0" * 32, "x", 0, 0)
    with pytest.raises(RecordError, match='"ord"'):
        attempt(O1, 5, T0, ts=T0 + 1)
    with pytest.raises(RecordError, match='"off"'):
        attempt(O1, 5, T0, utc_offset_s=86400)
    with pytest.raises(MemberNameError, match="Windows device name"):
        FileEntry(FileKind.SET, "aux.wpset", b"")
    with pytest.raises(RecordError, match="valid Unicode"):
        OpeningsDoc(0, {"name": "\ud800"})


def test_times_and_ords_end_before_the_year_3000() -> None:
    """Every date derived from a time of the file exists (§16.4), and the log keeps room to
    append after the largest `ord` (§16.1)."""
    assert ev(EventType.PUZZLE_SHOWN, 1, MAX_TS_MS, puzzle_index=0).ord == MAX_TS_MS
    for make in (
        lambda: ev(EventType.PUZZLE_SHOWN, 1, MAX_TS_MS + 1, puzzle_index=0),
        lambda: TombstoneRecord(O1, 1, -1, TombstoneKind.ERASE_ALL),
        lambda: TombstoneRecord(O1, 1, MAX_TS_MS + 1, TombstoneKind.ERASE_ALL),
        lambda: KnownSetRecord(SET, b"\0" * 32, "x", 1, MAX_TS_MS + 1),
        lambda: OpeningsDoc(MAX_TS_MS + 1, []),
        lambda: attempt(O1, 5, MAX_TS_MS + 1, ts=MAX_TS_MS + 1),
    ):
        with pytest.raises(RecordError, match="32503679999999"):
            make()


def test_encode_checks_the_order_and_the_manifest() -> None:
    save = basic_save()
    swapped = SaveFile.build(
        app_version="0.12.0",
        created_ms=0,
        utc_offset_s=0,
        device=Device(O1, "Test"),
        events=[save.events[1], save.events[0]],
        known_sets=save.known_sets,
    )
    with pytest.raises(RecordError, match="log order") as caught:
        encode(swapped)
    assert (caught.value.member, caught.value.line) == (fmt.EVENTS, 2)
    stale = SaveFile(save.manifest, save.events[:1], *(save.known_sets, (), (), save.settings))
    with pytest.raises(ManifestError, match="does not match"):
        encode(stale)
    twins = SaveFile.build(
        app_version="0",
        created_ms=0,
        utc_offset_s=0,
        device=Device(O1, "Test"),
        files=[FileEntry(FileKind.SET, "A.wpset", b"1"), FileEntry(FileKind.SET, "a.wpset", b"2")],
    )
    with pytest.raises(DuplicateMemberError):
        encode(twins)


# --- names -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Endgames.wpset",
        "a",
        "Partie à Paris.pgn",
        "con-test.pgn",
        "COM10.pgn",
        "x" * 255,
        "é" * 127,
    ],
)
def test_portable_names(name: str) -> None:
    assert is_portable_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".hidden",
        "ends.",
        "ends ",
        "a/b",
        "a\\b",
        "a:b",
        'a"b',
        "a<b",
        "a|b",
        "a?b",
        "a*b",
        "tab\there",
        "del\x7f",
        "CON",
        "con.wpset",
        "Lpt9.pgn",
        "nul.tar.gz",
        "x" * 256,
        "é" * 128,
        "e\u0301.pgn",
        "\ud800.pgn",
    ],
)
def test_names_that_are_not_portable(name: str) -> None:
    assert not is_portable_name(name)


def test_file_name_forms() -> None:
    assert file_name_problem(FileKind.SET, "x.WpSeT") is None
    assert file_name_problem(FileKind.ANALYSIS, "x.wpset") is not None
    assert file_name_problem(FileKind.REPORT, f"{REPORT_ID}.json") is None
    assert file_name_problem(FileKind.REPORT, f"{REPORT_ID.upper()}.json") is not None
    assert file_name_problem(FileKind.REPORT, f"{REPORT_ID}.JSON") is not None
    assert file_name_problem(FileKind.OPENING_ICON, f"{REPORT_ID.replace('-', '')}.png") is not None
    assert file_name_problem(FileKind.OPENING_ICON, f"{FOLDER_ID}.png") is None
    assert same_name_key("Straße.PGN") == same_name_key("STRASSE.pgn")
    assert same_name_key("e\u0301") == same_name_key("\u00c9")


# --- rejections: archive (rule 1) --------------------------------------------------------


@pytest.mark.parametrize("cut", [0, 1, 100, -22, -1])
def test_a_truncated_file_is_rejected(cut: int) -> None:
    data = encode(basic_save())
    with pytest.raises(ArchiveError):
        decode(data[:cut])


def test_not_a_zip_archive() -> None:
    with pytest.raises(ArchiveError, match="not a ZIP"):
        decode(b"\x28\xb5\x2f\xfd not a zip at all")


@pytest.mark.parametrize("member", [*fmt.MEMBERS, "files/"])
def test_a_flipped_byte_in_any_member_is_rejected(member: str) -> None:
    data = encode(full_save())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = [i for i in archive.infolist() if i.filename.startswith(member)]
    for info in infos:
        if info.file_size == 0:
            continue
        broken = bytearray(data)
        broken[data_offset(data, info) + info.file_size // 2] ^= 0x10
        with pytest.raises(SaveFileError):
            decode(bytes(broken))


def test_random_damage_raises_only_save_file_errors() -> None:
    data = encode(full_save())
    expected = decode(data)
    rng = random.Random(16)
    for _ in range(400):
        broken = bytearray(data)
        for _ in range(rng.choice((1, 1, 2, 8))):
            broken[rng.randrange(len(broken))] = rng.randrange(256)
        with contextlib.suppress(SaveFileError):
            assert decode(bytes(broken)) == expected
    for cut in range(0, len(data), 97):
        with pytest.raises(SaveFileError):
            decode(data[:cut])


def test_an_encrypted_member_is_rejected() -> None:
    data = bytearray(encode(basic_save()))
    entry = central_entries(bytes(data))[fmt.SETTINGS.encode()]
    data[entry + 8] |= 0x1
    with pytest.raises(ArchiveError, match="encrypted"):
        decode(bytes(data))


def test_a_compressed_member_is_rejected() -> None:
    manifest, contents = unpack(encode(basic_save()))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(fmt.MANIFEST, canonical_json(refreshed(manifest, contents)))
        for name, content in contents.items():
            data = zst(content) if name.endswith(".zst") else content
            method = zipfile.ZIP_DEFLATED if name == fmt.SETTINGS else zipfile.ZIP_STORED
            archive.writestr(name, data, compress_type=method)
    with pytest.raises(ArchiveError, match="compression method 8"):
        decode(stream.getvalue())


def test_a_directory_entry_is_rejected() -> None:
    manifest, contents = unpack(encode(basic_save()))
    with pytest.raises(ArchiveError, match="directory"):
        decode(pack(manifest, contents, extra=[("files/sets/", b"")]))


def test_too_many_members(monkeypatch: pytest.MonkeyPatch) -> None:
    data = encode(basic_save())
    monkeypatch.setattr(fmt, "MAX_MEMBERS", 8)
    decode(data)
    monkeypatch.setattr(fmt, "MAX_MEMBERS", 7)
    with pytest.raises(ArchiveError, match="more than 7"):
        decode(data)


# --- rejections: names (rule 2) ----------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "../x",
        "files/sets/../../x.wpset",
        "/manifest2.json",
        "files\\sets\\a.wpset",
        "c:x",
        "files//a.wpset",
        "files/./a.wpset",
        "files/sets/a:b.wpset",
    ],
)
def test_an_unsafe_name_is_rejected(name: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    with pytest.raises(MemberNameError, match="unsafe"):
        decode(pack(manifest, {**contents, name: b"x"}))


@pytest.mark.parametrize(
    "name",
    [
        "extra.txt",
        "Manifest.JSON.bak",
        "events.jsonl",
        "files/pieces/a.svg",
        "files/sets/deeper/a.wpset",
        "files/sets",
        "files/sets/notes.txt",
        "files/sets/CON.wpset",
        "files/sets/.hidden.wpset",
        "files/analysis/x.pgn ",
        "files/analysis/e\u0301.pgn",
        f"files/reports/{REPORT_ID.upper()}.json",
        "files/opening_icons/icon.png",
    ],
)
def test_an_unexpected_or_non_portable_name_is_rejected(name: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    with pytest.raises(MemberNameError) as caught:
        decode(pack(manifest, {**contents, name: b"x"}))
    assert caught.value.member == name
    assert not isinstance(caught.value, (DuplicateMemberError, MissingMemberError))


@pytest.mark.parametrize(
    "names",
    [
        (fmt.SETTINGS, fmt.SETTINGS),
        ("files/sets/A.wpset", "files/sets/a.WPSET"),
        ("files/analysis/Straße.pgn", "files/analysis/STRASSE.pgn"),
        (fmt.MANIFEST, fmt.MANIFEST),
    ],
)
def test_a_duplicate_member_is_rejected(names: tuple[str, str]) -> None:
    manifest, contents = unpack(encode(basic_save()))
    first, second = names
    contents = {**contents, first: contents.get(first, b"1")}
    with pytest.raises(DuplicateMemberError):
        decode(pack(manifest, contents, extra=[(second, contents.get(second, b"2"))]))


@pytest.mark.parametrize("member", fmt.REQUIRED_MEMBERS)
def test_a_missing_member_is_rejected(member: str) -> None:
    data = encode(basic_save())
    manifest, contents = unpack(data)
    if member == fmt.MANIFEST:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for name, content in contents.items():
                archive.writestr(name, zst(content) if name.endswith(".zst") else content)
        data = stream.getvalue()
    else:
        del contents[member]
        data = pack(manifest, contents)
    with pytest.raises(MissingMemberError) as caught:
        decode(data)
    assert caught.value.member == member


@pytest.mark.parametrize("utf8_flag", [False, True])
def test_a_name_that_is_not_utf8_is_rejected(utf8_flag: bool) -> None:
    manifest, contents = unpack(encode(basic_save()))
    data = bytearray(pack(manifest, {**contents, "files/sets/Q.wpset": b"x"}))
    if utf8_flag:
        data[central_entries(bytes(data))[b"files/sets/Q.wpset"] + 9] |= 0x08  # bit 11
    broken = bytes(data).replace(b"files/sets/Q.wpset", b"files/sets/\xff.wpset")
    with pytest.raises(MemberNameError, match="not UTF-8"):
        decode(broken)


# --- rejections: sizes and framing (rule 3) ----------------------------------------------


def test_a_declared_size_above_the_limit_is_rejected_before_reading() -> None:
    manifest, contents = unpack(encode(basic_save()))
    fixed = refreshed(manifest, contents)
    fixed["members"][fmt.EVENTS]["size"] = fmt.MAX_CONTENT_BYTES + 1
    with pytest.raises(LimitError, match="above"):
        decode(pack(fixed, contents, fix=False))
    fixed = refreshed(manifest, contents)
    fixed["members"][fmt.SETTINGS]["size"] = fmt.MAX_DOCUMENT_BYTES + 1
    with pytest.raises(LimitError) as caught:
        decode(pack(fixed, contents, fix=False))
    assert caught.value.member == fmt.SETTINGS


def test_a_zip_bomb_frame_is_rejected_before_decompressing() -> None:
    manifest, contents = unpack(encode(basic_save()))
    # single segment, checksum, 8-byte content size of 1 TiB; then an RLE block that never ends
    header = fmt._ZSTD_MAGIC + bytes([0xE4]) + (1 << 40).to_bytes(8, "little")
    bomb = header + bytes([0x03, 0x00, 0x10, 0x00]) * 1000
    with pytest.raises(LimitError, match="declares 1099511627776 bytes"):
        decode(pack(manifest, contents, stored={fmt.EVENTS: bomb}))


def test_a_manifest_above_16_mib_is_rejected_unread() -> None:
    manifest, contents = unpack(encode(basic_save()))
    padded = refreshed(manifest, contents) | {"pad": "x" * fmt.MAX_DOCUMENT_BYTES}
    with pytest.raises(LimitError) as caught:
        decode(pack(padded, contents, fix=False))
    assert caught.value.member == fmt.MANIFEST


def test_a_line_above_1_mib_is_rejected() -> None:
    with pytest.raises(LimitError, match="line above") as caught:
        decode(changed(fmt.EVENTS, 1, later="x" * fmt.MAX_LINE_BYTES))
    assert caught.value.line == 2
    line = unpack(encode(basic_save()))[1][fmt.EVENTS].splitlines()[1]
    fill = fmt.MAX_LINE_BYTES - len(line) - len(',"later":""')
    decode(changed(fmt.EVENTS, 1, later="x" * fill))  # exactly 1 MiB


@pytest.mark.parametrize(
    ("change", "message", "line"),
    [
        (lambda c: c[:-1], "does not end in a newline", 4),
        (lambda c: c + b"\n", "empty line", 5),
        (lambda c: b"\n" + c, "empty line", 1),
        (lambda c: b"{}\n" + c[:-1], "does not end in a newline", 5),  # before the bad record
    ],
)
def test_jsonl_framing(change: Callable[[bytes], bytes], message: str, line: int) -> None:
    manifest, contents = unpack(encode(basic_save()))
    contents[fmt.EVENTS] = change(contents[fmt.EVENTS])
    with pytest.raises(FramingError, match=message) as caught:
        decode(pack(manifest, contents))
    assert (caught.value.member, caught.value.line) == (fmt.EVENTS, line)


@pytest.mark.parametrize(
    ("content", "stored", "message"),
    [
        (b"", b"", "not a zstd frame"),
        (b"", b"plain text\n", "not a zstd frame"),
        (b"", zst(b"", write_checksum=False), "no checksum"),
        (b"", zst(b"", write_content_size=False), "content size"),
        (b"", zst(b"") + zst(b""), "data after the zstd frame"),
        (b"", zst(b"") + b"\0", "data after the zstd frame"),
        (b"x" * 1000, zst(b"x" * 1000)[:-6], "truncated|damaged"),
        (b"", bytes([0x50, 0x2A, 0x4D, 0x18, 0, 0, 0, 0]) + zst(b""), "not a zstd frame"),
    ],
)
def test_zstd_framing(content: bytes, stored: bytes, message: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    contents[fmt.TOMBSTONES] = content
    with pytest.raises(FramingError, match=message) as caught:
        decode(pack(manifest, contents, stored={fmt.TOMBSTONES: stored}))
    assert caught.value.member == fmt.TOMBSTONES


def test_a_bad_frame_checksum_is_rejected() -> None:
    manifest, contents = unpack(encode(basic_save()))
    frame = bytearray(zst(contents[fmt.EVENTS]))
    frame[-1] ^= 0xFF
    with pytest.raises(FramingError, match="checksum"):
        decode(pack(manifest, contents, stored={fmt.EVENTS: bytes(frame)}))


# --- rejections: manifest (rule 4) -------------------------------------------------------


def test_a_newer_format_is_rejected_first() -> None:
    manifest, contents = unpack(encode(basic_save()))
    newer = refreshed(manifest, contents) | {"format": 5, "app_version": "1.0.0"}
    del newer["counts"]
    data = pack(newer, {**contents, "events.v2.bin": b"?"}, fix=False)
    with pytest.raises(NewerFormatError) as caught:
        decode(data)
    assert caught.value.app_version == "1.0.0"
    assert caught.value.rule == 4


def test_a_newer_schema_is_rejected(tmp_path: Path) -> None:
    manifest, contents = unpack(encode(basic_save()))
    newer = refreshed(manifest, contents) | {"schema_version": SCHEMA_VERSION + 1}
    path = tmp_path / "newer.wpsave"
    path.write_bytes(pack(newer, contents, fix=False))
    with pytest.raises(NewerSchemaError, match="newer"):
        read_manifest(path)
    with pytest.raises(NewerSchemaError):
        read(path)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"format": "1"}, '"format" must be an integer'),
        ({"format": 0}, '"format" must be one of'),
        ({"format": True}, '"format" must be an integer'),
        ({"schema_version": 5}, '"schema_version"'),
        ({"app_version": "1" * 101}, '"app_version"'),
        ({"created_ms": -1}, '"created_ms"'),
        ({"created_ms": 2**53}, '"created_ms"'),
        ({"created_ms": MAX_TS_MS + 1}, '"created_ms"'),
        ({"utc_offset_s": 86400}, '"utc_offset_s"'),
        ({"device": {"id": O1.hex.upper(), "name": "Test"}}, '"id"'),
        ({"device": {"id": O1.hex, "name": " Test"}}, "trimmed"),
        ({"device": {"id": O1.hex, "name": "a\nb"}}, "control"),
        ({"device": {"id": O1.hex}}, '"name" is missing'),
        ({"counts": {"events": 4}}, '"tombstones" is missing'),
        ({"max_seq": {O1.hex: 0}}, '"max_seq'),
        ({"max_seq": [1]}, '"max_seq" must be an object'),
        ({"sets": {"x": {"events": 1, "solved": 0}}}, '"sets" key'),
        ({"members": {}}, "does not list"),
    ],
)
def test_a_bad_manifest_field_is_rejected(change: dict[str, Any], message: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    fixed = refreshed(manifest, contents) | change
    with pytest.raises(ManifestError, match=message):
        decode(pack(fixed, contents, fix=False))


def test_a_device_name_that_is_not_valid_unicode_is_rejected() -> None:
    """A lone surrogate (JSON's `\\ud800`) could name no renamed file (§16.4, §16.12)."""
    manifest, contents = unpack(encode(basic_save()))
    fixed = refreshed(manifest, contents) | {"device": {"id": O1.hex, "name": "Desk \ud800"}}
    escaped = json.dumps(fixed, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    with pytest.raises(ManifestError, match="surrogate"):
        decode(pack(fixed, contents, fix=False, manifest_bytes=escaped))


@pytest.mark.parametrize(
    "listed",
    ["files/sets/gone.wpset", fmt.MANIFEST, fmt.OPENINGS],
)
def test_members_must_list_exactly_the_other_members(listed: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    fixed = refreshed(manifest, contents)
    fixed["members"][listed] = {"sha256": EMPTY_SHA, "size": 0}
    with pytest.raises(ManifestError, match="lists"):
        decode(pack(fixed, contents, fix=False))


@pytest.mark.parametrize("member", [fmt.SETTINGS, fmt.EVENTS, fmt.MISTAKES, "files/sets/x.wpset"])
def test_a_sha256_or_size_mismatch_is_rejected(member: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    contents[member] = contents.get(member, b"abc")
    fixed = refreshed(manifest, contents)
    original = contents[member]
    contents[member] = original.replace(b"e", b"f") if b"e" in original else b"abd"
    with pytest.raises(MemberMismatchError, match="SHA-256"):
        decode(pack(fixed, contents, fix=False))
    contents[member] = original + b" "
    with pytest.raises(MemberMismatchError, match="bytes"):
        decode(pack(fixed, contents, fix=False))


def test_read_manifest_reads_only_the_manifest(tmp_path: Path) -> None:
    data = encode(full_save())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo(fmt.EVENTS)
    broken = bytearray(data)
    broken[data_offset(data, info) + 40] ^= 0xFF
    path = tmp_path / "x.wpsave"
    path.write_bytes(bytes(broken))
    assert read_manifest(path) == full_save().manifest
    with pytest.raises(SaveFileError):
        read(path)
    with pytest.raises(FileNotFoundError):
        read_manifest(tmp_path / "missing.wpsave")


# --- rejections: records (rule 5) --------------------------------------------------------


@pytest.mark.parametrize(
    ("index", "changes", "message"),
    [
        (1, {"s": 0}, '"s"'),
        (1, {"s": 1.0}, '"s" must be an integer'),
        (1, {"s": True}, '"s" must be an integer'),
        (1, {"s": "2"}, '"s" must be an integer'),
        (1, {"o": O1.hex.upper()}, '"o"'),
        (1, {"o": O1.hex[:30]}, '"o"'),
        (1, {"ord": T0 + 999}, '"ord"'),
        (1, {"ts": -1, "ord": 0}, '"ts"'),
        (1, {"ord": MAX_TS_MS + 1}, '"ord"'),
        (1, {"ts": MAX_TS_MS + 1, "ord": MAX_TS_MS + 1}, '"ts"'),
        (1, {"t": "puzzle_skipped"}, '"t" is not an event type'),
        (1, {"off": 86400}, '"off"'),
        (1, {"off": -86400}, '"off"'),
        (1, {"c": 0}, '"c"'),
        (1, {"i": -1}, '"i"'),
        (1, {"i": DROP}, '"i" is required'),
        (1, {"p": 0}, '"p" is not used by puzzle_shown'),
        (1, {"d": {}}, '"d.mode" is missing'),
        (1, {"d": {"mode": "drill"}}, '"d.mode"'),
        (1, {"d": "{}"}, '"d" must be an object'),
        (1, {"d": None}, '"d" must be an object'),
        (1, {"set": DROP}, '"set" is missing'),
        (2, {"p": 1}, '"p" must be even'),
        (2, {"p": 256}, '"p"'),
        (2, {"m": "e2e9"}, '"m" must be a UCI move'),
        (2, {"m": "0000"}, '"m" must be a UCI move'),
        (2, {"m": "E2E4"}, '"m" must be a UCI move'),
        (2, {"m": 5}, '"m" must be a string'),
        (2, {"ok": 2}, '"ok" must be 0 or 1'),
        (2, {"ok": True}, '"ok" must be an integer'),
        (2, {"ok": DROP}, '"ok" is required'),
        (2, {"d": {"hint": 1}}, '"ok" 0'),
        (2, {"d": {"hint": 3}, "ok": 0}, '"d.hint"'),
        (2, {"d": {}, "ok": 0}, '"d.hint" is missing'),
        (2, {"sh": 0}, '"sh"'),
        (3, {"d": {}}, '"d" is not used by puzzle_solved'),
        (3, {"m": "e2e4"}, '"m" is not used'),
        (0, {"d": DROP}, '"d" is required'),
        (0, {"i": 0}, '"i" is not used'),
        (0, {"d": {"strategy": {"kind": "halving"}}}, '"d.program_cycle" is missing'),
        (0, {"d": {"program_cycle": 0, "strategy": {"kind": "halving"}}}, "program_cycle"),
        (0, {"d": {"program_cycle": 1}}, '"d.strategy" is missing'),
        (0, {"d": {"program_cycle": 1, "strategy": {"kind": "weekly"}}}, "not a valid strategy"),
        (0, {"d": {"program_cycle": 1, "strategy": {"kind": "halving", "x": 1}}}, "strategy"),
        (0, {"d": {"program_cycle": 1, "strategy": "halving"}}, '"d.strategy" must be an object'),
        (0, {"d": HALVING | {"start_day": "2026-13-01"}}, '"d.start_day"'),
        (0, {"d": HALVING | {"start_day": "20261105"}}, '"d.start_day"'),
        (0, {"d": HALVING | {"program_cycle": 2, "start_day": "2026-11-05"}}, "only with"),
        (0, {"d": HALVING | {"note": "\ud800"}}, "valid Unicode"),
    ],
)
def test_a_bad_event_field_is_rejected(index: int, changes: dict[str, Any], message: str) -> None:
    with pytest.raises(RecordError, match=message) as caught:
        decode(changed(fmt.EVENTS, index, **changes))
    assert (caught.value.member, caught.value.line) == (fmt.EVENTS, index + 1)


@pytest.mark.parametrize(
    ("type_", "data", "message"),
    [
        ("schedule_changed", {"strategy": {"kind": "fixed_days", "days": 0}}, "strategy"),
        ("goal_reached", {"quota": -1, "solved_today": 0}, '"d.quota"'),
        ("goal_reached", {"quota": 1}, '"d.solved_today" is missing'),
        ("run_archived", {"reason": "bored"}, '"d.reason"'),
    ],
)
def test_bad_event_data_is_rejected(type_: str, data: dict[str, Any], message: str) -> None:
    with pytest.raises(RecordError, match=message):
        decode(changed(fmt.EVENTS, 3, t=type_, d=data, i=DROP, sh=DROP))


@pytest.mark.parametrize(
    ("line", "message"),
    [
        (b"[1]\n", "must be an object"),
        (b'"x"\n', "must be an object"),
        (b"{\n", "not JSON"),
        (b'{"s":1,"s":2}\n', "repeated key 's'"),
        (b'{"s":NaN}\n', "NaN is not allowed"),
        (b'{"s":-Infinity}\n', "-Infinity is not allowed"),
        (b'{"s":1e400}\n', "out of range"),
        (b'{"s":"\xff"}\n', "not UTF-8"),
        (b"\xef\xbb\xbf{}\n", "not JSON"),
        pytest.param(b"[" * 100_000 + b"\n", "not JSON", id="deeply-nested"),
    ],
)
def test_a_line_that_is_not_a_json_object_is_rejected(line: bytes, message: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    with pytest.raises(RecordError, match=message) as caught:
        decode(pack(manifest, {**contents, fmt.ENDGAME_ATTEMPTS: line}))
    assert (caught.value.member, caught.value.line) == (fmt.ENDGAME_ATTEMPTS, 1)


@pytest.mark.parametrize(
    ("member", "changes", "message"),
    [
        (fmt.KNOWN_SETS, {"digest": "1" * 63}, '"digest"'),
        (fmt.KNOWN_SETS, {"digest": "A" * 64}, '"digest"'),
        (fmt.KNOWN_SETS, {"lines_digest": None}, '"lines_digest"'),
        (fmt.KNOWN_SETS, {"name": ""}, '"name"'),
        (fmt.KNOWN_SETS, {"name": "x" * 4097}, '"name" is longer'),
        (fmt.KNOWN_SETS, {"puzzle_count": 1_000_001}, '"puzzle_count"'),
        (fmt.KNOWN_SETS, {"first_seen_ms": -5}, '"first_seen_ms"'),
        (fmt.TOMBSTONES, {"kind": "erase_some"}, '"kind"'),
        (fmt.TOMBSTONES, {"cycles": []}, '"cycles" must be a non-empty'),
        (fmt.TOMBSTONES, {"cycles": [0]}, '"cycles"'),
        (fmt.TOMBSTONES, {"cycles": [2, 1]}, "strictly ascending"),
        (fmt.TOMBSTONES, {"cycles": [1.0]}, "must hold integers"),
        (fmt.TOMBSTONES, {"set": DROP}, '"set" is required'),
        (fmt.TOMBSTONES, {"kind": "erase_all"}, '"set" is not used by erase_all'),
        (fmt.TOMBSTONES, {"s": 0}, '"s"'),
        (fmt.ENDGAME_ATTEMPTS, {"o": O1.hex.upper()}, '"o"'),
        (fmt.ENDGAME_ATTEMPTS, {"s": 0}, "origin_seq"),
        (fmt.ENDGAME_ATTEMPTS, {"ts": -1}, '"ts"'),
        (fmt.ENDGAME_ATTEMPTS, {"ord": T0 + 3999}, '"ord"'),
        (fmt.ENDGAME_ATTEMPTS, {"off": -86400}, '"off"'),
        (fmt.ENDGAME_ATTEMPTS, {"position": "8899" * 7}, '"position"'),
        (fmt.ENDGAME_ATTEMPTS, {"position": "8899AABBCCDDEEFF0011223344556677"}, '"position"'),
        (fmt.ENDGAME_ATTEMPTS, {"target": "loss"}, '"target" must be one of'),
        (fmt.ENDGAME_ATTEMPTS, {"orientation": 4}, "orientation"),
        (fmt.ENDGAME_ATTEMPTS, {"seed": 2**32}, "seed"),
        (fmt.ENDGAME_ATTEMPTS, {"seed": 1.0}, '"seed" must be an integer'),
        (fmt.ENDGAME_ATTEMPTS, {"mode": "blitz"}, '"mode" must be one of'),
        (fmt.ENDGAME_ATTEMPTS, {"rated": 2}, '"rated" must be 0 or 1'),
        (fmt.ENDGAME_ATTEMPTS, {"rated": True}, '"rated" must be an integer'),
        (fmt.ENDGAME_ATTEMPTS, {"mode": "practice"}, "rated mode"),
        (fmt.ENDGAME_ATTEMPTS, {"outcome": "won"}, '"outcome" must be one of'),
        (fmt.ENDGAME_ATTEMPTS, {"reason": "resigned"}, '"reason" must be one of'),
        (fmt.ENDGAME_ATTEMPTS, {"reason": "mistake"}, "has no reason"),
        (fmt.ENDGAME_ATTEMPTS, {"position_rating": 5001}, "position_rating"),
        (fmt.ENDGAME_ATTEMPTS, {"user_rating": -1}, "user_rating"),
        (fmt.ENDGAME_ATTEMPTS, {"user_moves": -1}, "user_moves"),
        (fmt.ENDGAME_ATTEMPTS, {"duration_ms": -1}, "duration_ms"),
        (fmt.ENDGAME_ATTEMPTS, {"threshold": 100}, "threshold"),
        (fmt.ENDGAME_ATTEMPTS, {"threshold": DROP}, '"threshold" is missing'),
    ],
)
def test_a_bad_record_field_is_rejected(member: str, changes: dict[str, Any], message: str) -> None:
    with pytest.raises(RecordError, match=message) as caught:
        decode(changed(member, 0, **changes))
    assert (caught.value.member, caught.value.line) == (member, 1)


def test_an_unknown_set_or_an_index_out_of_range_is_rejected() -> None:
    with pytest.raises(RecordError, match="is not in known_sets"):
        decode(changed(fmt.EVENTS, 0, set=SET2.hex))
    with pytest.raises(RecordError, match="not below the set's puzzle count 10"):
        decode(changed(fmt.EVENTS, 1, i=10))


@pytest.mark.parametrize(
    ("index", "changes"),
    [
        (2, {"sh": 7}),  # no such event
        (2, {"sh": 1}),  # not a puzzle_shown
        (2, {"sh": 3}),  # itself
        (3, {"sh": 3}),  # a move
        (2, {"c": 2}),  # a presentation of another cycle
        (2, {"i": 5}),  # of another puzzle
    ],
)
def test_a_dangling_sh_is_rejected(index: int, changes: dict[str, Any]) -> None:
    with pytest.raises(RecordError, match='"sh"') as caught:
        decode(changed(fmt.EVENTS, index, **changes))
    assert caught.value.line == index + 1


def test_sh_names_an_earlier_line() -> None:
    def shown_later(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        start, shown, move_ = records[:3]
        return [start, move_ | {"ord": shown["ord"] - 1, "ts": shown["ord"] - 1}, shown]

    with pytest.raises(RecordError, match='"sh"') as caught:
        decode(edited(shown_later, fmt.EVENTS))
    assert caught.value.line == 2


def test_sh_names_a_presentation_of_the_same_origin() -> None:
    def other_origin(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        records[2] |= {"o": O2.hex, "s": 1}
        return records

    with pytest.raises(RecordError, match='"sh"'):
        decode(edited(other_origin, fmt.EVENTS))


@pytest.mark.parametrize(
    ("member", "transform", "message"),
    [
        (fmt.EVENTS, lambda r: [r[1], r[0], *r[2:]], "log order"),
        (fmt.EVENTS, lambda r: [*r[:3], r[3] | {"ord": r[3]["ts"]}], "log order"),
        (fmt.EVENTS, lambda r: [*r[:3], r[3] | {"s": 3, "ord": r[3]["ord"] + 1}], "repeats"),
        (fmt.KNOWN_SETS, lambda r: [r[0], r[0]], "unique and sorted"),
        (fmt.KNOWN_SETS, lambda r: [r[0] | {"set": SET2.hex}, r[0]], "unique and sorted"),
        (fmt.TOMBSTONES, lambda r: [r[0] | {"o": O1.hex, "s": 2}], "repeats"),
        (fmt.TOMBSTONES, lambda r: [r[0], r[0] | {"s": 2, "ord": r[0]["ord"] - 1}], "log order"),
        (fmt.ENDGAME_ATTEMPTS, lambda r: [r[0] | {"s": 6}, r[0]], "log order"),
        (fmt.ENDGAME_ATTEMPTS, lambda r: [r[0], r[0] | {"ord": r[0]["ord"] + 1}], "repeats"),
        (fmt.ENDGAME_ATTEMPTS, lambda r: [r[0] | {"s": 4}], "repeats"),  # an event's identity
        (fmt.ENDGAME_ATTEMPTS, lambda r: [r[0] | {"o": O2.hex, "s": 1}], "repeats"),
        (fmt.MISTAKES, lambda r: [r[0] | {"s": 8}, r[0]], "log order"),
        (fmt.MISTAKES, lambda r: [r[0] | {"ord": r[0]["ord"] + 1}, r[0]], "log order"),
        (fmt.MISTAKES, lambda r: [r[0], r[0] | {"ord": r[0]["ord"] + 1}], "repeats"),
        (fmt.MISTAKES, lambda r: [r[0] | {"s": 4}], "repeats"),  # an event's identity
        (fmt.MISTAKES, lambda r: [r[0] | {"s": 5}], "repeats"),  # an endgame attempt's
        (fmt.MISTAKES, lambda r: [r[0] | {"s": 6}], "repeats"),  # a puzzle attempt's
        (fmt.MISTAKES, lambda r: [r[0] | {"o": O2.hex, "s": 1}], "repeats"),  # a tombstone's
    ],
)
def test_order_and_uniqueness_are_checked(
    member: str, transform: Callable[[list[dict[str, Any]]], list[dict[str, Any]]], message: str
) -> None:
    with pytest.raises(RecordError, match=message) as caught:
        decode(edited(transform, member))
    assert caught.value.member == member


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"counts": {"events": 3}}, '"counts.events" is 3, but the file holds 4'),
        ({"counts": {"files": 1}}, '"counts.files"'),
        ({"max_seq": {O1.hex: 4}}, '"max_seq"'),
        ({"max_seq": {O1.hex: 4, O2.hex: 1}}, '"max_seq"'),  # without the attempt
        ({"max_seq": {O1.hex: 6, O2.hex: 1}}, '"max_seq"'),  # without the mistake row
        ({"max_seq": {O1.hex: 8, O2.hex: 1}}, '"max_seq"'),
        ({"counts": {"endgame_attempts": 0}}, '"counts.endgame_attempts" is 0'),
        ({"counts": {"mistakes": 2}}, '"counts.mistakes" is 2, but the file holds 1'),
        ({"sets": {SET.hex: {"events": 4, "solved": 0}}}, '"sets"'),
        ({"sets": {}}, '"sets"'),
    ],
)
def test_the_manifest_tallies_must_match_the_records(change: dict[str, Any], message: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    fixed = refreshed(manifest, contents)
    for key, value in change.items():
        fixed[key] = fixed[key] | value if key == "counts" else value
    with pytest.raises(RecordError, match=message) as caught:
        decode(pack(fixed, contents, fix=False))
    assert caught.value.member == fmt.MANIFEST


@pytest.mark.parametrize(
    ("member", "content", "message"),
    [
        (fmt.SETTINGS, b"[]\n", "settings must be an object"),
        (fmt.SETTINGS, b'{"a":1,"a":2}\n', "repeated key"),
        (fmt.SETTINGS, b'{"a":"\\udc00"}\n', "valid Unicode"),
        (fmt.OPENINGS, b'{"document":{}}\n', '"modified_ms" is missing'),
        (fmt.OPENINGS, b'{"modified_ms":1}\n', '"document" is missing'),
        (fmt.OPENINGS, b'{"modified_ms":-1,"document":{}}\n', '"modified_ms"'),
        (fmt.OPENINGS, b"[]\n", "must be an object"),
        (fmt.OPENINGS, b"{", "not JSON"),
    ],
)
def test_bad_settings_or_openings_are_rejected(member: str, content: bytes, message: str) -> None:
    manifest, contents = unpack(encode(basic_save()))
    with pytest.raises(RecordError, match=message) as caught:
        decode(pack(manifest, {**contents, member: content}))
    assert caught.value.member == member


def test_errors_say_where() -> None:
    error = RecordError("bad", member=fmt.EVENTS, line=3)
    assert str(error) == "events.jsonl.zst line 3: bad"
    assert error.rule == 5 and error.detail == "bad"
    assert str(ArchiveError("x")) == "x"
