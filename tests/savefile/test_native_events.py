"""The events member read and written by the native codec (native DESIGN §14.7, card 13b),
held against this module's Python line reader, which stays for the lines the fast path leaves to
it and for every per-line message: a line the fast path takes is one `_parse` +
`_event_from_json` read the same; the encoder writes SPEC §16.4's canonical line; a panic in the
codec is a problem with the file (SPEC §16.6, §16.15)."""

from __future__ import annotations

import dataclasses
import json
import random
import uuid
from pathlib import Path
from typing import Any

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import MAX_TS_MS
from chess_trainer.savefile import (
    Device,
    EventRecord,
    KnownSetRecord,
    LimitError,
    RecordError,
    SaveFile,
    SaveFileError,
    decode,
    encode,
    read,
    verify,
)
from chess_trainer.savefile import format as fmt
from chess_trainer.storage.events import EventType

O1 = uuid.UUID("00112233445566778899aabbccddeeff")
O2 = uuid.UUID("9c4e0b6f2a1d47e8b35f6a7c8d9e0f12")
SET = uuid.UUID("0f0e0d0c0b0a09080706050403020100")
T0 = 1793836800000
HALVING = {"program_cycle": 1, "strategy": {"kind": "halving"}}

MOVE_VECTOR = (
    b'{"c":1,"i":0,"m":"e2e4","o":"00112233445566778899aabbccddeeff","off":3600,"ok":1,'
    b'"ord":1793836805123,"p":0,"s":3,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,'
    b'"t":"move_attempted","ts":1793836805123}'
)


def ev(type_: EventType, seq: int, ord_: int, **fields: Any) -> EventRecord:
    values: dict[str, Any] = {"origin": O1, "ts_ms": ord_, "utc_offset_s": 3600, "set_id": SET}
    return EventRecord(
        origin_seq=seq, ord=ord_, type=type_, cycle=fields.pop("cycle", 1), **(values | fields)
    )


def move(
    seq: int, ord_: int, shown: int, ply: int, uci: str, ok: bool, **fields: Any
) -> EventRecord:
    return ev(
        EventType.MOVE_ATTEMPTED,
        seq,
        ord_,
        puzzle_index=fields.pop("puzzle_index", 0),
        shown_seq=shown,
        ply=ply,
        move_uci=uci,
        correct=ok,
        **fields,
    )


def a_save(events: list[EventRecord]) -> SaveFile:
    return SaveFile.build(
        app_version="0.15.0",
        created_ms=T0 + 60_000,
        utc_offset_s=3600,
        device=Device(O1, "Desk"),
        events=events,
        known_sets=[KnownSetRecord(SET, b"\x11" * 32, "Test set", 10, T0 - 1000)],
    )


def basic_events() -> list[EventRecord]:
    """A run's first puzzle, solved, without `d`: lines the fast path takes."""
    return [
        ev(EventType.PUZZLE_SHOWN, 2, T0 + 1000, puzzle_index=0),
        move(3, T0 + 2000, 2, 0, "e2e4", True),
        move(4, T0 + 3000, 2, 2, "g1f3", False, utc_offset_s=-18000),
        ev(EventType.PUZZLE_SOLVED, 5, T0 + 4000, puzzle_index=0, shown_seq=2),
    ]


def full_events() -> list[EventRecord]:
    """Every event type, with and without `d`, from two origins."""
    return [
        ev(EventType.CYCLE_STARTED, 1, T0, data=HALVING | {"start_day": "2026-11-05"}),
        ev(EventType.PUZZLE_SHOWN, 2, T0 + 1000, puzzle_index=0),
        move(3, T0 + 2000, 2, 0, "e2e4", True),
        move(4, T0 + 3000, 2, 2, "g1f3", False, data={"hint": 2}),
        ev(EventType.PUZZLE_SOLVED, 5, T0 + 4000, puzzle_index=0, shown_seq=2),
        ev(EventType.PUZZLE_SHOWN, 1, T0 + 4500, origin=O2, puzzle_index=9, data={"mode": "learn"}),
        move(2, T0 + 4500, 1, 0, "e7e8q", True, origin=O2, puzzle_index=9, ts_ms=T0),
        ev(EventType.GOAL_REACHED, 6, T0 + 5000, data={"quota": 3, "solved_today": 1}),
        ev(EventType.SCHEDULE_CHANGED, 7, T0 + 6000, data={"strategy": {"kind": "halving"}}),
        ev(EventType.RUN_ARCHIVED, 8, T0 + 7000, data={"reason": "deleted", "x": [1.5, "é"]}),
        ev(EventType.RUN_ARCHIVED, 9, T0 + 7001, data={}),
    ]


