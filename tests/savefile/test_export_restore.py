"""Export, restore preview, restore and undo: SPEC §16.8 to §16.11 and §16.13. Every device is
an `AppPaths.under(tmp_path / name)` root with its own database (docs/sync/DESIGN.md §15)."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import uuid
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.openings.folders import OpeningFolder, Pin, openings_to_json
from chess_trainer.savefile import (
    AUTOMATIC_BACKUPS_KEPT,
    BackupKind,
    Device,
    FileAction,
    KnownSetRecord,
    OpeningsAction,
    ProblemKind,
    SaveFile,
    automatic_backups,
    default_name,
    encode,
    export_to,
    preview_restore,
    preview_undo,
    read,
    restore_from,
    undo,
    undo_target,
)
from chess_trainer.savefile import format as fmt
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, write_set
from chess_trainer.settings import (
    DEVICE_LOCAL_SETTINGS,
    SYNCED_SETTINGS,
    AppPaths,
    Settings,
    settings_to_json,
    synced_settings,
    with_device_local,
)
from chess_trainer.stats.report import build_report
from chess_trainer.storage import (
    SCHEMA_VERSION,
    ArchiveReason,
    AttemptResult,
    EventStore,
    EventType,
    History,
    MistakeKind,
    MistakeMode,
    Mode,
    Outcome,
    Reason,
    Target,
    queries,
    read_bundled_default,
    sync_meta,
)
from chess_trainer.storage.db import backup_stamp

LOCAL = timezone(timedelta(hours=2))
HALVING = {"kind": "halving"}
REPORT_ID = "6f9c2d0e-1b2a-4c3d-8e4f-5a6b7c8d9e0f"
FOLDER_ID = uuid.UUID("0b0b0b0b-0000-4000-8000-000000000001")
WON = AttemptResult(
    position_id=bytes(range(16)),
    target=Target.WIN,
    orientation=1,
    seed=42,
    mode=Mode.NORMAL,
    outcome=Outcome.SUCCESS,
    reason=Reason.CHANCE,
    position_rating=1250,
    user_rating=1000,
    user_moves=8,
    duration_ms=30_000,
    threshold=85,
)
"""A rated endgame attempt (SPEC §12.10)."""
PRACTICE = AttemptResult(
    position_id=bytes(range(16, 32)),
    target=Target.DRAW,
    orientation=2,
    seed=7,
    mode=Mode.PRACTICE,
    outcome=Outcome.FAILURE,
    reason=Reason.MISTAKE,
    position_rating=1800,
    user_rating=1400,
    user_moves=5,
    duration_ms=50_000,
    threshold=80,
)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 3, 9, 30, tzinfo=LOCAL))


@dataclass
class DeviceRoot:
    """One installation: its folders and its store."""

    paths: AppPaths
    store: EventStore

    @property
    def db(self) -> sqlite3.Connection:
        return self.store._conn


@pytest.fixture
def devices(tmp_path: Path, clock: ManualClock) -> Iterator[dict[str, DeviceRoot]]:
    opened: dict[str, DeviceRoot] = {}

    def device(name: str) -> DeviceRoot:
        paths = AppPaths.under(tmp_path / name)
        paths.create()
        root = DeviceRoot(paths, EventStore.open(paths.database, clock))
        root.store.device_name = name.title()
        opened[name] = root
        return root

    for name in ("desk", "laptop"):
        device(name)
    yield opened
    for root in opened.values():
        root.store.close()


def puzzle(fen: str, setup: str, *solution: str) -> Puzzle:
    from chess_trainer import chesscore

    return Puzzle(
        chesscore.Board(fen),
        chesscore.Move.from_uci(setup),
        tuple(chesscore.Move.from_uci(m) for m in solution),
        1500,
    )


def a_set(set_id: uuid.UUID, name: str) -> PuzzleSet:
    start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    return PuzzleSet(
        set_id=set_id,
        name=name,
        tiers=("Easy",),
        sections=(Section("Easy 1", 0, 3),),
        puzzles=(
            puzzle(start, "e2e4", "d7d5", "e4d5", "d8d5"),
            puzzle(after_e4, "e7e5", "g1f3", "b8c6", "f1b5"),
            puzzle(start, "d2d4", "g8f6"),
        ),
    )


SET_A = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000a1")
SET_B = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000b2")


def register(root: DeviceRoot, pset: PuzzleSet, folder: Path) -> None:
    """Write the set's file into `folder` and register it, as a library scan would."""
    from chess_trainer.setfile import content_digest

    payload = write_set(folder / f"{pset.name}.wpset", pset)
    root.store.register_set(
        pset.set_id, content_digest(payload), pset.name, len(pset.puzzles), lines=pset.puzzles
    )


def solve(
    root: DeviceRoot, clock: ManualClock, set_id: uuid.UUID, index: int, *, wrong: bool
) -> None:
    store = root.store
    shown = store.record_puzzle_shown(set_id, index)
    clock.advance(seconds=7)
    if wrong:
        store.record_move(shown.id, 0, "a2a3", False)
        store.record_move(shown.id, 0, "a2a3", False, hint=2)
        clock.advance(seconds=3)
    store.record_move(shown.id, 0, "h2h3", True, solves=True)
    clock.advance(minutes=1)


