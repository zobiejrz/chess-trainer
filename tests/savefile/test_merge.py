"""Merging save files between devices: SPEC §16.10 (the merge preview), §16.12, §16.3 and
§5.4 *Merged logs*. Every device is an `AppPaths.under(tmp_path / name)` root with its own
database (docs/sync/DESIGN.md §15), all on one manual clock that the tests move between actions.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.openings.folders import OpeningFolder, Pin, openings_to_json
from chess_trainer.savefile import (
    BackupKind,
    MergeAction,
    MergeOpeningsAction,
    ProblemKind,
    automatic_backups,
    export_to,
    merge_from,
    preview_merge,
    preview_undo,
    undo,
)
from chess_trainer.savefile import format as fmt
from chess_trainer.scheduling import CycleManager
from chess_trainer.scheduling.cycles import RunStatus
from chess_trainer.scheduling.plan import Plan
from chess_trainer.scheduling.strategies import FixedDaysStrategy, HalvingStrategy
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    content_digest,
    write_set,
)
from chess_trainer.settings import DEVICE_LOCAL_SETTINGS, AppPaths, synced_settings
from chess_trainer.stats.report import build_report
from chess_trainer.storage import (
    ArchiveReason,
    AttemptResult,
    EventStore,
    EventType,
    History,
    MistakeKind,
    MistakeMode,
    Mode,
    NoCycleError,
    Outcome,
    Reason,
    Target,
    TombstoneKind,
    queries,
    sync_meta,
)

LOCAL = timezone(timedelta(hours=2))
HALVING = {"kind": "halving"}
SET_A = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000a1")
OPENING = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000c3")
REPORT_ID = "6f9c2d0e-1b2a-4c3d-8e4f-5a6b7c8d9e0f"
FOLDER_ID = uuid.UUID("0b0b0b0b-0000-4000-8000-000000000001")
START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 3, 9, 30, tzinfo=LOCAL))


@dataclass
class Device:
    """One installation: its folders, its store, a cycle manager."""

    name: str
    paths: AppPaths
    store: EventStore
    clock: ManualClock

    @property
    def manager(self) -> CycleManager:
        return CycleManager(self.store)

    def export(self, tmp_path: Path) -> Path:
        self.clock.advance(seconds=1)
        result = export_to(tmp_path / f"{self.name}.wpsave", self.store, self.paths)
        assert result.path is not None, result.problems
        return result.path

    def merge(self, path: Path, *, use_settings: bool = False) -> None:
        self.clock.advance(seconds=1)
        result = merge_from(path, self.store, self.paths, use_settings=use_settings)
        assert not result.problems, result.problems
        assert result.merged or result.preview.nothing_new


@pytest.fixture
def devices(tmp_path: Path, clock: ManualClock) -> Iterator[Callable[[str], Device]]:
    opened: list[Device] = []

    def device(name: str) -> Device:
        paths = AppPaths.under(tmp_path / name)
        paths.create()
        root = Device(name, paths, EventStore.open(paths.database, clock), clock)
        root.store.device_name = name.title()
        opened.append(root)
        return root

    yield device
    for root in opened:
        root.store.close()


def puzzle(fen: str, setup: str, *solution: str) -> Puzzle:
    return Puzzle(
        chesscore.Board(fen),
        chesscore.Move.from_uci(setup),
        tuple(chesscore.Move.from_uci(m) for m in solution),
        1500,
    )


LINES = (
    puzzle(START, "e2e4", "d7d5", "e4d5", "d8d5"),
    puzzle(AFTER_E4, "e7e5", "g1f3", "b8c6", "f1b5"),
    puzzle(START, "d2d4", "g8f6"),
)


def tactics(count: int = 3) -> PuzzleSet:
    return PuzzleSet(SET_A, "Tactics", ("Easy",), (Section("Easy 1", 0, count),), LINES[:count])


def opening(lines: int) -> PuzzleSet:
    """Black's opening: its lines are the black ones of `LINES`, more of them in a newer
    version (§3.7)."""
    black = (LINES[0], LINES[2])[:lines]
    return PuzzleSet(
        OPENING,
        "Scandinavian",
        ("Lines",),
        (Section("Lines", 0, lines),),
        black,
        {"opening.side": "black"},
    )


def install(root: Device, pset: PuzzleSet, folder: Path, *, append: bool = False) -> None:
    """Write the set's file into `folder` and register it, as a library scan would."""
    payload = write_set(folder / f"{pset.name}.wpset", pset)
    root.store.register_set(
        pset.set_id,
        content_digest(payload),
        pset.name,
        len(pset.puzzles),
        lines=pset.puzzles,
        allow_append=append,
    )


def solve(root: Device, index: int, *, wrong: bool = False, hint: bool = False) -> None:
    store = root.store
    shown = store.record_puzzle_shown(SET_A, index)
    root.clock.advance(seconds=7)
    if wrong:
        store.record_move(shown.id, 0, "a2a3", False)
    if hint:
        store.record_move(shown.id, 0, "h2h3", False, hint=1)
    store.record_move(shown.id, 0, "h2h3", True, solves=True)
    root.clock.advance(seconds=30)