def fast_record(line: bytes) -> EventRecord | None:
    """The record `read` builds for `line` when the fast path takes it, else `None`."""
    table = chesscore.decode_events(line + b"\n")
    if next(table.pending(), None) is not None:
        return None
    (record,) = fmt._event_records(table, [])
    return record


def python_record(line: bytes) -> EventRecord | str:
    """What the Python line reader makes of `line`: its record, or its message."""
    try:
        obj = fmt._parse(line)
        if not isinstance(obj, dict):
            return "a record must be an object"
        return fmt._event_from_json(obj)
    except fmt._Invalid as exc:
        return str(exc)
    except SaveFileError as exc:
        return exc.detail


def typed(record: EventRecord) -> list[tuple[str, type, object]]:
    return [(f.name, type(v := getattr(record, f.name)), v) for f in dataclasses.fields(record)]


def mutations(line: bytes, rng: random.Random) -> list[bytes]:
    """Changes to one line: bytes flipped, keys dropped, repeated, escaped or reordered, values
    swapped for other JSON (big integers, -0, floats, constants, escapes, surrogates, nesting),
    white space, unknown keys, truncations."""
    out = [line[:cut] for cut in range(1, len(line))]
    for _ in range(8):
        flipped = bytearray(line)
        flipped[rng.randrange(len(flipped))] ^= 1 << rng.randrange(8)
        out.append(bytes(flipped))
    pairs = [
        (json.dumps(k), json.dumps(v, separators=(",", ":")))
        for k, v in json.loads(line, object_pairs_hook=lambda p: p)
    ]
    values = [
        "-0", "0", "1", "-1", "1.0", "1e0", "1e400", "NaN", "Infinity", "-Infinity", "01", "true",
        "null", '"1"', "[]", "{}", str(2**53), str(2**63), str(-(2**63) - 1), "1" * 5000,
        '"\\ud800"', '"\\u0041"', '"\\/"', '"e2e4"', '"E2E4"', "[" * 1100 + "]" * 1100,
    ]  # fmt: skip

    def joined(items: list[tuple[str, str]]) -> bytes:
        return ("{" + ",".join(f"{k}:{v}" for k, v in items) + "}").encode("utf-8", "surrogatepass")

    for i, (key, value) in enumerate(pairs):
        out.append(joined(pairs[:i] + pairs[i + 1 :]))
        out.append(joined([*pairs, (key, value)]))
        out.append(joined([*pairs[:i], (key, rng.choice(values)), *pairs[i + 1 :]]))
        escaped = f'"\\u{ord(json.loads(key)[0]):04x}' + key[2:]
        out.append(joined([*pairs[:i], (escaped, value), *pairs[i + 1 :]]))
    unknown = ['"zz"', '""', '"é"']
    for value in values:
        out.append(joined([*pairs, (rng.choice(unknown), value)]))
    out.append(joined(pairs + [(f'"u{n}"', str(n)) for n in range(16)]))
    out.append(joined(pairs + [(f'"u{n}"', str(n)) for n in range(17)]))
    shuffled = list(pairs)
    rng.shuffle(shuffled)
    out.append(joined(shuffled))
    at = rng.randrange(1, len(line))
    out += [line[:at] + b" " + line[at:], b" " + line, line + b"\t", b"\xef\xbb\xbf" + line]
    return out


def corpus_lines() -> list[bytes]:
    rng = random.Random(1313)
    canonical = [MOVE_VECTOR]
    for events in (basic_events(), full_events()):
        canonical += encode_lines(tuple(events))
    lines = list(canonical)
    for line in canonical:
        lines += mutations(line, rng)
    return [line for line in lines if b"\n" not in line]