def train(root: DeviceRoot, clock: ManualClock) -> None:
    """Two sets: one with a finished and an active cycle over two days, one with an archived
    run and a new one; schedule changes, a goal, presentations of openings, endgames."""
    store = root.store
    register(root, a_set(SET_A, "Tactics"), root.paths.sets_dir)
    register(root, a_set(SET_B, "Openers"), root.paths.openings_dir)
    store.record_cycle_started(SET_A, 1, HALVING)
    for index in range(3):
        solve(root, clock, SET_A, index, wrong=index == 1)
    store.record_goal_reached(SET_A, 3, 3)
    clock.advance(days=1)
    store.record_cycle_started(SET_A, 2, HALVING)
    store.record_schedule_changed(SET_A, HALVING)
    solve(root, clock, SET_A, 2, wrong=False)
    shown = store.record_puzzle_shown(SET_A, 0)  # left unfinished
    store.record_move(shown.id, 0, "b2b3", False)

    store.record_cycle_started(SET_B, 1, HALVING)
    learn = store.record_puzzle_shown(SET_B, 1, data={"mode": "learn"})
    store.record_move(learn.id, 0, "g1f3", True, solves=True)
    store.record_run_archived(SET_B, ArchiveReason.DELETED)
    clock.advance(hours=2)
    store.record_cycle_started(SET_B, 1, HALVING)
    practice = store.record_puzzle_shown(SET_B, 0, data={"mode": "practice"})
    store.record_move(practice.id, 0, "d7d5", True, solves=True)

    store.record_endgame_attempt(WON)
    clock.advance(minutes=5)
    store.record_endgame_attempt(PRACTICE)
    clock.advance(minutes=1)
    store.record_mistake(MistakeKind.MISSED, SET_A, 1, MistakeMode.FREE_PLAY)
    store.clear_mistakes(SET_B)
    clock.advance(minutes=1)


def write_files(paths: AppPaths, *, tag: str = "") -> None:
    """The user's files of SPEC §16.5, plus files a save never takes."""
    (paths.analysis_dir / "Game one.pgn").write_text(f"1. e4 e5 *{tag}\n", encoding="utf-8")
    (paths.analysis_dir / ".autosave.pgn").write_text("1. d4 *\n", encoding="utf-8")
    (paths.analysis_dir / "notes.txt").write_text("not a pgn\n", encoding="utf-8")
    icons = paths.openings_dir / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    (icons / f"{FOLDER_ID}.png").write_bytes(b"\x89PNG icon" + tag.encode())
    reports = paths.player_eval_reports_dir
    reports.mkdir(parents=True, exist_ok=True)
    (reports / f"{REPORT_ID}.json").write_text(f'{{"report": "{tag}"}}', encoding="utf-8")
    document = openings_to_json(
        [OpeningFolder(FOLDER_ID, "Main", (SET_B,))], [Pin.folder(FOLDER_ID), Pin.opening(SET_B)]
    )
    path = paths.openings_dir / "openings.json"
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    os.utime(path, ns=(1_700_000_000_123_000_000, 1_700_000_000_123_000_000))


def write_settings(paths: AppPaths, document: dict[str, object]) -> None:
    paths.settings_file.parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file.write_text(json.dumps(document), encoding="utf-8")


