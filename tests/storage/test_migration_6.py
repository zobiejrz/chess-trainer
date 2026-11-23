"""Migration 6 on a version-5 database (SPEC §5.2, §5.3, §16.1, §16.8; DESIGN §15): every row,
id and order kept, `ord` per §16.1's formula, every derived figure the same, and the copy made
before migrating. (Migration 7 then drops the endgame rows it keyed by origin.)"""

import itertools
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.openings.training import read_progress
from chess_trainer.scheduling import (
    CycleManager,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    Plan,
)
from chess_trainer.stats import build_history, build_report
from chess_trainer.storage import ArchiveReason, EventStore, queries
from chess_trainer.storage.db import (
    MIGRATION_BACKUPS_KEPT,
    MIGRATIONS,
    SCHEMA_VERSION,
    MigrationBackupError,
    backup_before_migrating,
    backup_stamp,
    connect,
    migrate,
    schema_version,
    transaction,
)

LOCAL = timezone(timedelta(hours=2))
ALPHA = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000a1")
BETA = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000b2")
OPENING = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000c3")
DELTA = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000d4")
SETS = {ALPHA: ("Alpha", 5), BETA: ("Beta", 3), OPENING: ("An opening", 4), DELTA: ("Delta", 2)}

V5_EVENTS = (
    "id, type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id, ply, move_uci, "
    "correct, data"
)
V5_KNOWN_SETS = "set_id, digest, name, puzzle_count, first_seen_ms, lines_digest"
V5_ENDGAMES = (
    "type_id, role, attempts, completed, failed, total_ms, best_ms, correct_moves, "
    "attempted_moves, hints_level1, hints_level2, featured_done, last_practiced_ms, "
    "last_utc_offset_s, learned_score"
)
V5_ENDGAME_ROWS = [
    ("d_krvk", "defend", 1, 1, 0, 30000, 30000, 7, 7, 0, 0, "[]", 1791100000000, 7200, 1.0),
    ("e_kpvk", "attack", 2, 1, 1, 24000, 9000, 7, 10, 1, 1, '["fen-1"]', 1791100180000, 7200, 0.6),
]
"""The themed trainer's aggregates as an app before migration 6 wrote them."""


def solve(store: EventStore, set_id: uuid.UUID, index: int, *, wrong: int = 0) -> None:
    shown = store.record_puzzle_shown(set_id, index)
    for _ in range(wrong):
        store.record_move(shown.id, 0, "h2h3", False)
    store.record_move(shown.id, 0, "a2a3", True, solves=True)


