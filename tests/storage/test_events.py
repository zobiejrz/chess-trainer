import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.setfile import Puzzle, lines_digest
from chess_trainer.storage import (
    DigestMismatchError,
    Event,
    EventRejectedError,
    EventStore,
    EventType,
    NoCycleError,
    UnknownSetError,
)
from chess_trainer.storage.events import PUZZLE_EVENT_TYPES

HALVING = {"kind": "halving"}


# --- known sets ----------------------------------------------------------------------------


def test_register_set(store: EventStore, clock: ManualClock) -> None:
    set_id = uuid.uuid4()
    assert store.known_set(set_id) is None
    known = store.register_set(set_id, b"\x01" * 32, "My set", 7)
    assert (known.set_id, known.digest, known.name, known.puzzle_count) == (
        set_id,
        b"\x01" * 32,
        "My set",
        7,
    )
    assert known.first_seen_ms == clock.now().ts_ms
    clock.advance(days=1)
    assert store.register_set(set_id, b"\x01" * 32, "My set", 7) == known  # idempotent
    assert store.known_set(set_id) == known


def test_registering_a_known_set_again_writes_nothing(store: EventStore) -> None:
    set_id = uuid.uuid4()
    store.register_set(set_id, b"\x01" * 32, "My set", 1, lines=[LINE])
    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    try:
        store.register_set(set_id, b"\x01" * 32, "My set", 1, lines=[LINE])  # every scan
        assert not [s for s in statements if s.startswith(("BEGIN", "INSERT", "UPDATE"))]
        with pytest.raises(DigestMismatchError):
            store.register_set(set_id, b"\x02" * 32, "Edited", 1, lines=[OTHER_LINE])
        assert any(s.startswith("BEGIN") for s in statements)  # a change is checked and written
    finally:
        store._conn.set_trace_callback(None)


def test_register_set_refuses_changed_content(store: EventStore) -> None:
    set_id = uuid.uuid4()
    store.register_set(set_id, b"\x01" * 32, "Original", 7)
    with pytest.raises(DigestMismatchError, match="different lines"):
        store.register_set(set_id, b"\x02" * 32, "Edited", 8)
    known = store.known_set(set_id)
    assert known is not None
    assert (known.digest, known.name) == (b"\x01" * 32, "Original")


LINE = Puzzle(
    chesscore.Board(), chesscore.Move.from_uci("e2e4"), (chesscore.Move.from_uci("e7e5"),)
)
OTHER_LINE = Puzzle(
    chesscore.Board(), chesscore.Move.from_uci("d2d4"), (chesscore.Move.from_uci("d7d5"),)
)


def test_register_set_accepts_a_new_header_over_the_same_lines(
    store: EventStore, clock: ManualClock
) -> None:
    set_id = uuid.uuid4()
    first = store.register_set(set_id, b"\x01" * 32, "Original", 2, lines=(LINE, OTHER_LINE))
    assert first.lines_digest == lines_digest((LINE, OTHER_LINE))
    clock.advance(days=1)
    renamed = store.register_set(set_id, b"\x02" * 32, "Renamed", 2, lines=(LINE, OTHER_LINE))
    assert (renamed.digest, renamed.name, renamed.first_seen_ms) == (
        b"\x02" * 32,
        "Renamed",
        first.first_seen_ms,
    )
    with pytest.raises(DigestMismatchError, match="different lines"):
        store.register_set(set_id, b"\x03" * 32, "Swapped", 2, lines=(OTHER_LINE, LINE))
    with pytest.raises(DigestMismatchError):  # without its lines a change cannot be checked
        store.register_set(set_id, b"\x03" * 32, "Renamed", 2)
    assert store.known_set(set_id) == renamed


def test_register_set_appends_only_when_allowed(store: EventStore) -> None:
    set_id = uuid.uuid4()
    store.register_set(set_id, b"\x01" * 32, "Opening", 1, lines=(LINE,))
    with pytest.raises(DigestMismatchError):
        store.register_set(set_id, b"\x02" * 32, "Opening", 2, lines=(LINE, OTHER_LINE))
    grown = store.register_set(
        set_id, b"\x02" * 32, "Opening", 2, lines=(LINE, OTHER_LINE), allow_append=True
    )
    assert grown.puzzle_count == 2 and grown.lines_digest == lines_digest((LINE, OTHER_LINE))
    with pytest.raises(DigestMismatchError):  # dropping lines is never allowed
        store.register_set(set_id, b"\x01" * 32, "Opening", 1, lines=(LINE,), allow_append=True)


