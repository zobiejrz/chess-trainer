"""The trip, rehearsed end to end on the core (SPEC §16.9-§16.14; DESIGN §12, §15).

A desktop with a history exports a save file; a laptop that has some old progress of its own
restores it (M1). The laptop trains on the trip: solves, a wrong move and a hint, a completed
cycle and the next one started, an endgame attempt, a set added and trained, an analysis saved.
The desktop trains a little too, on the same cycle. The laptop quits, writing its file to the
transfer folder; the desktop starts, is offered that file and merges it (M3); the laptop merges
the desktop's export by hand (M2). Both then hold the same events in the same log order, the
same files and the same figures; Undo on the desktop returns it to before the merge, which is
offered and merged again. A missing transfer folder is reported and never created.

Each device is an `AppPaths.under(tmp_path / name)` root, all on one manual clock.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.openings.folders import OpeningFolder, Pin, openings_to_json
from chess_trainer.openings.training import read_progress
from chess_trainer.savefile import (
    BackupKind,
    FileAction,
    MergeAction,
    ProblemKind,
    automatic_backups,
    export_to,
    merge_from,
    preview_merge,
    preview_restore,
    preview_undo,
    read,
    restore_from,
    undo,
    undo_target,
)
from chess_trainer.savefile.transfer import export_own, plan_offers, scan
from chess_trainer.scheduling import CycleManager
from chess_trainer.scheduling.plan import Plan
from chess_trainer.scheduling.strategies import HalvingStrategy
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, content_digest, write_set
from chess_trainer.settings import AppPaths, SettingsStore
from chess_trainer.stats import build_history, build_report
from chess_trainer.storage import (
    AttemptResult,
    EventStore,
    Mode,
    Outcome,
    Reason,
    Target,
    queries,
)

LOCAL = timezone(timedelta(hours=-5))
TACTICS = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000a1")
TRAVEL = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000b2")
OPENING = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000c3")
FOLDER_ID = uuid.UUID("0b0b0b0b-0000-4000-8000-000000000001")
REPORT_ID = "6f9c2d0e-1b2a-4c3d-8e4f-5a6b7c8d9e0f"
START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def puzzle(fen: str, setup: str, *solution: str) -> Puzzle:
    moves = tuple(chesscore.Move.from_uci(m) for m in solution)
    return Puzzle(chesscore.Board(fen), chesscore.Move.from_uci(setup), moves, 1500)


LINES = (
    puzzle(START, "e2e4", "d7d5", "e4d5", "d8d5"),
    puzzle(AFTER_E4, "e7e5", "g1f3", "b8c6", "f1b5"),
    puzzle(START, "d2d4", "g8f6"),
)


def a_set(set_id: uuid.UUID, name: str) -> PuzzleSet:
    return PuzzleSet(set_id, name, ("Easy",), (Section("Easy 1", 0, 3),), LINES)


def an_opening() -> PuzzleSet:
    black = (LINES[0], LINES[2])
    meta = {"opening.side": "black"}
    return PuzzleSet(OPENING, "Scandinavian", ("Lines",), (Section("Lines", 0, 2),), black, meta)


class Device:
    """One computer: its data folders, its store (as the app opens it) and a cycle manager."""

    def __init__(self, root: Path, name: str, clock: ManualClock) -> None:
        self.paths = AppPaths.under(root)
        self.paths.create()
        self.clock = clock
        self.store = EventStore.open(self.paths.database, clock, backups_dir=self.paths.backups_dir)
        self.store.device_name = name
        self.manager = CycleManager(self.store)

    def add(self, pset: PuzzleSet, folder: Path, *, opening: bool = False) -> None:
        """Write the set's file and register it, as the library scan does when it appears."""
        payload = write_set(folder / f"{pset.name}.wpset", pset)
        digest = content_digest(payload)
        self.store.register_set(
            pset.set_id,
            digest,
            pset.name,
            len(pset.puzzles),
            lines=pset.puzzles,
            allow_append=opening,
        )

    def solve(
        self, set_id: uuid.UUID, index: int, *, wrong: bool = False, hint: bool = False
    ) -> None:
        shown = self.store.record_puzzle_shown(set_id, index)
        self.clock.advance(seconds=8)
        if wrong:
            self.store.record_move(shown.id, 0, "a2a3", False)
            self.clock.advance(seconds=3)
        if hint:
            self.store.record_move(shown.id, 0, "h2h3", False, hint=1)
            self.clock.advance(seconds=2)
        self.store.record_move(shown.id, 0, "h2h3", True, solves=True)
        self.clock.advance(seconds=25)

    def learn(self, index: int) -> None:
        shown = self.store.record_puzzle_shown(OPENING, index, data={"mode": "learn"})
        self.store.record_move(shown.id, 0, "d7d5", True, solves=True)
        self.clock.advance(seconds=20)

    def endgame(self, *, completed: bool = True) -> None:
        self.store.record_endgame_attempt(
            AttemptResult(
                position_id=bytes(range(16)),
                target=Target.WIN,
                orientation=0,
                seed=5,
                mode=Mode.NORMAL,
                outcome=Outcome.SUCCESS if completed else Outcome.FAILURE,
                reason=Reason.CHANCE if completed else Reason.MISTAKE,
                position_rating=1300,
                user_rating=1000,
                user_moves=5,
                duration_ms=30_000,
                threshold=85,
            )
        )
        self.clock.advance(seconds=40)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 6, 18, 0, tzinfo=LOCAL))