def make_history(store: EventStore, clock: ManualClock) -> None:
    """Several sets, cycles and runs, an archived and a deleted run, a removed set, hints,
    wrong moves, unfinished presentations, an opening's tagged presentations, events in one
    millisecond (the clock stands still) and the clock going back."""
    manager = CycleManager(store)
    for set_id, (name, count) in SETS.items():
        store.register_set(set_id, bytes([count]) * 32, name, count)

    # Alpha: run 1 with two cycles, archived; run 2 planned for tomorrow.
    manager.start_cycle(ALPHA)
    solve(store, ALPHA, 0)
    solve(store, ALPHA, 1, wrong=2)
    shown = store.record_puzzle_shown(ALPHA, 2)
    store.record_move(shown.id, 0, "a2a3", False, hint=1)
    store.record_move(shown.id, 0, "a2a3", False, hint=2)
    store.record_move(shown.id, 0, "a2a3", True, solves=True)
    unfinished = store.record_puzzle_shown(ALPHA, 3)
    store.record_move(unfinished.id, 0, "h2h3", False)
    store.record_goal_reached(ALPHA, 3, 3)
    clock.advance(days=1)
    solve(store, ALPHA, 3)
    clock.advance(minutes=5)
    solve(store, ALPHA, 4)
    manager.start_cycle(ALPHA)
    clock.set(datetime(2026, 10, 3, 9, 0, tzinfo=LOCAL))  # the clock goes back a day
    solve(store, ALPHA, 0, wrong=1)
    manager.change_schedule(ALPHA, FixedPerDayStrategy(per_day=2, cycles=4))
    clock.advance(hours=30)
    solve(store, ALPHA, 1)
    manager.archive_run(ALPHA, ArchiveReason.DELETED)
    manager.start_run(ALPHA, Plan(FixedDaysStrategy(days=3, cycles=2), clock.now().local_day()))
    solve(store, ALPHA, 4)

    # Beta: a completed cycle, an abandoned one, then the set removed.
    clock.advance(hours=2)
    manager.start_cycle(BETA)
    for index in range(3):
        solve(store, BETA, index, wrong=index % 2)
        clock.advance(minutes=1)
    manager.start_cycle(BETA)
    solve(store, BETA, 1)
    manager.start_cycle(BETA, abandon=True)
    manager.archive_run(BETA, ArchiveReason.SET_REMOVED)

    # An opening: learn and practice presentations, one unfinished.
    clock.advance(days=1)
    manager.start_cycle(OPENING)
    for index, mode in ((0, "learn"), (1, "learn"), (0, "practice"), (2, "learn")):
        shown = store.record_puzzle_shown(OPENING, index, data={"mode": mode})
        store.record_move(shown.id, 0, "a2a3", True, solves=True)
        clock.advance(seconds=20)
    store.record_puzzle_shown(OPENING, 3, data={"mode": "learn"})

    # Delta: run 1 deleted from the history, which leaves a gap in the ids.
    manager.start_cycle(DELTA)
    solve(store, DELTA, 0)
    manager.archive_run(DELTA, ArchiveReason.DELETED)
    manager.start_cycle(DELTA)
    solve(store, DELTA, 1)
    manager.archive_run(DELTA, ArchiveReason.DELETED)
    manager.delete_run(DELTA, 1)
    manager.start_cycle(DELTA)
    solve(store, DELTA, 0)


def write_version_5(source: EventStore, path: Path, *, wal: bool = True) -> None:
    """A version-5 database holding `source`'s rows as an older app wrote them, and the
    endgame rows of `V5_ENDGAME_ROWS`."""
    old = sqlite3.connect(path, isolation_level=None)
    old.execute("PRAGMA foreign_keys = ON")
    if wal:
        old.execute("PRAGMA journal_mode = WAL")
    migrate(old, MIGRATIONS[:5])
    src = source._conn
    with transaction(old):
        for table, columns, order in (
            ("known_sets", V5_KNOWN_SETS, "set_id"),
            ("events", V5_EVENTS, "id"),
        ):
            rows = src.execute(f"SELECT {columns} FROM {table} ORDER BY {order}").fetchall()
            marks = ", ".join("?" * len(columns.split(", ")))
            old.executemany(f"INSERT INTO {table} ({columns}) VALUES ({marks})", rows)
        marks = ", ".join("?" * len(V5_ENDGAMES.split(", ")))
        old.executemany(
            f"INSERT INTO endgame_stats ({V5_ENDGAMES}) VALUES ({marks})", V5_ENDGAME_ROWS
        )
    assert schema_version(old) == 5
    old.close()


def figures(store: EventStore) -> dict[str, Any]:
    """Every derived figure of every set, as the app reads them."""
    manager = CycleManager(store)
    out: dict[str, Any] = {
        "sets": store.sets_with_runs(),
        "history": build_history(store, manager, loaded=[ALPHA, BETA], openings=[OPENING]),
        "opening": read_progress(store, OPENING, 4),
    }
    for set_id in SETS:
        known = store.require_set(set_id)
        cycles = queries.cycles(store, set_id)
        out[f"{set_id}"] = {
            "events": [
                (
                    e.id,
                    e.type,
                    e.at,
                    e.cycle,
                    e.puzzle_index,
                    e.shown_id,
                    e.ply,
                    e.move_uci,
                    e.correct,
                    e.data,
                )
                for e in store.events(set_id)
            ],
            "current": (store.current_cycle(set_id), store.run_archived(set_id)),
            "active": store.active_cycle(set_id),
            "tagged": store.has_tagged_presentations(set_id),
            "cycles": cycles,
            "runs": queries.runs(store, set_id),
            "managed": manager.runs(set_id),
            "status": manager.status(set_id),
            "finished": manager.finished(set_id),
            "summaries": queries.cycle_summaries(store, set_id),
            "histories": queries.puzzle_histories(store, set_id),
            "days": queries.daily_progress(store, set_id),
            "per_cycle": [
                (
                    queries.puzzle_stats(store, set_id, info.cycle),
                    queries.first_solves(store, set_id, info.cycle),
                    queries.daily_progress(store, set_id, info.cycle),
                    queries.cycle_progress(store, set_id, info.cycle),
                )
                for info in cycles
            ],
            "reports": [
                build_report(store, known, run=run.number) for run in queries.runs(store, set_id)
            ],
        }
    return out