def test_register_set_fills_in_the_lines_digest_of_an_older_row(store: EventStore) -> None:
    set_id = uuid.uuid4()
    store.register_set(set_id, b"\x01" * 32, "Old", 1)  # as registered before schema 5
    known = store.register_set(set_id, b"\x01" * 32, "Old", 1, lines=(LINE,))
    assert known.lines_digest == lines_digest((LINE,))
    with pytest.raises(ValueError):
        store.register_set(set_id, b"\x01" * 32, "Old", 2, lines=(LINE,))


@pytest.mark.parametrize(("digest", "count"), [(b"\x01" * 31, 1), (b"\x01" * 32, 0)])
def test_register_set_validates(store: EventStore, digest: bytes, count: int) -> None:
    with pytest.raises(ValueError):
        store.register_set(uuid.uuid4(), digest, "x", count)


def test_require_set(store: EventStore, set_id: uuid.UUID) -> None:
    assert store.require_set(set_id).puzzle_count == 10
    with pytest.raises(UnknownSetError):
        store.require_set(uuid.uuid4())


# --- cycle and schedule events -------------------------------------------------------------


def test_cycles_are_numbered_per_set(store: EventStore, set_id: uuid.UUID) -> None:
    other = uuid.uuid4()
    store.register_set(other, bytes(32), "Other", 3)
    assert store.current_cycle(set_id) is None
    first = store.record_cycle_started(set_id, 1, HALVING)
    store.record_cycle_started(other, 1, HALVING)
    second = store.record_cycle_started(set_id, 2, {"kind": "fixed_days", "days": 3})
    assert (first.cycle, second.cycle) == (1, 2)
    assert store.current_cycle(set_id) == 2
    assert store.current_cycle(other) == 1
    assert first.type is EventType.CYCLE_STARTED
    assert first.data == {"program_cycle": 1, "strategy": HALVING}
    assert second.data == {"program_cycle": 2, "strategy": {"kind": "fixed_days", "days": 3}}
    assert first.puzzle_index is None and first.shown_id is None


def test_cycle_started_validation(store: EventStore, set_id: uuid.UUID) -> None:
    with pytest.raises(UnknownSetError):
        store.record_cycle_started(uuid.uuid4(), 1, HALVING)
    for program_cycle in (0, -1, True):
        with pytest.raises(EventRejectedError, match="program cycle"):
            store.record_cycle_started(set_id, program_cycle, HALVING)
    with pytest.raises(EventRejectedError, match="JSON"):
        store.record_cycle_started(set_id, 1, {"kind": object()})
    assert store.events(set_id) == []


def test_schedule_changed(store: EventStore, set_id: uuid.UUID) -> None:
    with pytest.raises(NoCycleError):
        store.record_schedule_changed(set_id, HALVING)
    store.record_cycle_started(set_id, 1, HALVING)
    event = store.record_schedule_changed(set_id, {"kind": "fixed_days", "days": 9})
    assert (event.type, event.cycle) == (EventType.SCHEDULE_CHANGED, 1)
    assert event.data == {"strategy": {"kind": "fixed_days", "days": 9}}


# --- puzzle events -------------------------------------------------------------------------


@pytest.fixture
def cycle(store: EventStore, set_id: uuid.UUID) -> int:
    return store.record_cycle_started(set_id, 1, HALVING).cycle


def test_puzzle_shown(store: EventStore, set_id: uuid.UUID, clock: ManualClock) -> None:
    with pytest.raises(NoCycleError):
        store.record_puzzle_shown(set_id, 0)
    store.record_cycle_started(set_id, 1, HALVING)
    store.record_cycle_started(set_id, 1, HALVING)
    shown = store.record_puzzle_shown(set_id, 9)
    assert (shown.type, shown.cycle, shown.puzzle_index) == (EventType.PUZZLE_SHOWN, 2, 9)
    assert shown.at == clock.now()
    assert store.event(shown.id) == shown


@pytest.mark.parametrize("index", [-1, 10, True])
def test_puzzle_shown_index_range(
    store: EventStore, set_id: uuid.UUID, cycle: int, index: int
) -> None:
    with pytest.raises(EventRejectedError, match="out of range"):
        store.record_puzzle_shown(set_id, index)


def test_puzzle_shown_unknown_set(store: EventStore) -> None:
    with pytest.raises(UnknownSetError):
        store.record_puzzle_shown(uuid.uuid4(), 0)


