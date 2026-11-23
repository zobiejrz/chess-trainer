"""The transfer folder's core: own file names, the folder scan, "something new", the plans of the
offers and this device's export (SPEC §16.14). Every device is an `AppPaths.under(tmp_path /
name)` root sharing one transfer folder under `tmp_path`, all on one manual clock.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.savefile import (
    Device,
    MergeAction,
    ProblemKind,
    export_own,
    last_written,
    merge_from,
    own_file_name,
    plan_offers,
    read,
    scan,
)
from chess_trainer.savefile import format as fmt
from chess_trainer.savefile.transfer import SLUG_MAX, is_candidate, slug
from chess_trainer.scheduling import CycleManager
from chess_trainer.scheduling.plan import Plan
from chess_trainer.scheduling.strategies import HalvingStrategy
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, content_digest, write_set
from chess_trainer.settings import AppPaths
from chess_trainer.storage import EventStore

LOCAL = timezone(timedelta(hours=2))
SET_A = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000a1")
START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 3, 9, 30, tzinfo=LOCAL))


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    shared = tmp_path / "Dropbox" / "Chess Trainer"
    shared.mkdir(parents=True)
    return shared


@dataclass
class Root:
    """One installation: its folders and its store."""

    name: str
    paths: AppPaths
    store: EventStore
    clock: ManualClock

    @property
    def device(self) -> Device:
        return Device(self.store.device_id, self.store.device_name)

    def export(self, folder: Path) -> Path:
        self.clock.advance(seconds=1)
        result = export_own(folder, self.store, self.paths)
        assert result.path is not None and not result.problems, result.problems
        return result.path

    def solve(self, index: int) -> None:
        store = self.store
        if store.current_cycle(SET_A) is None:
            manager = CycleManager(store)
            manager.start_run(SET_A, Plan(HalvingStrategy(), manager.today()))
        shown = store.record_puzzle_shown(SET_A, index)
        self.clock.advance(seconds=7)
        store.record_move(shown.id, 0, "e2e4", True, solves=True)
        self.clock.advance(seconds=30)


@pytest.fixture
def roots(tmp_path: Path, clock: ManualClock) -> Iterator[Callable[[str], Root]]:
    opened: list[Root] = []

    def make(name: str) -> Root:
        paths = AppPaths.under(tmp_path / name)
        paths.create()
        root = Root(name, paths, EventStore.open(paths.database, clock), clock)
        root.store.device_name = name.title()
        tactics = PuzzleSet(
            SET_A,
            "Tactics",
            ("All",),
            (Section("All", 0, 3),),
            tuple(
                Puzzle(
                    chesscore.Board(START),
                    chesscore.Move.from_uci("g1f3"),
                    (chesscore.Move.from_uci(m),),
                )
                for m in ("e7e5", "d7d5", "c7c5")
            ),
        )
        payload = write_set(paths.sets_dir / "Tactics.wpset", tactics)
        root.store.register_set(SET_A, content_digest(payload), "Tactics", 3)
        opened.append(root)
        return root

    yield make
    for root in opened:
        root.store.close()


# --- names ----------------------------------------------------------------------------------


def test_own_file_name_follows_the_slug_rule() -> None:
    device_id = uuid.UUID("00112233-4455-6677-8899-aabbccddeeff")
    assert own_file_name(Device(device_id, "Ben\u2019s MacBook Pro")) == (
        "ben-s-macbook-pro-00112233.wpsave"
    )
    assert slug("Zoë\u2019s Ünïcode  PC") == "zoe-s-unicode-pc"
    assert slug("ＤＥＳＫ①") == "desk1"  # NFKD: full-width letters and circled digits
    assert slug("Straße") == "stra-e"  # ß has no decomposition: not a-z
    assert slug("--  --") == slug("台式机") == slug("") == "device"
    long = slug("a" * 31 + " b")  # cut to 32 leaves a trailing "-", trimmed again
    assert long == "a" * 31 and len(slug("x" * 80)) == SLUG_MAX


def test_candidates_are_save_files_but_not_dot_partial_or_temporary_files() -> None:
    assert is_candidate("desk-00112233.wpsave") and is_candidate("Laptop.WPSAVE")
    assert not is_candidate(".desk-00112233.wpsave.k2j3.tmp")  # export's temporary file
    assert not is_candidate(".desk-00112233.wpsave")
    assert not is_candidate("desk-00112233.wpsave.part")
    assert not is_candidate("notes.txt")


# --- scan -----------------------------------------------------------------------------------


def test_scan_lists_the_other_devices_files_oldest_first(
    roots: Callable[[str], Root], folder: Path
) -> None:
    here, desk, laptop = roots("here"), roots("desk"), roots("laptop")
    laptop.solve(0)
    from_laptop = laptop.export(folder)
    desk.solve(1)
    from_desk = desk.export(folder)
    here.export(folder)  # its own file: skipped

    found = scan(folder, here.store)
    assert found.problems == ()
    assert [f.path for f in found.files] == [from_laptop, from_desk]  # by created_ms
    assert all(f.new for f in found.files)
    assert [f.manifest.device.name for f in found.files] == ["Laptop", "Desk"]
    assert from_desk.name == own_file_name(desk.device)


def test_scan_skips_this_devices_files_under_any_name_and_ignores_other_files(
    roots: Callable[[str], Root], folder: Path
) -> None:
    here, desk = roots("here"), roots("desk")
    old_name = here.export(folder)
    here.store.device_name = "Renamed"
    new_name = here.export(folder)
    assert old_name != new_name and old_name.exists()  # the old file stays
    from_desk = desk.export(folder)
    uppercase = folder / "Desk copy.WPSAVE"
    uppercase.write_bytes(from_desk.read_bytes())
    (folder / f".{from_desk.name}.x1y2.tmp").write_bytes(b"half")
    (folder / f"{from_desk.name}.part").write_bytes(b"half")
    (folder / ".hidden.wpsave").write_bytes(b"x")
    (folder / "notes.txt").write_text("hello", encoding="utf-8")
    (folder / "directory.wpsave").mkdir()

    found = scan(folder, here.store)
    assert found.problems == ()
    assert sorted(f.path.name for f in found.files) == sorted([from_desk.name, uppercase.name])


def test_unreadable_files_are_problems_and_skipped(
    roots: Callable[[str], Root], folder: Path
) -> None:
    here, desk = roots("here"), roots("desk")
    from_desk = desk.export(folder)
    damaged = folder / "damaged.wpsave"
    damaged.write_bytes(b"PK\x03\x04 not really a zip")
    half = folder / "half-synced.wpsave"
    half.write_bytes(from_desk.read_bytes()[:-200])  # cut short: the archive does not read

    found = scan(folder, here.store)
    assert [f.path for f in found.files] == [from_desk]
    assert {p.path: p.kind for p in found.problems} == {
        damaged: ProblemKind.DAMAGED,
        half: ProblemKind.DAMAGED,
    }


def test_a_missing_folder_is_a_problem(roots: Callable[[str], Root], tmp_path: Path) -> None:
    here = roots("here")
    missing = tmp_path / "unmounted" / "Chess Trainer"
    found = scan(missing, here.store)
    assert found.files == ()
    ((problem,),) = (found.problems,)
    assert problem.kind is ProblemKind.FOLDER_MISSING and problem.path == missing
    a_file = tmp_path / "a file"
    a_file.write_text("", encoding="utf-8")
    (problem,) = scan(a_file, here.store).problems
    assert problem.kind is ProblemKind.FOLDER_MISSING
    assert not missing.parent.exists()  # never created


# --- something new --------------------------------------------------------------------------


def test_a_file_is_new_until_merged_and_again_when_its_device_adds_events(
    roots: Callable[[str], Root], folder: Path
) -> None:
    here, desk = roots("here"), roots("desk")
    desk.solve(0)
    first = desk.export(folder)
    (found,) = scan(folder, here.store).files
    assert found.new  # never merged
    result = merge_from(first, here.store, here.paths)
    assert result.merged
    assert here.store.merged(desk.store.device_id) == found.manifest.created_ms
    (found,) = scan(folder, here.store).files
    assert not found.new  # merged: nothing above what this device holds, not newer

    desk.solve(1)
    desk.export(folder)  # replaces the first
    (found,) = scan(folder, here.store).files
    assert found.new  # the desk's max_seq is above this device's


def test_a_newer_file_is_new_even_without_new_events(
    roots: Callable[[str], Root], folder: Path
) -> None:
    """Files change no `max_seq`: a newer `created_ms` than the last merged is planned."""
    here, desk = roots("here"), roots("desk")
    first = desk.export(folder)
    assert plan_offers(folder, here.store, here.paths).remembered == (first,)  # the same set
    assert not scan(folder, here.store).new
    desk.paths.analysis_dir.mkdir(parents=True, exist_ok=True)
    (desk.paths.analysis_dir / "game.pgn").write_text("1. e4 *\n", encoding="utf-8")
    desk.export(folder)
    (found,) = scan(folder, here.store).files
    assert found.new
    plan = plan_offers(folder, here.store, here.paths)
    (offer,) = plan.offers
    assert {f.name: f.action for f in offer.files} == {
        "game.pgn": MergeAction.ADD,
        "Tactics.wpset": MergeAction.SAME,
    }
    assert not offer.stats.changed  # the database part changes nothing


def test_a_file_with_nothing_new_is_remembered_and_not_offered(
    roots: Callable[[str], Root], folder: Path
) -> None:
    here, desk = roots("here"), roots("desk")
    desk.solve(0)
    first = desk.export(folder)
    assert merge_from(first, here.store, here.paths).merged
    merged_at = here.store.merged(desk.store.device_id)
    second = desk.export(folder)  # the same progress, exported again later
    (found,) = scan(folder, here.store).files
    assert found.new and found.manifest.created_ms > (merged_at or 0)

    plan = plan_offers(folder, here.store, here.paths)
    assert plan.offers == () and plan.problems == ()
    assert plan.remembered == (second,)
    assert here.store.merged(desk.store.device_id) == found.manifest.created_ms
    (found,) = scan(folder, here.store).files
    assert not found.new  # not even planned next time


def test_a_device_never_merged_is_planned_once(roots: Callable[[str], Root], folder: Path) -> None:
    """No `merged:` key yet means any file of that device is new; a fresh device's (the same
    set file, no events) has nothing to merge, so it is remembered and not planned again."""
    here, fresh = roots("here"), roots("fresh")
    from_fresh = fresh.export(folder)
    (found,) = scan(folder, here.store).files
    assert found.new
    plan = plan_offers(folder, here.store, here.paths)
    assert plan.offers == () and plan.remembered == (from_fresh,)
    assert not scan(folder, here.store).new


def test_lost_events_make_a_merged_file_new_again(
    roots: Callable[[str], Root], folder: Path
) -> None:
    """`max_seq` above what this device holds also catches events this device lost (as after
    restoring an older backup, which keeps the `merged:` keys)."""
    here, desk = roots("here"), roots("desk")
    desk.solve(0)
    assert merge_from(desk.export(folder), here.store, here.paths).merged
    assert not scan(folder, here.store).new
    held = here.store.max_seqs()
    assert held[desk.store.device_id] == desk.store.max_seqs()[desk.store.device_id]
    with closing(sqlite3.connect(here.paths.database)) as conn:  # as an older backup would
        conn.execute("DROP TRIGGER IF EXISTS events_no_delete")
        conn.execute("DELETE FROM events WHERE origin = ?", (desk.store.device_id.bytes,))
        conn.commit()
    (found,) = scan(folder, here.store).files
    assert found.new


def test_max_seqs_counts_events_and_tombstones(roots: Callable[[str], Root]) -> None:
    here = roots("here")
    assert here.store.max_seqs() == {}
    here.solve(0)
    seq = here.store.max_seqs()[here.store.device_id]
    assert seq >= 3  # cycle_started, puzzle_shown, move_attempted (+ puzzle_solved)
    here.store.erase_history()  # deletes every event, writes a tombstone with the next seq
    assert here.store.max_seqs() == {here.store.device_id: seq + 1}


# --- plans ----------------------------------------------------------------------------------


def test_offers_are_oldest_first_and_skipped_ones_are_left_out(
    roots: Callable[[str], Root], folder: Path
) -> None:
    here, desk, laptop = roots("here"), roots("desk"), roots("laptop")
    desk.solve(0)
    from_desk = desk.export(folder)
    laptop.solve(1)
    from_laptop = laptop.export(folder)
    plan = plan_offers(folder, here.store, here.paths)
    assert [o.path for o in plan.offers] == [from_desk, from_laptop]
    assert all(o.ok and not o.nothing_new for o in plan.offers)
    plan = plan_offers(folder, here.store, here.paths, skip={from_desk})
    assert [o.path for o in plan.offers] == [from_laptop]
    assert here.store.merged(desk.store.device_id) is None  # planned without changing anything


def test_a_refused_file_is_a_problem_not_an_offer(
    roots: Callable[[str], Root], folder: Path, tmp_path: Path
) -> None:
    """A copy of this device's database that went on recording (here given another id so its
    manifest names another device) is refused as copied data: skipped and listed."""
    here = roots("here")
    here.solve(0)
    copy = roots("copy")
    copy.store.close()
    with (
        closing(sqlite3.connect(here.paths.database)) as source,
        closing(sqlite3.connect(copy.paths.database)) as target,
    ):
        source.backup(target)
    copy.store = EventStore.open(copy.paths.database, copy.clock)
    copy.solve(1)  # this device's origin, a seq this device has not used yet
    copy.store.close()
    with closing(sqlite3.connect(copy.paths.database)) as conn:
        conn.execute(
            "UPDATE sync_meta SET value = ? WHERE key = 'device_id'", (uuid.uuid4().bytes,)
        )
        conn.commit()
    copy.store = EventStore.open(copy.paths.database, copy.clock)
    copied = copy.export(folder)

    plan = plan_offers(folder, here.store, here.paths)
    assert plan.offers == ()
    (problem,) = plan.problems
    assert problem.kind is ProblemKind.COPIED_DATA and problem.path == copied


def test_a_newer_version_is_a_problem_of_the_scan(
    roots: Callable[[str], Root], folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here, desk = roots("here"), roots("desk")
    monkeypatch.setattr(fmt, "FORMAT", fmt.FORMAT + 1)  # writes format 4, reads up to 4
    monkeypatch.setattr(fmt, "FORMATS", (*fmt.FORMATS, fmt.FORMAT))
    desk.export(folder)
    monkeypatch.undo()
    (problem,) = plan_offers(folder, here.store, here.paths).problems
    assert problem.kind is ProblemKind.NEWER_VERSION


# --- export ---------------------------------------------------------------------------------


def test_export_own_writes_this_devices_file_atomically(
    roots: Callable[[str], Root], folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = roots("here")
    assert last_written(folder, here.device) is None
    here.solve(0)
    first = here.export(folder)
    assert first == folder / own_file_name(here.device)
    assert len(read(first).events) == 4
    assert last_written(folder, here.device) == read(first).manifest.created_ms

    here.solve(1)
    second = here.export(folder)
    assert second == first and len(read(second).events) == 7  # replaced
    assert [p.name for p in folder.iterdir()] == [first.name]  # no temporary file left
    before = first.read_bytes()

    def broken(path: Path) -> object:
        raise fmt.ArchiveError("damaged on the way")

    monkeypatch.setattr(fmt, "verify", broken)  # the file written does not read back
    here.solve(2)
    result = export_own(folder, here.store, here.paths)
    assert result.path is None
    assert [p.kind for p in result.problems] == [ProblemKind.NOT_WRITTEN]
    assert first.read_bytes() == before  # left as it was
    assert [p.name for p in folder.iterdir()] == [first.name]


def test_export_own_never_creates_a_missing_folder(
    roots: Callable[[str], Root], tmp_path: Path
) -> None:
    here = roots("here")
    missing = tmp_path / "USB" / "Chess Trainer"
    result = export_own(missing, here.store, here.paths)
    assert result.path is None
    (problem,) = result.problems
    assert problem.kind is ProblemKind.FOLDER_MISSING and problem.path == missing
    assert not (tmp_path / "USB").exists()
