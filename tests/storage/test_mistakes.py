"""The mistakes log (SPEC §5.3, §5.4 *Mistakes*, §16.1, §16.3): rows checked by the table and by
`Mistake`, appended with an identity and a place on the hybrid clock shared with events (with a
wrong move in training or a failed rated puzzle in the same transaction), read in log order,
never updated, deleted only by Erase data, an `erase_all` and Restore, merged as a union that a
`delete_run` never covers."""

import dataclasses
import sqlite3
import uuid
from pathlib import Path

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.storage import (
    ArchiveReason,
    EventRejectedError,
    EventStore,
    History,
    Mistake,
    MistakeError,
    MistakeKind,
    MistakeMode,
    Mode,
    Outcome,
    PuzzleAttemptResult,
    PuzzleReason,
    mistakes,
)

HALVING = {"kind": "halving"}
POOL = uuid.UUID("5c1f0f7e-9d0a-4b8e-a6f4-2f3c8f1d7a91")
ORIGIN = uuid.UUID("00112233-4455-6677-8899-aabbccddeeff")
FAILURE = PuzzleAttemptResult(
    pool_id=POOL,
    puzzle_index=4242,
    mode=Mode.HARD,
    outcome=Outcome.FAILURE,
    reason=PuzzleReason.MISTAKE,
    puzzle_rating=1180,
    user_rating=1030,
    duration_ms=21_000,
)
MISSED, CORRECTED, CLEARED = MistakeKind.MISSED, MistakeKind.CORRECTED, MistakeKind.CLEARED

ROW = "origin, origin_seq, ord, ts_ms, utc_offset_s, kind, set_id, puzzle_index, mode"
GOOD = {
    "origin": b"\x01" * 16,
    "origin_seq": 1,
    "ord": 10,
    "ts_ms": 10,
    "utc_offset_s": 0,
    "kind": "missed",
    "set_id": b"\x02" * 16,
    "puzzle_index": 0,
    "mode": "training",
}


def insert(conn: sqlite3.Connection, **changes: object) -> None:
    row = GOOD | changes
    conn.execute(
        f"INSERT INTO mistakes ({ROW}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())
    )


def row(seq: int, ord_: int, kind: MistakeKind = MISSED, **fields: object) -> Mistake:
    values: dict[str, object] = {}
    if kind is not CLEARED:
        values = {"set_id": POOL, "puzzle_index": 7, "mode": MistakeMode.RATED}
    return Mistake(ORIGIN, seq, ord_, ord_, 3600, kind, **(values | fields))  # type: ignore[arg-type]


# --- the table ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"origin": b"\x01" * 15},
        {"origin_seq": 0},
        {"kind": "forgotten"},
        {"set_id": b"\x02" * 15},
        {"puzzle_index": -1},
        {"puzzle_index": 1_000_000},
        {"mode": "blitz"},
        {"set_id": None},  # missed: set, index and mode
        {"puzzle_index": None},
        {"mode": None},
        {"kind": "corrected"},  # corrected: in Correct mistakes mode only
        {"kind": "corrected", "set_id": None, "mode": "correct"},
        {"kind": "cleared"},  # cleared: no index or mode
        {"kind": "cleared", "mode": None},
        {"kind": "cleared", "puzzle_index": None},
    ],
)
def test_the_table_checks_its_rows(store: EventStore, changes: dict[str, object]) -> None:
    conn = store._conn
    insert(conn, origin_seq=99)  # the good row is accepted
    with pytest.raises(sqlite3.IntegrityError):
        insert(conn, **changes)


def test_every_kind_and_mode_is_accepted_and_identities_are_unique(store: EventStore) -> None:
    conn = store._conn
    for seq, mode in enumerate(MistakeMode, 1):
        insert(conn, origin_seq=seq, mode=mode.value)
    insert(conn, origin_seq=10, kind="corrected", mode="correct", puzzle_index=999_999)
    insert(conn, origin_seq=11, kind="cleared", puzzle_index=None, mode=None)  # one set
    insert(conn, origin_seq=12, kind="cleared", set_id=None, puzzle_index=None, mode=None)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        insert(conn, origin_seq=12)
    assert len(store.mistakes()) == 8