def history_of(store: EventStore) -> object:
    """The database part without local ids: events by (origin, seq, ord) with their content."""
    history = store.snapshot().history
    events = [(replace(e.event, id=0, shown_id=None), e.shown_seq) for e in history.events]
    return (
        events,
        history.known_sets,
        history.tombstones,
        history.endgame_attempts,
        history.mistakes,
    )


def figures(store: EventStore) -> dict[str, object]:
    """Every derived figure of the stats view for every set, and the endgame view."""
    out: dict[str, object] = {"endgames": store.endgame_attempts()}
    manager = CycleManager(store)
    for set_id in sorted(store.sets_with_runs()):
        known = store.require_set(set_id)
        runs = queries.runs(store, set_id)
        out[str(set_id)] = (
            known,
            runs,
            manager.runs(set_id),
            manager.status(set_id),
            queries.cycles(store, set_id),
            queries.cycle_summaries(store, set_id),
            queries.puzzle_histories(store, set_id),
            queries.daily_progress(store, set_id),
            [build_report(store, known, run=run.number) for run in runs],
            store.active_cycle(set_id),
        )
    return out


def assert_same(*roots: Device) -> None:
    first = roots[0]
    for other in roots[1:]:
        assert history_of(other.store) == history_of(first.store)
        assert figures(other.store) == figures(first.store)


def result(*, completed: bool = True, mode: Mode = Mode.NORMAL) -> AttemptResult:
    """A decided endgame attempt (SPEC §12.10)."""
    return AttemptResult(
        position_id=bytes(range(16)),
        target=Target.WIN,
        orientation=0,
        seed=11,
        mode=mode,
        outcome=Outcome.SUCCESS if completed else Outcome.FAILURE,
        reason=Reason.CHANCE if completed else Reason.MISTAKE,
        position_rating=1300,
        user_rating=1000,
        user_moves=5,
        duration_ms=30_000,
        threshold=85,
    )


def endgame(root: Device, *, completed: bool = True) -> None:
    root.store.record_endgame_attempt(result(completed=completed))
    root.clock.advance(seconds=40)


# --- handoffs and concurrent training --------------------------------------------------------


def test_a_sequential_handoff_gives_the_same_figures(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0, wrong=True)
    endgame(desk)

    first = desk.export(tmp_path)
    preview = preview_merge(first, laptop.store, laptop.paths)
    assert preview.ok and not preview.nothing_new
    [tactics_row] = preview.sets
    assert tactics_row.adds.events == tactics_row.in_file.events and tactics_row.adds.solved == 1
    assert (preview.attempts.in_file, preview.attempts.here) == (1, 0)
    assert preview.stats.attempts_added == 1
    laptop.merge(first)
    assert (laptop.paths.sets_dir / "Tactics.wpset").exists()
    assert sync_meta.merged(laptop.store._conn, desk.store.device_id) is not None

    laptop.clock.advance(days=1)  # the trip
    solve(laptop, 1)
    solve(laptop, 2, hint=True)
    laptop.manager.start_cycle(SET_A)
    solve(laptop, 2)
    endgame(laptop, completed=False)

    laptop.merge(laptop.export(tmp_path))  # its own file: nothing new
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)
    state = desk.manager.state(SET_A)
    assert state is not None and (state.cycle, state.program_cycle, state.solved) == (2, 2, 1)
    assert [a.origin for a in desk.store.endgame_attempts()] == [
        desk.store.device_id,
        laptop.store.device_id,
    ]  # both devices' attempts, in log order


def test_both_trained_the_same_set_offline(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0)
    laptop.merge(desk.export(tmp_path))

    # Apart: both finish cycle 1 (each solving puzzle 2, the desk with a mistake) …
    solve(desk, 1)
    solve(laptop, 2)
    solve(desk, 2, wrong=True)
    solve(laptop, 1)
    endgame(desk)
    endgame(laptop, completed=False)
    # … both start cycle 2; the laptop deletes the training cycle while the desk trains on.
    laptop.manager.start_cycle(SET_A)
    desk.manager.start_cycle(SET_A)
    solve(laptop, 1)
    solve(desk, 0)
    laptop.manager.archive_run(SET_A, ArchiveReason.DELETED)
    solve(desk, 1)
    endgame(laptop)

    from_desk, from_laptop = desk.export(tmp_path), laptop.export(tmp_path)
    preview = preview_merge(from_laptop, desk.store, desk.paths)
    assert preview.ok and preview.sets[0].adds.solved == 3
    desk.merge(from_laptop)
    laptop.merge(from_desk)
    assert_same(desk, laptop)

    store = desk.store
    _, second = queries.cycles(store, SET_A)
    assert second.started.ts_ms == min(  # the earlier cycle_started defines cycle 2
        e.event.at.ts_ms for e in store.snapshot().history.events if e.event.cycle == 2
    )
    [summary, _] = queries.cycle_summaries(store, SET_A)
    assert summary.solved == 3 and summary.accuracy.first_try == 2  # the desk's mistake counts
    stats = queries.puzzle_stats(store, SET_A, 2)
    assert stats[1].presentations == 2  # both devices' presentations of puzzle 1 in cycle 2
    [run] = CycleManager(store).runs(SET_A)
    assert run.status is RunStatus.DELETED  # archived on the laptop stays archived
    assert len(store.endgame_attempts()) == 3  # the union of both devices' attempts


