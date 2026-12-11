"""Merged logs and tombstones in the store: SPEC §5.4 *Merged logs*, §16.3 and the database part
of §16.12 (`EventStore.merge_history`).

The merged logs are written with raw SQL through a second connection, as a merge would leave
them. Each rule is checked twice: by asserting what the readers return, and by comparing every
reader's figures with those of a database that holds only the events the rules keep (where the
effective log is the whole log)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from chess_trainer.clock import Instant, ManualClock
from chess_trainer.openings.training import read_progress
from chess_trainer.scheduling import CycleManager
from chess_trainer.scheduling.cycles import RunStatus
from chess_trainer.stats.report import build_report
from chess_trainer.stats.streak import Streak, training_streak
from chess_trainer.storage import (
    ArchiveReason,
    AttemptResult,
    EndgameAttempt,
    Event,
    EventRejectedError,
    EventStore,
    EventType,
    History,
    KnownSet,
    LogEntry,
    Mode,
    Outcome,
    Reason,
    Target,
    Tombstone,
    TombstoneKind,
    queries,
    sync_meta,
    tombstones,
)

HALVING: dict[str, object] = {"kind": "halving"}
FIXED: dict[str, object] = {"kind": "fixed_days", "days": 3, "cycles": 4}
A = uuid.UUID("0a000000-0000-4000-8000-00000000000a")
B = uuid.UUID("0b000000-0000-4000-8000-00000000000b")
SET = uuid.UUID("5e7c0de5-0000-4000-8000-000000000010")
T0 = 1_791_000_000_000  # 2026-10-03, about noon UTC
MINUTE = 60_000
ATTEMPT = AttemptResult(
    position_id=bytes(range(16)),
    target=Target.WIN,
    orientation=0,
    seed=1,
    mode=Mode.HARD,
    outcome=Outcome.SUCCESS,
    reason=Reason.MATE,
    position_rating=1400,
    user_rating=1000,
    user_moves=3,
    duration_ms=1000,
    threshold=85,
)


def attempt(origin: uuid.UUID, seq: int, ord_: int) -> EndgameAttempt:
    """An endgame attempt of `origin`, as a save file brings it."""
    return EndgameAttempt(
        origin=origin,
        origin_seq=seq,
        ord=ord_,
        ts_ms=ord_,
        utc_offset_s=0,
        position_id=bytes(16),
        target=Target.DRAW,
        orientation=3,
        seed=seq,
        mode=Mode.NORMAL,
        rated=True,
        outcome=Outcome.FAILURE,
        reason=Reason.MISTAKE,
        position_rating=1500,
        user_rating=1000,
        user_moves=2,
        duration_ms=500,
        threshold=85,
    )


def start(program_cycle: int, strategy: dict[str, object] = HALVING) -> str:
    return json.dumps({"program_cycle": program_cycle, "strategy": strategy})


@dataclass
class Row:
    origin: uuid.UUID
    seq: int
    ord: int
    type: EventType
    cycle: int
    index: int | None = None
    shown: int | None = None
    """The presentation's `origin_seq` (same origin)."""
    correct: bool | None = None
    data: str | None = None
    kept: bool = True
    """Whether the effective log keeps it (what the test expects)."""