def test_record_moves(store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock) -> None:
    shown = store.record_puzzle_shown(set_id, 4)
    clock.advance(seconds=3)
    (wrong,) = store.record_move(shown.id, 0, "e2e4", False)
    clock.advance(seconds=2)
    (right,) = store.record_move(shown.id, 0, chesscore.Move.from_uci("d2d4"), True)
    clock.advance(seconds=4)
    final, solved = store.record_move(shown.id, 2, "e7e8q", True, solves=True)

    assert wrong == Event(
        id=wrong.id,
        type=EventType.MOVE_ATTEMPTED,
        at=Instant(shown.at.ts_ms + 3000, 7200),
        set_id=set_id,
        cycle=1,
        puzzle_index=4,
        shown_id=shown.id,
        ply=0,
        move_uci="e2e4",
        correct=False,
        origin=store.device_id,
        origin_seq=shown.origin_seq + 1,
        ord=shown.at.ts_ms + 3000,  # the clock moved on: ord is its time (§16.1)
    )
    assert (right.move_uci, right.correct) == ("d2d4", True)
    assert (final.ply, final.move_uci, final.correct) == (2, "e7e8q", True)
    assert solved.type is EventType.PUZZLE_SOLVED
    assert (solved.puzzle_index, solved.shown_id, solved.cycle) == (4, shown.id, 1)
    assert solved.at == final.at
    assert solved.ply is None and solved.move_uci is None and solved.correct is None


def test_a_pause_moves_ts_back_but_not_ord(
    store: EventStore, set_id: uuid.UUID, cycle: int, clock: ManualClock
) -> None:
    shown = store.record_puzzle_shown(set_id, 4)
    clock.advance(hours=11)  # paused overnight, resumed a minute before the move
    pause_ms = 11 * 3_600_000 - 60_000
    final, solved = store.record_move(shown.id, 0, "d2d4", True, solves=True, shift_ms=pause_ms)
    now = clock.now().ts_ms
    for event in (final, solved):
        assert event.at.ts_ms == shown.at.ts_ms + 60_000  # durations leave the pause out (§7.4)
        assert event.ord >= now  # log order is the clock's, not moved back (§16.1)
        assert store.event(event.id) == event
    assert solved.log_key > final.log_key > shown.log_key


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ((1, "e2e4", True), "even plies"),
        ((-2, "e2e4", True), "even plies"),
        ((0, "e2e9", True), "not a UCI move"),
        ((0, "0000", True), "null move"),
        ((0, chesscore.Move.null(), True), "null move"),
    ],
)
def test_record_move_validation(
    store: EventStore, set_id: uuid.UUID, cycle: int, args: tuple[Any, ...], message: str
) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    with pytest.raises(EventRejectedError, match=message):
        store.record_move(shown.id, *args)