@pytest.fixture
def history(tmp_path: Path) -> tuple[EventStore, ManualClock]:
    clock = ManualClock(datetime(2026, 10, 3, 12, 0, tzinfo=LOCAL))
    source = EventStore.open(tmp_path / "source.sqlite3", clock)
    make_history(source, clock)
    return source, clock


def expected_ords(ts: list[int]) -> list[int]:
    """§16.1: `ord_k = k + max_{j ≤ k}(ts_ms_j - j)` over the rows in id order, k from 1."""
    ords, highest = [], None
    for k, ts_ms in enumerate(ts, 1):
        highest = ts_ms - k if highest is None else max(highest, ts_ms - k)
        ords.append(k + highest)
    return ords


def test_migrating_a_version_5_history_keeps_every_row_order_and_figure(
    tmp_path: Path, history: tuple[EventStore, ManualClock]
) -> None:
    source, clock = history
    path = tmp_path / "trainer.sqlite3"
    write_version_5(source, path)
    old = sqlite3.connect(path)
    events_before = old.execute(f"SELECT {V5_EVENTS} FROM events ORDER BY id").fetchall()
    sets_before = old.execute(f"SELECT {V5_KNOWN_SETS} FROM known_sets ORDER BY set_id").fetchall()
    assert old.execute(f"SELECT {V5_ENDGAMES} FROM endgame_stats").fetchall() == V5_ENDGAME_ROWS
    old.close()
    ids = [row[0] for row in events_before]
    assert ids != list(range(1, len(ids) + 1))  # the deleted run left a gap

    with EventStore.open(path, clock, backups_dir=tmp_path / "backups") as store:
        conn = store._conn
        assert schema_version(conn) == SCHEMA_VERSION == 8
        assert conn.execute(f"SELECT {V5_EVENTS} FROM events ORDER BY id").fetchall() == (
            events_before
        )
        assert conn.execute(
            f"SELECT {V5_KNOWN_SETS} FROM known_sets ORDER BY set_id"
        ).fetchall() == (sets_before)
        rows = conn.execute("SELECT id, origin, origin_seq, ord, ts_ms FROM events ORDER BY id")
        identities = rows.fetchall()
        device = store.device_id.bytes
        assert {origin for _, origin, _, _, _ in identities} == {device}
        assert [seq for _, _, seq, _, _ in identities] == ids  # origin_seq = id
        ords = [ord_ for _, _, _, ord_, _ in identities]
        assert ords == expected_ords([ts for *_, ts in identities])
        assert all(b > a for a, b in itertools.pairwise(ords))  # log order = id order
        assert all(ord_ >= ts for *_, ord_, ts in identities)
        assert any(ord_ > ts for *_, ord_, ts in identities)  # one millisecond, the clock back
        log_order = conn.execute("SELECT id FROM events ORDER BY ord, origin, origin_seq")
        assert [row[0] for row in log_order] == ids
        meta = dict(conn.execute("SELECT key, value FROM sync_meta"))
        assert meta["next_seq"] == max(ids) + 1
        assert meta["device_id"] == device and len(device) == 16
        assert conn.execute("SELECT COUNT(*) FROM endgame_attempts").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM sync_tombstones").fetchone() == (0,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert {"events_by_set", "events_by_ord", "events_no_update", "events_no_delete"} <= names
        assert not {"events_new", "endgame_stats_new"} & names

        assert figures(store) == figures(source)

        next_event = store.record_puzzle_shown(ALPHA, 0)  # appending carries on
        assert next_event.origin_seq == max(ids) + 1 and next_event.ord > max(ords)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM events")
    source.close()