@dataclass
class Log:
    """A merged log written with raw SQL: the rows, in any order of insertion."""

    rows: list[Row] = field(default_factory=list)
    seqs: dict[uuid.UUID, int] = field(default_factory=dict)

    def add(
        self, origin: uuid.UUID, minute: float, type_: EventType, cycle: int, **fields: object
    ) -> Row:
        seq = self.seqs.get(origin, 0) + 1
        self.seqs[origin] = seq
        row = Row(origin, seq, T0 + int(minute * MINUTE), type_, cycle, **fields)  # type: ignore[arg-type]
        self.rows.append(row)
        return row

    def cycle(
        self,
        origin: uuid.UUID,
        minute: float,
        cycle: int,
        program_cycle: int,
        strategy: dict[str, object] = HALVING,
        **fields: object,
    ) -> Row:
        data = start(program_cycle, strategy)
        return self.add(origin, minute, EventType.CYCLE_STARTED, cycle, data=data, **fields)

    def solve(
        self,
        origin: uuid.UUID,
        minute: float,
        cycle: int,
        index: int,
        *,
        wrong: bool = False,
        kept: bool = True,
        moves_kept: bool | None = None,
    ) -> Row:
        """A presentation and its moves: a wrong move first if `wrong`, then the solve."""
        moves_kept = kept if moves_kept is None else moves_kept
        shown = self.add(origin, minute, EventType.PUZZLE_SHOWN, cycle, index=index, kept=kept)
        common = {"index": index, "shown": shown.seq, "kept": moves_kept}
        if wrong:
            self.add(origin, minute + 0.2, EventType.MOVE_ATTEMPTED, cycle, correct=False, **common)
        self.add(origin, minute + 0.5, EventType.MOVE_ATTEMPTED, cycle, correct=True, **common)
        self.add(origin, minute + 0.5, EventType.PUZZLE_SOLVED, cycle, **common)
        return shown

    def archive(
        self, origin: uuid.UUID, minute: float, cycle: int, reason: str, **f: object
    ) -> Row:
        data = json.dumps({"reason": reason})
        return self.add(origin, minute, EventType.RUN_ARCHIVED, cycle, data=data, **f)

    def write(self, path: Path, *, only_kept: bool = False) -> None:
        """Insert the rows (all, or those the effective log keeps) in log order."""
        conn = sqlite3.connect(path, isolation_level=None)
        ids: dict[tuple[uuid.UUID, int], int] = {}
        conn.execute("BEGIN")
        for row in sorted(self.rows, key=lambda r: (r.ord, r.origin.bytes, r.seq)):
            if only_kept and not row.kept:
                continue
            shown_id = None if row.shown is None else ids[row.origin, row.shown]
            correct = None if row.correct is None else int(row.correct)
            ply = 0 if row.type is EventType.MOVE_ATTEMPTED else None
            uci = "e2e4" if row.type is EventType.MOVE_ATTEMPTED else None
            cursor = conn.execute(
                "INSERT INTO events (origin, origin_seq, ord, type, ts_ms, utc_offset_s, set_id, "
                "cycle, puzzle_index, shown_id, ply, move_uci, correct, data) "
                "VALUES (?, ?, ?, ?, ?, 7200, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row.origin.bytes,
                    row.seq,
                    row.ord,
                    str(row.type),
                    row.ord,
                    SET.bytes,
                    row.cycle,
                    row.index,
                    shown_id,
                    ply,
                    uci,
                    correct,
                    row.data,
                ),
            )
            assert cursor.lastrowid is not None
            ids[row.origin, row.seq] = cursor.lastrowid
        conn.execute("COMMIT")
        conn.close()

    def kept(self) -> list[tuple[uuid.UUID, int]]:
        ordered = sorted(self.rows, key=lambda r: (r.ord, r.origin.bytes, r.seq))
        return [(r.origin, r.seq) for r in ordered if r.kept]


@pytest.fixture
def clock() -> ManualClock:
    """Two days after the log's events (every cycle has begun)."""
    return ManualClock(Instant(T0 + 2 * 24 * 60 * MINUTE, 7200))


@dataclass
class Pair:
    merged: EventStore
    effective: EventStore
    log: Log

    def check(self) -> None:
        """Every reader honours the rules: the merged log reads as the kept events do."""
        identities = [(e.origin, e.origin_seq) for e in self.merged.events(SET)]
        assert identities == self.log.kept()
        assert figures(self.merged) == figures(self.effective)


def open_store(path: Path, clock: ManualClock) -> EventStore:
    store = EventStore.open(path, clock)
    store.register_set(SET, bytes(32), "Five", 5)
    return store


@pytest.fixture
def pair(tmp_path: Path, clock: ManualClock) -> Iterator[Pair]:
    merged = open_store(tmp_path / "merged.sqlite3", clock)
    effective = open_store(tmp_path / "effective.sqlite3", clock)
    yield Pair(merged, effective, Log())
    merged.close()
    effective.close()


def written(pair: Pair, tmp_path: Path) -> Pair:
    pair.log.write(tmp_path / "merged.sqlite3")
    pair.log.write(tmp_path / "effective.sqlite3", only_kept=True)
    return pair