# --- tombstones -------------------------------------------------------------------------------


def test_an_erase_carries_over_bounded_by_its_key(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0)
    endgame(desk)
    laptop.merge(desk.export(tmp_path))
    solve(laptop, 1)  # before the erase: erased too

    desk.clock.advance(minutes=5)
    desk.store.erase_history()
    laptop.clock.advance(minutes=5)
    solve(laptop, 2)  # after the erase, in the erased run: kept, but its cycle is gone (§5.4)
    laptop.manager.archive_run(SET_A, ArchiveReason.DELETED)
    laptop.manager.start_run(SET_A, Plan(HalvingStrategy(), laptop.manager.today()))
    solve(laptop, 0)  # a new run after the erase: kept and counted
    endgame(laptop)

    from_desk = desk.export(tmp_path)
    preview = preview_merge(from_desk, laptop.store, laptop.paths)
    [erase] = preview.tombstones
    assert erase.kind is TombstoneKind.ERASE_ALL and erase.events > 0
    assert erase.attempts == 1  # the desk's attempt, merged here before the erase
    laptop.merge(from_desk)
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)

    store = desk.store
    [tombstone] = store.tombstones()
    survivors = [e.event for e in store.snapshot().history.events]
    assert survivors and all(e.log_key > tombstone.log_key for e in survivors)
    assert {e.origin for e in survivors} == {laptop.store.device_id}
    [run] = queries.runs(store, SET_A)  # the run that started after the erase
    assert set(store.first_solves(SET_A, run.cycles[0])) == {0}
    assert [a.origin for a in store.endgame_attempts()] == [laptop.store.device_id]


def test_a_deleted_run_carries_over_with_its_cycle_numbers_reused(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    manager = desk.manager
    manager.start_run(SET_A, Plan(HalvingStrategy(), manager.today()))
    solve(desk, 0)
    manager.archive_run(SET_A, ArchiveReason.DELETED)
    manager.start_run(SET_A, Plan(HalvingStrategy(), manager.today()))  # run 2: cycle 2
    solve(desk, 1, wrong=True)
    manager.archive_run(SET_A, ArchiveReason.DELETED)
    laptop.merge(desk.export(tmp_path))

    desk.clock.advance(minutes=2)
    manager.delete_run(SET_A, 2)
    manager.start_run(SET_A, Plan(HalvingStrategy(), manager.today()))  # cycle 2 again
    solve(desk, 2)
    assert queries.runs(desk.store, SET_A)[-1].cycles == (2,)

    from_desk = desk.export(tmp_path)
    [deleting] = preview_merge(from_desk, laptop.store, laptop.paths).tombstones
    assert (deleting.kind, deleting.set_name) == (TombstoneKind.DELETE_RUN, "Tactics")
    assert deleting.events == 6  # the old cycle 2: start, presentation, two moves, solve, archive
    laptop.merge(from_desk)
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)
    first, second = queries.runs(laptop.store, SET_A)
    assert (first.cycles, second.cycles) == ((1,), (2,))
    assert set(laptop.store.first_solves(SET_A, 2)) == {2}  # the new run's, not the old one's