def encode_lines(events: tuple[EventRecord, ...]) -> list[bytes]:
    return fmt._events_content(events).splitlines()


def test_a_line_the_fast_path_takes_reads_the_same_in_python() -> None:
    taken = 0
    for line in corpus_lines():
        record = fast_record(line)
        if record is None:
            continue
        expected = python_record(line)
        assert isinstance(expected, EventRecord), (line, expected)
        assert typed(record) == typed(expected), line
        taken += 1
    assert taken > 100  # the canonical lines without d, and the changes Python reads alike


def test_the_fast_path_takes_the_plain_lines_and_leaves_d_to_python() -> None:
    events = tuple(full_events())
    for event, line in zip(events, encode_lines(events), strict=True):
        assert (fast_record(line) is None) == (event.data is not None)


def reference_line(e: EventRecord) -> bytes:
    """SPEC §16.5's line of an event, written with Python's `json` (`canonical_json`)."""
    obj: dict[str, object] = {
        "o": e.origin.hex,
        "s": e.origin_seq,
        "ord": e.ord,
        "t": e.type.value,
        "ts": e.ts_ms,
        "off": e.utc_offset_s,
        "set": e.set_id.hex,
        "c": e.cycle,
    }
    optional = {
        "i": e.puzzle_index,
        "sh": e.shown_seq,
        "p": e.ply,
        "m": e.move_uci,
        "ok": None if e.correct is None else int(e.correct),
        "d": e.data,
    }
    obj |= {key: value for key, value in optional.items() if value is not None}
    return fmt.canonical_json(obj)


def random_data(rng: random.Random, depth: int = 0) -> Any:
    if depth > 3 or rng.random() < 0.4:
        return rng.choice(
            [None, True, False, 0, -1, 2**53, 2**64, -(2**70), "", "é", "😀", "a\u2028b",
             "\x00\x1f", '\\"/', 0.0, -0.0, 1.5, 1e-05, 2.5e-07, 1e16, 5e-324,
             1.7976931348623157e308, 0.1]
        )  # fmt: skip
    if rng.random() < 0.5:
        return [random_data(rng, depth + 1) for _ in range(rng.randrange(4))]
    keys = ["z", "é", "😀", "a", "A", "", "\u2028"]
    return {rng.choice(keys) + str(n): random_data(rng, depth + 1) for n in range(rng.randrange(4))}


def random_event(rng: random.Random, seq: int) -> EventRecord:
    hint = rng.random() < 0.5
    data = {"hint": rng.choice([1, 2])} if hint else None
    if data is not None and rng.random() < 0.7:
        data["x"] = random_data(rng)
    ts = rng.choice([0, MAX_TS_MS, rng.randrange(MAX_TS_MS)])  # the ord, ts the same
    return move(
        seq, ts, rng.choice([1, 2**53 - 1]), rng.randrange(0, 255, 2),
        rng.choice(["e2e4", "a7a8q", "h2h1n"]), not hint and rng.random() < 0.5,
        origin=uuid.UUID(int=rng.getrandbits(128)), puzzle_index=rng.choice([0, 999_999]),
        data=data, set_id=uuid.UUID(int=rng.getrandbits(128)),
        utc_offset_s=rng.choice([0, 86399, -86399]), cycle=rng.choice([1, 2**53 - 1]),
    )  # fmt: skip


def test_the_encoder_writes_the_canonical_lines() -> None:
    rng = random.Random(7)
    for _ in range(200):
        events = tuple(random_event(rng, n + 1) for n in range(rng.randrange(20)))
        expected = b"".join(map(reference_line, events))
        assert fmt._events_content(events) == expected
    for listed in (basic_events(), full_events()):
        events = tuple(listed)
        assert fmt._events_content(events) == b"".join(map(reference_line, events))