def without_ids(events: list[Event]) -> list[Event]:
    return [replace(e, id=0, shown_id=None) for e in events]


def figures(store: EventStore) -> dict[str, object]:
    """What every reader of the set returns, without local ids."""
    known = store.require_set(SET)
    manager = CycleManager(store)
    runs = queries.runs(store, SET)
    cycles = queries.cycles(store, SET)
    state, quota = manager.status(SET)
    return {
        "events": without_ids(store.events(SET)),
        "current": store.current_cycle(SET),
        "archived": store.run_archived(SET),
        "active": store.active_cycle(SET),
        "sets": store.sets_with_runs(),
        "tagged": store.has_tagged_presentations(SET),
        "first_solves": {c.cycle: store.first_solves(SET, c.cycle) for c in cycles},
        "solves_and_mistakes": store.solves_and_mistakes(SET),
        "streak": training_streak(store, SET),
        "cycles": cycles,
        "runs": runs,
        "summaries": queries.cycle_summaries(store, SET),
        "histories": queries.puzzle_histories(store, SET),
        "daily": queries.daily_progress(store, SET),
        "state": (state, quota),
        "manager_runs": manager.runs(SET),
        "finished": manager.finished(SET),
        "reports": [build_report(store, known, run=run.number) for run in runs],
        "openings": read_progress(store, SET, known.puzzle_count),
    }


# --- §5.4 Merged logs: the rules -----------------------------------------------------------