def test_mistakes_merge_as_a_union_that_only_an_erase_deletes(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    manager = desk.manager
    manager.start_run(SET_A, Plan(HalvingStrategy(), manager.today()))
    shown = desk.store.record_puzzle_shown(SET_A, 0)
    desk.store.record_move(shown.id, 0, "a2a3", False, miss=True)
    manager.archive_run(SET_A, ArchiveReason.DELETED)
    laptop.merge(desk.export(tmp_path))
    laptop.store.record_mistake(MistakeKind.MISSED, SET_A, 2, MistakeMode.FREE_PLAY)

    desk.clock.advance(minutes=2)
    manager.delete_run(SET_A, 1)  # a delete_run never covers mistake rows (§16.3)
    desk.store.record_mistake(MistakeKind.CORRECTED, SET_A, 0, MistakeMode.CORRECT)
    from_desk = desk.export(tmp_path)
    old_file = tmp_path / "old.wpsave"
    old_file.write_bytes(from_desk.read_bytes())
    preview = preview_merge(from_desk, laptop.store, laptop.paths)
    [deleting] = preview.tombstones
    assert deleting.kind is TombstoneKind.DELETE_RUN and deleting.events > 0
    assert deleting.mistakes == 0
    assert (preview.mistakes.in_file, preview.mistakes.here) == (2, 2)
    assert preview.stats.mistakes_added == 1 and preview.stats.mistakes_covered == 0
    laptop.merge(from_desk)
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)
    kinds = [(m.origin, m.kind, m.mode) for m in desk.store.mistakes()]
    assert kinds == [
        (desk.store.device_id, MistakeKind.MISSED, MistakeMode.TRAINING),
        (laptop.store.device_id, MistakeKind.MISSED, MistakeMode.FREE_PLAY),
        (desk.store.device_id, MistakeKind.CORRECTED, MistakeMode.CORRECT),
    ]  # both devices' rows, in log order; the deleted run's miss kept

    desk.clock.advance(minutes=2)
    desk.store.erase_history()
    laptop.clock.advance(minutes=3)
    later = laptop.store.clear_mistakes(None)  # after the erase: kept
    preview = preview_merge(desk.export(tmp_path), laptop.store, laptop.paths)
    [erase] = preview.tombstones
    assert erase.kind is TombstoneKind.ERASE_ALL and erase.mistakes == 3
    assert erase.deletes == erase.events + erase.attempts + 3
    laptop.merge(desk.export(tmp_path))
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)
    assert desk.store.mistakes() == [later]
    stale = preview_merge(old_file, desk.store, desk.paths)  # the old file brings none back
    assert stale.stats.mistakes_covered == 2 and stale.stats.mistakes_added == 0


def test_a_run_whose_program_cycles_fall_after_a_merge_ends_at_its_completed_cycle(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    """A run planned on one device starts at a cycle number that another device used to
    continue the old run, which defines it (§5.4 *Merged logs*): the new run's cycles join the
    old one, whose program cycles then fall (1, 2, 3, 2). The run is completed once any of its
    cycles at or past the plan is complete, not only its current one (§5.4 *Runs*, §6.2)."""
    desk, laptop = devices("desk"), devices("laptop")
    for root in (desk, laptop):
        install(root, tactics(), root.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(FixedDaysStrategy(1, 2), desk.manager.today()))
    laptop.merge(desk.export(tmp_path))

    for index in range(3):  # the desk extends the plan and goes on to cycle 3 …
        solve(desk, index)
    desk.manager.start_cycle(SET_A)
    desk.manager.change_schedule(SET_A, FixedDaysStrategy(1, 3))
    for index in range(3):
        solve(desk, index)
    assert desk.manager.start_cycle(SET_A).cycle == 3

    for _ in range(2):  # … while the laptop finishes the plan of two and plans a new run
        for index in range(3):
            solve(laptop, index)
        if laptop.manager.state(SET_A) is not None:
            laptop.manager.start_cycle(SET_A)
    assert laptop.manager.finished(SET_A)
    laptop.manager.start_run(SET_A, Plan(FixedDaysStrategy(1, 3), laptop.manager.today()))
    for index in range(3):
        solve(laptop, index)  # cycle 3 of its new run
    laptop.manager.start_cycle(SET_A)  # cycle 4, program cycle 2

    laptop.merge(desk.export(tmp_path))
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)
    [run] = queries.runs(laptop.store, SET_A)
    assert run.cycles == (1, 2, 3, 4)
    assert [i.program_cycle for i in queries.cycles(laptop.store, SET_A)] == [1, 2, 3, 2]
    [listed] = laptop.manager.runs(SET_A)
    assert listed.status is RunStatus.COMPLETED  # cycle 3 (program cycle 3 of 3) is complete
    assert laptop.manager.state(SET_A) is None and laptop.manager.finished(SET_A)


def test_a_file_never_brings_back_what_a_tombstone_deleted(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0)
    desk.manager.archive_run(SET_A, ArchiveReason.DELETED)
    laptop.merge(desk.export(tmp_path))
    old = laptop.export(tmp_path)  # holds the run

    desk.manager.delete_run(SET_A, 1)
    before = history_of(desk.store)
    preview = preview_merge(old, desk.store, desk.paths)
    assert preview.nothing_new and preview.covered == 5
    result = merge_from(old, desk.store, desk.paths)
    assert not result.merged and result.backup is None  # nothing written, no backup
    assert history_of(desk.store) == before
    assert not desk.paths.backups_dir.exists()

    laptop.merge(desk.export(tmp_path))  # the deletion reaches the laptop …
    desk.merge(old)  # … and an old file of it, merged again, still brings nothing back
    assert_same(desk, laptop)
    assert queries.runs(desk.store, SET_A) == []


def test_merging_the_same_file_twice_changes_nothing(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0)
    endgame(desk)
    desk.store.erase_history()
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 1)
    write_files(desk.paths, "desk")
    saved = desk.export(tmp_path)
    laptop.merge(saved)
    state = (history_of(laptop.store), files_of(laptop.paths))
    backups = automatic_backups(laptop.paths.backups_dir)
    again = preview_merge(saved, laptop.store, laptop.paths)
    assert again.ok and again.nothing_new
    assert {f.action for f in again.files} == {MergeAction.SAME}
    laptop.clock.advance(minutes=1)
    result = merge_from(saved, laptop.store, laptop.paths)
    assert not result.merged and result.preview.nothing_new
    assert (history_of(laptop.store), files_of(laptop.paths)) == state
    assert automatic_backups(laptop.paths.backups_dir) == backups