def test_a_hint_is_a_wrong_attempt_tagged_with_its_level(
    store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    (hint,) = store.record_move(shown.id, 0, "d2d4", False, hint=1)
    (again,) = store.record_move(shown.id, 0, "d2d4", False, hint=2)
    assert (hint.move_uci, hint.correct, hint.data) == ("d2d4", False, {"hint": 1})
    assert again.data == {"hint": 2}
    (move,) = store.record_move(shown.id, 0, "d2d4", True)
    assert move.data is None


@pytest.mark.parametrize(("correct", "hint"), [(True, 1), (False, 0), (False, 3), (False, True)])
def test_a_hint_must_be_a_wrong_attempt_of_level_one_or_two(
    store: EventStore, set_id: uuid.UUID, cycle: int, correct: bool, hint: int
) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    with pytest.raises(EventRejectedError, match="hint"):
        store.record_move(shown.id, 0, "d2d4", correct, hint=hint)


def test_only_a_correct_move_solves(store: EventStore, set_id: uuid.UUID, cycle: int) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    with pytest.raises(EventRejectedError, match="correct"):
        store.record_move(shown.id, 0, "e2e4", False, solves=True)


def test_record_move_needs_a_presentation(store: EventStore, set_id: uuid.UUID, cycle: int) -> None:
    with pytest.raises(EventRejectedError, match="not a puzzle_shown"):
        store.record_move(999, 0, "e2e4", True)
    started = store.events(set_id)[0]
    with pytest.raises(EventRejectedError, match="not a puzzle_shown"):
        store.record_move(started.id, 0, "e2e4", True)


def test_solved_presentation_is_closed(store: EventStore, set_id: uuid.UUID, cycle: int) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_move(shown.id, 0, "e2e4", True, solves=True)
    with pytest.raises(EventRejectedError, match="already solved"):
        store.record_move(shown.id, 0, "e2e4", True)
    # A new presentation of the same puzzle is fine.
    again = store.record_puzzle_shown(set_id, 0)
    store.record_move(again.id, 0, "e2e4", True, solves=True)


def test_stale_presentation(store: EventStore, set_id: uuid.UUID, cycle: int) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_cycle_started(set_id, 2, HALVING)
    with pytest.raises(EventRejectedError, match=r"no\s+longer current"):
        store.record_move(shown.id, 0, "e2e4", True)


def test_final_move_and_solved_are_atomic(
    store: EventStore, set_id: uuid.UUID, cycle: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    insert = store._insert

    def failing_insert(type_: EventType, *args: Any, **kwargs: Any) -> Event:
        if type_ is EventType.PUZZLE_SOLVED:
            raise OSError("disk full")
        return insert(type_, *args, **kwargs)

    monkeypatch.setattr(store, "_insert", failing_insert)
    with pytest.raises(OSError):
        store.record_move(shown.id, 0, "e2e4", True, solves=True)
    assert [e.type for e in store.events(set_id)] == [
        EventType.CYCLE_STARTED,
        EventType.PUZZLE_SHOWN,
    ]


def test_events_are_written_with_the_clock(
    store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(hours=5)
    clock.set_utc_offset(-4 * 3600)
    shown = store.record_puzzle_shown(set_id, 0)
    assert shown.at == clock.now()
    assert shown.at.utc_offset_s == -14400


# --- reads ---------------------------------------------------------------------------------


def test_event_filters(store: EventStore, set_id: uuid.UUID) -> None:
    other = uuid.uuid4()
    store.register_set(other, bytes(32), "Other", 3)
    store.record_cycle_started(other, 1, HALVING)
    store.record_puzzle_shown(other, 0)
    store.record_cycle_started(set_id, 1, HALVING)
    a = store.record_puzzle_shown(set_id, 0)
    store.record_move(a.id, 0, "e2e4", True, solves=True)
    store.record_cycle_started(set_id, 2, HALVING)
    b = store.record_puzzle_shown(set_id, 1)
    store.record_move(b.id, 0, "e2e4", False)

    all_events = store.events(set_id)
    assert [e.id for e in all_events] == sorted(e.id for e in all_events)
    assert {e.set_id for e in all_events} == {set_id}
    assert len(all_events) == 7
    assert [e.type for e in store.events(set_id, cycle=2)] == [
        EventType.CYCLE_STARTED,
        EventType.PUZZLE_SHOWN,
        EventType.MOVE_ATTEMPTED,
    ]
    shown = store.events(set_id, types=[EventType.PUZZLE_SHOWN])
    assert [e.puzzle_index for e in shown] == [0, 1]
    assert [e.type for e in store.events(set_id, puzzle_index=0)] == [
        EventType.PUZZLE_SHOWN,
        EventType.MOVE_ATTEMPTED,
        EventType.PUZZLE_SOLVED,
    ]
    assert store.events(set_id, cycle=1, types=[EventType.PUZZLE_SOLVED], puzzle_index=1) == []
    assert store.event(10_000) is None


def test_solves_and_mistakes(store: EventStore, set_id: uuid.UUID) -> None:
    """Every solve and wrong move (hints included) of the set, every cycle, in log order; no
    presentation, correct move or other event, and nothing of another set (§5.5 *Streak*)."""
    other = uuid.uuid4()
    store.register_set(other, bytes(32), "Other", 3)
    store.record_cycle_started(other, 1, HALVING)
    elsewhere = store.record_puzzle_shown(other, 0)
    store.record_move(elsewhere.id, 0, "a2a3", False)
    assert store.solves_and_mistakes(set_id) == []
    store.record_cycle_started(set_id, 1, HALVING)
    a = store.record_puzzle_shown(set_id, 3)
    store.record_move(a.id, 0, "a2a3", False)
    store.record_move(a.id, 0, "e2e4", True)
    store.record_move(a.id, 2, "g1f3", True, solves=True)
    b = store.record_puzzle_shown(set_id, 1)
    store.record_move(b.id, 0, "e2e4", False, hint=1)
    store.record_move(b.id, 0, "e2e4", False, hint=2)
    store.record_move(b.id, 0, "e2e4", True, solves=True)
    store.record_goal_reached(set_id, 1, 2)
    store.record_cycle_started(set_id, 2, HALVING)
    c = store.record_puzzle_shown(set_id, 3)
    store.record_move(c.id, 0, "e2e4", True, solves=True)
    assert store.solves_and_mistakes(set_id) == [
        (1, 3, False),
        (1, 3, True),
        (1, 1, False),
        (1, 1, False),
        (1, 1, True),
        (2, 3, True),
    ]
    assert store.solves_and_mistakes(other) == [(1, 0, False)]


def test_persists_across_reopen(tmp_path: Path, clock: ManualClock) -> None:
    set_id = uuid.uuid4()
    with EventStore.open(tmp_path / "db.sqlite3", clock) as store:
        store.register_set(set_id, bytes(32), "x", 2)
        store.record_cycle_started(set_id, 1, HALVING)
        written = store.events(set_id)
    with EventStore.open(tmp_path / "db.sqlite3", clock) as store:
        assert store.events(set_id) == written
        assert store.current_cycle(set_id) == 1


def test_in_memory_store(clock: ManualClock) -> None:
    with EventStore.open(":memory:", clock) as store:
        set_id = uuid.uuid4()
        store.register_set(set_id, bytes(32), "x", 2)
        assert store.record_cycle_started(set_id, 1, HALVING).cycle == 1


# --- erase (§5.1, §8) ------------------------------------------------------------------------


def test_erase_history_deletes_every_event_but_keeps_sets(
    tmp_path: Path, store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    shown = store.record_puzzle_shown(set_id, 4)
    store.record_move(shown.id, 0, "e2e4", False)
    store.record_move(shown.id, 0, "d2d4", True, solves=True)
    known = store.known_set(set_id)

    store.erase_history()
    assert store.events(set_id) == []
    assert store.current_cycle(set_id) is None
    assert store.known_set(set_id) == known

    started = store.record_cycle_started(set_id, program_cycle=1, strategy=HALVING)
    assert (started.id, started.cycle) == (1, 1)  # numbering starts afresh


def test_log_stays_append_only_after_an_erase(
    tmp_path: Path, store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    store.erase_history()
    store.record_cycle_started(set_id, program_cycle=1, strategy=HALVING)
    conn = sqlite3.connect(tmp_path / "trainer.sqlite3")
    try:
        for statement in ("DELETE FROM events", "UPDATE events SET cycle = 2"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(statement)
    finally:
        conn.close()


# --- kept reads -----------------------------------------------------------------------------


def test_a_read_again_is_kept_until_the_log_changes(
    store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    first = store.events(set_id, types=PUZZLE_EVENT_TYPES)
    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    again = store.events(set_id, types=PUZZLE_EVENT_TYPES)
    assert again == first and again is not first  # a fresh list, not the kept one
    assert not [s for s in statements if "FROM events" in s]
    store.record_move(shown.id, 0, "e2e4", False)
    assert len(store.events(set_id, types=PUZZLE_EVENT_TYPES)) == len(first) + 1
    store._conn.set_trace_callback(None)


def test_the_streak_read_is_kept_until_the_log_changes(
    tmp_path: Path, store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_move(shown.id, 0, "a2a3", False)
    first = store.solves_and_mistakes(set_id)
    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    again = store.solves_and_mistakes(set_id)
    assert again == first == [(cycle, 0, False)] and again is not first
    assert not [s for s in statements if "FROM events" in s]
    store._conn.set_trace_callback(None)
    store.record_move(shown.id, 0, "e2e4", True, solves=True)  # this store's write
    assert store.solves_and_mistakes(set_id) == [(cycle, 0, False), (cycle, 0, True)]
    with EventStore.open(tmp_path / "trainer.sqlite3", store.clock) as other:  # another instance
        mistake = other.record_puzzle_shown(set_id, 1)
        other.record_move(mistake.id, 0, "a2a3", False)
    assert store.solves_and_mistakes(set_id)[-1] == (cycle, 1, False)
    store.erase_history()
    assert store.solves_and_mistakes(set_id) == []


def test_another_connections_commit_is_seen(
    tmp_path: Path, store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    before = store.events(set_id)
    with EventStore.open(tmp_path / "trainer.sqlite3", store.clock) as other:  # another instance
        other.record_puzzle_shown(set_id, 1)
    assert len(store.events(set_id)) == len(before) + 1


def test_erasing_the_history_drops_kept_reads(
    store: EventStore, set_id: uuid.UUID, cycle: int
) -> None:
    assert store.events(set_id)
    store.erase_history()
    assert store.events(set_id) == []