def test_migration_6_keys_the_endgame_rows_by_this_device(
    tmp_path: Path, history: tuple[EventStore, ManualClock]
) -> None:
    source, _ = history
    path = tmp_path / "trainer.sqlite3"
    write_version_5(source, path)
    conn = sqlite3.connect(path, isolation_level=None)
    migrate(conn, MIGRATIONS[:6])
    (device,) = conn.execute("SELECT value FROM sync_meta WHERE key = 'device_id'").fetchone()
    rows = conn.execute(f"SELECT origin, {V5_ENDGAMES} FROM endgame_stats ORDER BY type_id")
    assert rows.fetchall() == [(device, *row) for row in V5_ENDGAME_ROWS]
    conn.close()
    source.close()


def test_an_empty_version_5_database_starts_its_counter_at_one(tmp_path: Path) -> None:
    path = tmp_path / "trainer.sqlite3"
    old = sqlite3.connect(path, isolation_level=None)
    migrate(old, MIGRATIONS[:5])
    old.close()
    conn = connect(path)
    assert dict(conn.execute("SELECT key, value FROM sync_meta WHERE key = 'next_seq'")) == {
        "next_seq": 1
    }


# --- the copy before migrating (§5.2, §16.8) ----------------------------------------------------


def test_the_copy_before_migrating_is_the_old_database(
    tmp_path: Path, history: tuple[EventStore, ManualClock]
) -> None:
    source, clock = history
    path = tmp_path / "trainer.sqlite3"
    write_version_5(source, path)
    old = sqlite3.connect(path)
    before = old.execute(f"SELECT {V5_EVENTS} FROM events ORDER BY id").fetchall()
    old.close()
    backups = tmp_path / "data" / "backups"
    assert not backups.exists()  # made when first needed

    EventStore.open(path, clock, backups_dir=backups).close()

    stamp = backup_stamp(clock.now().ts_ms)
    [copy] = backups.iterdir()
    assert copy.name == f"trainer-v5-{stamp}.sqlite3"
    copied = sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)
    try:
        assert schema_version(copied) == 5
        assert copied.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert copied.execute(f"SELECT {V5_EVENTS} FROM events ORDER BY id").fetchall() == before
        tables = {row[0] for row in copied.execute("SELECT name FROM sqlite_master")}
        assert "sync_meta" not in tables
    finally:
        copied.close()
    EventStore.open(path, clock, backups_dir=backups).close()  # migrated: no copy again
    assert [p.name for p in backups.iterdir()] == [copy.name]
    source.close()


def test_the_stamp_is_utc() -> None:
    moment = datetime(2026, 11, 5, 1, 2, 3, tzinfo=LOCAL)
    assert backup_stamp(int(moment.timestamp() * 1000)) == "20261104T230203Z"


def version_5(path: Path) -> None:
    old = sqlite3.connect(path, isolation_level=None)
    migrate(old, MIGRATIONS[:5])
    old.close()


@pytest.mark.parametrize("version", [0, SCHEMA_VERSION])
def test_a_new_or_current_database_is_not_copied(tmp_path: Path, version: int) -> None:
    path = tmp_path / "trainer.sqlite3"
    if version:
        connect(path).close()
    clock = ManualClock(datetime(2026, 10, 3, 12, tzinfo=LOCAL))
    EventStore.open(path, clock, backups_dir=tmp_path / "backups").close()
    assert not (tmp_path / "backups").exists()


def test_an_in_memory_database_is_not_copied(tmp_path: Path) -> None:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    migrate(conn, MIGRATIONS[:5])
    assert backup_before_migrating(conn, tmp_path / "backups", 0) is None
    assert not (tmp_path / "backups").exists()


def test_without_a_backups_folder_nothing_is_copied(tmp_path: Path) -> None:
    version_5(tmp_path / "trainer.sqlite3")
    conn = connect(tmp_path / "trainer.sqlite3")
    assert schema_version(conn) == SCHEMA_VERSION
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_dir()) == []