# --- undo -----------------------------------------------------------------------------------


def test_undo_after_a_merge_returns_to_the_state_before(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(laptop, tactics(), laptop.paths.sets_dir)
    laptop.manager.start_run(SET_A, Plan(HalvingStrategy(), laptop.manager.today()))
    solve(laptop, 1, wrong=True)
    laptop.store.erase_history()  # a tombstone the undo must keep
    laptop.manager.start_run(SET_A, Plan(HalvingStrategy(), laptop.manager.today()))
    solve(laptop, 2)
    endgame(laptop)
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0)
    endgame(desk)
    write_settings(desk.paths, {"rollover_hour": 2, "window": {"geometry": "desk"}})
    write_settings(laptop.paths, {"rollover_hour": 5, "window": {"geometry": "laptop"}})
    before = (history_of(laptop.store), figures(laptop.store), settings_of(laptop.paths))

    result = merge_from(desk.export(tmp_path), laptop.store, laptop.paths, use_settings=True)
    assert result.merged and result.backup is not None
    assert result.backup.name.startswith("before-merge-")
    assert settings_of(laptop.paths)["rollover_hour"] == 2
    assert history_of(laptop.store) != before[0]

    preview = preview_undo(laptop.store, laptop.paths)
    assert preview.ok and preview.undo_of is not None
    assert preview.undo_of.kind is BackupKind.MERGE
    laptop.clock.advance(minutes=1)
    assert undo(laptop.store, laptop.paths).restored
    assert (history_of(laptop.store), figures(laptop.store), settings_of(laptop.paths)) == before


# --- pauses -----------------------------------------------------------------------------------


