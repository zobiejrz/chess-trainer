"""The settings dialog's Data tab: device name, export, restore, merge, undo, the transfer folder
and erase (SPEC §8, §16).

Two "devices" are two data folders (`AppPaths.under(tmp_path / name)`), each with its own real
main window; the file dialogs and the preview are fakes, the workers real threads. Devices that
use a transfer folder share one under `tmp_path`.
"""

import json
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)
from pytestqt.qtbot import QtBot

from chess_trainer import __version__, app, chesscore
from chess_trainer.app import MainWindow, create_main_window
from chess_trainer.clock import ManualClock
from chess_trainer.openings import SIDE_KEY, Opening, OpeningLibrary
from chess_trainer.savefile import (
    AttemptsPreview,
    BackupKind,
    MergeAction,
    MergePreview,
    MergeResult,
    Problem,
    ProblemKind,
    RestorePreview,
    RestoreResult,
    Tally,
    TombstoneKind,
    TombstoneMerge,
    automatic_backups,
    canonical_json,
    default_name,
    export_own,
    export_to,
    own_file_name,
    preview_merge,
    preview_restore,
    read,
    undo_target,
)
from chess_trainer.savefile import Device as SaveDevice
from chess_trainer.scheduling import HalvingStrategy, Plan
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps, normalize_board
from chess_trainer.settings import AppPaths, Autoplay, SettingsStore
from chess_trainer.storage import (
    AttemptResult,
    EventStore,
    History,
    MergeStats,
    MistakeKind,
    Mode,
    Outcome,
    Reason,
    Target,
)
from chess_trainer.storage.queries import CycleSummary
from chess_trainer.ui import save_dialogs
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.formatting import format_size
from chess_trainer.ui.goal_dialog import GoalChoice
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.save_dialogs import (
    PROBLEM_KEYS,
    Activity,
    MergeChoice,
    Operation,
    PreviewDialog,
    QtSaveDialogs,
    Round,
    SaveFiles,
    TransferSync,
    problem_text,
    tombstone_text,
)
from chess_trainer.ui.settings_data import DataContext, DataTab, name_problem
from chess_trainer.ui.settings_dialog import SettingsDialog, SettingsTab
from chess_trainer.ui.threads import wait_for_lingering

USER_ID = uuid.UUID("05e70001-0000-4000-8000-0000000000da")
ATTEMPT = AttemptResult(
    position_id=bytes(range(16)),
    target=Target.WIN,
    orientation=0,
    seed=3,
    mode=Mode.NORMAL,
    outcome=Outcome.SUCCESS,
    reason=Reason.CHANCE,
    position_rating=1200,
    user_rating=1000,
    user_moves=7,
    duration_ms=20_000,
    threshold=85,
)
OTHER_ID = uuid.UUID("05e70002-0000-4000-8000-0000000000da")
WAIT_MS = 30_000


class FakeDialogs:
    """The window's message boxes: records errors."""

    def __init__(self) -> None:
        self.errors: list[tuple[str, str]] = []

    def choose_set_file(self) -> Path | None:
        return None

    def confirm(self, title: str, text: str, action: str) -> bool:
        return True

    def error(self, title: str, text: str) -> None:
        self.errors.append((title, text))

    def info(self, title: str, text: str) -> None:
        self.errors.append((title, text))


class FakeSaveDialogs:
    """The Data tab's file dialogs and preview: answers set by the test, questions recorded."""

    def __init__(self) -> None:
        self.export_to: Path | None = None
        self.save_file: Path | None = None
        """The file chosen to restore or merge."""
        self.answer = True
        self.merge_answer: MergeChoice | None = MergeChoice()
        self.suggested: list[Path] = []
        self.folders: list[Path] = []
        self.previews: list[RestorePreview] = []
        self.merge_previews: list[MergePreview] = []
        self.offer_answer: MergeChoice | None = MergeChoice()
        self.offers: list[MergePreview] = []
        self.transfer_folder: Path | None = None

    def choose_export(self, suggested: Path) -> Path | None:
        self.suggested.append(suggested)
        return self.export_to

    def choose_save_file(self, folder: Path) -> Path | None:
        self.folders.append(folder)
        return self.save_file

    def choose_merge_file(self, folder: Path) -> Path | None:
        self.folders.append(folder)
        return self.save_file

    def confirm(self, preview: RestorePreview) -> bool:
        self.previews.append(preview)
        return self.answer and preview.ok

    def confirm_merge(self, preview: MergePreview) -> MergeChoice | None:
        self.merge_previews.append(preview)
        return self.merge_answer if preview.ok and not preview.nothing_new else None

    def offer_merge(self, preview: MergePreview) -> MergeChoice | None:
        self.offers.append(preview)
        return self.offer_answer if preview.ok and not preview.nothing_new else None

    def choose_transfer_folder(self, folder: Path) -> Path | None:
        self.folders.append(folder)
        return self.transfer_folder


ACCEPT = MergeChoice()
"""The answer to the transfer folder's offers: Merge."""


class Device:
    """One data folder and its main window; with `folder`, its transfer folder (set before the
    window opens, as a saved setting)."""

    def __init__(
        self,
        qtbot: QtBot,
        root: Path,
        clock: ManualClock,
        name: str,
        folder: Path | None = None,
        offer: MergeChoice | None = ACCEPT,
    ) -> None:
        self.paths = AppPaths.under(root)
        self.dialogs = FakeDialogs()
        self.save_dialogs = FakeSaveDialogs()
        self.save_dialogs.offer_answer = offer
        if folder is not None:
            SettingsStore(self.paths.settings_file).update(transfer_folder=str(folder))
        self.closed = False
        self.window = create_main_window(
            self.paths,
            clock=clock,
            dialogs=self.dialogs,
            goal_popup=lambda goal, name: GoalChoice.KEEP_GOING,
            plan=lambda request: Plan(HalvingStrategy(), request.today),
            save_dialogs=self.save_dialogs,
        )
        qtbot.addWidget(self.window)
        self.window.show()
        self.store.device_name = name
        self.settings_dialog = self.window.open_settings()
        self.settings_dialog.show_tab(SettingsTab.DATA)

    @property
    def store(self) -> EventStore:
        return self.window._store

    @property
    def tab(self) -> DataTab:
        return self.settings_dialog.data_tab

    @property
    def save_files(self) -> SaveFiles:
        save_files = self.window.save_files()
        assert save_files is not None
        return save_files

    @property
    def transfer(self) -> TransferSync:
        transfer = self.window.transfer()
        assert transfer is not None
        return transfer

    def quit(self) -> None:
        """Close the window, as quitting the app does (the export on quit included)."""
        self.window.close()
        self.closed = True

    def events(self) -> list[tuple[str, int]]:
        """Every event's identity, in log order."""
        return [
            (e.event.origin.hex, e.event.origin_seq) for e in self.store.snapshot().history.events
        ]