def history_of(store: EventStore) -> object:
    """The database without local ids: the events in log order with their content, the known
    sets, tombstones and every origin's endgame attempts."""
    history = store.snapshot().history
    events = [(replace(e.event, id=0, shown_id=None), e.shown_seq) for e in history.events]
    return events, history.known_sets, history.tombstones, history.endgame_attempts


def figures(store: EventStore) -> dict[str, object]:
    """What the home screen, statistics, history, openings and endgame views show."""
    manager = CycleManager(store)
    sets = [TACTICS, TRAVEL]
    out: dict[str, object] = {
        "endgames": store.endgame_attempts(),
        "history": build_history(store, manager, loaded=sets, openings=[OPENING]),
        "opening": read_progress(store, OPENING, 2),
    }
    for set_id in sets:
        known = store.known_set(set_id)
        if known is None:
            continue
        runs = queries.runs(store, set_id)
        out[str(set_id)] = (
            known,
            runs,
            manager.runs(set_id),
            manager.status(set_id),
            store.active_cycle(set_id),
            queries.cycles(store, set_id),
            queries.cycle_summaries(store, set_id),
            queries.puzzle_histories(store, set_id),
            queries.daily_progress(store, set_id),
            [build_report(store, known, run=run.number) for run in runs],
        )
    return out


def files_of(paths: AppPaths) -> dict[str, object]:
    """The user's files a save file carries (§16.5), by path in the data folder; `openings.json`
    as its document (a restore or merge writes it from the document, §16.11)."""
    found: dict[str, object] = {}
    for path in sorted(paths.data_dir.rglob("*")):
        relative = path.relative_to(paths.data_dir).as_posix()
        if not path.is_file():
            continue
        if relative == "openings/openings.json":
            found[relative] = json.loads(path.read_text(encoding="utf-8"))
        elif relative.startswith(("sets/", "openings/", "analysis/", "player_eval/reports/")):
            found[relative] = path.read_bytes()
    return found