def test_a_paused_solve_sorts_after_what_another_device_recorded_during_the_pause(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    laptop.merge(desk.export(tmp_path))

    shown = laptop.store.record_puzzle_shown(SET_A, 1)  # then paused overnight (§7.4)
    desk.clock.advance(hours=1)
    solve(desk, 1)  # during the laptop's pause
    laptop.clock.advance(hours=10)
    pause_ms = laptop.clock.now().ts_ms - shown.at.ts_ms - 60_000  # resumed a minute ago
    _, paused = laptop.store.record_move(shown.id, 0, "h2h3", True, solves=True, shift_ms=pause_ms)
    assert paused.at.ts_ms == shown.at.ts_ms + 60_000  # its time leaves the pause out

    laptop.merge(desk.export(tmp_path))
    desk.merge(laptop.export(tmp_path))
    assert_same(desk, laptop)
    solves = [
        e.event
        for e in desk.store.snapshot().history.events
        if e.event.type is EventType.PUZZLE_SOLVED
    ]
    assert [e.origin for e in solves] == [desk.store.device_id, laptop.store.device_id]
    assert solves[1].at == paused.at  # the paused solve sorts last although its time is earlier
    assert desk.store.first_solves(SET_A, 1) == {1: solves[0].at}


# --- files and settings -----------------------------------------------------------------------


def write_files(paths: AppPaths, tag: str) -> None:
    """An analysis, a report, a folder icon and `openings.json` (from `tag`'s device)."""
    (paths.analysis_dir / "Game one.pgn").write_text(f"1. e4 e5 * {{{tag}}}\n", encoding="utf-8")
    icons = paths.openings_dir / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    (icons / f"{FOLDER_ID}.png").write_bytes(b"\x89PNG icon " + tag.encode())
    reports = paths.player_eval_reports_dir
    reports.mkdir(parents=True, exist_ok=True)
    (reports / f"{REPORT_ID}.json").write_text(f'{{"report": "{tag}"}}', encoding="utf-8")
    document = openings_to_json([OpeningFolder(FOLDER_ID, tag, (OPENING,))], [Pin.opening(OPENING)])
    (paths.openings_dir / "openings.json").write_text(json.dumps(document), encoding="utf-8")


def set_mtime(path: Path, ms: int) -> None:
    os.utime(path, ns=(ms * 1_000_000, ms * 1_000_000))


def write_settings(paths: AppPaths, document: dict[str, object]) -> None:
    paths.settings_file.write_text(json.dumps(document), encoding="utf-8")


def settings_of(paths: AppPaths) -> dict[str, object]:
    document = json.loads(paths.settings_file.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def files_of(paths: AppPaths) -> dict[str, bytes]:
    found = {}
    for path in paths.data_dir.rglob("*"):
        relative = path.relative_to(paths.data_dir).as_posix()
        if path.is_file() and not relative.startswith(("trainer.sqlite3", "backups/")):
            found[relative] = path.read_bytes()
    return found


def test_files_are_merged_by_kind(devices: Callable[[str], Device], tmp_path: Path) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    install(desk, opening(2), desk.paths.openings_dir, append=True)  # lines appended
    write_files(desk.paths, "desk")
    (desk.paths.analysis_dir / "Only here.pgn").write_text("1. d4 *\n", encoding="utf-8")
    set_mtime(desk.paths.openings_dir / "openings.json", 1_800_000_000_000)

    install(laptop, opening(1), laptop.paths.openings_dir, append=True)
    other = replace(tactics(), set_id=uuid.UUID(int=99), name="Other")
    write_set(laptop.paths.sets_dir / "Tactics.wpset", other)  # the name is taken
    write_files(laptop.paths, "laptop")
    set_mtime(laptop.paths.openings_dir / "openings.json", 1_700_000_000_000)
    report = laptop.paths.player_eval_reports_dir / f"{REPORT_ID}.json"
    (laptop.paths.analysis_dir / "Game one (from Desk).pgn").write_text("x", encoding="utf-8")

    saved = desk.export(tmp_path)
    preview = preview_merge(saved, laptop.store, laptop.paths)
    actions = {(f.kind.value, f.name): (f.action, f.path.name) for f in preview.files}
    assert actions == {
        ("analysis", "Game one.pgn"): (MergeAction.ADD_RENAMED, "Game one (from Desk) (2).pgn"),
        ("analysis", "Only here.pgn"): (MergeAction.ADD, "Only here.pgn"),
        ("opening", "Scandinavian.wpset"): (MergeAction.REPLACE, "Scandinavian.wpset"),
        ("opening_icon", f"{FOLDER_ID}.png"): (MergeAction.REPLACE, f"{FOLDER_ID}.png"),
        ("report", f"{REPORT_ID}.json"): (MergeAction.KEEP, f"{REPORT_ID}.json"),
        ("set", "Tactics.wpset"): (MergeAction.ADD, "Tactics (2).wpset"),
    }
    assert preview.openings is MergeOpeningsAction.REPLACE and not preview.notes
    laptop.merge(saved)

    files = files_of(laptop.paths)
    desk_files = files_of(desk.paths)
    assert files["sets/Tactics (2).wpset"] == desk_files["sets/Tactics.wpset"]
    assert files["openings/Scandinavian.wpset"] == desk_files["openings/Scandinavian.wpset"]
    assert files["analysis/Game one.pgn"] != desk_files["analysis/Game one.pgn"]  # kept
    assert files["analysis/Game one (from Desk) (2).pgn"] == desk_files["analysis/Game one.pgn"]
    assert report.read_text(encoding="utf-8") == '{"report": "laptop"}'
    assert json.loads(files["openings/openings.json"]) == json.loads(
        desk_files["openings/openings.json"]
    )
    assert (laptop.paths.openings_dir / "openings.json").stat().st_mtime_ns == (
        1_800_000_000_000 * 1_000_000
    )
    assert files[f"openings/icons/{FOLDER_ID}.png"] == b"\x89PNG icon desk"
    known = laptop.store.require_set(OPENING)  # the newer compatible version is taken
    assert known.puzzle_count == 2
    assert laptop.store.require_set(SET_A).name == "Tactics"

    # the other way: the laptop's opening is an older version, kept and reported; the newer
    # openings.json stays; the renamed analysis is already there
    desk.clock.advance(minutes=1)
    back = preview_merge(laptop.export(tmp_path), desk.store, desk.paths)
    assert back.openings is MergeOpeningsAction.KEEP_NEWER
    by_name = {(f.kind.value, f.name): f.action for f in back.files}
    assert by_name["opening", "Scandinavian.wpset"] is MergeAction.SAME
    assert by_name["analysis", "Game one (from Desk) (2).pgn"] is MergeAction.ADD


def test_an_older_or_other_version_is_kept_and_reported(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, opening(1), desk.paths.openings_dir, append=True)
    (desk.paths.sets_dir / "Broken.wpset").write_bytes(b"not a set")
    install(laptop, opening(2), laptop.paths.openings_dir, append=True)
    preview = preview_merge(desk.export(tmp_path), laptop.store, laptop.paths)
    kinds = sorted((p.kind, p.path.name if p.path else None) for p in preview.notes)
    assert kinds == [
        (ProblemKind.SET_KEPT, "Scandinavian.wpset"),
        (ProblemKind.SET_SKIPPED, "Broken.wpset"),
    ]
    actions = {f.name: f.action for f in preview.files}
    assert actions == {"Scandinavian.wpset": MergeAction.KEEP, "Broken.wpset": MergeAction.SKIP}
    assert laptop.store.require_set(OPENING).puzzle_count == 2


def test_set_files_of_both_sides_are_decoded(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    """A merge plan decodes each set and opening of the save and of this computer (§16.12): a
    newer opening replaces the local one, the same set changes nothing, a broken one is skipped,
    and planning again gives the same plan."""
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, opening(2), desk.paths.openings_dir, append=True)
    install(desk, tactics(), desk.paths.sets_dir)
    (desk.paths.sets_dir / "Broken.wpset").write_bytes(b"not a set")
    install(laptop, opening(1), laptop.paths.openings_dir, append=True)
    install(laptop, tactics(), laptop.paths.sets_dir)
    path = desk.export(tmp_path)
    first = preview_merge(path, laptop.store, laptop.paths)
    again = preview_merge(path, laptop.store, laptop.paths)
    assert again.files == first.files
    actions = {f.name: f.action for f in again.files}
    assert actions == {
        "Broken.wpset": MergeAction.SKIP,
        "Scandinavian.wpset": MergeAction.REPLACE,
        "Tactics.wpset": MergeAction.SAME,
    }


def test_events_beyond_this_computers_version_are_left_out(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(3), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    solve(desk, 0)
    solve(desk, 2)
    (desk.paths.sets_dir / "Tactics.wpset").unlink()  # removals are not propagated anyway
    small = replace(tactics(2), set_id=SET_A)
    install(laptop, small, laptop.paths.sets_dir)
    preview = preview_merge(desk.export(tmp_path), laptop.store, laptop.paths)
    assert preview.left_out == 3  # puzzle 2's presentation, move and solve
    assert [p.kind for p in preview.notes] == [ProblemKind.EVENTS_LEFT_OUT, ProblemKind.SET_KEPT]
    assert preview.sets[0].left_out == 3


def test_settings_are_used_only_when_asked(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk_settings: dict[str, object] = {
        "rollover_hour": 2,
        "language": "de",
        "window": {"geometry": "desk"},
        "transfer": {"folder": "/desk", "export_on_quit": True},
    }
    write_settings(desk.paths, desk_settings)
    laptop_settings: dict[str, object] = {"rollover_hour": 6, "window": {"geometry": "laptop"}}
    write_settings(laptop.paths, laptop_settings)
    saved = desk.export(tmp_path)
    laptop.merge(saved)
    assert settings_of(laptop.paths) == laptop_settings
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    laptop.merge(desk.export(tmp_path), use_settings=True)
    merged = settings_of(laptop.paths)
    assert synced_settings(merged) == synced_settings(desk_settings)
    for key in DEVICE_LOCAL_SETTINGS:
        assert merged.get(key) == laptop_settings.get(key)


def test_a_merge_is_refused_as_a_restore_is(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk = devices("desk")
    damaged = tmp_path / "damaged.wpsave"
    damaged.write_bytes(b"PK not really")
    refusal = preview_merge(damaged, desk.store, desk.paths).refusal
    assert refusal is not None and refusal.kind is ProblemKind.DAMAGED
    result = merge_from(damaged, desk.store, desk.paths)
    assert not result.merged and [p.kind for p in result.problems] == [ProblemKind.DAMAGED]

    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    saved = desk.export(tmp_path)
    desk.store._conn.execute("UPDATE sync_meta SET value = 1 WHERE key = 'next_seq'")
    copied = preview_merge(saved, desk.store, desk.paths).refusal  # numbered beyond next_seq
    assert copied is not None and copied.kind is ProblemKind.COPIED_DATA
    assert not desk.paths.backups_dir.exists()


def test_a_failure_after_the_backup_points_to_undo(
    devices: Callable[[str], Device], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    install(desk, tactics(), desk.paths.sets_dir)
    desk.manager.start_run(SET_A, Plan(HalvingStrategy(), desk.manager.today()))
    saved = desk.export(tmp_path)

    real = EventStore.merge_history

    def failing(self: EventStore, history: History, **options: object) -> object:
        if not options.get("dry_run"):
            raise OSError("disk full")
        return real(self, history, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(EventStore, "merge_history", failing)
    result = merge_from(saved, laptop.store, laptop.paths)
    assert result.failed_after_backup
    assert result.problems[-1].kind is ProblemKind.CANNOT_ACCESS
    assert result.problems[-1].after_backup


def test_a_renamed_file_is_cut_to_a_portable_name(
    devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desk, laptop = devices("desk"), devices("laptop")
    desk.store.device_name = "\U0001f600" * 64  # 256 bytes of UTF-8
    analysis, long_set = f"{'a' * 200}.pgn", f"{'b' * 249}.wpset"  # 204 and 255 bytes
    (desk.paths.analysis_dir / analysis).write_text("1. e4 *\n", encoding="utf-8")
    (laptop.paths.analysis_dir / analysis).write_text("1. d4 *\n", encoding="utf-8")
    for root, pset in ((desk, tactics()), (laptop, replace(tactics(), set_id=uuid.UUID(int=99)))):
        short = root.paths.sets_dir / "short.wpset"  # write_set's temporary name would not fit
        write_set(short, pset)
        short.rename(root.paths.sets_dir / long_set)

    saved = desk.export(tmp_path)
    preview = preview_merge(saved, laptop.store, laptop.paths)
    planned = {f.kind.value: (f.action, f.path.name) for f in preview.files}
    (renamed_action, renamed), (numbered_action, numbered) = planned["analysis"], planned["set"]
    assert renamed_action is MergeAction.ADD_RENAMED and numbered_action is MergeAction.ADD
    for name in (renamed, numbered):
        assert fmt.is_portable_name(name), name
    assert renamed.startswith("a" * 100)
    assert renamed.endswith(f" (from {'\U0001f600' * 25}).pgn")  # the device cut to 100 bytes
    assert numbered.endswith(" (2).wpset") and numbered.startswith("b" * 200)

    laptop.merge(saved)  # nothing fails after the backup
    files = files_of(laptop.paths)
    assert files[f"analysis/{renamed}"] == b"1. e4 *\n"
    assert files[f"analysis/{analysis}"] == b"1. d4 *\n"
    assert files[f"sets/{numbered}"] == files_of(desk.paths)[f"sets/{long_set}"]


# --- a randomised test: three devices ---------------------------------------------------------


class Simulation:
    def __init__(self, devices: Callable[[str], Device], tmp_path: Path, seed: int) -> None:
        self.random = random.Random(seed)
        self.tmp_path = tmp_path
        self.devices = [devices(name) for name in ("desk", "laptop", "tablet")]
        for root in self.devices:
            install(root, tactics(), root.paths.sets_dir)

    def step(self) -> None:
        rnd = self.random
        root = rnd.choice(self.devices)
        root.clock.advance(seconds=rnd.randint(1, 900))
        action = rnd.choices(
            ["solve", "wrong", "hint", "cycle", "archive", "delete", "erase", "endgame", "merge"],
            weights=[30, 8, 5, 8, 3, 2, 0.4, 6, 12],
        )[0]
        getattr(self, action)(root)

    def _shown(self, root: Device) -> int | None:
        state = root.manager.state(SET_A)
        if state is None:
            return None
        return root.store.record_puzzle_shown(SET_A, self.random.randrange(3)).id

    def solve(self, root: Device) -> None:
        if (shown := self._shown(root)) is not None:
            if self.random.random() < 0.3:
                root.store.record_move(shown, 0, "a2a3", False, miss=True)
            root.store.record_move(shown, 0, "h2h3", True, solves=True)

    def wrong(self, root: Device) -> None:
        if (shown := self._shown(root)) is not None:
            root.store.record_move(shown, 0, "a2a3", False, miss=True)

    def hint(self, root: Device) -> None:
        if (shown := self._shown(root)) is not None:
            hint = self.random.choice((1, 2))
            root.store.record_move(shown, 0, "h2h3", False, hint=hint, miss=True)

    def cycle(self, root: Device) -> None:
        manager = root.manager
        if manager.state(SET_A) is None:
            manager.start_run(SET_A, Plan(HalvingStrategy(), manager.today()))
        else:
            manager.start_cycle(SET_A, abandon=True)

    def archive(self, root: Device) -> None:
        with contextlib.suppress(NoCycleError):  # no active run
            root.manager.archive_run(SET_A, ArchiveReason.DELETED)

    def delete(self, root: Device) -> None:
        ended = [r.number for r in root.manager.runs(SET_A) if r.status is not RunStatus.ACTIVE]
        if ended:
            root.manager.delete_run(SET_A, self.random.choice(ended))

    def erase(self, root: Device) -> None:
        root.store.erase_history()

    def endgame(self, root: Device) -> None:
        # three draws, as before rated endgames, so every seed keeps its scenario
        mode = self.random.choice((Mode.NORMAL, Mode.PRACTICE))
        mode = self.random.choice((mode, Mode.HARD if mode is Mode.NORMAL else Mode.RETRY))
        completed = self.random.random() < 0.6
        root.store.record_endgame_attempt(result(completed=completed, mode=mode))

    def merge(self, root: Device) -> None:
        source = self.random.choice([d for d in self.devices if d is not root])
        root.merge(source.export(self.tmp_path))

    def everyone_merges_everyone(self) -> None:
        for _ in range(2):
            for root in self.devices:
                for source in self.devices:
                    if source is not root:
                        root.merge(source.export(self.tmp_path))


def simulate(devices: Callable[[str], Device], tmp_path: Path, seed: int) -> None:
    simulation = Simulation(devices, tmp_path, seed)
    for _ in range(200):
        simulation.step()
    simulation.everyone_merges_everyone()
    assert_same(*simulation.devices)


@pytest.mark.parametrize("seed", range(20))
def test_three_devices_end_equal(
    devices: Callable[[str], Device], tmp_path: Path, seed: int
) -> None:
    simulate(devices, tmp_path, seed)


@pytest.mark.slow
@pytest.mark.parametrize("seed", range(20, 320))
def test_three_devices_end_equal_many_seeds(
    devices: Callable[[str], Device], tmp_path: Path, seed: int
) -> None:
    simulate(devices, tmp_path, seed)