def settings_of(paths: AppPaths) -> dict[str, object]:
    document = json.loads(paths.settings_file.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


DESK_SETTINGS: dict[str, object] = {
    "schema_version": 1,
    "piece_set": "cburnett",
    "rollover_hour": 3,
    "language": "de",
    "language_picker_shown": True,
    "window": {"geometry": "desk"},
    "transfer": {"folder": "/desk/sync", "export_on_quit": True},
    "player_eval": {
        "players": [{"platform": "lichess", "username": "Me", "platform_id": "me"}],
        "engine_depth": 18,
        "engine_path": "/desk/stockfish",
        "engine_count": 4,
    },
    "user_agent": {"username": "me", "email": "me@example.com"},
    "future_key": {"kept": [1, 2]},
}
LAPTOP_SETTINGS: dict[str, object] = {
    "schema_version": 1,
    "rollover_hour": 6,
    "language_picker_shown": False,
    "window": {"geometry": "laptop"},
    "player_eval": {"engine_threads": 2, "engine_depth": 10},
}


def figures(store: EventStore) -> dict[str, object]:
    """Every derived figure of the stats view for every set, and the endgame view."""
    out: dict[str, object] = {"endgames": store.endgame_attempts()}
    for set_id in sorted(store.sets_with_runs()):
        known = store.require_set(set_id)
        runs = queries.runs(store, set_id)
        out[str(set_id)] = (
            known,
            runs,
            queries.cycles(store, set_id),
            queries.cycle_summaries(store, set_id),
            queries.puzzle_histories(store, set_id),
            queries.daily_progress(store, set_id),
            [build_report(store, known, run=run.number) for run in runs],
            store.active_cycle(set_id),
        )
    return out


def files_of(paths: AppPaths) -> dict[str, bytes]:
    """Every file under the data folder but the database and backups, by relative path."""
    found = {}
    for path in paths.data_dir.rglob("*"):
        relative = path.relative_to(paths.data_dir).as_posix()
        if path.is_file() and not relative.startswith(("trainer.sqlite3", "backups/")):
            data = path.read_bytes()
            if relative == "openings/openings.json":  # written from the parsed document
                data = json.dumps(json.loads(data), sort_keys=True).encode()
            found[relative] = data
    return found


def contents(history: History) -> object:
    """The history without local ids: what a restore must keep."""
    events = [(replace(e.event, id=0, shown_id=None), e.shown_seq) for e in history.events]
    return (
        events,
        history.known_sets,
        history.tombstones,
        history.endgame_attempts,
        history.mistakes,
    )


@pytest.fixture
def desk(devices: dict[str, DeviceRoot], clock: ManualClock) -> DeviceRoot:
    root = devices["desk"]
    train(root, clock)
    write_files(root.paths, tag="desk")
    write_settings(root.paths, DESK_SETTINGS)
    return root


@pytest.fixture
def laptop(devices: dict[str, DeviceRoot]) -> DeviceRoot:
    root = devices["laptop"]
    write_settings(root.paths, LAPTOP_SETTINGS)
    return root


@pytest.fixture
def saved(desk: DeviceRoot, tmp_path: Path) -> Path:
    result = export_to(tmp_path / "desk.wpsave", desk.store, desk.paths)
    assert result.ok and not result.problems, result.problems
    assert result.path is not None
    return result.path


# --- settings key lists -----------------------------------------------------------------------


def test_every_setting_is_synced_or_device_local() -> None:
    written = set(settings_to_json(Settings())) | {"window", "transfer"}
    assert written <= SYNCED_SETTINGS | DEVICE_LOCAL_SETTINGS
    assert not SYNCED_SETTINGS & DEVICE_LOCAL_SETTINGS


def test_synced_and_device_local_settings_combine() -> None:
    synced = synced_settings(DESK_SETTINGS)
    assert synced == {k: v for k, v in DESK_SETTINGS.items() if k not in DEVICE_LOCAL_SETTINGS} | {
        "player_eval": {
            "players": [{"platform": "lichess", "username": "Me", "platform_id": "me"}],
            "engine_depth": 18,
        }
    }
    combined = with_device_local(synced, LAPTOP_SETTINGS)
    assert combined["window"] == {"geometry": "laptop"}
    assert combined["language_picker_shown"] is False
    assert "transfer" not in combined
    assert combined["player_eval"] == {
        "players": [{"platform": "lichess", "username": "Me", "platform_id": "me"}],
        "engine_depth": 18,
        "engine_threads": 2,
    }
    assert with_device_local(synced, "not an object") == synced
    assert synced_settings([1, 2]) == {}


# --- export ---------------------------------------------------------------------------------


def test_the_default_name() -> None:
    from datetime import date

    assert default_name("Desk", date(2026, 11, 3)) == "Chess Trainer Desk 2026-11-03.wpsave"
    assert (
        default_name('Ben\'s "PC": a/b\\c|d?e*<f>', date(2026, 1, 9))
        == "Chess Trainer Ben's _PC__ a_b_c_d_e__f_ 2026-01-09.wpsave"
    )


def test_an_export_holds_the_device(desk: DeviceRoot, saved: Path, clock: ManualClock) -> None:
    save = read(saved)
    manifest = save.manifest
    assert manifest.device == Device(desk.store.device_id, "Desk")
    assert manifest.created_ms == clock.now().ts_ms
    assert manifest.utc_offset_s == 7200
    assert manifest.schema_version == SCHEMA_VERSION
    snapshot = desk.store.snapshot()
    assert manifest.counts.events == len(snapshot.history.events)
    assert manifest.max_seq == {desk.store.device_id: snapshot.next_seq - 1}
    assert [e.origin_seq for e in save.events] == [
        e.event.origin_seq for e in snapshot.history.events
    ]
    assert [r.origin for r in save.endgame_attempts] == [desk.store.device_id] * 2
    assert manifest.counts.endgame_attempts == 2
    assert [r.attempt for r in save.endgame_attempts] == desk.store.endgame_attempts()
    assert [r.mistake for r in save.mistakes] == desk.store.mistakes()
    assert manifest.counts.mistakes == 2
    assert {f.member for f in save.files} == {
        "files/analysis/Game one.pgn",
        f"files/opening_icons/{FOLDER_ID}.png",
        "files/openings/Openers.wpset",
        f"files/reports/{REPORT_ID}.json",
        "files/sets/Tactics.wpset",
    }
    assert save.settings.values == synced_settings(DESK_SETTINGS)
    assert save.openings is not None
    assert save.openings.modified_ms == 1_700_000_000_123
    # nothing else written beside it
    assert sorted(p.name for p in saved.parent.iterdir() if p.suffix == ".tmp") == []


def test_an_export_reports_files_it_leaves_out(desk: DeviceRoot, tmp_path: Path) -> None:
    sets = desk.paths.sets_dir
    (sets / "CON.wpset").write_bytes(b"windows device name")
    (sets / "bad?.wpset").write_bytes(b"not portable")
    (sets / "tactics.WPSET").write_bytes(b"the same name as Tactics.wpset, after it")
    (sets / "readme.txt").write_bytes(b"not a set: never taken, never reported")
    (sets / "broken.wpset").write_bytes(b"does not decode, taken anyway")
    (sets / "folder.wpset").mkdir()
    (desk.paths.openings_dir / "openings.json").write_text("{not json", encoding="utf-8")
    result = export_to(tmp_path / "out.wpsave", desk.store, desk.paths)
    assert result.ok and result.manifest is not None
    left_out = {(p.kind, p.path.name if p.path else None) for p in result.problems}
    assert left_out == {
        (ProblemKind.FILE_LEFT_OUT, "CON.wpset"),
        (ProblemKind.FILE_LEFT_OUT, "bad?.wpset"),
        (ProblemKind.FILE_LEFT_OUT, "tactics.WPSET"),
        (ProblemKind.OPENINGS_LEFT_OUT, "openings.json"),
    }
    names = {name for name in result.manifest.members if name.startswith("files/sets/")}
    assert names == {"files/sets/Tactics.wpset", "files/sets/broken.wpset"}
    assert "openings.json" not in result.manifest.members


def test_a_failed_export_leaves_the_destination(
    desk: DeviceRoot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "keep.wpsave"
    destination.write_bytes(b"the previous file")

    def broken(path: Path) -> fmt.Manifest:
        raise fmt.MemberMismatchError("SHA-256 does not match", member="events.jsonl.zst")

    monkeypatch.setattr(fmt, "verify", broken)
    result = export_to(destination, desk.store, desk.paths)
    assert not result.ok
    assert [p.kind for p in result.problems] == [ProblemKind.NOT_WRITTEN]
    assert destination.read_bytes() == b"the previous file"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []

    missing = export_to(tmp_path / "no such folder" / "x.wpsave", desk.store, desk.paths)
    assert [p.kind for p in missing.problems] == [ProblemKind.CANNOT_ACCESS]


def test_settings_with_a_byte_order_mark_are_kept(
    desk: DeviceRoot, laptop: DeviceRoot, tmp_path: Path
) -> None:
    """A BOM (some editors write one) neither drops the settings from an export nor the device's
    own settings in a restore (§9.1)."""
    for root, document in ((desk, DESK_SETTINGS), (laptop, LAPTOP_SETTINGS)):
        root.paths.settings_file.write_bytes(b"\xef\xbb\xbf" + json.dumps(document).encode())
    exported = export_to(tmp_path / "bom.wpsave", desk.store, desk.paths)
    assert exported.ok and exported.path is not None
    assert read(exported.path).settings.values == synced_settings(DESK_SETTINGS)

    assert restore_from(exported.path, laptop.store, laptop.paths).restored
    settings = settings_of(laptop.paths)
    for key in DEVICE_LOCAL_SETTINGS:
        assert settings.get(key) == LAPTOP_SETTINGS.get(key)


# --- restore --------------------------------------------------------------------------------


def test_restore_into_a_fresh_device(
    desk: DeviceRoot, laptop: DeviceRoot, saved: Path, clock: ManualClock
) -> None:
    laptop_id = laptop.store.device_id
    preview = preview_restore(saved, laptop.store, laptop.paths)
    assert preview.ok and not preview.this_device and preview.missing == 0
    assert {f.action for f in preview.files} == {FileAction.ADD}
    assert preview.openings is OpeningsAction.WRITE

    result = restore_from(saved, laptop.store, laptop.paths)
    assert result.restored and not result.problems, result.problems
    assert result.backup is not None and result.backup.parent == laptop.paths.backups_dir

    assert figures(laptop.store) == figures(desk.store)
    assert contents(laptop.store.snapshot().history) == contents(desk.store.snapshot().history)
    desk_files = files_of(desk.paths)
    assert files_of(laptop.paths) == {
        k: v for k, v in desk_files.items() if not k.startswith("analysis/.") and "notes" not in k
    }
    for root in (desk, laptop):
        opening_doc = root.paths.openings_dir / "openings.json"
        assert opening_doc.stat().st_mtime_ns // 1_000_000 == 1_700_000_000_123

    settings = settings_of(laptop.paths)
    assert synced_settings(settings) == synced_settings(DESK_SETTINGS)
    for key in DEVICE_LOCAL_SETTINGS:
        assert settings.get(key) == LAPTOP_SETTINGS.get(key)
    assert settings["player_eval"] == {
        "players": [{"platform": "lichess", "username": "Me", "platform_id": "me"}],
        "engine_depth": 18,
        "engine_threads": 2,
    }

    # the laptop stays itself: its id, its name, its own numbering
    assert laptop.store.device_id == laptop_id
    assert laptop.store.device_name == "Laptop"
    clock.advance(minutes=1)
    shown = laptop.store.record_puzzle_shown(SET_A, 1)
    assert (shown.origin, shown.origin_seq) == (laptop_id, 1)
    assert shown.ord > max(e.event.ord for e in desk.store.snapshot().history.events)
    attempt = laptop.store.record_endgame_attempt(WON)
    assert (attempt.origin, attempt.origin_seq) == (laptop_id, 2)  # the same counter
    rows = [a.origin for a in laptop.store.endgame_attempts()]
    assert rows == [desk.store.device_id] * 2 + [laptop_id]


def test_next_seq_never_decreases(
    desk: DeviceRoot, laptop: DeviceRoot, saved: Path, clock: ManualClock
) -> None:
    store = laptop.store
    store.register_set(SET_A, bytes(32), "Old tactics", 3)
    store.record_cycle_started(SET_A, 1, HALVING)
    for _ in range(5):
        store.record_puzzle_shown(SET_A, 0)
    before = sync_meta.next_seq(laptop.db)
    assert restore_from(saved, store, laptop.paths).restored
    assert sync_meta.next_seq(laptop.db) == before == 7
    assert store.record_puzzle_shown(SET_A, 2).origin_seq == 7


def test_the_preview_counts(
    desk: DeviceRoot, laptop: DeviceRoot, saved: Path, clock: ManualClock
) -> None:
    store = laptop.store
    register(laptop, a_set(SET_A, "Tactics"), laptop.paths.sets_dir)
    store.record_cycle_started(SET_A, 1, HALVING)
    solve(laptop, clock, SET_A, 0, wrong=True)  # shown, 2 wrong, the move, solved
    (laptop.paths.analysis_dir / "game ONE.pgn").write_text("local version\n", encoding="utf-8")
    (laptop.paths.analysis_dir / "mine.pgn").write_text("kept\n", encoding="utf-8")

    store.record_endgame_attempt(WON)  # not in the file: removed
    store.clear_mistakes(None)  # likewise

    preview = preview_restore(saved, store, laptop.paths)
    assert preview.ok and preview.manifest is not None
    assert preview.manifest.device.name == "Desk"
    assert preview.missing == 6  # with the cycle_started
    attempts = preview.attempts
    assert (attempts.in_file, attempts.here, attempts.missing) == (2, 1, 1)
    mistakes = preview.mistakes
    assert (mistakes.in_file, mistakes.here, mistakes.missing) == (2, 1, 1)
    by_set = {s.set_id: s for s in preview.sets}
    desk_counts = {s: (c.events, c.solved) for s, c in preview.manifest.sets.items()}
    tactics = by_set[SET_A]
    assert tactics.name == "Tactics"
    assert (tactics.in_file.events, tactics.in_file.solved) == desk_counts[SET_A]
    assert (tactics.here.events, tactics.here.solved, tactics.missing) == (6, 1, 6)
    assert (by_set[SET_B].here.events, by_set[SET_B].missing) == (0, 0)
    actions = {(f.kind.folder, f.path.name): f.action for f in preview.files}
    assert actions[("analysis", "game ONE.pgn")] is FileAction.REPLACE  # the local spelling
    assert actions[("sets", "Tactics.wpset")] is FileAction.SAME  # the same bytes
    assert actions[("openings", "Openers.wpset")] is FileAction.ADD

    result = restore_from(saved, store, laptop.paths)
    assert result.restored
    analysis = laptop.paths.analysis_dir
    assert sorted(p.name for p in analysis.iterdir()) == ["game ONE.pgn", "mine.pgn"]
    assert (analysis / "game ONE.pgn").read_text(encoding="utf-8") == "1. e4 e5 *desk\n"

    # on the device that wrote it: nothing missing, until it trains on
    own = preview_restore(saved, desk.store, desk.paths)
    assert own.ok and own.this_device and own.missing == 0 and own.attempts.missing == 0
    assert (own.mistakes.in_file, own.mistakes.here, own.mistakes.missing) == (2, 2, 0)
    assert store.endgame_attempts() == desk.store.endgame_attempts()  # replaced by the file's
    assert store.mistakes() == desk.store.mistakes()
    desk.store.record_puzzle_shown(SET_A, 1)
    assert preview_restore(saved, desk.store, desk.paths).missing == 1


def rewrite_manifest(data: bytes, **changes: object) -> bytes:
    """The save file with manifest keys changed (its digests then no longer hold)."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            content = source.read(info)
            if info.filename == "manifest.json":
                manifest = json.loads(content) | changes
                content = fmt.canonical_json(manifest)
            target.writestr(info, content)
    return out.getvalue()


def assert_unchanged(root: DeviceRoot, before: object, files: dict[str, bytes]) -> None:
    assert contents(root.store.snapshot().history) == before
    assert files_of(root.paths) == files
    assert not root.paths.backups_dir.exists()


@pytest.mark.parametrize(
    ("changes", "app_version"),
    [({"format": 5}, "2.0.0"), ({"schema_version": 99}, "0.11.0")],
)
def test_a_newer_file_is_refused(
    laptop: DeviceRoot,
    saved: Path,
    tmp_path: Path,
    changes: dict[str, object],
    app_version: str,
) -> None:
    newer = tmp_path / "newer.wpsave"
    newer.write_bytes(rewrite_manifest(saved.read_bytes(), **changes, app_version=app_version))
    before, files = contents(laptop.store.snapshot().history), files_of(laptop.paths)
    preview = preview_restore(newer, laptop.store, laptop.paths)
    assert preview.refusal is not None
    assert preview.refusal.kind is ProblemKind.NEWER_VERSION
    assert preview.refusal.app_version == app_version
    result = restore_from(newer, laptop.store, laptop.paths)
    assert not result.restored and result.backup is None
    assert [p.kind for p in result.problems] == [ProblemKind.NEWER_VERSION]
    assert_unchanged(laptop, before, files)


def test_a_newer_bundled_set_is_refused(laptop: DeviceRoot, tmp_path: Path) -> None:
    from chess_trainer.setfile import decode_payload, decompress

    bundled = decode_payload(decompress(read_bundled_default()))
    newer = KnownSetRecord(bundled.set_id, b"\x01" * 32, bundled.name, 2000, 0, b"\x02" * 32)
    save = SaveFile.build(
        app_version="0.13.0",
        created_ms=1,
        utc_offset_s=0,
        device=Device(uuid.UUID(int=1), "Elsewhere"),
        known_sets=[newer],
    )
    path = tmp_path / "bundled.wpsave"
    path.write_bytes(encode(save))
    preview = preview_restore(path, laptop.store, laptop.paths)
    assert preview.refusal is not None
    assert preview.refusal.kind is ProblemKind.NEWER_VERSION
    assert preview.refusal.app_version == "0.13.0"

    # the same version as this app's copy (or one it keeps) is restored
    from chess_trainer.setfile import content_digest

    same = replace(newer, digest=content_digest(decompress(read_bundled_default())))
    path.write_bytes(encode(replace_known(save, same)))
    assert preview_restore(path, laptop.store, laptop.paths).ok


def replace_known(save: SaveFile, known: KnownSetRecord) -> SaveFile:
    m = save.manifest
    return SaveFile.build(
        app_version=m.app_version,
        created_ms=m.created_ms,
        utc_offset_s=m.utc_offset_s,
        device=m.device,
        known_sets=[known],
    )


def copy_database(source: DeviceRoot, target: AppPaths, clock: ManualClock) -> EventStore:
    """`target` with a hand-made copy of `source`'s database: the same identity."""
    target.create()
    copy = sqlite3.connect(target.database)
    source.db.backup(copy)
    copy.close()
    return EventStore.open(target.database, clock)


def test_a_copied_database_is_refused(desk: DeviceRoot, tmp_path: Path, clock: ManualClock) -> None:
    twin_paths = AppPaths.under(tmp_path / "twin")
    with copy_database(desk, twin_paths, clock) as twin:
        assert twin.device_id == desk.store.device_id
        twin.record_puzzle_shown(SET_A, 1)  # numbered beyond what the desk has
        ahead = export_to(tmp_path / "twin.wpsave", twin, twin_paths)
        assert ahead.path is not None
    before, files = contents(desk.store.snapshot().history), files_of(desk.paths)
    refusal = preview_restore(ahead.path, desk.store, desk.paths).refusal
    assert refusal is not None and refusal.kind is ProblemKind.COPIED_DATA
    assert_unchanged(desk, before, files)

    # an endgame attempt numbered beyond what the desk has: refused as well
    with copy_database(desk, twin_paths, clock) as twin:
        twin.record_endgame_attempt(WON)
        attempt_ahead = export_to(tmp_path / "twin-attempt.wpsave", twin, twin_paths)
        assert attempt_ahead.path is not None
    refusal = preview_restore(attempt_ahead.path, desk.store, desk.paths).refusal
    assert refusal is not None and refusal.kind is ProblemKind.COPIED_DATA
    assert_unchanged(desk, before, files)

    # a mistake row numbered beyond what the desk has: refused as well
    with copy_database(desk, twin_paths, clock) as twin:
        twin.clear_mistakes(None)
        mistake_ahead = export_to(tmp_path / "twin-mistake.wpsave", twin, twin_paths)
        assert mistake_ahead.path is not None
    refusal = preview_restore(mistake_ahead.path, desk.store, desk.paths).refusal
    assert refusal is not None and refusal.kind is ProblemKind.COPIED_DATA
    assert_unchanged(desk, before, files)

    # both number the same event differently: refused as well
    clock.advance(minutes=1)
    desk.store.record_puzzle_shown(SET_A, 0)
    result = restore_from(ahead.path, desk.store, desk.paths)
    assert not result.restored and result.backup is None
    assert [p.kind for p in result.problems] == [ProblemKind.COPIED_DATA]


@pytest.mark.parametrize("damage", ["truncated", "flipped", "garbage", "missing"])
def test_a_damaged_file_changes_nothing(
    laptop: DeviceRoot, saved: Path, tmp_path: Path, damage: str, clock: ManualClock
) -> None:
    register(laptop, a_set(SET_A, "Tactics"), laptop.paths.sets_dir)
    laptop.store.record_cycle_started(SET_A, 1, HALVING)
    data = saved.read_bytes()
    target = tmp_path / "damaged.wpsave"
    if damage == "truncated":
        target.write_bytes(data[: len(data) // 2])
    elif damage == "flipped":
        at = len(data) // 2
        target.write_bytes(data[:at] + bytes([data[at] ^ 0xFF]) + data[at + 1 :])
    elif damage == "garbage":
        target.write_bytes(b"PK\x03\x04 not really a zip")
    before, files = contents(laptop.store.snapshot().history), files_of(laptop.paths)
    settings = settings_of(laptop.paths)
    result = restore_from(target, laptop.store, laptop.paths)
    assert not result.restored and result.backup is None
    expected = ProblemKind.CANNOT_ACCESS if damage == "missing" else ProblemKind.DAMAGED
    assert [p.kind for p in result.problems] == [expected]
    assert result.preview.refusal == result.problems[0]
    assert_unchanged(laptop, before, files)
    assert settings_of(laptop.paths) == settings


def test_restoring_twice_is_stable(laptop: DeviceRoot, saved: Path, clock: ManualClock) -> None:
    assert restore_from(saved, laptop.store, laptop.paths).restored
    first = (laptop.store.snapshot(), files_of(laptop.paths), settings_of(laptop.paths))
    clock.advance(seconds=1)
    again = restore_from(saved, laptop.store, laptop.paths)
    assert again.restored
    assert again.preview.missing == 0
    assert {f.action for f in again.preview.files} == {FileAction.SAME}
    assert (laptop.store.snapshot(), files_of(laptop.paths), settings_of(laptop.paths)) == first


def test_events_covered_by_the_files_tombstones_are_left_out(
    laptop: DeviceRoot, tmp_path: Path
) -> None:
    origin = uuid.UUID(int=0xD0)
    known = KnownSetRecord(SET_A, b"\x03" * 32, "Tactics", 3, 0)
    start = {"program_cycle": 1, "strategy": HALVING}

    events = [
        fmt.EventRecord(origin, 1, 100, EventType.CYCLE_STARTED, 100, 0, SET_A, 1, data=start),
        fmt.EventRecord(origin, 2, 110, EventType.PUZZLE_SHOWN, 110, 0, SET_A, 1, puzzle_index=0),
        fmt.EventRecord(
            origin,
            4,
            200,
            EventType.MOVE_ATTEMPTED,
            200,
            0,
            SET_A,
            1,
            puzzle_index=0,
            shown_seq=2,
            ply=0,
            move_uci="e2e4",
            correct=False,
        ),
        fmt.EventRecord(
            origin,
            5,
            300,
            EventType.CYCLE_STARTED,
            300,
            0,
            SET_A,
            2,
            data={"program_cycle": 2, "strategy": HALVING},
        ),
    ]
    tombstones = [fmt.TombstoneRecord(origin, 3, 150, fmt.TombstoneKind.DELETE_RUN, SET_A, (1,))]
    save = SaveFile.build(
        app_version="0.11.0",
        created_ms=400,
        utc_offset_s=0,
        device=Device(origin, "Crafted"),
        events=events,
        known_sets=[known],
        tombstones=tombstones,
    )
    path = tmp_path / "crafted.wpsave"
    path.write_bytes(encode(save))
    preview = preview_restore(path, laptop.store, laptop.paths)
    assert preview.ok and preview.left_out == 3  # the run's events, and the move with them
    assert restore_from(path, laptop.store, laptop.paths).restored
    history = laptop.store.snapshot().history
    assert [e.event.origin_seq for e in history.events] == [5]
    assert [t.origin_seq for t in history.tombstones] == [3]


def test_the_openings_file_is_kept_when_not_loaded(laptop: DeviceRoot, saved: Path) -> None:
    local = laptop.paths.openings_dir / "openings.json"
    local.write_text("{damaged", encoding="utf-8")
    preview = preview_restore(saved, laptop.store, laptop.paths)
    assert preview.openings is OpeningsAction.KEEP_NOT_LOADED
    assert [n.kind for n in preview.notes] == [ProblemKind.OPENINGS_KEPT]
    result = restore_from(saved, laptop.store, laptop.paths)
    assert result.restored
    # the backup leaves the damaged file out, the restore leaves it as it is
    kinds = [p.kind for p in result.problems]
    assert kinds == [ProblemKind.OPENINGS_LEFT_OUT, ProblemKind.OPENINGS_KEPT]
    assert local.read_text(encoding="utf-8") == "{damaged"


# --- backups and undo -----------------------------------------------------------------------


def test_the_automatic_backup_is_named_and_pruned(
    laptop: DeviceRoot, saved: Path, clock: ManualClock
) -> None:
    folder = laptop.paths.backups_dir
    folder.mkdir(parents=True)
    old = [folder / f"before-merge-2025010{n}T000000Z.wpsave" for n in range(1, 10)]
    old.append(folder / "before-undo-20250109T000000Z-2.wpsave")
    for path in old:
        path.write_bytes(b"an old backup")
    others = ["trainer-v5-20250101T000000Z.sqlite3", "notes.txt", "before-other-1.wpsave"]
    for name in others:
        (folder / name).write_bytes(b"not an automatic backup")

    stamp = backup_stamp(clock.now().ts_ms)
    first = restore_from(saved, laptop.store, laptop.paths)
    assert first.backup == folder / f"before-restore-{stamp}.wpsave"
    assert read(first.backup).manifest.device.id == laptop.store.device_id
    second = restore_from(saved, laptop.store, laptop.paths)  # in the same second
    assert second.backup == folder / f"before-restore-{stamp}-2.wpsave"

    backups = automatic_backups(folder)
    assert len(backups) == AUTOMATIC_BACKUPS_KEPT
    assert [b.path for b in backups[:3]] == [second.backup, first.backup, old[-1]]
    assert not old[0].exists() and not old[1].exists() and old[2].exists()
    for name in others:
        assert (folder / name).exists()
    target = undo_target(folder)
    assert target is not None and target.kind is BackupKind.RESTORE
    assert target.created_ms == clock.now().ts_ms // 1000 * 1000


def test_backups_of_different_kinds_in_one_second_never_tie_for_newest(
    laptop: DeviceRoot, saved: Path, clock: ManualClock
) -> None:
    """A restore and then its undo in the same clock second (§16.8): the undo's backup is
    numbered past the restore's, so it is the newest and Undo is disabled (§16.13)."""
    folder = laptop.paths.backups_dir
    stamp = backup_stamp(clock.now().ts_ms)
    restored = restore_from(saved, laptop.store, laptop.paths)
    assert restored.backup == folder / f"before-restore-{stamp}.wpsave"
    undone = undo(laptop.store, laptop.paths)  # the clock has not moved
    assert undone.restored
    assert undone.backup == folder / f"before-undo-{stamp}-2.wpsave"
    assert [b.kind for b in automatic_backups(folder)] == [BackupKind.UNDO, BackupKind.RESTORE]
    assert undo_target(folder) is None
    again = restore_from(saved, laptop.store, laptop.paths)
    assert again.backup == folder / f"before-restore-{stamp}-3.wpsave"
    target = undo_target(folder)
    assert target is not None and target.path == again.backup


def test_undo_returns_to_the_state_before(
    laptop: DeviceRoot, saved: Path, clock: ManualClock
) -> None:
    store = laptop.store
    register(laptop, a_set(SET_A, "Tactics"), laptop.paths.sets_dir)
    store.record_cycle_started(SET_A, 1, HALVING)
    solve(laptop, clock, SET_A, 0, wrong=True)
    store.record_endgame_attempt(WON)
    store.record_mistake(MistakeKind.MISSED, SET_A, 0, MistakeMode.TRAINING)
    write_files(laptop.paths, tag="laptop")
    (laptop.paths.openings_dir / "icons" / f"{FOLDER_ID}.png").unlink()  # added by the restore
    before = (contents(store.snapshot().history), figures(store), settings_of(laptop.paths))
    files_before = files_of(laptop.paths)
    next_seq = sync_meta.next_seq(laptop.db)
    assert preview_undo(store, laptop.paths).refusal is not None  # nothing to undo yet

    assert restore_from(saved, store, laptop.paths).restored
    clock.advance(minutes=3)
    store.record_puzzle_shown(SET_A, 2)  # recorded since: lost by the undo, kept in its backup

    preview = preview_undo(store, laptop.paths)
    assert preview.ok and preview.undo_of is not None
    assert preview.undo_of.kind is BackupKind.RESTORE
    assert preview.missing == len(store.snapshot().history.events)  # none is in the backup
    result = undo(store, laptop.paths)
    assert result.restored and result.backup is not None
    assert result.backup.name.startswith("before-undo-")

    assert (contents(store.snapshot().history), figures(store), settings_of(laptop.paths)) == before
    after = files_of(laptop.paths)
    added = {f"openings/icons/{FOLDER_ID}.png", "openings/Openers.wpset"}
    assert set(after) - set(files_before) == added  # files the restore added stay
    saved_files = files_of_saved(saved)
    assert all(after.pop(name) == saved_files[name] for name in added)
    assert after == files_before
    assert sync_meta.next_seq(laptop.db) == next_seq + 1  # the event recorded since

    # Undo is now disabled; the before-undo backup brings the restore back
    assert undo_target(laptop.paths.backups_dir) is None
    refused = undo(store, laptop.paths)
    assert [p.kind for p in refused.problems] == [ProblemKind.NOTHING_TO_UNDO]
    again = restore_from(result.backup, store, laptop.paths)
    assert again.restored
    assert store.snapshot().history.events[-1].event.origin == store.device_id


def files_of_saved(path: Path) -> dict[str, bytes]:
    folders = {"analysis": "analysis", "opening_icons": "openings/icons", "openings": "openings"}
    folders |= {"reports": "player_eval/reports", "sets": "sets"}
    return {f"{folders[f.kind.folder]}/{f.name}": f.data for f in read(path).files}


def test_a_failure_after_the_backup_points_to_undo(
    laptop: DeviceRoot, saved: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = laptop.store
    register(laptop, a_set(SET_A, "Tactics"), laptop.paths.sets_dir)
    store.record_cycle_started(SET_A, 1, HALVING)
    before = contents(store.snapshot().history)
    settings = settings_of(laptop.paths)

    def broken(history: History) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "replace_history", broken)
    result = restore_from(saved, store, laptop.paths)
    assert not result.restored and result.failed_after_backup
    assert [(p.kind, p.after_backup) for p in result.problems] == [(ProblemKind.FAILED, True)]
    assert contents(store.snapshot().history) == before
    assert settings_of(laptop.paths) == settings  # stopped before the settings
    monkeypatch.undo()
    assert undo(store, laptop.paths).restored
    assert contents(store.snapshot().history) == before


def test_a_failed_backup_stops_the_restore(laptop: DeviceRoot, saved: Path) -> None:
    laptop.paths.backups_dir.parent.mkdir(parents=True, exist_ok=True)
    laptop.paths.backups_dir.write_bytes(b"a file where the folder should be")
    before, files = contents(laptop.store.snapshot().history), files_of(laptop.paths)
    result = restore_from(saved, laptop.store, laptop.paths)
    assert not result.restored and result.backup is None
    assert [p.kind for p in result.problems] == [ProblemKind.BACKUP_FAILED]
    assert contents(laptop.store.snapshot().history) == before
    assert files_of(laptop.paths) == files


def test_preview_and_restore_never_raise(
    laptop: DeviceRoot, saved: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> object:
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(EventStore, "snapshot", broken)
    preview = preview_restore(saved, laptop.store, laptop.paths)
    assert preview.refusal is not None and preview.refusal.kind is ProblemKind.FAILED
    result = restore_from(saved, laptop.store, laptop.paths)
    assert [p.kind for p in result.problems] == [ProblemKind.FAILED]