def test_the_first_cycle_started_defines_the_cycle(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(A, 1, 1, 0)
    log.solve(B, 2, 1, 1, wrong=True)
    log.cycle(A, 10, 2, 2)  # defines cycle 2
    log.cycle(B, 11, 2, 2, FIXED, kept=False)  # B started cycle 2 apart: ignored
    log.solve(A, 12, 2, 0)
    log.solve(B, 13, 2, 0, wrong=True)  # B's events of cycle 2 count in it
    log.solve(B, 14, 2, 1)
    written(pair, tmp_path).check()
    [_, second] = queries.cycles(pair.merged, SET)
    assert second.strategy == HALVING and second.started.ts_ms == T0 + 10 * MINUTE
    stats = queries.puzzle_stats(pair.merged, SET, 2)
    assert stats[0].presentations == 2 and not stats[0].first_try  # B's mistake counts
    assert set(pair.merged.first_solves(SET, 2)) == {0, 1}


def test_events_before_the_defining_cycle_started_are_left_out(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    # Left over from a run another device deleted (its cycle_started went with it): B's
    # presentation sorts before the new cycle 2's start, and its moves after it.
    log.solve(B, 5, 2, 3, kept=False)
    log.add(B, 9, EventType.MOVE_ATTEMPTED, 2, index=3, shown=1, correct=False, kept=False)
    log.cycle(A, 8, 2, 1)
    log.add(B, 10, EventType.MOVE_ATTEMPTED, 2, index=3, shown=1, correct=True, kept=False)
    log.solve(A, 11, 2, 2)
    log.add(B, 12, EventType.GOAL_REACHED, 2, data='{"quota": 1, "solved_today": 1}')
    written(pair, tmp_path).check()
    assert set(pair.merged.first_solves(SET, 2)) == {2}


def test_events_of_a_cycle_without_a_cycle_started_are_left_out(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(A, 1, 1, 0)
    log.solve(B, 2, 4, 1, kept=False)  # cycle 4 has no cycle_started here
    log.archive(B, 3, 4, "deleted", kept=False)
    written(pair, tmp_path).check()
    assert pair.merged.current_cycle(SET) == 1
    assert pair.merged.active_cycle(SET) == 1  # the archive of the dropped cycle ends nothing


def test_the_first_run_archived_ends_the_run(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(A, 1, 1, 0)
    log.archive(B, 5, 1, "set_removed")  # first: ends the run
    log.archive(A, 6, 1, "deleted")  # also archived on A: ignored
    log.solve(A, 4, 1, 1)
    written(pair, tmp_path).check()
    [run] = queries.runs(pair.merged, SET)
    assert run.archived_at is not None and run.archived_at.ts_ms == T0 + 5 * MINUTE
    assert run.archive_reason == "set_removed"
    assert CycleManager(pair.merged).runs(SET)[0].status is RunStatus.SET_REMOVED
    assert pair.merged.active_cycle(SET) is None


def test_a_cycle_started_after_an_archive_starts_a_new_run(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(A, 1, 1, 0)
    log.archive(A, 5, 1, "deleted")  # A deleted the training cycle …
    log.solve(B, 6, 1, 1)  # … while B kept training: its events count in cycle 1
    log.cycle(B, 7, 2, 2)  # and started cycle 2: a run of its own
    log.solve(B, 8, 2, 4)
    written(pair, tmp_path).check()
    first, second = queries.runs(pair.merged, SET)
    assert (first.cycles, first.archived) == ((1,), True)
    assert (second.cycles, second.archived) == ((2,), False)
    assert set(pair.merged.first_solves(SET, 1)) == {0, 1}
    state = CycleManager(pair.merged).state(SET)
    assert state is not None and (state.cycle, state.program_cycle) == (2, 2)


def test_a_mistake_on_another_device_denies_the_streak_hit(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(A, 1, 1, 1)  # a hit
    log.solve(A, 2, 1, 0)  # solved cleanly on A …
    log.solve(B, 3, 1, 0, wrong=True)  # … but B missed it in the same cycle: not a hit
    log.solve(B, 4, 1, 2)
    written(pair, tmp_path).check()
    assert training_streak(pair.merged, SET) == Streak(current=1, best=1, previous_best=1)


def test_tagged_presentations_follow_the_rules(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.add(B, 1, EventType.PUZZLE_SHOWN, 3, index=0, data='{"mode": "learn"}', kept=False)
    written(pair, tmp_path).check()
    assert not pair.merged.has_tagged_presentations(SET)


def test_a_log_of_one_device_is_its_own_effective_log(pair: Pair, tmp_path: Path) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(A, 1, 1, 0, wrong=True)
    log.archive(A, 2, 1, "deleted")
    log.cycle(A, 3, 2, 1, FIXED)
    log.solve(A, 4, 2, 1)
    written(pair, tmp_path).check()


def test_the_store_checks_appends_against_the_effective_log(
    pair: Pair, tmp_path: Path, clock: ManualClock
) -> None:
    log = pair.log
    log.cycle(A, 0, 1, 1)
    log.solve(B, 1, 5, 0, kept=False)  # cycle 5 without a cycle_started
    left_over = log.add(B, 2, EventType.PUZZLE_SHOWN, 5, index=1, kept=False)
    written(pair, tmp_path)
    store = pair.merged
    (shown_id,) = store._conn.execute(
        "SELECT id FROM events WHERE origin = ? AND origin_seq = ?", (B.bytes, left_over.seq)
    ).fetchone()
    with pytest.raises(EventRejectedError):
        store.record_move(shown_id, 0, "e2e4", True)
    assert store.current_cycle(SET) == 1
    started = store.record_cycle_started(SET, 2, HALVING)
    assert started.cycle == 6  # above every cycle number in the log, used or not
    assert store.current_cycle(SET) == 6


# --- tombstones (§16.3) -----------------------------------------------------------------------


@pytest.fixture
def one(tmp_path: Path, clock: ManualClock) -> Iterator[EventStore]:
    with open_store(tmp_path / "one.sqlite3", clock) as store:
        yield store


def play(store: EventStore, clock: ManualClock, index: int, *, wrong: bool = False) -> None:
    shown = store.record_puzzle_shown(SET, index)
    clock.advance(seconds=20)
    if wrong:
        store.record_move(shown.id, 0, "a2a3", False)
    store.record_move(shown.id, 0, "e2e4", True, solves=True)
    clock.advance(seconds=20)


def test_erase_writes_its_tombstone_after_every_event(one: EventStore, clock: ManualClock) -> None:
    one.record_cycle_started(SET, 1, HALVING)
    play(one, clock, 0)
    recorded = one.record_endgame_attempt(ATTEMPT)
    last = one.events(SET)[-1]
    assert recorded.origin_seq == last.origin_seq + 1 and recorded.log_key > last.log_key
    one.erase_history()
    [erase] = one.tombstones()
    assert (erase.origin, erase.kind, erase.set_id, erase.cycles) == (
        one.device_id,
        TombstoneKind.ERASE_ALL,
        None,
        None,
    )
    assert erase.origin_seq == recorded.origin_seq + 1 and erase.log_key > recorded.log_key
    assert sync_meta.next_seq(one._conn) == erase.origin_seq + 1
    assert one.events(SET) == [] and one.endgame_attempts() == []
    again = one.record_endgame_attempt(ATTEMPT)  # numbering carries on after the erase
    assert again.origin_seq == erase.origin_seq + 1 and again.log_key > erase.log_key
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        one._conn.execute("DELETE FROM endgame_attempts")  # the trigger is back


def test_deleting_a_run_never_touches_endgame_attempts(one: EventStore, clock: ManualClock) -> None:
    manager = CycleManager(one)
    manager.start_cycle(SET)
    play(one, clock, 0)
    one.record_endgame_attempt(ATTEMPT)
    manager.archive_run(SET, ArchiveReason.DELETED)
    manager.delete_run(SET, 1)
    assert one.events(SET) == [] and len(one.endgame_attempts()) == 1


def test_delete_run_writes_its_tombstone_before_the_archive(
    one: EventStore, clock: ManualClock
) -> None:
    manager = CycleManager(one)
    manager.start_cycle(SET)
    play(one, clock, 0)
    manager.start_cycle(SET, abandon=True)
    manager.archive_run(SET, ArchiveReason.DELETED)
    clock.advance(minutes=1)
    one.record_cycle_started(SET, 1, HALVING)  # a second run, ended by a third
    clock.advance(minutes=1)
    one.record_cycle_started(SET, 1, HALVING)
    manager.archive_run(SET, ArchiveReason.DELETED)
    manager.delete_run(SET, 3)
    manager.delete_run(SET, 1)
    first, second = one.tombstones()
    assert (first.kind, first.set_id, first.cycles) == (TombstoneKind.DELETE_RUN, SET, (4,))
    assert (second.set_id, second.cycles) == (SET, (1, 2))
    archive = one.events(SET, types=(EventType.RUN_ARCHIVED,))[-1]
    assert archive.cycle == 3 and archive.log_key > first.log_key  # written after it


def test_coverage_is_bounded_by_the_tombstones_key() -> None:
    @dataclass(frozen=True)
    class E:
        origin: uuid.UUID
        origin_seq: int
        ord: int
        set_id: uuid.UUID
        cycle: int
        shown_seq: int | None = None

        @property
        def log_key(self) -> tuple[int, bytes, int]:
            return (self.ord, self.origin.bytes, self.origin_seq)

    other = uuid.UUID(int=7)
    events = [
        E(A, 1, 100, SET, 1),
        E(A, 2, 110, SET, 1),  # a presentation before the tombstone …
        E(A, 3, 300, SET, 1, shown_seq=2),  # … takes its move after it
        E(A, 4, 300, SET, 2),  # another cycle
        E(B, 1, 150, other, 1),  # another set
        E(A, 5, 400, SET, 1),  # after it: a later run's cycle 1
    ]
    run = Tombstone(B, 9, 200, TombstoneKind.DELETE_RUN, SET, (1,))
    assert tombstones.covered(events, [run]) == {(A, 1), (A, 2), (A, 3)}
    erase = Tombstone(B, 10, 150, TombstoneKind.ERASE_ALL)  # every set, up to (150, B, 10)
    assert tombstones.covered(events, [erase]) == {(A, 1), (A, 2), (A, 3), (B, 1)}
    tie = Tombstone(A, 4, 300, TombstoneKind.ERASE_ALL)  # equal ord: by origin, then number
    assert (A, 4) not in tombstones.covered(events, [tie])
    coverage = tombstones.Coverage([erase, run])
    assert coverage.covers_attempt((150, A.bytes, 99))  # A sorts before B at the same ord
    assert not coverage.covers_attempt((150, B.bytes, 10)) and not coverage.covers_attempt(
        (151, A.bytes, 1)
    )
    assert not tombstones.Coverage([run]).covers_attempt((100, A.bytes, 1))  # never a run's


# --- merge_history (§16.12, database part) ----------------------------------------------------


def entry(event: Event, shown_seq: int | None = None) -> LogEntry:
    return LogEntry(event, shown_seq)


def foreign(seq: int, minute: float, type_: EventType, cycle: int, **fields: object) -> Event:
    ord_ = T0 + int(minute * MINUTE)
    return Event(
        id=0,
        type=type_,
        at=Instant(ord_, 3600),
        set_id=SET,
        cycle=cycle,
        origin=B,
        origin_seq=seq,
        ord=ord_,
        **fields,  # type: ignore[arg-type]
    )


def b_history(*, tombstone: Tombstone | None = None) -> History:
    """B's cycle 1 of SET: a presentation of puzzle 1 with a wrong move and the solve, and a
    presentation of puzzle 4."""
    data = {"program_cycle": 1, "strategy": HALVING}
    events = (
        entry(foreign(1, 0, EventType.CYCLE_STARTED, 1, data=data)),
        entry(foreign(2, 1, EventType.PUZZLE_SHOWN, 1, puzzle_index=1)),
        entry(
            foreign(
                3,
                2,
                EventType.MOVE_ATTEMPTED,
                1,
                puzzle_index=1,
                ply=0,
                move_uci="a2a3",
                correct=False,
            ),
            2,
        ),
        entry(
            foreign(
                4,
                3,
                EventType.MOVE_ATTEMPTED,
                1,
                puzzle_index=1,
                ply=0,
                move_uci="e2e4",
                correct=True,
            ),
            2,
        ),
        entry(foreign(5, 3, EventType.PUZZLE_SOLVED, 1, puzzle_index=1), 2),
        entry(foreign(6, 4, EventType.PUZZLE_SHOWN, 1, puzzle_index=4)),
    )
    known = (KnownSet(SET, bytes(32), "Five", 5, 0),)
    return History(events, known, () if tombstone is None else (tombstone,))


def test_merging_inserts_events_once(one: EventStore) -> None:
    stats = one.merge_history(b_history(), merged_from=(B, 1234))
    assert stats.added == {SET: (6, 1)} and stats.changed_sets == {SET}
    assert sync_meta.merged(one._conn, B) == 1234
    moves = one.events(SET, types=(EventType.MOVE_ATTEMPTED, EventType.PUZZLE_SOLVED))
    [shown] = one.events(SET, types=(EventType.PUZZLE_SHOWN,), puzzle_index=1)
    assert {m.shown_id for m in moves} == {shown.id}  # sh mapped to the local id
    again = one.merge_history(b_history(), merged_from=(B, 1000))
    assert not again.changed and again.added == {}
    assert sync_meta.merged(one._conn, B) == 1234  # never goes back
    assert len(one.events(SET)) == 6


def test_a_file_with_nothing_new_can_be_remembered(one: EventStore) -> None:
    one.record_merged(B, 500)
    one.record_merged(B, 400)
    assert sync_meta.merged(one._conn, B) == 500


def test_a_dry_run_changes_nothing(one: EventStore) -> None:
    before = one.snapshot()
    stats = one.merge_history(b_history(), merged_from=(B, 1), dry_run=True)
    assert stats.added == {SET: (6, 1)}
    assert one.snapshot() == before and sync_meta.merged(one._conn, B) is None
    assert one.merge_history(b_history()) == stats  # the merge does what the dry run said


def test_merging_applies_new_tombstones_and_skips_what_they_cover(
    one: EventStore, clock: ManualClock
) -> None:
    one.merge_history(b_history())
    one.record_endgame_attempt(ATTEMPT)
    erase = Tombstone(B, 7, T0 + 3 * MINUTE + 1, TombstoneKind.ERASE_ALL)  # after the solve
    stats = one.merge_history(b_history(tombstone=erase))
    [applied] = stats.tombstones
    assert (applied.tombstone, applied.events, applied.endgame_attempts) == (erase, 5, 0)
    stored = one.snapshot().history.events
    assert [e.event.origin_seq for e in stored] == [6]  # after the erase: kept …
    assert one.events(SET) == []  # … though its cycle has lost its cycle_started (§5.4)
    assert len(one.endgame_attempts()) == 1  # after it (the clock is days later)
    assert one.tombstones() == [erase]
    fresh = one.merge_history(b_history(tombstone=erase))
    assert not fresh.changed and fresh.covered == 5  # never brought back


def test_moves_of_a_left_out_presentation_are_left_out(one: EventStore) -> None:
    one.merge_history(History(known_sets=(KnownSet(SET, bytes(32), "Five", 5, 0),)))
    small = uuid.UUID("5e7c0de5-0000-4000-8000-000000000011")
    one.register_set(small, b"\x01" * 32, "Two", 2)
    history = b_history()
    events = tuple(LogEntry(replace(e.event, set_id=small), e.shown_seq) for e in history.events)
    known = (KnownSet(small, b"\x02" * 32, "Two", 5, 0),)  # a newer version: not taken
    stats = one.merge_history(History(events, known))
    assert stats.other_versions == (small,)
    # puzzle 1 fits, puzzle 4 does not (the local version has 2 puzzles)
    assert stats.left_out == {small: 1} and stats.added == {small: (5, 1)}
    taken = one.merge_history(History(events, known), take_sets={small})
    assert taken.known_sets_updated == (small,) and taken.added == {small: (1, 0)}
    assert one.require_set(small).puzzle_count == 5


def test_known_sets_follow_register_sets_rules(one: EventStore) -> None:
    lines = b"\x05" * 32
    unknown = uuid.UUID("5e7c0de5-0000-4000-8000-000000000012")
    history = History(
        known_sets=(
            KnownSet(SET, bytes(32), "Renamed", 5, 99, lines),  # the same digest
            KnownSet(unknown, b"\x03" * 32, "New", 3, 42),
        )
    )
    stats = one.merge_history(history)
    assert stats.known_sets_added == (unknown,) and stats.known_sets_updated == (SET,)
    known = one.require_set(SET)
    assert (known.name, known.lines_digest) == ("Five", lines)  # only the missing digest
    assert one.require_set(unknown) == KnownSet(unknown, b"\x03" * 32, "New", 3, 42)


def test_endgame_attempts_merge_by_identity_less_what_an_erase_covers(
    one: EventStore,
) -> None:
    own = one.record_endgame_attempt(ATTEMPT)
    first = History(endgame_attempts=(attempt(B, 1, T0), attempt(B, 2, T0 + 10), own))
    stats = one.merge_history(first)
    assert (stats.attempts_added, stats.attempts_covered) == (2, 0) and stats.changed
    assert [a.identity for a in one.endgame_attempts()] == [(B, 1), (B, 2), own.identity]
    assert not one.merge_history(first).changed  # again: nothing new
    erase = Tombstone(B, 50, T0 + 5, TombstoneKind.ERASE_ALL)  # after (B, 1) only
    later = History(
        tombstones=(erase,), endgame_attempts=(attempt(A, 1, T0 + 1), attempt(A, 2, T0 + 9))
    )
    stats = one.merge_history(later)
    assert stats.tombstones[0].endgame_attempts == 1  # (B, 1) deleted here
    assert (stats.attempts_added, stats.attempts_covered) == (1, 1)  # (A, 1) is covered
    held = [a.identity for a in one.endgame_attempts()]
    assert held == [(A, 2), (B, 2), own.identity]  # in log order
    again = one.merge_history(first)
    assert again.attempts_covered == 1 and again.attempts_added == 0  # never brought back


@pytest.mark.parametrize("fault", ["order", "repeat"])
def test_endgame_attempts_out_of_order_are_refused(one: EventStore, fault: str) -> None:
    second = attempt(B, 2, T0 - 1) if fault == "order" else attempt(B, 1, T0 + 1)
    with pytest.raises(EventRejectedError, match="endgame attempt 2"):
        one.merge_history(History(endgame_attempts=(attempt(B, 1, T0), second)))
    assert one.endgame_attempts() == []


def test_events_out_of_order_are_refused(one: EventStore) -> None:
    history = b_history()
    swapped = History((history.events[1], history.events[0]), history.known_sets)
    before = one.snapshot()
    with pytest.raises(EventRejectedError):
        one.merge_history(swapped)
    assert one.snapshot() == before