def test_rows_are_never_updated_or_deleted(store: EventStore) -> None:
    insert(store._conn)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store._conn.execute("UPDATE mistakes SET puzzle_index = 1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store._conn.execute("DELETE FROM mistakes")


@pytest.mark.parametrize(
    "changes",
    [
        {"origin_seq": 0},
        {"kind": "missed"},  # not a MistakeKind
        {"set_id": POOL.bytes},
        {"puzzle_index": -1},
        {"puzzle_index": 1_000_000},
        {"puzzle_index": True},
        {"mode": "rated"},  # not a MistakeMode
        {"mode": None},
        {"set_id": None},
        {"kind": CORRECTED},
        {"kind": CLEARED},
        {"kind": CLEARED, "puzzle_index": None},
    ],
)
def test_a_row_checks_itself(changes: dict[str, object]) -> None:
    good = row(1, 10)
    with pytest.raises(MistakeError):
        dataclasses.replace(good, **changes)  # type: ignore[arg-type]


def test_the_rows_that_pass() -> None:
    assert row(1, 10, CLEARED).set_id is None
    assert row(1, 10, CLEARED, set_id=POOL).set_id == POOL
    assert row(1, 10, CORRECTED, mode=MistakeMode.CORRECT).mode is MistakeMode.CORRECT
    assert row(1, 10, mode=MistakeMode.CORRECT).kind is MISSED  # failed in correction itself
    assert row(3, 10).identity == (ORIGIN, 3) and row(3, 10).log_key == (10, ORIGIN.bytes, 3)


# --- appending ------------------------------------------------------------------------------


def test_a_row_shares_the_counter_and_the_clock(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    event = store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(seconds=5)
    missed = store.record_mistake(MISSED, set_id, 3, MistakeMode.FREE_PLAY)
    assert (missed.origin, missed.origin_seq) == (store.device_id, event.origin_seq + 1)
    assert missed.ord > event.ord and missed.ts_ms == clock.now().ts_ms == missed.ord
    assert missed.utc_offset_s == clock.now().utc_offset_s
    corrected = store.record_mistake(CORRECTED, set_id, 3, MistakeMode.CORRECT)
    assert corrected.origin_seq == missed.origin_seq + 1 and corrected.ord == missed.ord + 1
    assert store.mistakes() == [missed, corrected]
    assert store.max_seqs()[store.device_id] == corrected.origin_seq
    shown = store.record_puzzle_shown(set_id, 0)
    assert shown.ord > corrected.ord  # events are placed after the rows (§16.1)


def test_clearing_one_set_or_every_set(store: EventStore, set_id: uuid.UUID) -> None:
    one = store.clear_mistakes(set_id)
    every = store.clear_mistakes(None)
    assert (one.kind, one.set_id, one.puzzle_index, one.mode) == (CLEARED, set_id, None, None)
    assert (every.kind, every.set_id) == (CLEARED, None)
    assert store.mistakes() == [one, every]


def test_bad_values_write_nothing(store: EventStore) -> None:
    seq = store.max_seqs()
    with pytest.raises(MistakeError):
        store.record_mistake(CORRECTED, POOL, 1, MistakeMode.RATED)
    with pytest.raises(MistakeError):
        store.record_mistake(MISSED, None, 1, MistakeMode.RATED)
    assert store.mistakes() == [] and store.max_seqs() == seq
    assert store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED).origin_seq == 1


def test_reads_are_kept_until_the_log_changes(tmp_path: Path, clock: ManualClock) -> None:
    path = tmp_path / "trainer.sqlite3"
    with EventStore.open(path, clock) as store, EventStore.open(path, clock) as other:
        assert store.mistakes() == []
        first = store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
        assert store.mistakes() == [first]
        assert store.mistakes() is not store.mistakes()  # a new list of the kept rows
        second = other.record_mistake(MISSED, POOL, 2, MistakeMode.PRACTICE)  # another instance
        assert store.mistakes() == [first, second]


# --- written beside a move or an attempt ----------------------------------------------------


def presentation(store: EventStore, set_id: uuid.UUID, index: int = 4) -> int:
    store.record_cycle_started(set_id, 1, HALVING)
    return store.record_puzzle_shown(set_id, index).id


def test_a_missed_move_writes_its_row(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    shown = presentation(store, set_id)
    clock.advance(seconds=30)
    (move,) = store.record_move(shown, 0, "e2e4", correct=False, miss=True, shift_ms=10_000)
    (missed,) = store.mistakes()
    assert (missed.kind, missed.set_id, missed.puzzle_index, missed.mode) == (
        MISSED,
        set_id,
        4,
        MistakeMode.TRAINING,
    )
    assert missed.origin_seq == move.origin_seq + 1 and missed.ord == move.ord + 1
    assert (missed.ts_ms, missed.utc_offset_s) == (move.at.ts_ms, move.at.utc_offset_s)
    assert missed.ts_ms == clock.now().ts_ms - 10_000  # the move's time, paused time left out
    (hint,) = store.record_move(shown, 0, "e2e4", correct=False, hint=1, miss=True)
    assert hint.data == {"hint": 1} and len(store.mistakes()) == 2


def test_only_a_miss_writes_a_row(store: EventStore, set_id: uuid.UUID) -> None:
    shown = presentation(store, set_id)
    store.record_move(shown, 0, "e2e4", correct=False)
    store.record_move(shown, 0, "e2e4", correct=True, solves=True)
    assert store.mistakes() == []


def test_a_correct_move_is_never_a_miss(store: EventStore, set_id: uuid.UUID) -> None:
    shown = presentation(store, set_id)
    before = store.events(set_id)
    with pytest.raises(EventRejectedError, match="miss"):
        store.record_move(shown, 0, "e2e4", correct=True, miss=True)
    assert store.events(set_id) == before and store.mistakes() == []


def test_a_miss_and_its_move_are_one_transaction(
    store: EventStore, set_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = presentation(store, set_id)
    before, seqs = store.events(set_id), store.max_seqs()

    def broken(*args: object, **kwargs: object) -> Mistake:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(mistakes, "append", broken)
    with pytest.raises(sqlite3.OperationalError):
        store.record_move(shown, 0, "e2e4", correct=False, miss=True)
    assert store.events(set_id) == before and store.max_seqs() == seqs
    assert store.mistakes() == []


def test_a_failed_rated_puzzle_writes_its_row(store: EventStore, clock: ManualClock) -> None:
    attempt = store.record_puzzle_attempt(FAILURE)
    (missed,) = store.mistakes()
    assert (missed.kind, missed.set_id, missed.puzzle_index, missed.mode) == (
        MISSED,
        POOL,
        4242,
        MistakeMode.RATED,
    )
    assert missed.origin_seq == attempt.origin_seq + 1 and missed.ord == attempt.ord + 1
    assert (missed.ts_ms, missed.utc_offset_s) == (attempt.ts_ms, attempt.utc_offset_s)
    hint = dataclasses.replace(FAILURE, mode=Mode.PRACTICE, reason=PuzzleReason.HINT)
    store.record_puzzle_attempt(hint)
    assert store.mistakes()[-1].mode is MistakeMode.PRACTICE


def test_a_solved_rated_puzzle_writes_none(store: EventStore) -> None:
    for mode in (Mode.NORMAL, Mode.PRACTICE):
        store.record_puzzle_attempt(
            dataclasses.replace(
                FAILURE, mode=mode, outcome=Outcome.SUCCESS, reason=PuzzleReason.SOLVED
            )
        )
    assert len(store.puzzle_attempts()) == 2 and store.mistakes() == []


def test_a_failed_attempt_and_its_row_are_one_transaction(
    store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> Mistake:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(mistakes, "append", broken)
    with pytest.raises(sqlite3.OperationalError):
        store.record_puzzle_attempt(FAILURE)
    assert store.puzzle_attempts() == [] and store.max_seqs() == {}


# --- deleting -------------------------------------------------------------------------------


def test_delete_before_lifts_and_restores_the_trigger(store: EventStore) -> None:
    rows = [store.record_mistake(MISSED, POOL, i, MistakeMode.RATED) for i in range(3)]
    conn = store._conn
    with conn:
        assert mistakes.count_before(conn, rows[2].log_key) == 2
        assert mistakes.delete_before(conn, rows[2].log_key) == 2
    assert mistakes.read_all(conn) == [rows[2]]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM mistakes")
    with conn:
        assert mistakes.delete_before(conn) == 1
    assert mistakes.read_all(conn) == []
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE name = 'mistakes_no_delete'"
    ).fetchone()


def test_replace_all_renumbers_the_local_ids(store: EventStore) -> None:
    store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    store.record_mistake(MISSED, POOL, 2, MistakeMode.RATED)
    kept = [row(5, 50), row(6, 51, CLEARED)]
    conn = store._conn
    with conn:
        mistakes.replace_all(conn, kept)
    assert mistakes.read_all(conn) == kept
    assert conn.execute("SELECT id FROM mistakes ORDER BY id").fetchall() == [(1,), (2,)]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM mistakes")


def test_erase_deletes_them_and_resets_the_ids(store: EventStore) -> None:
    store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    store.erase_history()
    assert store.mistakes() == []
    store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    assert store._conn.execute("SELECT id FROM mistakes").fetchall() == [(1,)]


def test_deleting_a_run_keeps_them(store: EventStore, set_id: uuid.UUID) -> None:
    shown = presentation(store, set_id)
    store.record_move(shown, 0, "e2e4", correct=False, miss=True)
    kept = store.mistakes()
    store.record_run_archived(set_id, ArchiveReason.DELETED)
    store.delete_run(set_id, [1])
    assert store.events(set_id) == [] and store.mistakes() == kept and kept


# --- save files: restore and merge ----------------------------------------------------------


@pytest.fixture
def other(clock: ManualClock) -> EventStore:
    return EventStore.open(":memory:", clock)


def test_restore_replaces_them(store: EventStore, other: EventStore) -> None:
    store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    theirs = other.record_mistake(MISSED, POOL, 2, MistakeMode.PRACTICE)
    store.replace_history(other.snapshot().history)
    assert store.mistakes() == [theirs]
    assert store.snapshot().history.mistakes == (theirs,)
    mine = store.record_mistake(MISSED, POOL, 3, MistakeMode.RATED)
    assert mine.ord > theirs.ord


def test_restore_raises_the_counter_above_own_rows(store: EventStore, clock: ManualClock) -> None:
    own = dataclasses.replace(row(40, 10), origin=store.device_id)
    store.replace_history(History(mistakes=(own,)))
    assert store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED).origin_seq == 41


@pytest.mark.parametrize(
    ("mistakes_", "message"),
    [
        ((row(2, 10), row(1, 10)), "mistake 2 is not after the one before it"),
        ((row(1, 10), row(1, 11)), "mistake 2 repeats an identity"),
    ],
)
def test_restore_and_merge_check_the_order_and_identities(
    store: EventStore, mistakes_: tuple[Mistake, ...], message: str
) -> None:
    with pytest.raises(EventRejectedError, match=message):
        store.replace_history(History(mistakes=mistakes_))
    with pytest.raises(EventRejectedError, match=message):
        store.merge_history(History(mistakes=mistakes_))
    assert store.mistakes() == []


def test_restore_refuses_a_row_with_an_attempts_identity(
    store: EventStore, other: EventStore
) -> None:
    attempt = other.record_puzzle_attempt(
        dataclasses.replace(FAILURE, outcome=Outcome.SUCCESS, reason=PuzzleReason.SOLVED)
    )
    clash = Mistake(attempt.origin, attempt.origin_seq, attempt.ord + 1, attempt.ts_ms, 0, CLEARED)
    history = History(puzzle_attempts=(attempt,), mistakes=(clash,))
    with pytest.raises(EventRejectedError, match="mistake 1 repeats an identity"):
        store.replace_history(history)


def test_merge_is_a_union(store: EventStore, other: EventStore, clock: ManualClock) -> None:
    mine = store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    clock.advance(seconds=1)
    theirs = other.record_mistake(CORRECTED, POOL, 1, MistakeMode.CORRECT)
    stats = store.merge_history(other.snapshot().history)
    assert stats.mistakes_added == 1 and stats.changed
    assert store.mistakes() == [mine, theirs]
    again = store.merge_history(other.snapshot().history)
    assert again.mistakes_added == 0 and not again.changed
    dry = other.merge_history(store.snapshot().history, dry_run=True)
    assert dry.mistakes_added == 1 and other.mistakes() == [theirs]


def test_an_erase_elsewhere_covers_them(
    store: EventStore, other: EventStore, clock: ManualClock
) -> None:
    store.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    other.merge_history(store.snapshot().history)
    clock.advance(seconds=1)
    store.erase_history()
    clock.advance(seconds=1)
    later = store.record_mistake(MISSED, POOL, 2, MistakeMode.RATED)
    stats = other.merge_history(store.snapshot().history)
    (applied,) = stats.tombstones
    assert applied.mistakes == 1 and applied.events == 0
    assert other.mistakes() == [later]  # progress after the erase survives


def test_a_stored_erase_skips_the_rows_it_covers(
    store: EventStore, other: EventStore, clock: ManualClock
) -> None:
    old = other.record_mistake(MISSED, POOL, 1, MistakeMode.RATED)
    clock.advance(seconds=1)
    store.erase_history()
    clock.advance(seconds=1)
    other.merge_history(store.snapshot().history)  # the erase deletes `old` there
    assert other.mistakes() == []
    stats = store.merge_history(History(mistakes=(old,)))
    assert stats.mistakes_covered == 1 and stats.mistakes_added == 0
    assert not stats.changed and store.mistakes() == []


def test_a_run_deleted_elsewhere_never_covers_them(
    store: EventStore, other: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    shown = presentation(store, set_id)
    store.record_move(shown, 0, "e2e4", correct=False, miss=True)
    (missed,) = store.mistakes()
    other.merge_history(store.snapshot().history)
    clock.advance(seconds=1)
    store.record_run_archived(set_id, ArchiveReason.DELETED)
    store.delete_run(set_id, [1])
    stats = other.merge_history(store.snapshot().history)
    (applied,) = stats.tombstones
    assert applied.events > 0 and applied.mistakes == 0
    assert other.events(set_id) == [] and other.mistakes() == [missed]
    fresh = EventStore.open(":memory:", clock)
    fresh.register_set(set_id, bytes(32), "Ten puzzles", 10)
    assert fresh.merge_history(store.snapshot().history).mistakes_covered == 0
    assert fresh.mistakes() == [missed]