def settings_of(paths: AppPaths) -> dict[str, object]:
    document = json.loads(paths.settings_file.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def desktop_before_the_trip(desk: Device) -> None:
    """A month of training on the desktop: a run of Tactics, an opening learnt, endgames, an
    analysis, a report, folders and pins, and its settings."""
    desk.add(a_set(TACTICS, "Tactics"), desk.paths.sets_dir)
    desk.add(an_opening(), desk.paths.openings_dir, opening=True)
    desk.manager.start_run(TACTICS, Plan(HalvingStrategy(), desk.manager.today()))
    desk.solve(TACTICS, 0)
    desk.solve(TACTICS, 1, wrong=True)
    desk.manager.start_cycle(OPENING)
    desk.learn(0)
    desk.endgame()
    desk.endgame(completed=False)
    (desk.paths.analysis_dir / "Club game.pgn").write_text("1. e4 e5 *\n", encoding="utf-8")
    reports = desk.paths.player_eval_reports_dir
    reports.mkdir(parents=True, exist_ok=True)
    (reports / f"{REPORT_ID}.json").write_text('{"report": "desk"}', encoding="utf-8")
    folders = [OpeningFolder(FOLDER_ID, "Black", (OPENING,))]
    document = openings_to_json(folders, [Pin.opening(OPENING)])
    (desk.paths.openings_dir / "openings.json").write_text(json.dumps(document), "utf-8")
    SettingsStore(desk.paths.settings_file).update(rollover_hour=3, show_coordinates=False)


def laptop_on_the_trip(laptop: Device) -> None:
    """Training away: the cycle finished (a wrong move and a hint on the way), the next one
    started, an endgame attempt, a set bought on the trip trained, and an analysis saved."""
    laptop.solve(TACTICS, 2, wrong=True, hint=True)
    assert queries.cycle_progress(laptop.store, TACTICS, 1).complete
    laptop.clock.advance(hours=10)
    laptop.manager.start_cycle(TACTICS)  # cycle 1 complete: cycle 2
    laptop.solve(TACTICS, 0, hint=True)
    laptop.endgame()
    laptop.add(a_set(TRAVEL, "Travel"), laptop.paths.sets_dir)
    laptop.manager.start_run(TRAVEL, Plan(HalvingStrategy(), laptop.manager.today()))
    laptop.solve(TRAVEL, 0)
    laptop.learn(1)
    (laptop.paths.analysis_dir / "Hotel blitz.pgn").write_text("1. d4 d5 *\n", "utf-8")


def test_the_trip_restore_train_quit_offer_merge_undo_and_merge_again(
    tmp_path: Path, clock: ManualClock
) -> None:
    folder = tmp_path / "Dropbox" / "Chess Trainer"
    folder.mkdir(parents=True)
    desk = Device(tmp_path / "desk", "Desk", clock)
    laptop = Device(tmp_path / "laptop", "Laptop", clock)
    for device in (desk, laptop):
        SettingsStore(device.paths.settings_file).update(transfer_folder=str(folder))

    # Before leaving: the desktop exports, the laptop (with old progress of its own) restores.
    desktop_before_the_trip(desk)
    laptop.add(a_set(TACTICS, "Tactics"), laptop.paths.sets_dir)
    laptop.manager.start_run(TACTICS, Plan(HalvingStrategy(), laptop.manager.today()))
    laptop.solve(TACTICS, 2)  # practice from long ago, replaced by the restore
    old_laptop_events = len(laptop.store.snapshot().history.events)
    laptop_id, laptop_seq = laptop.store.device_id, laptop.store.snapshot().next_seq
    clock.advance(minutes=5)
    exported = export_to(tmp_path / "USB" / "desk.wpsave", desk.store, desk.paths)
    assert not exported.ok  # the stick's folder does not exist: nothing written, nothing made
    assert not (tmp_path / "USB").exists()
    (tmp_path / "USB").mkdir()
    exported = export_to(tmp_path / "USB" / "desk.wpsave", desk.store, desk.paths)
    assert exported.ok and exported.path is not None and not exported.problems

    clock.advance(minutes=5)
    preview = preview_restore(exported.path, laptop.store, laptop.paths)
    assert preview.ok and not preview.this_device and preview.missing == old_laptop_events
    actions = {change.path.name: change.action for change in preview.files}
    assert actions["Tactics.wpset"] is FileAction.SAME and actions["Club game.pgn"] is (
        FileAction.ADD
    )
    restored = restore_from(exported.path, laptop.store, laptop.paths)
    assert restored.restored and not restored.problems
    assert restored.backup is not None and restored.backup.name.startswith("before-restore-")
    assert history_of(laptop.store) == history_of(desk.store)
    assert figures(laptop.store) == figures(desk.store)
    assert files_of(laptop.paths) == files_of(desk.paths)
    assert laptop.store.device_id == laptop_id and laptop.store.snapshot().next_seq >= laptop_seq
    laptop_settings = settings_of(laptop.paths)
    assert laptop_settings["rollover_hour"] == 3 and laptop_settings["show_coordinates"] is False
    assert laptop_settings["transfer"]["folder"] == str(folder)  # type: ignore[index]  # device-local: kept

    # The trip: the laptop trains; the desktop, left at home, does a puzzle too.
    clock.advance(days=1)
    laptop_on_the_trip(laptop)
    desk.solve(TACTICS, 2)  # the same puzzle of the same cycle, solved first try at home
    clock.advance(days=6)

    # The laptop quits: its file goes to the transfer folder.
    written = export_own(folder, laptop.store, laptop.paths)
    assert written.ok and written.path is not None
    assert written.path.name == f"laptop-{laptop_id.hex[:8]}.wpsave"
    export_own(folder, desk.store, desk.paths)  # the desktop's own file from before is there too
    before_merge = (history_of(desk.store), figures(desk.store), files_of(desk.paths))

    # Home again: the desktop starts and is offered the laptop's file.
    clock.advance(hours=2)
    plan = plan_offers(folder, desk.store, desk.paths)
    assert not plan.problems and not plan.remembered
    (offer,) = plan.offers
    assert offer.manifest is not None and offer.manifest.device.name == "Laptop"
    adds = {s.name: (s.adds.events, s.adds.solved) for s in offer.sets}
    assert adds["Travel"] == (4, 1) and adds["Tactics"][1] == 2 and adds["Scandinavian"][1] == 1
    files = {change.name: change.action for change in offer.files}
    assert files["Travel.wpset"] is MergeAction.ADD
    assert files["Hotel blitz.pgn"] is MergeAction.ADD
    assert files["Tactics.wpset"] is MergeAction.SAME
    assert offer.stats.attempts_added == 1  # the laptop's endgame attempt
    assert not offer.tombstones and not offer.left_out and not offer.notes
    merged = merge_from(offer.path, desk.store, desk.paths)
    assert merged.merged and not merged.problems
    assert merged.backup is not None and merged.backup.name.startswith("before-merge-")
    assert desk.store.merged(laptop_id) == offer.manifest.created_ms
    assert not plan_offers(folder, desk.store, desk.paths).offers  # nothing new any more
    assert settings_of(desk.paths) == before_merge_settings(desk)  # settings not asked for

    # The laptop merges the desktop's export by hand (Merge from another device…).
    clock.advance(minutes=10)
    back = export_to(tmp_path / "USB" / "desk-home.wpsave", desk.store, desk.paths)
    assert back.path is not None
    by_hand = preview_merge(back.path, laptop.store, laptop.paths)
    assert by_hand.ok and not by_hand.nothing_new
    assert {s.name: s.adds.solved for s in by_hand.sets if s.adds.events} == {"Tactics": 1}
    assert merge_from(back.path, laptop.store, laptop.paths).merged

    # Both computers now agree on everything.
    assert history_of(desk.store) == history_of(laptop.store)
    assert figures(desk.store) == figures(laptop.store)
    assert files_of(desk.paths) == files_of(laptop.paths)
    tactics = queries.puzzle_stats(desk.store, TACTICS, 1)
    assert [tactics[i].solved for i in range(3)] == [True, True, True]
    assert tactics[2].wrong_attempts == 2  # the laptop's wrong move and hint on puzzle 2
    assert not tactics[2].first_try  # though the desktop solved it first try
    assert desk.store.active_cycle(TACTICS) == 2
    assert len(desk.store.endgame_attempts()) == 3  # two on the desktop, one on the laptop
    assert merge_from(back.path, laptop.store, laptop.paths).preview.nothing_new

    # Undo on the desktop: back to before the merge; then it is offered and merged again.
    after = (history_of(desk.store), figures(desk.store))
    undo_preview = preview_undo(desk.store, desk.paths)
    assert undo_preview.ok and undo_preview.undo_of is not None
    assert undo_preview.undo_of.kind is BackupKind.MERGE
    clock.advance(minutes=1)
    undone = undo(desk.store, desk.paths)
    assert undone.restored and not undone.problems
    assert history_of(desk.store) == before_merge[0]
    assert figures(desk.store) == before_merge[1]
    assert undo_target(desk.paths.backups_dir) is None  # the newest is the before-undo one
    kinds = [b.kind for b in automatic_backups(desk.paths.backups_dir)]
    assert kinds == [BackupKind.UNDO, BackupKind.MERGE]
    clock.advance(minutes=1)
    (again,) = plan_offers(folder, desk.store, desk.paths).offers  # its events are gone again
    assert merge_from(again.path, desk.store, desk.paths).merged
    assert history_of(desk.store) == history_of(laptop.store) == after[0]
    assert figures(desk.store) == after[1]

    # The stick pulled out: reported, never created.
    folder_files = sorted(p.name for p in folder.iterdir())
    assert folder_files == [f"desk-{desk.store.device_id.hex[:8]}.wpsave", written.path.name]
    gone = tmp_path / "Dropbox" / "Unplugged"
    failed = export_own(gone, desk.store, desk.paths)
    assert not failed.ok and [p.kind for p in failed.problems] == [ProblemKind.FOLDER_MISSING]
    looked = plan_offers(gone, desk.store, desk.paths)
    assert [p.kind for p in looked.problems] == [ProblemKind.FOLDER_MISSING]
    assert not gone.exists()
    for device in (desk, laptop):
        device.store.close()


def before_merge_settings(desk: Device) -> dict[str, object]:
    """The desktop's settings as it wrote them (the merge did not take the laptop's)."""
    document = settings_of(desk.paths)
    assert document["rollover_hour"] == 3
    return document


def test_the_laptops_file_is_read_whole_before_it_is_offered(
    tmp_path: Path, clock: ManualClock
) -> None:
    """A file half-synced by the cloud drive is skipped and listed, not offered (§16.14)."""
    folder = tmp_path / "Dropbox"
    folder.mkdir()
    desk = Device(tmp_path / "desk", "Desk", clock)
    laptop = Device(tmp_path / "laptop", "Laptop", clock)
    laptop.add(a_set(TACTICS, "Tactics"), laptop.paths.sets_dir)
    laptop.manager.start_run(TACTICS, Plan(HalvingStrategy(), laptop.manager.today()))
    laptop.solve(TACTICS, 0)
    written = export_own(folder, laptop.store, laptop.paths)
    assert written.path is not None
    whole = written.path.read_bytes()
    written.path.write_bytes(whole[: len(whole) // 2])
    found = scan(folder, desk.store)
    assert not found.files and [p.kind for p in found.problems] == [ProblemKind.DAMAGED]
    assert not plan_offers(folder, desk.store, desk.paths).offers
    written.path.write_bytes(whole)  # the sync finished
    (offer,) = plan_offers(folder, desk.store, desk.paths).offers
    assert read(offer.path).manifest.device.name == "Laptop"
    for device in (desk, laptop):
        device.store.close()