def test_a_member_is_written_and_read_in_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_PART` events per native call: the lines, the line numbers and the records are those of
    one call."""
    rng = random.Random(11)
    events = tuple(random_event(rng, n + 1) for n in range(20))
    content = fmt._events_content(events)
    monkeypatch.setattr(fmt, "_PART", 3)
    assert fmt._events_content(events) == content == b"".join(map(reference_line, events))
    table, records = fmt._read_events(content, keep=True)
    assert fmt._event_records(table, records) == events
    pad = {"hint": 1, "pad": "x" * fmt.MAX_LINE_BYTES}
    long = dataclasses.replace(events[13], data=pad, correct=False)
    with pytest.raises(LimitError) as caught:
        fmt._events_content((*events[:13], long, *events[14:]))
    assert caught.value.line == 14


def test_the_first_line_that_cannot_be_written_is_reported() -> None:
    rng = random.Random(3)
    events = [random_event(rng, n + 1) for n in range(6)]
    long = {"hint": 1, "pad": "x" * fmt.MAX_LINE_BYTES}
    loop: dict[str, object] = {"hint": 1}
    loop["self"] = loop
    for long_at, loop_at in ((1, 4), (4, 1)):
        changed = list(events)
        changed[long_at] = dataclasses.replace(events[long_at], data=long, correct=False)
        changed[loop_at] = dataclasses.replace(events[loop_at], data=loop, correct=False)
        if long_at < loop_at:
            with pytest.raises(LimitError) as caught:
                fmt._events_content(tuple(changed))
            assert (caught.value.member, caught.value.line) == (fmt.EVENTS, long_at + 1)
        else:
            with pytest.raises(SaveFileError, match="Circular reference") as refused:
                fmt._events_content(tuple(changed))
            assert type(refused.value) is SaveFileError


def test_a_member_mixing_fast_and_python_lines_reads_back() -> None:
    events = full_events()
    events[2] = dataclasses.replace(events[2], data={"hint": 1}, correct=False)
    events[3] = dataclasses.replace(events[3], data=None)
    save = a_save(events)
    assert decode(encode(save)) == save


def test_a_line_python_reads_after_fast_lines_keeps_its_place() -> None:
    save = a_save(basic_events())
    data = encode(save)
    lines = encode_lines(save.events)
    bad = lines[-1][:-1] + b',"d":{"hint":1}}'  # its type does not use d
    assert fast_record(bad) is None
    with pytest.raises(RecordError) as caught:
        fmt._read_events(b"\n".join([*lines[:-1], bad]) + b"\n", keep=True)
    assert (caught.value.member, caught.value.line) == (fmt.EVENTS, len(lines))
    assert caught.value.detail == python_record(bad)
    assert decode(data) == save


def _panic(*args: object) -> object:
    chesscore._panic_for_tests("codec panic")
    raise AssertionError("unreachable")


def test_a_panic_in_the_codec_is_a_problem_with_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SPEC §16.6, §16.15: `read`, `decode` and `verify` raise only `SaveFileError`; a Rust panic
    reaches `savefile.format` as `NativePanicError` and becomes a problem with the events
    member."""
    save = a_save(full_events())
    data = encode(save)
    path = tmp_path / "a.wpsave"
    path.write_bytes(data)
    calls = (lambda: decode(data), lambda: read(path), lambda: verify(path))
    for target in ("decode_events", "EventsTable.pending", "EventsTable.check"):
        with monkeypatch.context() as patch:
            owner, _, name = target.rpartition(".")
            patch.setattr(getattr(chesscore, owner) if owner else chesscore, name, _panic)
            for call in calls:
                with pytest.raises(RecordError) as caught:
                    call()
                assert str(caught.value) == (
                    "events.jsonl.zst: cannot be read (NativePanicError: codec panic)"
                )
    with monkeypatch.context() as patch:
        patch.setattr(chesscore.EventsTable, "rows", _panic)
        with pytest.raises(RecordError, match="cannot be read"):
            decode(data)
        assert verify(path) == save.manifest  # the records are not built
    with monkeypatch.context() as patch:
        patch.setattr(chesscore, "encode_events", _panic)
        with pytest.raises(RecordError) as caught:
            encode(dataclasses.replace(save))
        assert str(caught.value) == (
            "events.jsonl.zst: cannot be written (NativePanicError: codec panic)"
        )