@pytest.fixture
def devices(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> Iterator[Callable[..., Device]]:
    """`devices(name, folder=None, offer=MergeChoice())`: a device's window, its data folder
    `tmp_path / name` (the same name opens the same data again)."""
    made: list[Device] = []

    def make(name: str, folder: Path | None = None, offer: MergeChoice | None = ACCEPT) -> Device:
        device = Device(qtbot, tmp_path / name, clock, name, folder, offer)
        made.append(device)
        return device

    yield make
    for device in made:
        # pytest-qt has closed them already; one that exported on quit ran an event loop that
        # deleted the others
        if not device.closed and shiboken6.isValid(device.window):
            device.window.close()


SET_FILES = {USER_ID: ("mine.wpset", "Mine"), OTHER_ID: ("other.wpset", "Other")}
"""The user sets the tests train: file and set name."""


def user_set_bytes(set_id: uuid.UUID = USER_ID) -> bytes:
    puzzle = Puzzle(
        normalize_board(chesscore.Board()),
        chesscore.Move.from_uci("e2e4"),
        (chesscore.Move.from_uci("e7e5"),),
    )
    name = SET_FILES[set_id][1]
    return dumps(PuzzleSet(set_id, name, ("All",), (Section("All", 0, 1),), (puzzle,)))


def click_at(widget: QWidget, pos: QPointF) -> None:
    for kind, buttons in (
        (QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
    ):
        event = QMouseEvent(
            kind,
            pos,
            widget.mapToGlobal(pos),
            Qt.MouseButton.LeftButton,
            buttons,
            Qt.KeyboardModifier(0),
        )
        QApplication.sendEvent(widget, event)


def make_move(window: MainWindow, uci: str) -> None:
    move = chesscore.Move.from_uci(uci)
    board = window.solving.board
    for square in (move.from_square, move.to_square):
        click_at(board, QPointF(board.square_rect(square).center()))


def train(device: Device, *, mistake: bool = False, set_id: uuid.UUID = USER_ID) -> None:
    """Add a user set, plan a run, solve its puzzle (after a wrong move with `mistake`) and go
    back home: the progress the home screen shows."""
    window = device.window
    device.paths.sets_dir.mkdir(parents=True, exist_ok=True)
    (device.paths.sets_dir / SET_FILES[set_id][0]).write_bytes(user_set_bytes(set_id))
    window.settings.update(
        animation_ms=0,
        setup_move_delay_ms=0,
        opponent_reply_delay_ms=0,
        wrong_move_display_ms=0,
        autoplay_puzzles=Autoplay.OFF,
        sound_enabled=False,
    )
    window.show_home()
    row = window.home.row(set_id)
    assert row is not None
    row.train_action.trigger()
    card = window.home.card(set_id)
    assert card is not None
    card.primary_button.click()
    if mistake:
        make_move(window, "a7a6")
    make_move(window, "e7e5")
    window.show_home()


def solved(device: Device, set_id: uuid.UUID = USER_ID) -> int:
    """The puzzles of a user set's current cycle solved, as the home screen shows them."""
    card = device.window.home.card(set_id)
    assert card is not None and card.status.cycle is not None
    return card.status.cycle.solved


def run(qtbot: QtBot, device: Device, start: Callable[[], object], count: int) -> list[object]:
    """Start an action of the tab and wait until `count` operations have finished."""
    done: list[tuple[object, object]] = []

    def record(operation: object, result: object) -> None:
        done.append((operation, result))

    device.save_files.finished.connect(record)
    try:
        start()
        qtbot.waitUntil(
            lambda: len(done) >= count and device.save_files.busy is None, timeout=WAIT_MS
        )
    finally:
        device.save_files.finished.disconnect(record)
    return [result for _operation, result in done]


def table_text(table: QTableWidget | None) -> tuple[list[str], list[list[str]]]:
    """A table's header texts and its cells' texts, row by row."""
    assert table is not None

    def text(item: QTableWidgetItem | None) -> str:
        assert item is not None
        return item.text()

    columns = range(table.columnCount())
    headers = [text(table.horizontalHeaderItem(c)) for c in columns]
    return headers, [[text(table.item(r, c)) for c in columns] for r in range(table.rowCount())]


def export_file(qtbot: QtBot, device: Device, path: Path) -> Path:
    device.save_dialogs.export_to = path
    run(qtbot, device, device.tab.export_button.click, 1)
    assert path.is_file()
    return path


# --- export ---------------------------------------------------------------------------------


def test_export_writes_a_valid_file_named_after_the_device(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path
) -> None:
    laptop = devices("Ben's laptop")
    train(laptop)
    destination = tmp_path / "out.wpsave"
    laptop.save_dialogs.export_to = destination
    run(qtbot, laptop, laptop.tab.export_button.click, 1)

    (suggested,) = laptop.save_dialogs.suggested
    assert suggested == Path.home() / default_name("Ben's laptop", date(2026, 10, 3))
    assert suggested.name == "Chess Trainer Ben's laptop 2026-10-03.wpsave"
    save = read(destination)
    assert save.manifest.device.name == "Ben's laptop"
    assert save.manifest.device.id == laptop.store.device_id
    assert save.manifest.app_version == __version__
    assert len(save.events) == len(laptop.events()) > 0
    assert [f.name for f in save.files] == ["mine.wpset"]
    size = destination.stat().st_size
    status = laptop.tab.status_label.text()
    assert status == f"Saved {destination} ({format_size(size)})"
    assert laptop.tab.problems_label.isHidden()
    assert laptop.tab.export_button.isEnabled()
    assert laptop.dialogs.errors == []

    laptop.save_dialogs.save_file = None
    laptop.tab.restore_button.click()  # the dialogs start in the folder last used
    assert laptop.save_dialogs.folders == [tmp_path]


def test_a_failed_export_is_shown(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path
) -> None:
    laptop = devices("Laptop")
    laptop.save_dialogs.export_to = tmp_path / "missing" / "out.wpsave"  # no such folder
    run(qtbot, laptop, laptop.tab.export_button.click, 1)
    assert laptop.tab.status_label.text() == "The save file was not written."
    assert "Cannot read or write" in laptop.tab.problems_label.text()
    ((title, text),) = laptop.dialogs.errors
    assert title == "Save file not written" and "Cannot read or write" in text


def test_the_buttons_are_disabled_while_an_operation_runs(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path
) -> None:
    laptop = devices("Laptop")
    laptop.save_dialogs.export_to = tmp_path / "out.wpsave"
    tab = laptop.tab

    def start_and_check() -> None:
        tab.export_button.click()
        assert laptop.save_files.busy is Operation.EXPORT
        assert not any(
            b.isEnabled()
            for b in (
                tab.export_button,
                tab.restore_button,
                tab.merge_button,
                tab.undo_button,
                tab.erase_button,
            )
        )
        assert not tab.name_edit.isEnabled()
        assert tab.status_label.text() == "Saving out.wpsave\u2026"
        assert not laptop.save_files.export(tmp_path / "again.wpsave")  # one at a time

    run(qtbot, laptop, start_and_check, 1)
    assert tab.export_button.isEnabled() and tab.name_edit.isEnabled()


# --- restore --------------------------------------------------------------------------------


def test_restoring_another_devices_file_previews_replaces_and_refreshes(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    """The end-to-end path: export on one window's Data tab, restore on another's; the second
    then shows the first's progress, settings and set file, and keeps its own name."""
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    assert laptop.window.home.card(USER_ID) is None  # nothing here yet
    assert laptop.window.settings.current.sound_enabled
    assert not laptop.tab.undo_button.isEnabled()

    clock.advance(minutes=5)
    laptop.save_dialogs.save_file = exported
    preview_result, restore_result = run(qtbot, laptop, laptop.tab.restore_button.click, 2)
    assert laptop.save_dialogs.folders == [Path.home()]  # no backups folder yet

    (preview,) = laptop.save_dialogs.previews
    assert preview is preview_result and preview.ok and preview.manifest is not None
    assert preview.manifest.device.name == "Desktop" and not preview.this_device
    assert preview.missing == 0
    (mine,) = [s for s in preview.sets if s.set_id == USER_ID]
    assert mine.name == "Mine" and mine.in_file.solved == 1 and mine.here == Tally()
    assert [c.path.name for c in preview.files] == ["mine.wpset"]

    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.source["device"].text() == "Desktop"
    assert dialog.source["exported"].text() == "3 Oct 2026, 12:00"
    assert dialog.source["version"].text() == __version__
    assert dialog.warning is None  # nothing here would be lost
    headers, rows = table_text(dialog.sets_table)
    assert headers == ["Set", "In the file", "On this computer"]
    (row,) = [r for r in rows if r[0] == "Mine"]
    assert row[1].endswith(", 1 solved")
    assert row[2] == "\u2013"  # en dash: none here
    assert [label.text() for label in dialog.lines] == ["Puzzle sets: adds mine.wpset"]
    assert dialog.accept_button is not None and dialog.accept_button.text() == "Restore"
    assert dialog.cancel_button.isDefault() and not dialog.accept_button.isDefault()

    assert restore_result.restored  # type: ignore[attr-defined]
    assert laptop.events() == desktop.events()
    assert (laptop.paths.sets_dir / "mine.wpset").is_file()
    assert solved(laptop) == 1  # the home screen shows the restored progress
    assert not laptop.window.settings.current.sound_enabled  # the file's settings, applied
    assert not SettingsStore(laptop.paths.settings_file).current.sound_enabled
    assert laptop.store.device_name == "Laptop" and laptop.tab.name_edit.text() == "Laptop"
    assert laptop.store.device_id != desktop.store.device_id
    assert laptop.tab.status_label.text() == "Restored from Desktop"
    assert laptop.window._stack.isEnabled() and laptop.window.sidebar.isEnabled()
    target = undo_target(laptop.paths.backups_dir)
    assert target is not None and target.kind is BackupKind.RESTORE
    assert laptop.tab.undo_button.isEnabled()
    assert laptop.tab.undo_button.toolTip() == (
        "Bring back this computer\u2019s data as it was before the restore of 3 Oct 2026, 12:05"
    )
    assert laptop.dialogs.errors == []


def test_after_a_restore_the_solving_view_trains_the_files_version_of_its_set(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    """A restore can replace the file of the set the solving view holds with another version
    (§16.11 step 3); the view then takes the file as rescanned, not the version it held."""
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop)
    held = laptop.window.solving.trainer.puzzle_set
    rebuilt = PuzzleSet(USER_ID, "Mine, rebuilt", held.tiers, held.sections, held.puzzles)
    (laptop.paths.sets_dir / "mine.wpset").write_bytes(dumps(rebuilt))  # same lines (§3.7)
    laptop.window.show_home()
    card = laptop.window.home.card(USER_ID)
    assert card is not None
    card.primary_button.click()
    assert laptop.window.solving.trainer.puzzle_set.name == "Mine, rebuilt"

    clock.advance(minutes=5)
    laptop.save_dialogs.save_file = exported
    _, restored = run(qtbot, laptop, laptop.tab.restore_button.click, 2)
    assert isinstance(restored, RestoreResult) and restored.restored
    assert (laptop.paths.sets_dir / "mine.wpset").read_bytes() == user_set_bytes()
    assert laptop.window.solving.trainer.puzzle_set.name == "Mine"
    assert laptop.store.require_set(USER_ID).name == "Mine"
    assert laptop.dialogs.errors == []


def test_after_an_undo_the_solving_view_trains_the_restored_version_of_its_opening(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    """A merge replaced an opening by a newer version with more lines (§16.12), which the
    solving view then trained; undoing the merge puts the older file back (§16.13), and the view
    must not keep training lines the log's version of the set does not have."""
    opening_id = uuid.UUID("05e70003-0000-4000-8000-0000000000da")
    lines = (
        Puzzle(
            chesscore.Board(), chesscore.Move.from_uci("e2e4"), (chesscore.Move.from_uci("c7c5"),)
        ),
        Puzzle(
            chesscore.Board(), chesscore.Move.from_uci("d2d4"), (chesscore.Move.from_uci("g8f6"),)
        ),
    )

    def write(device: Device, count: int) -> Opening:
        pset = PuzzleSet(
            opening_id,
            "Black",
            ("Lines",),
            (Section("Lines", 0, count),),
            lines[:count],
            {SIDE_KEY: "black"},
        )
        (device.paths.openings_dir / "Black.wpset").write_bytes(dumps(pset))
        scan = OpeningLibrary(device.paths.openings_dir, device.store).scan()
        (opening,) = [o for o in scan.openings if o.set_id == opening_id]
        return opening

    desktop, laptop = devices("Desktop"), devices("Laptop")
    write(desktop, 2)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop.window.open_opening(write(laptop, 1))
    clock.advance(minutes=5)
    laptop.save_dialogs.save_file = exported
    _, merged = run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert isinstance(merged, MergeResult) and merged.merged
    assert laptop.store.require_set(opening_id).puzzle_count == 2
    trained = laptop.window.solving.opening
    assert trained is not None and len(trained.puzzle_set.puzzles) == 2  # the merged version

    clock.advance(minutes=5)
    _, undone = run(qtbot, laptop, laptop.tab.undo_button.click, 2)
    assert isinstance(undone, RestoreResult) and undone.restored
    assert laptop.store.require_set(opening_id).puzzle_count == 1
    trained = laptop.window.solving.opening
    assert trained is not None and len(trained.puzzle_set.puzzles) == 1
    assert laptop.dialogs.errors == []


def test_cancelling_the_preview_changes_nothing(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop)
    before = laptop.events()
    settings = laptop.paths.settings_file.read_bytes()

    laptop.save_dialogs.save_file = exported
    laptop.save_dialogs.answer = False
    (preview,) = run(qtbot, laptop, laptop.tab.restore_button.click, 1)
    assert isinstance(preview, RestorePreview) and preview.ok
    assert laptop.events() == before
    assert laptop.paths.settings_file.read_bytes() == settings
    assert not laptop.paths.backups_dir.exists()  # a preview writes no backup
    assert not laptop.tab.undo_button.isEnabled()
    assert laptop.tab.status_label.isHidden()


def test_the_preview_warns_when_this_computers_events_would_be_lost(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop, mistake=True)
    laptop.window._store.record_endgame_attempt(ATTEMPT)
    laptop.window._store.clear_mistakes(None)
    here = len(laptop.events())

    laptop.save_dialogs.save_file = exported
    laptop.save_dialogs.answer = False
    (preview,) = run(qtbot, laptop, laptop.tab.restore_button.click, 1)
    assert isinstance(preview, RestorePreview)
    assert preview.missing == here > 0
    (mine,) = [s for s in preview.sets if s.set_id == USER_ID]
    assert mine.missing == mine.here.events and mine.here.solved == 1

    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.warning is not None and dialog.warning.isVisible()
    assert dialog.warning.text() == (
        f"This computer has {here} events that are not in the file. Restoring removes them; "
        "they are kept in the automatic backup."
    )
    assert preview.attempts == AttemptsPreview(0, 1, 1)
    assert dialog.attempts_warning is not None and dialog.attempts_warning.text() == (
        "This computer has 1 endgame attempt that is not in the file. Restoring removes it; "
        "it is kept in the automatic backup."
    )
    assert "Endgame attempts: 0 in the file, 1 on this computer" in [
        label.text() for label in dialog.lines
    ]
    assert preview.mistakes == AttemptsPreview(0, 2, 2)  # the wrong move's and the clear
    assert dialog.mistakes_warning is not None and dialog.mistakes_warning.text() == (
        "This computer has 2 mistake records that are not in the file. Restoring removes them; "
        "they are kept in the automatic backup."
    )
    assert "Mistake records: 0 in the file, 2 on this computer" in [
        label.text() for label in dialog.lines
    ]
    headers, rows = table_text(dialog.sets_table)
    assert headers[3] == "Removed"
    (row,) = [r for r in rows if r[0] == "Mine"]
    assert row[3] == str(mine.missing)


def test_a_damaged_file_is_refused_with_only_close(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    laptop = devices("Laptop")
    damaged = tmp_path / "damaged.wpsave"
    damaged.write_bytes(b"not a save file")
    laptop.save_dialogs.save_file = damaged
    (preview,) = run(qtbot, laptop, laptop.tab.restore_button.click, 1)
    assert isinstance(preview, RestorePreview) and preview.refusal is not None
    assert preview.refusal.kind is ProblemKind.DAMAGED
    assert laptop.save_dialogs.previews == [preview]  # shown, and nothing ran after it

    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.accept_button is None and dialog.cancel_button.text() == "Close"
    assert dialog.title.text() == "This file cannot be restored"
    assert dialog.refusal is not None
    assert dialog.refusal.text().startswith(f"{damaged} is not a save file, or it is damaged.")
    assert not laptop.paths.backups_dir.exists()


def test_a_newer_bundled_set_or_version_is_worded(qtbot: QtBot, clock: ManualClock) -> None:
    newer = Problem(ProblemKind.NEWER_VERSION, "format 2", app_version="9.0")
    assert problem_text(newer) == (
        "This file was saved by a newer version of Chess Trainer (9.0). Update the app on "
        "this computer, then try again."
    )
    unknown = Problem(ProblemKind.NEWER_VERSION, "format 2")
    assert "(" not in problem_text(unknown)
    preview = RestorePreview(Path("x.wpsave"), Problem(ProblemKind.COPIED_DATA, "seq 9"))
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.refusal is not None and "copied from this one" in dialog.refusal.text()
    assert "seq 9" not in dialog.refusal.text()  # the detail only goes to the log


@pytest.mark.parametrize("kind", list(ProblemKind))
def test_every_problem_kind_is_worded(kind: ProblemKind) -> None:
    """Every kind of §16.15 has its own message (export, restore, merge and undo report them),
    with or without a path."""
    assert kind in PROBLEM_KEYS
    problem = Problem(kind, "technical detail", path=Path("x.wpsave"), app_version="9.0")
    text = problem_text(problem)
    assert text and "{" not in text
    if kind is not ProblemKind.FAILED:  # not the fallback for a kind without a message
        assert not text.startswith("Something went wrong.")
    without_path = problem_text(Problem(kind, "d"))
    assert without_path and "{" not in without_path and "  " not in without_path
    after = problem_text(Problem(kind, "d", after_backup=True))
    assert after.endswith("brings back the state before it.")


def test_the_merge_problems_are_worded() -> None:
    path = Path("sets") / "mine.wpset"
    assert problem_text(Problem(ProblemKind.SET_SKIPPED, "bad", path=path)).startswith(
        f"{path} was not added: the save file\u2019s copy cannot be read."
    )
    assert problem_text(Problem(ProblemKind.SET_KEPT, "other lines", path=path)).startswith(
        f"This computer\u2019s {path} was kept"
    )
    unnamed = problem_text(Problem(ProblemKind.SET_KEPT, "the save file knows 'Mine'"))
    assert unnamed.startswith("This computer\u2019s version of a puzzle set or opening was kept")
    assert "'Mine'" in unnamed  # the detail names it
    left_out = problem_text(Problem(ProblemKind.EVENTS_LEFT_OUT, "3 events of 'Mine'"))
    assert left_out.startswith("Some of the file\u2019s events were left out")
    assert "3 events of 'Mine'" in left_out


def test_a_restore_that_stops_after_its_backup_points_to_undo(
    qtbot: QtBot,
    devices: Callable[[str], Device],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop)
    before = laptop.events()

    def fail(self: EventStore, history: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(EventStore, "replace_history", fail)
    laptop.save_dialogs.save_file = exported
    _preview, result = run(qtbot, laptop, laptop.tab.restore_button.click, 2)
    assert result.failed_after_backup  # type: ignore[attr-defined]
    assert laptop.events() == before  # the database step did not happen
    ((title, text),) = laptop.dialogs.errors
    assert title == "Not restored"
    assert "disk I/O error" in text and "Undo last restore or merge" in text
    assert laptop.tab.status_label.text() == "Not restored."
    assert "Undo last restore or merge" in laptop.tab.problems_label.text()
    assert laptop.tab.undo_button.isEnabled()  # its backup was written
    assert laptop.window._stack.isEnabled() and laptop.window.sidebar.isEnabled()


def test_a_restore_that_fails_before_its_backup_changes_nothing(
    qtbot: QtBot,
    devices: Callable[[str], Device],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desktop = devices("Desktop")
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    laptop.paths.backups_dir.parent.mkdir(parents=True, exist_ok=True)
    laptop.paths.backups_dir.write_text("not a folder", encoding="utf-8")
    laptop.save_dialogs.save_file = exported
    _preview, result = run(qtbot, laptop, laptop.tab.restore_button.click, 2)
    assert not result.restored and result.backup is None  # type: ignore[attr-defined]
    ((_title, text),) = laptop.dialogs.errors
    assert text.startswith("The automatic backup could not be written, so nothing was changed.")
    assert "Undo" not in text
    assert not laptop.tab.undo_button.isEnabled()


# --- undo -----------------------------------------------------------------------------------


def test_undo_brings_back_the_state_before_the_restore(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop, mistake=True)
    laptop.window.settings.update(animation_ms=300)
    before = laptop.events()

    clock.advance(minutes=1)
    laptop.save_dialogs.save_file = exported
    run(qtbot, laptop, laptop.tab.restore_button.click, 2)
    assert laptop.events() == desktop.events() != before
    assert laptop.window.settings.current.animation_ms == 0

    clock.advance(minutes=1)
    preview, result = run(qtbot, laptop, laptop.tab.undo_button.click, 2)
    assert isinstance(preview, RestorePreview) and preview.undo_of is not None
    assert preview.undo_of.kind is BackupKind.RESTORE
    assert laptop.save_dialogs.previews[-1] is preview
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.title.text() == "Undo the restore of 3 Oct 2026, 12:01?"
    assert dialog.accept_button is not None and dialog.accept_button.text() == "Undo"
    assert dialog.source["device"].text() == "This computer"

    assert result.restored  # type: ignore[attr-defined]
    assert laptop.events() == before
    assert laptop.window.settings.current.animation_ms == 300
    assert solved(laptop) == 1
    assert laptop.tab.status_label.text() == "Undid the restore of 3 Oct 2026, 12:01"
    assert not laptop.tab.undo_button.isEnabled()  # the newest backup is a before-undo one
    assert undo_target(laptop.paths.backups_dir) is None


# --- merge ----------------------------------------------------------------------------------


def cycle_summary(device: Device, set_id: uuid.UUID = USER_ID) -> CycleSummary:
    """The current cycle of a user set as its statistics show it (opened from the home card)."""
    card = device.window.home.card(set_id)
    assert card is not None
    card.stats_button.click()
    report = device.window.stats.report
    assert report is not None and report.set_id == set_id
    device.window.show_home()
    return report.cycles[-1].summary


def rewrite_manifest(source: Path, destination: Path, **changes: object) -> Path:
    """A copy of the save file at `source` whose manifest has `changes`."""
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(destination, "w") as new:
        for info in old.infolist():
            data = old.read(info)
            if info.filename == "manifest.json":
                data = canonical_json({**json.loads(data), **changes})
            new.writestr(info, data)
    return destination


def test_merging_another_devices_file_adds_its_progress_and_keeps_this_computers(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    desktop.window._store.record_endgame_attempt(ATTEMPT)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    clock.advance(minutes=5)
    laptop = devices("Laptop")
    train(laptop, set_id=OTHER_ID, mistake=True)
    before = laptop.events()
    statuses: list[str] = []
    laptop.save_files.started.connect(lambda *_: statuses.append(laptop.tab.status_label.text()))

    laptop.save_dialogs.save_file = exported
    preview, result = run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert laptop.save_dialogs.folders == [Path.home()]
    assert statuses == [
        "Reading desktop.wpsave\u2026",
        "Merging progress from desktop.wpsave\u2026",
    ]

    assert isinstance(preview, MergePreview) and preview.ok and not preview.nothing_new
    assert laptop.save_dialogs.merge_previews == [preview]
    assert preview.manifest is not None and preview.manifest.device.name == "Desktop"
    assert not preview.this_device
    mine, other = preview.sets
    assert mine.set_id == USER_ID and mine.here == Tally()
    assert mine.adds == mine.in_file and mine.adds.solved == 1
    assert other.set_id == OTHER_ID and other.in_file == other.adds == Tally()
    assert other.here.solved == 1
    assert [(c.name, c.action) for c in preview.files] == [("mine.wpset", MergeAction.ADD)]
    assert preview.tombstones == () and preview.left_out == preview.covered == 0

    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == "Merge from another device"
    assert dialog.title.text() == "Merge the progress in desktop.wpsave into this computer\u2019s?"
    assert dialog.source["device"].text() == "Desktop"
    assert dialog.source["exported"].text() == "3 Oct 2026, 12:00"
    headers, rows = table_text(dialog.sets_table)
    assert headers == ["Set", "In the file", "On this computer", "Adds"]
    assert rows[0][0] == "Mine" and rows[0][2] == "\u2013" and rows[0][3] == rows[0][1]
    assert rows[0][3].endswith(", 1 solved")
    assert rows[1][0] == "Other" and rows[1][1] == rows[1][3] == "\u2013"
    assert [label.text() for label in dialog.lines] == [
        "Puzzle sets: adds mine.wpset",
        "Endgame attempts: 1 in the file, 0 on this computer; adds 1",
        "Mistake records: 0 in the file, 1 on this computer; adds 0",  # the wrong move's
    ]
    assert dialog.deletions is None and dialog.warning is None
    assert dialog.use_settings is not None and not dialog.use_settings.isChecked()
    assert dialog.use_settings.text() == "Also use this file\u2019s settings"
    assert dialog.accept_button is not None and dialog.accept_button.text() == "Merge"
    assert dialog.accept_button.isDefault() and not dialog.cancel_button.isDefault()
    assert dialog.cancel_button.text() == "Cancel"

    assert isinstance(result, MergeResult) and result.merged and result.problems == ()
    after = laptop.events()
    assert set(after) == set(before) | set(desktop.events())
    assert len(after) == len(before) + len(desktop.events())
    # the home screen and the statistics show both computers' progress
    assert solved(laptop, USER_ID) == 1 and solved(laptop, OTHER_ID) == 1
    assert cycle_summary(laptop, USER_ID).first_try == 1  # the desktop's
    assert cycle_summary(laptop, OTHER_ID).wrong_attempts == 1  # this computer's own, kept
    assert (laptop.paths.sets_dir / "mine.wpset").read_bytes() == user_set_bytes()
    assert laptop.tab.status_label.text() == "Merged progress from Desktop"
    assert laptop.tab.problems_label.isHidden()
    assert laptop.store.device_name == "Laptop"
    assert laptop.window.settings.current.sound_enabled is False  # this computer's own
    target = undo_target(laptop.paths.backups_dir)
    assert target is not None and target.kind is BackupKind.MERGE
    assert laptop.tab.undo_button.isEnabled()
    assert laptop.tab.undo_button.toolTip() == (
        "Bring back this computer\u2019s data as it was before the merge of 3 Oct 2026, 12:05"
    )
    assert laptop.window._stack.isEnabled() and laptop.window.sidebar.isEnabled()
    assert laptop.dialogs.errors == []

    laptop.save_dialogs.save_file = None
    laptop.tab.merge_button.click()  # the dialogs start in the folder last used
    assert laptop.save_dialogs.folders[-1] == tmp_path


@pytest.mark.parametrize("use_settings", [False, True])
def test_the_settings_check_box_is_honoured(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, use_settings: bool
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    desktop.window.settings.update(animation_ms=300)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop, set_id=OTHER_ID)
    assert laptop.window.settings.current.animation_ms == 0

    laptop.save_dialogs.save_file = exported
    laptop.save_dialogs.merge_answer = MergeChoice(use_settings=use_settings)
    _preview, result = run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert isinstance(result, MergeResult) and result.merged
    expected = 300 if use_settings else 0
    assert laptop.window.settings.current.animation_ms == expected  # applied
    assert SettingsStore(laptop.paths.settings_file).current.animation_ms == expected
    assert solved(laptop, USER_ID) == 1  # the progress is merged either way


def test_a_file_with_nothing_new_shows_only_close_and_writes_nothing(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    laptop.save_dialogs.save_file = exported
    run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    backups = automatic_backups(laptop.paths.backups_dir)
    assert len(backups) == 1
    events = laptop.events()

    clock.advance(minutes=1)
    (preview,) = run(qtbot, laptop, laptop.tab.merge_button.click, 1)  # the same file again
    assert isinstance(preview, MergePreview) and preview.ok and preview.nothing_new
    assert laptop.save_dialogs.merge_previews[-1] is preview
    assert laptop.save_files.busy is None  # nothing ran after the preview
    assert automatic_backups(laptop.paths.backups_dir) == backups  # no backup either
    assert laptop.events() == events
    assert laptop.tab.status_label.isHidden()
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.title.text() == "Nothing new in this file."
    assert dialog.accept_button is None
    assert dialog.cancel_button.text() == "Close" and dialog.cancel_button.isDefault()
    assert dialog.use_settings is None and dialog.sets_table is None

    # this computer's own file has nothing new for it: no backup folder is even made
    phone = devices("Phone")
    train(phone)
    own = export_file(qtbot, phone, tmp_path / "phone.wpsave")
    phone.save_dialogs.save_file = own
    (preview,) = run(qtbot, phone, phone.tab.merge_button.click, 1)
    assert isinstance(preview, MergePreview) and preview.this_device and preview.nothing_new
    assert not phone.paths.backups_dir.exists()
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.source["device"].text() == "This computer"
    assert dialog.accept_button is None


def test_an_erase_in_the_file_is_shown_in_the_preview_and_made_here(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    laptop = devices("Laptop")
    train(laptop)
    here = len(laptop.events())
    desktop = devices("Desktop")
    train(desktop)
    clock.advance(minutes=10)
    assert desktop.window.erase_data()  # writes its tombstone (§16.3)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")

    laptop.save_dialogs.save_file = exported
    preview, result = run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert isinstance(preview, MergePreview)
    (tombstone,) = preview.tombstones
    assert tombstone.kind is TombstoneKind.ERASE_ALL and tombstone.events == here > 0
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.deletions is not None and dialog.deletions.objectName() == "previewWarning"
    assert dialog.deletions.text() == (
        "Deletions in the file, which the merge makes here too:\n"
        f"Erase data on 3 Oct 2026: removes {here} events from this computer"
    )

    assert isinstance(result, MergeResult) and result.merged
    assert laptop.events() == []
    assert laptop.window.home.card(USER_ID) is None  # the home screen shows the erase


def test_deletions_are_worded_with_their_day(clock: ManualClock) -> None:
    now = clock.now().ts_ms
    run_deleted = TombstoneMerge(TombstoneKind.DELETE_RUN, now, USER_ID, "Mine", 1)
    assert tombstone_text(run_deleted, clock) == (
        "A training cycle of \u201cMine\u201d deleted on 3 Oct 2026: removes 1 event "
        "from this computer"
    )
    unknown = TombstoneMerge(TombstoneKind.DELETE_RUN, now, USER_ID, None, 2500)
    assert tombstone_text(unknown, clock) == (
        f"A training cycle of \u201c{USER_ID.hex}\u201d deleted on 3 Oct 2026: removes 2,500 "
        "events from this computer"
    )
    erase = TombstoneMerge(TombstoneKind.ERASE_ALL, now - 86_400_000, None, None, 0)
    assert tombstone_text(erase, clock) == (
        "Erase data on 2 Oct 2026: removes nothing from this computer"
    )


def test_an_erase_counts_the_endgame_attempts_it_removes(clock: ManualClock) -> None:
    erase = TombstoneMerge(TombstoneKind.ERASE_ALL, clock.now().ts_ms, None, None, 3, 2)
    assert erase.deletes == 5
    assert tombstone_text(erase, clock) == (
        "Erase data on 3 Oct 2026: removes 5 events and attempts from this computer"
    )


def test_an_erase_counts_the_mistake_records_it_removes(clock: ManualClock) -> None:
    erase = TombstoneMerge(TombstoneKind.ERASE_ALL, clock.now().ts_ms, None, None, 3, 2, 4)
    assert erase.deletes == 9
    assert tombstone_text(erase, clock) == (
        "Erase data on 3 Oct 2026: removes 9 events, attempts and mistake records from this "
        "computer"
    )
    only = TombstoneMerge(TombstoneKind.ERASE_ALL, clock.now().ts_ms, None, None, 0, 0, 1)
    assert tombstone_text(only, clock) == (
        "Erase data on 3 Oct 2026: removes 1 record from this computer"
    )


def test_the_merge_preview_counts_the_mistake_records(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    desktop.store.clear_mistakes(None)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    preview = preview_merge(exported, laptop.store, laptop.paths)
    assert preview.mistakes == AttemptsPreview(1, 0) and preview.stats.mistakes_added == 1
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert "Mistake records: 1 in the file, 0 on this computer; adds 1" in [
        label.text() for label in dialog.lines
    ]


def test_undo_after_a_merge_returns_to_the_state_before_it(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop, set_id=OTHER_ID, mistake=True)
    before = laptop.events()

    clock.advance(minutes=1)
    laptop.save_dialogs.save_file = exported
    run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert solved(laptop, USER_ID) == 1
    assert laptop.tab.undo_button.toolTip() == (
        "Bring back this computer\u2019s data as it was before the merge of 3 Oct 2026, 12:01"
    )

    clock.advance(minutes=1)
    preview, result = run(qtbot, laptop, laptop.tab.undo_button.click, 2)
    assert isinstance(preview, RestorePreview) and preview.undo_of is not None
    assert preview.undo_of.kind is BackupKind.MERGE
    assert preview.missing == len(desktop.events())  # the merged events are what is lost
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.title.text() == "Undo the merge of 3 Oct 2026, 12:01?"
    assert dialog.accept_button is not None and dialog.accept_button.text() == "Undo"

    assert result.restored  # type: ignore[attr-defined]
    assert laptop.events() == before
    assert laptop.window.home.card(USER_ID) is None  # the merged progress is gone
    assert solved(laptop, OTHER_ID) == 1
    assert cycle_summary(laptop, OTHER_ID).wrong_attempts == 1
    assert (laptop.paths.sets_dir / "mine.wpset").is_file()  # files a merge added stay
    assert laptop.tab.status_label.text() == "Undid the merge of 3 Oct 2026, 12:01"
    assert not laptop.tab.undo_button.isEnabled()
    assert laptop.dialogs.errors == []


def test_a_file_of_a_newer_version_is_refused(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    newer = rewrite_manifest(exported, tmp_path / "newer.wpsave", format=5, app_version="9.0")
    laptop = devices("Laptop")

    laptop.save_dialogs.save_file = newer
    (preview,) = run(qtbot, laptop, laptop.tab.merge_button.click, 1)
    assert isinstance(preview, MergePreview) and preview.refusal is not None
    assert preview.refusal.kind is ProblemKind.NEWER_VERSION
    assert laptop.save_dialogs.merge_previews == [preview]  # shown, and nothing ran after it
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.title.text() == "This file cannot be merged"
    assert dialog.refusal is not None and dialog.refusal.text() == (
        "This file was saved by a newer version of Chess Trainer (9.0). Update the app on this "
        "computer, then try again."
    )
    assert dialog.accept_button is None and dialog.cancel_button.text() == "Close"
    assert dialog.use_settings is None
    assert not laptop.paths.backups_dir.exists() and laptop.events() == []


def test_a_file_from_a_copy_of_this_computers_data_is_refused(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    laptop = devices("Laptop")
    copied = AppPaths.under(tmp_path / "Copy")  # another installation of this database
    copied.database.parent.mkdir(parents=True)
    with (
        closing(sqlite3.connect(laptop.paths.database)) as source,
        closing(sqlite3.connect(copied.database)) as target,
    ):
        source.backup(target)
    copy = devices("Copy")
    assert copy.store.device_id == laptop.store.device_id
    train(copy)  # events of the laptop's identity that the laptop never recorded
    exported = export_file(qtbot, copy, tmp_path / "copy.wpsave")

    laptop.save_dialogs.save_file = exported
    (preview,) = run(qtbot, laptop, laptop.tab.merge_button.click, 1)
    assert isinstance(preview, MergePreview) and preview.refusal is not None
    assert preview.refusal.kind is ProblemKind.COPIED_DATA
    dialog = PreviewDialog(preview, clock)
    qtbot.addWidget(dialog)
    assert dialog.title.text() == "This file cannot be merged"
    assert dialog.refusal is not None
    assert dialog.refusal.text().startswith(
        "This file comes from a computer whose data was copied from this one"
    )
    assert dialog.accept_button is None
    assert not laptop.paths.backups_dir.exists() and laptop.events() == []


def test_a_merge_that_stops_after_its_backup_points_to_undo(
    qtbot: QtBot,
    devices: Callable[[str], Device],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    train(laptop, set_id=OTHER_ID)
    before = laptop.events()
    merge_history = EventStore.merge_history

    def fail(self: EventStore, history: History, **options: Any) -> MergeStats:
        if not options.get("dry_run"):  # the preview's dry run works; the merge does not
            raise sqlite3.OperationalError("disk I/O error")
        return merge_history(self, history, **options)

    monkeypatch.setattr(EventStore, "merge_history", fail)
    laptop.save_dialogs.save_file = exported
    _preview, result = run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert isinstance(result, MergeResult) and result.failed_after_backup
    assert laptop.events() == before  # the database step did not happen
    ((title, text),) = laptop.dialogs.errors
    assert title == "Not merged"
    assert "disk I/O error" in text and "Undo last restore or merge" in text
    assert laptop.tab.status_label.text() == "Not merged."
    assert "Undo last restore or merge" in laptop.tab.problems_label.text()
    assert laptop.tab.undo_button.isEnabled()  # its backup was written
    assert laptop.window._stack.isEnabled() and laptop.window.sidebar.isEnabled()


def test_two_devices_merging_each_others_files_end_with_the_same_progress(
    qtbot: QtBot, devices: Callable[[str], Device], tmp_path: Path, clock: ManualClock
) -> None:
    """End to end through the Data tab's actions: both train, the desk exports, the laptop
    merges that, the laptop exports, the desk merges that; both then show the same progress."""
    desk = devices("Desk")
    train(desk, mistake=True)
    clock.advance(minutes=2)
    laptop = devices("Laptop")
    train(laptop)
    train(laptop, set_id=OTHER_ID)
    clock.advance(minutes=2)

    from_desk = export_file(qtbot, desk, tmp_path / "desk.wpsave")
    laptop.save_dialogs.save_file = from_desk
    _preview, merged = run(qtbot, laptop, laptop.tab.merge_button.click, 2)
    assert isinstance(merged, MergeResult) and merged.merged
    assert laptop.tab.status_label.text() == "Merged progress from Desk"

    clock.advance(minutes=2)
    from_laptop = export_file(qtbot, laptop, tmp_path / "laptop.wpsave")
    desk_before = set(desk.events())
    desk.save_dialogs.save_file = from_laptop
    preview, merged = run(qtbot, desk, desk.tab.merge_button.click, 2)
    assert isinstance(preview, MergePreview) and preview.manifest is not None
    assert preview.manifest.device.name == "Laptop"
    adds = {s.set_id: s.adds for s in preview.sets}
    assert adds[OTHER_ID].solved == 1
    # only the laptop's own events: the desk's own came back in the file and are here
    assert sum(tally.events for tally in adds.values()) == len(set(laptop.events()) - desk_before)
    assert isinstance(merged, MergeResult) and merged.merged
    assert desk.tab.status_label.text() == "Merged progress from Laptop"

    assert desk.events() == laptop.events()  # the same events, in the same log order
    for set_id in (USER_ID, OTHER_ID):
        assert solved(desk, set_id) == solved(laptop, set_id) == 1
        assert cycle_summary(desk, set_id) == cycle_summary(laptop, set_id)
    mine = cycle_summary(desk)
    assert mine.first_try == 0 and mine.wrong_attempts == 1  # the desk's mistake, on both
    assert desk.dialogs.errors == laptop.dialogs.errors == []

    laptop.save_dialogs.save_file = from_desk  # either file again: nothing new
    (again,) = run(qtbot, laptop, laptop.tab.merge_button.click, 1)
    assert isinstance(again, MergePreview) and again.nothing_new


# --- this computer and the danger zone -------------------------------------------------------


def test_the_device_name_is_saved_on_return_and_an_invalid_one_is_not(
    qtbot: QtBot, devices: Callable[[str], Device]
) -> None:
    laptop = devices("Laptop")
    edit, problem = laptop.tab.name_edit, laptop.tab.name_problem
    assert edit.text() == "Laptop"
    edit.setText("  Study room  ")
    edit.editingFinished.emit()
    assert laptop.store.device_name == "Study room" and edit.text() == "Study room"
    assert problem.isHidden()
    edit.setText("   ")
    edit.editingFinished.emit()
    assert laptop.store.device_name == "Study room"
    assert not problem.isHidden() and problem.text() == "Type a name for this computer."
    edit.setText("x" * 65)
    edit.editingFinished.emit()
    assert problem.text() == "A name has at most 64 characters."
    assert name_problem("tab\there") == "A name cannot contain control characters."
    assert name_problem("Ben\u2019s MacBook Pro") is None
    laptop.settings_dialog.reset()  # not a pending setting: Reset leaves it
    assert laptop.store.device_name == "Study room"


def test_erase_data_works_from_the_data_tab(
    qtbot: QtBot, devices: Callable[[str], Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def confirm(self: QtDialogs, title: str, text: str, action: str) -> bool:
        asked.append(text)
        return True

    monkeypatch.setattr(QtDialogs, "confirm", confirm)  # before the dialog takes it
    laptop = devices("Laptop")
    train(laptop)
    tab = laptop.tab
    assert laptop.settings_dialog.current_tab() is SettingsTab.DATA
    assert tab.erase_button.isVisible()
    tab.erase_button.click()
    assert asked and asked[0].startswith("Are you sure?")
    assert "also reaches your other computers" in asked[0]  # §16.3: a tombstone
    assert "endgame attempts and mistakes" in asked[0]
    assert laptop.events() == []
    assert laptop.window.home.card(USER_ID) is None


def test_clear_mistakes_works_from_the_data_tab(
    qtbot: QtBot, devices: Callable[[str], Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def confirm(self: QtDialogs, title: str, text: str, action: str) -> bool:
        asked.append(text)
        return True

    monkeypatch.setattr(QtDialogs, "confirm", confirm)  # before the dialog takes it
    laptop = devices("Laptop")
    train(laptop, mistake=True)
    row = laptop.window.home.row(USER_ID)
    assert row is not None and row.correct_action.text() == "Correct mistakes (1)"
    tab = laptop.tab
    assert tab.clear_mistakes_button.isVisible()
    tab.clear_mistakes_button.click()
    assert asked and asked[0].startswith("Are you sure?")
    assert "rated puzzles" in asked[0] and "other computers" in asked[0]
    cleared = laptop.store.mistakes()[-1]
    assert cleared.kind is MistakeKind.CLEARED and cleared.set_id is None  # every set
    row = laptop.window.home.row(USER_ID)
    assert row is not None and row.correct_action.text() == "Correct mistakes"
    assert solved(laptop) == 1  # the history is kept
    assert laptop.dialogs.errors == []


def test_the_tab_without_data_has_only_the_danger_zone(qtbot: QtBot) -> None:
    dialog = SettingsDialog(
        SettingsStore(None), lambda: scan_renderable(None), erase_data=lambda: None
    )
    qtbot.addWidget(dialog)
    tab = dialog.data_tab
    assert tab.computer.isHidden() and tab.save_file.isHidden()
    assert not tab.danger.isHidden()
    assert tab.clear_mistakes_button.isHidden()  # not given: no button


def test_the_worker_reports_a_database_it_cannot_open(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    def broken() -> EventStore:
        raise sqlite3.OperationalError("unable to open database file")

    save_files = SaveFiles(AppPaths.under(tmp_path), broken, clock)
    with qtbot.waitSignal(save_files.finished, timeout=WAIT_MS) as blocker:
        assert save_files.export(tmp_path / "out.wpsave")
    operation, result = blocker.args
    assert operation is Operation.EXPORT
    (problem,) = result.problems
    assert problem.kind is ProblemKind.FAILED and "unable to open" in problem.detail
    assert save_files.busy is None


def test_a_data_tab_on_a_store_shows_its_name(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    with EventStore.open(tmp_path / "trainer.sqlite3", clock) as store:
        store.device_name = "Desk"
        save_files = SaveFiles(paths, lambda: EventStore.open(paths.database, clock), clock)
        tab = DataTab(
            DataContext(store, save_files, FakeSaveDialogs()),
            erase_data=None,
            confirm=lambda *a: False,
        )
        qtbot.addWidget(tab)
        assert tab.name_edit.text() == "Desk"
        assert tab.danger.isHidden() and not tab.save_file.isHidden()
        assert tab.undo_button.toolTip().startswith("Nothing to undo")


# --- the Qt dialogs -------------------------------------------------------------------------


def test_the_export_dialog_adds_the_extension(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clock: ManualClock
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    dialogs = QtSaveDialogs(parent, clock)
    answers = [str(tmp_path / "progress"), str(tmp_path / "Progress.WPSAVE"), ""]
    asked: list[tuple[str, str]] = []

    def save_name(_parent: QWidget, title: str, start: str, filter: str) -> tuple[str, str]:
        asked.append((start, filter))
        return answers.pop(0), filter

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_name)
    suggested = tmp_path / "Chess Trainer Desk 2026-10-03.wpsave"
    assert dialogs.choose_export(suggested) == tmp_path / "progress.wpsave"
    assert dialogs.choose_export(suggested) == tmp_path / "Progress.WPSAVE"
    assert dialogs.choose_export(suggested) is None
    assert asked[0] == (str(suggested), "Save files (*.wpsave)")


def test_the_preview_dialog_answers_with_its_buttons(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    dialogs = QtSaveDialogs(parent, clock)
    pressed: list[str] = []

    def press(name: str) -> None:
        def click() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, PreviewDialog)
            button = dialog.accept_button if name == "accept" else dialog.cancel_button
            assert button is not None
            pressed.append(button.text())
            button.click()

        QTimer.singleShot(0, click)

    with EventStore.open(tmp_path / "a.sqlite3", clock) as store:
        paths = AppPaths.under(tmp_path / "a")
        assert export_to(tmp_path / "a.wpsave", store, paths).ok
        preview = preview_restore(tmp_path / "a.wpsave", store, paths)
    assert preview.ok and preview.this_device
    press("accept")
    assert dialogs.confirm(preview)
    press("cancel")
    assert not dialogs.confirm(preview)
    refused = RestorePreview(tmp_path / "b.wpsave", Problem(ProblemKind.DAMAGED, "rule 1"))
    press("cancel")
    assert not dialogs.confirm(refused)
    assert pressed == ["Restore", "Cancel", "Close"]


def test_the_merge_preview_answers_with_its_buttons_and_check_box(
    qtbot: QtBot,
    devices: Callable[[str], Device],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: ManualClock,
) -> None:
    desktop = devices("Desktop")
    train(desktop)
    exported = export_file(qtbot, desktop, tmp_path / "desktop.wpsave")
    laptop = devices("Laptop")
    preview = preview_merge(exported, laptop.store, laptop.paths)
    nothing_new = preview_merge(exported, desktop.store, desktop.paths)
    assert preview.ok and not preview.nothing_new and nothing_new.nothing_new
    parent = QWidget()
    qtbot.addWidget(parent)
    dialogs = QtSaveDialogs(parent, clock)
    pressed: list[str] = []

    def press(name: str, *, tick: bool = False) -> None:
        def click() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, PreviewDialog)
            if tick:
                assert dialog.use_settings is not None
                dialog.use_settings.setChecked(True)
            button = dialog.accept_button if name == "accept" else dialog.cancel_button
            assert button is not None
            pressed.append(button.text())
            button.click()

        QTimer.singleShot(0, click)

    press("accept", tick=True)
    assert dialogs.confirm_merge(preview) == MergeChoice(use_settings=True)
    press("accept")
    assert dialogs.confirm_merge(preview) == MergeChoice(use_settings=False)
    press("cancel")
    assert dialogs.confirm_merge(preview) is None
    press("cancel")
    assert dialogs.confirm_merge(nothing_new) is None
    assert pressed == ["Merge", "Merge", "Cancel", "Close"]

    asked: list[tuple[str, str]] = []

    def open_name(_parent: QWidget, title: str, start: str, filter: str) -> tuple[str, str]:
        asked.append((title, start))
        return str(exported), filter

    monkeypatch.setattr(QFileDialog, "getOpenFileName", open_name)
    assert dialogs.choose_merge_file(tmp_path) == exported
    assert dialogs.choose_save_file(tmp_path) == exported
    assert asked == [
        ("Merge from another device", str(tmp_path)),
        ("Restore from backup", str(tmp_path)),
    ]


# --- the transfer folder ---------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The transfer folder the devices share (a cloud drive's folder)."""
    shared = tmp_path / "Dropbox" / "Chess Trainer"
    shared.mkdir(parents=True)
    return shared


def settle(qtbot: QtBot, device: Device) -> None:
    """Let the window's startup round start (a zero timer after it shows), then wait until no
    round runs and the worker is free."""
    QApplication.processEvents()
    transfer = device.transfer
    qtbot.waitUntil(
        lambda: transfer.round is None and device.save_files.busy is None, timeout=WAIT_MS
    )


def own_file(device: Device, folder: Path) -> Path:
    return folder / own_file_name(SaveDevice(device.store.device_id, device.store.device_name))


def test_startup_offers_the_newer_files_and_merges_what_the_user_accepts(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path, clock: ManualClock
) -> None:
    desk = devices("Desk")
    train(desk, mistake=True)
    assert export_own(folder, desk.store, desk.paths).ok
    spare = devices("Spare")  # a device with nothing to offer
    assert export_own(folder, spare.store, spare.paths).ok
    clock.advance(minutes=5)

    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    (offer,) = laptop.save_dialogs.offers  # the spare's file was planned, but not offered
    assert offer.manifest is not None and offer.manifest.device.name == "Desk"
    assert laptop.store.merged(spare.store.device_id) is not None  # remembered as merged
    assert solved(laptop) == 1  # merged and shown: the window reread everything
    assert laptop.events() == desk.events()
    assert cycle_summary(laptop) == cycle_summary(desk)
    (backup,) = automatic_backups(laptop.paths.backups_dir)  # as any merge: undo is possible
    assert backup.kind is BackupKind.MERGE
    assert laptop.tab.undo_button.isEnabled()
    assert laptop.dialogs.errors == []
    # the offer is the transfer's own: the Data tab neither previewed nor merged it again
    assert laptop.save_dialogs.merge_previews == [] and laptop.save_dialogs.previews == []
    assert laptop.tab.status_label.isHidden()
    assert laptop.tab.merge_button.isEnabled()

    laptop.quit()
    clock.advance(minutes=5)
    again = devices("Laptop", folder)  # the next start: nothing new, nothing offered
    settle(qtbot, again)
    assert again.save_dialogs.offers == []
    assert len(automatic_backups(again.paths.backups_dir)) == 1


def test_not_now_changes_nothing_and_the_file_is_offered_again(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path, clock: ManualClock
) -> None:
    desk = devices("Desk")
    train(desk)
    assert export_own(folder, desk.store, desk.paths).ok
    laptop = devices("Laptop", folder, offer=None)
    settle(qtbot, laptop)
    assert len(laptop.save_dialogs.offers) == 1
    assert laptop.window.home.card(USER_ID) is None
    assert laptop.store.merged(desk.store.device_id) is None
    assert not laptop.paths.backups_dir.exists()  # nothing written, no backup either

    clock.advance(minutes=1)
    laptop.tab.sync_button.click()  # offered again in the same run
    settle(qtbot, laptop)
    assert len(laptop.save_dialogs.offers) == 2
    assert laptop.window.home.card(USER_ID) is None
    assert own_file(laptop, folder).is_file()  # Sync now still wrote this device's file

    laptop.quit()
    later = devices("Laptop", folder)  # and on the next start, where it is merged
    settle(qtbot, later)
    assert len(later.save_dialogs.offers) == 1
    assert solved(later) == 1


def test_startup_offers_wait_for_the_home_screen(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path
) -> None:
    desk = devices("Desk")
    train(desk)
    assert export_own(folder, desk.store, desk.paths).ok
    laptop = devices("Laptop", folder)
    laptop.window.show_history()  # the user left home before the offers were ready
    QApplication.processEvents()
    transfer = laptop.transfer
    qtbot.waitUntil(
        lambda: transfer.activity is Activity.OFFERING and laptop.save_files.busy is None,
        timeout=WAIT_MS,
    )
    assert laptop.save_dialogs.offers == [] and not laptop.window.may_offer()
    assert transfer.round is Round.STARTUP

    laptop.window.show_home()
    settle(qtbot, laptop)
    assert len(laptop.save_dialogs.offers) == 1
    assert solved(laptop) == 1


def test_sync_now_merges_the_offers_then_writes_this_devices_file(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path, clock: ManualClock
) -> None:
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)  # an empty folder: nothing to offer
    assert laptop.save_dialogs.offers == []
    tab = laptop.tab
    assert tab.sync_button.isEnabled()
    assert tab.transfer_status.text() == "This computer has not saved its progress there yet."

    desk = devices("Desk")
    train(desk)
    assert export_own(folder, desk.store, desk.paths).ok
    clock.advance(minutes=1)

    def start_and_check() -> None:
        tab.sync_button.click()
        assert not tab.sync_button.isEnabled() and not tab.merge_button.isEnabled()
        assert tab.transfer_status.text() == (
            "Looking for other computers\u2019 progress in the folder\u2026"
        )

    operations = run(qtbot, laptop, start_and_check, 4)
    settle(qtbot, laptop)
    assert [type(result).__name__ for result in operations] == [
        "TransferPlan",
        "MergeResult",
        "TransferPlan",  # the rest planned again after the merge: nothing left
        "ExportResult",
    ]
    assert solved(laptop) == 1
    written = read(own_file(laptop, folder))
    assert len(written.events) == len(laptop.events())  # it holds what was just merged
    assert {e.origin for e in written.events} == {desk.store.device_id}
    assert tab.transfer_status.text() == (
        "Merged progress from Desk.\nThis computer last saved its progress there on "
        "3 Oct 2026, 12:01."
    )
    assert tab.transfer_problems.isHidden() and tab.sync_button.isEnabled()
    assert laptop.save_dialogs.merge_previews == []  # never the tab's own merge flow
    assert laptop.dialogs.errors == []


def test_the_transfer_status_lists_unreadable_files_and_a_missing_folder(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path
) -> None:
    damaged = folder / "Phone-12345678.wpsave"
    damaged.write_bytes(b"not a zip")
    (folder / ".Phone-12345678.wpsave.tmp").write_bytes(b"ignored")
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    tab = laptop.tab
    assert tab.transfer_problems.text().startswith(
        f"Skipped Phone-12345678.wpsave:\n{damaged} is not a save file, or it is damaged."
    )

    run(qtbot, laptop, tab.sync_button.click, 2)  # the look (nothing to offer), the export
    settle(qtbot, laptop)
    assert own_file(laptop, folder).is_file()
    assert tab.transfer_problems.text().startswith("Skipped Phone-12345678.wpsave:")

    for path in folder.iterdir():
        path.unlink()
    folder.rmdir()  # the drive is unplugged
    run(qtbot, laptop, tab.sync_button.click, 2)
    settle(qtbot, laptop)
    assert not folder.exists()  # never created
    assert tab.transfer_problems.text() == (
        f"The transfer folder {folder} cannot be found. Is the drive connected, or the cloud "
        "folder synced to this computer?\nDetails: the transfer folder does not exist or is not "
        "a folder"
    )  # once, though both the look and the export found it
    ((title, text),) = laptop.dialogs.errors  # Sync now's export did not happen
    assert title == "Save file not written" and "cannot be found" in text


def test_the_transfer_status_looks_again_whether_the_drive_is_plugged_in(
    qtbot: QtBot, devices: Callable[..., Device], tmp_path: Path
) -> None:
    drive = tmp_path / "usb" / "Chess Trainer"  # unplugged when the app starts
    laptop = devices("Laptop", drive)
    settle(qtbot, laptop)
    tab = laptop.tab
    missing = f"The transfer folder {drive} cannot be found."
    assert tab.transfer_problems.text().startswith(missing)
    assert tab.transfer_status.isHidden()  # not "has not saved its progress there yet"

    drive.mkdir(parents=True)  # plugged in, holding this computer's file from before
    assert export_own(drive, laptop.store, laptop.paths).ok
    laptop.settings_dialog.close()
    assert laptop.window.open_settings() is laptop.settings_dialog  # opened again
    assert tab.transfer_problems.isHidden()
    assert tab.transfer_status.text().startswith("This computer last saved its progress there on")

    shutil.rmtree(drive)  # unplugged while the dialog is open, then back in the app
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    assert tab.transfer_problems.text().startswith(missing)
    assert tab.transfer_status.isHidden()
    assert laptop.transfer.round is None  # looking is not a round: nothing offered or written


def test_the_transfer_folder_settings_are_pending_edits(
    qtbot: QtBot, devices: Callable[..., Device], tmp_path: Path
) -> None:
    laptop = devices("Laptop")
    tab, dialog = laptop.tab, laptop.settings_dialog
    assert not tab.transfer.isHidden()
    assert tab.transfer_folder_label.text() == "Not set"
    assert tab.export_on_quit_box.isChecked()
    assert not tab.sync_button.isEnabled() and not tab.clear_folder_button.isEnabled()
    shared = tmp_path / "Shared"
    shared.mkdir()

    laptop.save_dialogs.transfer_folder = shared
    tab.choose_folder_button.click()
    assert laptop.save_dialogs.folders == [Path.home()]
    assert tab.transfer_folder_label.toolTip() == str(shared)
    assert dialog.pending and dialog.apply_button.isEnabled()
    assert not tab.sync_button.isEnabled()  # Sync now uses the saved folder
    tab.export_on_quit_box.click()
    dialog.reset()  # Reset leaves the transfer folder settings
    assert dialog.draft.values.transfer_folder == str(shared)
    assert not dialog.draft.values.transfer_export_on_quit
    dialog.apply()
    saved = json.loads(laptop.paths.settings_file.read_text(encoding="utf-8"))
    assert saved["transfer"] == {"folder": str(shared), "export_on_quit": False}
    assert tab.sync_button.isEnabled() and tab.clear_folder_button.isEnabled()
    assert not tab.export_on_quit_box.isChecked()

    tab.choose_folder_button.click()  # starts in the folder chosen
    assert laptop.save_dialogs.folders[-1] == shared
    tab.clear_folder_button.click()
    assert tab.transfer_folder_label.text() == "Not set" and dialog.pending
    dialog.apply()
    assert laptop.window.settings.current.transfer_folder is None
    assert not tab.sync_button.isEnabled()
    assert tab.transfer_status.isHidden()


def test_quitting_exports_to_the_transfer_folder(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path
) -> None:
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    train(laptop)
    events = laptop.events()
    path = own_file(laptop, folder)
    assert not path.exists()
    laptop.quit()
    save = read(path)
    assert [(e.origin.hex, e.origin_seq) for e in save.events] == events
    assert save.manifest.device.name == "Laptop"
    assert laptop.dialogs.errors == []
    assert [p.name for p in folder.iterdir()] == [path.name]  # no temporary file left


def test_quitting_without_export_on_quit_writes_nothing(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path
) -> None:
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    laptop.window.settings.update(transfer_export_on_quit=False)
    laptop.quit()
    assert list(folder.iterdir()) == []


def test_a_failed_export_on_quit_is_shown(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path
) -> None:
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    folder.rmdir()  # the USB stick was pulled out
    laptop.quit()
    ((title, text),) = laptop.dialogs.errors
    assert title == "Progress not saved to the transfer folder"
    assert text.startswith(f"The transfer folder {folder} cannot be found.")
    assert not folder.exists()


def test_the_export_on_quit_is_bounded(
    qtbot: QtBot,
    devices: Callable[..., Device],
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A slow folder (a network drive) does not hold the window open: after the bound it is left
    to finish on its own, and the process waits for it (§8 Quitting)."""
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    release = threading.Event()
    real = export_own

    def slow(*args: Any, **kwargs: Any) -> Any:
        release.wait(WAIT_MS / 1000)
        return real(*args, **kwargs)

    monkeypatch.setattr(save_dialogs, "export_own", slow)
    monkeypatch.setattr(app, "QUIT_EXPORT_WAIT_MS", 100)
    path = own_file(laptop, folder)
    started = time.monotonic()
    try:
        laptop.quit()
        assert time.monotonic() - started < 5
        assert "saving to the transfer folder still runs after 100 ms" in caplog.text
        assert laptop.dialogs.errors == []
        assert not path.exists()
    finally:
        release.set()
        assert wait_for_lingering(WAIT_MS)  # what `main` does after the window closed
    assert read(path).manifest.device.name == "Laptop"


def test_two_computers_sharing_a_transfer_folder_end_with_the_same_progress(
    qtbot: QtBot, devices: Callable[..., Device], folder: Path, clock: ManualClock
) -> None:
    """The trip: the desk trains and quits (its file goes to the folder); the laptop starts, is
    offered the desk's file and merges it, trains and quits; the desk starts again, is offered
    the laptop's file and merges it. Both then show the same progress."""
    desk = devices("Desk", folder)
    settle(qtbot, desk)
    train(desk, mistake=True)
    desk.quit()
    clock.advance(hours=2)

    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    (offer,) = laptop.save_dialogs.offers
    assert offer.manifest is not None and offer.manifest.device.name == "Desk"
    assert solved(laptop) == 1
    train(laptop, set_id=OTHER_ID)
    laptop.quit()
    clock.advance(days=3)

    desk = devices("Desk", folder)  # the same data folder, started again
    settle(qtbot, desk)
    (offer,) = desk.save_dialogs.offers
    assert offer.manifest is not None and offer.manifest.device.name == "Laptop"
    assert (desk.paths.sets_dir / "other.wpset").is_file()  # the laptop's set came along
    laptop = devices("Laptop", folder)
    settle(qtbot, laptop)
    assert laptop.save_dialogs.offers == []  # the desk's file has nothing new for it

    assert desk.events() == laptop.events()  # the same events, in the same log order
    for set_id in (USER_ID, OTHER_ID):
        assert solved(desk, set_id) == solved(laptop, set_id) == 1
        assert cycle_summary(desk, set_id) == cycle_summary(laptop, set_id)
    assert cycle_summary(desk).wrong_attempts == 1  # the desk's mistake, on both
    assert desk.dialogs.errors == laptop.dialogs.errors == []


def test_the_offer_dialog_asks_merge_or_not_now(
    qtbot: QtBot,
    devices: Callable[..., Device],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: ManualClock,
) -> None:
    desk = devices("Desk")
    train(desk)
    exported = export_file(qtbot, desk, tmp_path / "desk.wpsave")
    laptop = devices("Laptop")
    preview = preview_merge(exported, laptop.store, laptop.paths)
    dialog = PreviewDialog(preview, clock, offer=True)
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == "Progress from another computer"
    assert dialog.title.text() == "Merge progress from Desk (exported 3 Oct 2026, 12:00)?"
    assert dialog.accept_button is not None and dialog.accept_button.text() == "Merge"
    assert dialog.accept_button.isDefault()
    assert dialog.cancel_button.text() == "Not now"
    assert dialog.use_settings is not None and not dialog.use_settings.isChecked()
    assert dialog.sets_table is not None

    parent = QWidget()
    qtbot.addWidget(parent)
    dialogs = QtSaveDialogs(parent, clock)

    def press(accept: bool) -> None:
        def click() -> None:
            shown = QApplication.activeModalWidget()
            assert isinstance(shown, PreviewDialog)
            button = shown.accept_button if accept else shown.cancel_button
            assert button is not None
            button.click()

        QTimer.singleShot(0, click)

    press(True)
    assert dialogs.offer_merge(preview) == MergeChoice(use_settings=False)
    press(False)
    assert dialogs.offer_merge(preview) is None

    asked: list[tuple[str, str]] = []

    def directory(_parent: QWidget, title: str, start: str) -> str:
        asked.append((title, start))
        return str(tmp_path)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", directory)
    assert dialogs.choose_transfer_folder(Path.home()) == tmp_path
    assert asked == [("Choose the transfer folder", str(Path.home()))]