def test_a_backup_needs_a_clock(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="clock"):
        connect(tmp_path / "trainer.sqlite3", backups_dir=tmp_path / "backups")


def test_a_failed_copy_migrates_nothing(tmp_path: Path) -> None:
    path = tmp_path / "trainer.sqlite3"
    version_5(path)
    blocked = tmp_path / "backups"
    blocked.write_text("a file where the folder should be", encoding="utf-8")
    clock = ManualClock(datetime(2026, 10, 3, 12, tzinfo=LOCAL))
    with pytest.raises(MigrationBackupError, match="before migrating") as caught:
        EventStore.open(path, clock, backups_dir=blocked)
    assert isinstance(caught.value, OSError)  # shown as the data-folder startup failure (§8)
    old = sqlite3.connect(path)
    try:
        assert schema_version(old) == 5
    finally:
        old.close()


def test_a_copy_that_cannot_be_written_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "trainer.sqlite3"
    version_5(path)
    conn = sqlite3.connect(path, isolation_level=None)

    class Failing:
        def __getattr__(self, name: str) -> object:
            return getattr(conn, name)

        def backup(self, target: sqlite3.Connection) -> None:
            target.execute("CREATE TABLE partial (x)")
            raise sqlite3.OperationalError("database or disk is full")

    with pytest.raises(MigrationBackupError, match="disk is full"):
        backup_before_migrating(Failing(), tmp_path / "backups", 0)  # type: ignore[arg-type]
    assert list((tmp_path / "backups").iterdir()) == []
    conn.close()


def touch(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"old copy")


def test_the_newest_three_copies_are_kept(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    others = (
        "notes.txt",
        "before-merge-20200101T000000Z.wpsave",
        "trainer-v4-not-a-stamp.sqlite3",
        "trainer-v3-20200101T000000Z.sqlite3.part",
    )
    touch(
        backups,
        "trainer-v3-20250101T000000Z.sqlite3",
        "trainer-v4-20250601T000000Z.sqlite3",
        "trainer-v4-20250601T000000Z-2.sqlite3",
        "trainer-v4-20250601T000000Z-10.sqlite3",
        "trainer-v5-20240101T000000Z.sqlite3",
        *others,
    )
    path = tmp_path / "trainer.sqlite3"
    version_5(path)
    conn = sqlite3.connect(path, isolation_level=None)
    now = int(datetime(2026, 10, 3, 12, tzinfo=LOCAL).timestamp() * 1000)
    made = backup_before_migrating(conn, backups, now)
    conn.close()
    assert made is not None and made.name == "trainer-v5-20261003T100000Z.sqlite3"
    assert MIGRATION_BACKUPS_KEPT == 3
    assert sorted(p.name for p in backups.iterdir()) == sorted(
        [
            made.name,
            "trainer-v4-20250601T000000Z-10.sqlite3",  # newest: by stamp, then number
            "trainer-v4-20250601T000000Z-2.sqlite3",
            *others,  # nothing else in the folder is deleted
        ]
    )


def test_a_name_that_exists_gets_a_number(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    touch(backups, "trainer-v5-20261003T100000Z.sqlite3", "trainer-v5-20261003T100000Z-2.sqlite3")
    path = tmp_path / "trainer.sqlite3"
    version_5(path)
    conn = sqlite3.connect(path, isolation_level=None)
    now = int(datetime(2026, 10, 3, 12, tzinfo=LOCAL).timestamp() * 1000)
    made = backup_before_migrating(conn, backups, now)
    conn.close()
    assert made is not None and made.name == "trainer-v5-20261003T100000Z-3.sqlite3"
    assert (backups / "trainer-v5-20261003T100000Z.sqlite3").read_bytes() == b"old copy"


def test_the_planned_start_day_survives(
    tmp_path: Path, history: tuple[EventStore, ManualClock]
) -> None:
    """A run planned ahead keeps its day (a figure that reads `data`, not only order)."""
    source, clock = history
    path = tmp_path / "trainer.sqlite3"
    write_version_5(source, path, wal=False)
    with EventStore.open(path, clock) as store:
        [*_, last] = queries.runs(store, ALPHA)
        assert last.start_day == date(2026, 10, 4)
    source.close()
