"""Save files in the UI: the worker that runs export, restore, merge and undo, the preview
dialog, the transfer folder's offers and the words for every problem. See SPEC.md §8 (Data),
§16.9 to §16.15.

`SaveFiles` runs one operation at a time in a worker thread, each with its own database
connection (§16.9). Starting one emits `started` at once, in the UI thread, so the window can
stop the solving view before a restore, merge or undo changes anything (§16.11 step 1);
`finished` carries the result once the thread has ended, and is where the window rereads
everything (step 6). Results reach widgets only through these signals' slots. A running
operation is never cancelled: closing the window waits for it (§16.14 Quitting).

`PreviewDialog` shows a `RestorePreview` or a `MergePreview` (§16.10): **Restore** (or **Undo**)
and **Cancel**, Cancel the default; **Merge** and **Cancel**, Merge the default, with "Also use
this file's settings"; or, with only **Close**, a refusal or "Nothing new in this file.".
`problem_text` words each problem from its kind, with the technical detail (not translated,
§8.1) below it.

`TransferSync` runs the transfer folder's rounds (§16.14) through the same `SaveFiles`: on startup
(offers only, shown on the home screen) and for "Sync now" (offers, then this device's file).
It plans the folder in the worker (`Operation.OFFERS`), shows each offer with the merge preview
("Merge progress from *device* (exported *when*)?", Merge or Not now) and merges what the user
accepts as any merge is (backup, undo). It reacts only to the operations it started, as the Data
tab does to its own. `wait_for_job` runs the export on quit, bounded.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QEventLoop, QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import APP_NAME
from chess_trainer.clock import Clock, Instant
from chess_trainer.i18n import format_day_month_year, format_day_month_year_time, tr, tr_key
from chess_trainer.savefile import (
    SUFFIX,
    Backup,
    BackupKind,
    ExportResult,
    FileAction,
    FileKind,
    MergeAction,
    MergeOpeningsAction,
    MergePreview,
    MergeResult,
    OpeningsAction,
    Problem,
    ProblemKind,
    RestorePreview,
    RestoreResult,
    Tally,
    TombstoneKind,
    TombstoneMerge,
    TransferPlan,
    export_own,
    export_to,
    merge_from,
    plan_offers,
    preview_merge,
    preview_restore,
    preview_undo,
    restore_from,
    undo,
)
from chess_trainer.settings import AppPaths
from chess_trainer.storage import EventStore
from chess_trainer.ui.appearance import BAD
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

MAX_NAMES = 8
"""File names listed per folder and action in the preview; the rest are counted."""

_STYLE = f"""
#previewTitle {{ font-size: 15px; font-weight: 600; }}
#previewWarning {{ color: {BAD}; font-weight: 600; border: 1px solid {BAD};
                   border-radius: 6px; padding: 8px; }}
#previewRefusal {{ color: {BAD}; }}
"""

PROBLEM_KEYS = {
    ProblemKind.DAMAGED: tr_key("data.problem.damaged"),
    ProblemKind.NEWER_VERSION: tr_key("data.problem.newer_version"),
    ProblemKind.COPIED_DATA: tr_key("data.problem.copied_data"),
    ProblemKind.BACKUP_FAILED: tr_key("data.problem.backup_failed"),
    ProblemKind.CANNOT_ACCESS: tr_key("data.problem.cannot_access"),
    ProblemKind.NOT_WRITTEN: tr_key("data.problem.not_written"),
    ProblemKind.FILE_LEFT_OUT: tr_key("data.problem.file_left_out"),
    ProblemKind.OPENINGS_LEFT_OUT: tr_key("data.problem.openings_left_out"),
    ProblemKind.OPENINGS_KEPT: tr_key("data.problem.openings_kept"),
    ProblemKind.SETTINGS_LEFT_OUT: tr_key("data.problem.settings_left_out"),
    ProblemKind.SET_SKIPPED: tr_key("data.problem.set_skipped"),
    ProblemKind.SET_KEPT: tr_key("data.problem.set_kept"),
    ProblemKind.EVENTS_LEFT_OUT: tr_key("data.problem.events_left_out"),
    ProblemKind.FOLDER_MISSING: tr_key("data.problem.folder_missing"),
    ProblemKind.NOTHING_TO_UNDO: tr_key("data.problem.nothing_to_undo"),
    ProblemKind.FAILED: tr_key("data.problem.failed"),
}
"""The message of each kind of problem (§16.15); `{path}` and `{version}` are filled in."""
_WITHOUT_PATH = {
    ProblemKind.SET_KEPT: tr_key("data.problem.set_kept_unnamed"),
    ProblemKind.FOLDER_MISSING: tr_key("data.problem.folder_missing_unnamed"),
}
"""Messages for kinds whose problem may name no file (a set known only from the log)."""
_WITHOUT_DETAIL = {ProblemKind.NEWER_VERSION, ProblemKind.COPIED_DATA, ProblemKind.NOTHING_TO_UNDO}
"""Kinds whose message says everything: their technical detail only goes to the log."""
FOLDER_KEYS = {
    FileKind.SET: tr_key("data.folder.sets"),
    FileKind.OPENING: tr_key("data.folder.openings"),
    FileKind.OPENING_ICON: tr_key("data.folder.opening_icons"),
    FileKind.ANALYSIS: tr_key("data.folder.analyses"),
    FileKind.REPORT: tr_key("data.folder.reports"),
}
_FOLDER_ORDER = (
    FileKind.SET,
    FileKind.OPENING,
    FileKind.OPENING_ICON,
    FileKind.ANALYSIS,
    FileKind.REPORT,
)


def problem_text(problem: Problem) -> str:
    """What to tell the user about `problem` (§16.15): its kind's message, then the technical
    detail where it helps, then, for a restore that stopped after its backup, the way back."""
    path = "" if problem.path is None else str(problem.path)
    if problem.kind is ProblemKind.NEWER_VERSION and not problem.app_version:
        text = tr("data.problem.newer_version_unknown", app=APP_NAME)
    else:
        version = problem.app_version or ""
        key = PROBLEM_KEYS.get(problem.kind, tr_key("data.problem.failed"))
        if problem.path is None:
            key = _WITHOUT_PATH.get(problem.kind, key)
        text = tr(key, path=path, version=version, app=APP_NAME)
    if problem.kind not in _WITHOUT_DETAIL and problem.detail:
        text += "\n" + tr("data.problem.detail", detail=problem.detail)
    if problem.after_backup:
        text += "\n" + tr("data.problem.undo_hint")
    return text


def local_moment(ts_ms: int, clock: Clock) -> str:
    """`ts_ms` in this computer's local time (the clock's UTC offset), as `3 Oct 2026, 14:05`."""
    return format_day_month_year_time(Instant(ts_ms, clock.now().utc_offset_s).local_time())


def undo_tip(backup: Backup | None, clock: Clock) -> str:
    """The Undo button's tooltip: which operation it undoes and when (§16.13)."""
    if backup is None:
        return tr("data.undo_tip_none")
    when = local_moment(backup.created_ms, clock)
    if backup.kind is BackupKind.MERGE:
        return tr("data.undo_tip_merge", when=when)
    return tr("data.undo_tip_restore", when=when)


# --- the worker -----------------------------------------------------------------------------


class Operation(Enum):
    """What `SaveFiles` runs."""

    EXPORT = "export"
    PREVIEW = "preview"
    """Reading and planning a restore, merge or undo (§16.10)."""
    OFFERS = "offers"
    """Looking at the transfer folder and planning its offers (§16.14)."""
    RESTORE = "restore"
    MERGE = "merge"
    UNDO = "undo"

    @property
    def replaces(self) -> bool:
        """It changes this device's data (§16.11 to §16.13): the solving view stops first and
        every view rereads everything after."""
        return self in (Operation.RESTORE, Operation.MERGE, Operation.UNDO)


type Job = Callable[[], object]
"""An operation's work, run in the worker thread; it returns its result and never raises."""


class SaveWorker(QObject):
    finished = Signal(object)
    """The job's result (the exception, should it raise)."""

    def __init__(self, job: Job) -> None:
        super().__init__()
        self._job = job

    @Slot()
    def run(self) -> None:
        try:
            result = self._job()
        except Exception as exc:  # jobs report their failures: this is a bug, but must end
            _log.exception("save-file job failed")
            result = exc
        self.finished.emit(result)


class SaveTask(QObject):
    """One running job: its thread and worker. `done` fires once the thread has ended."""

    done = Signal()

    def __init__(self, job: Job, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.qthread = QThread(self)
        self.worker = SaveWorker(job)
        self.worker.moveToThread(self.qthread)
        self.qthread.started.connect(self.worker.run)
        # direct: quit() is thread-safe, and a queued call would wait for the UI thread
        self.worker.finished.connect(self.qthread.quit, Qt.ConnectionType.DirectConnection)
        self.qthread.finished.connect(self._on_thread_finished)

    def start(self) -> None:
        self.qthread.start()

    @Slot()
    def _on_thread_finished(self) -> None:
        self.worker.deleteLater()
        self.done.emit()


def _failure(exc: Exception, path: Path | None, *, after_backup: bool = False) -> Problem:
    """An operation that raised (it should not): the database or a file could not be used."""
    _log.exception("save-file operation failed")
    kind = ProblemKind.CANNOT_ACCESS if isinstance(exc, OSError) else ProblemKind.FAILED
    detail = (
        str(exc) if isinstance(exc, OSError | sqlite3.Error) else f"{type(exc).__name__}: {exc}"
    )
    return Problem(kind, detail, path=path, after_backup=after_backup)


def export_own_job(
    folder: Path, paths: AppPaths, open_store: Callable[[], EventStore], clock: Clock
) -> Callable[[], ExportResult]:
    """The job that writes this device's file into the transfer folder (§16.14), with its own
    database connection: "Sync now" and the export on quit."""

    def job() -> ExportResult:
        try:
            with open_store() as store:
                return export_own(folder, store, paths, clock=clock)
        except Exception as exc:
            return ExportResult(None, None, None, (_failure(exc, folder),))

    return job


class SaveFiles(QObject):
    """Runs export, restore, merge and undo (and their previews), and the transfer folder's
    plans, in a worker thread, one at a time (§8 Data, §16.9 to §16.14). Each opens its own
    database connection with `open_store`."""

    started = Signal(object, object)
    """`(Operation, Path | None)`: the save file, or `None` for an undo; in the UI thread,
    before the worker starts."""
    finished = Signal(object, object)
    """`(Operation, result)`: an `ExportResult`, a `RestorePreview` or `MergePreview`, a
    `RestoreResult` or `MergeResult`, or a `TransferPlan`."""

    def __init__(
        self,
        paths: AppPaths,
        open_store: Callable[[], EventStore],
        clock: Clock,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.paths = paths
        self.clock = clock
        self._open_store = open_store
        self._task: SaveTask | None = None
        self._operation: Operation | None = None
        self._result: object = None

    @property
    def busy(self) -> Operation | None:
        """The operation running, if any."""
        return self._operation

    def export(self, destination: Path) -> bool:
        """Write this device's save file to `destination` (§16.9); whether it started."""
        paths, clock, open_store = self.paths, self.clock, self._open_store

        def job() -> ExportResult:
            try:
                with open_store() as store:
                    return export_to(destination, store, paths, clock=clock)
            except Exception as exc:
                return ExportResult(None, None, None, (_failure(exc, destination),))

        return self._start(Operation.EXPORT, destination, job)

    def preview_restore(self, path: Path) -> bool:
        """Read and plan the restore of `path` (§16.10); whether it started."""
        paths, open_store = self.paths, self._open_store

        def job() -> RestorePreview:
            try:
                with open_store() as store:
                    return preview_restore(path, store, paths)
            except Exception as exc:
                return RestorePreview(path, _failure(exc, path))

        return self._start(Operation.PREVIEW, path, job)

    def preview_undo(self) -> bool:
        """Plan "Undo last restore or merge" (§16.13); whether it started."""
        paths, open_store = self.paths, self._open_store

        def job() -> RestorePreview:
            try:
                with open_store() as store:
                    return preview_undo(store, paths)
            except Exception as exc:
                return RestorePreview(paths.backups_dir, _failure(exc, None))

        return self._start(Operation.PREVIEW, None, job)

    def restore(self, path: Path) -> bool:
        """Replace this device's data with the save file at `path` (§16.11); whether it
        started."""
        paths, clock, open_store = self.paths, self.clock, self._open_store

        def job() -> RestoreResult:
            try:
                with open_store() as store:
                    return restore_from(path, store, paths, clock=clock)
            except Exception as exc:
                return RestoreResult(RestorePreview(path), False, None, (_failure(exc, path),))

        return self._start(Operation.RESTORE, path, job)

    def preview_merge(self, path: Path) -> bool:
        """Read and plan the merge of `path` (§16.10); whether it started."""
        paths, open_store = self.paths, self._open_store

        def job() -> MergePreview:
            try:
                with open_store() as store:
                    return preview_merge(path, store, paths)
            except Exception as exc:
                return MergePreview(path, _failure(exc, path))

        return self._start(Operation.PREVIEW, path, job)

    def merge(self, path: Path, *, use_settings: bool = False) -> bool:
        """Merge the save file at `path` into this device's data (§16.12), its settings too with
        `use_settings`; whether it started."""
        paths, clock, open_store = self.paths, self.clock, self._open_store

        def job() -> MergeResult:
            try:
                with open_store() as store:
                    return merge_from(path, store, paths, use_settings=use_settings, clock=clock)
            except Exception as exc:
                failure = _failure(exc, path)  # a refusal, so never "nothing new"
                return MergeResult(MergePreview(path, failure), False, None, (failure,))

        return self._start(Operation.MERGE, path, job)

    def plan_offers(self, folder: Path, *, skip: frozenset[Path] = frozenset()) -> bool:
        """Scan the transfer folder and plan the merge of the files with something new but those
        in `skip` (§16.14); a `TransferPlan`. Whether it started."""
        paths, open_store = self.paths, self._open_store

        def job() -> TransferPlan:
            try:
                with open_store() as store:
                    return plan_offers(folder, store, paths, skip=skip)
            except Exception as exc:
                return TransferPlan(folder, problems=(_failure(exc, folder),))

        return self._start(Operation.OFFERS, folder, job)

    def export_own(self, folder: Path) -> bool:
        """Write this device's file into the transfer folder (§16.14); whether it started."""
        job = export_own_job(folder, self.paths, self._open_store, self.clock)
        return self._start(Operation.EXPORT, folder, job)

    def undo(self) -> bool:
        """Restore the newest automatic backup (§16.13); whether it started."""
        paths, clock, open_store = self.paths, self.clock, self._open_store

        def job() -> RestoreResult:
            try:
                with open_store() as store:
                    return undo(store, paths, clock=clock)
            except Exception as exc:
                preview = RestorePreview(paths.backups_dir)
                return RestoreResult(preview, False, None, (_failure(exc, None),))

        return self._start(Operation.UNDO, None, job)

    def wait(self, timeout_ms: int) -> bool:
        """Wait up to `timeout_ms` for the running operation (closing the window); `False` if it
        is still running (it is then left to end on its own, `ui.threads`)."""
        task = self._task
        return task is None or stop_thread(task.qthread, timeout_ms)

    def _start(self, operation: Operation, path: Path | None, job: Job) -> bool:
        if self._task is not None:
            return False
        task = SaveTask(job, self)
        task.worker.finished.connect(self._on_result)
        task.done.connect(self._on_done)
        self._task, self._operation, self._result = task, operation, None
        self.started.emit(operation, path)
        task.start()
        return True

    @Slot(object)
    def _on_result(self, result: object) -> None:
        self._result = result

    @Slot()
    def _on_done(self) -> None:
        task, operation, result = self._task, self._operation, self._result
        self._task, self._operation, self._result = None, None, None
        if task is not None:
            task.deleteLater()
        if operation is not None:
            self.finished.emit(operation, result)


# --- the preview ----------------------------------------------------------------------------


def _tally(tally: Tally) -> str:
    if tally.events == 0:
        return tr("data.preview.none")
    return tr("data.preview.tally", count=tally.events, solved=tally.solved)


def _listed(texts: Sequence[str]) -> str:
    listed = list(texts[:MAX_NAMES])
    if len(texts) > MAX_NAMES:
        listed.append(tr("data.preview.more", count=len(texts) - MAX_NAMES))
    return ", ".join(listed)


def _names(paths: Sequence[Path]) -> str:
    return _listed([path.name for path in paths])


_RESTORE_FILE_KEYS: tuple[tuple[Enum, str], ...] = (
    (FileAction.ADD, tr_key("data.preview.files_added")),
    (FileAction.REPLACE, tr_key("data.preview.files_replaced")),
)
_MERGE_FILE_KEYS: tuple[tuple[Enum, str], ...] = (
    (MergeAction.ADD, tr_key("data.preview.files_added")),
    (MergeAction.ADD_RENAMED, tr_key("data.preview.files_renamed")),
    (MergeAction.REPLACE, tr_key("data.preview.files_replaced")),
    (MergeAction.KEEP, tr_key("data.preview.files_kept")),
)
"""The file actions a preview lists, in this order. Files here already with the same bytes change
nothing, and a merge's skipped files are among its notes."""


def file_lines(preview: RestorePreview | MergePreview) -> list[str]:
    """The files the restore or merge adds and replaces (a merge also those it adds under another
    name, or keeps as they are here), by folder (§16.10)."""
    keys = _MERGE_FILE_KEYS if isinstance(preview, MergePreview) else _RESTORE_FILE_KEYS
    found: dict[tuple[FileKind, Enum], list[Path]] = defaultdict(list)
    for change in preview.files:
        found[change.kind, change.action].append(change.path)
    lines = []
    for kind in _FOLDER_ORDER:
        folder = tr(FOLDER_KEYS[kind])
        for action, key in keys:
            if paths := found.get((kind, action)):
                lines.append(tr(key, folder=folder, names=_names(paths)))
    return lines


def tombstone_text(tombstone: TombstoneMerge, clock: Clock) -> str:
    """A deletion the merge makes here (§16.10): what, on which day (this computer's local date
    of its `ord`), and how many of this computer's events and endgame attempts it removes."""
    moment = Instant(tombstone.ord, clock.now().utc_offset_s).local_time()
    day = format_day_month_year(moment.date())
    if tombstone.kind is TombstoneKind.ERASE_ALL:
        what = tr("data.preview.erase_tombstone", date=day)
    else:
        name = tombstone.set_name or ("" if tombstone.set_id is None else tombstone.set_id.hex)
        what = tr("data.preview.run_tombstone", set=name, date=day)
    if tombstone.mistakes:
        return tr("data.preview.tombstone_removes_records", what=what, count=tombstone.deletes)
    if tombstone.attempts:
        return tr("data.preview.tombstone_removes_attempts", what=what, count=tombstone.deletes)
    if tombstone.events:
        return tr("data.preview.tombstone_removes", what=what, count=tombstone.events)
    return tr("data.preview.tombstone_nothing", what=what)


class PreviewDialog(QDialog):
    """A restore, merge or undo planned, before anything changes (§16.10): where the file comes
    from, its events per set beside this computer's, the files it writes and what is lost (a
    restore or undo) or what it adds and deletes (a merge); or why it is refused, or that a
    merge has nothing new. Accepted means "Restore", "Undo" or "Merge".

    With `offer` a merge is the transfer folder's offer (§16.14): "Merge progress from *device*
    (exported *when*)?", with **Merge** (the default) and **Not now**."""

    def __init__(
        self,
        preview: RestorePreview | MergePreview,
        clock: Clock,
        parent: QWidget | None = None,
        *,
        offer: bool = False,
    ) -> None:
        super().__init__(parent)
        self.preview = preview
        merging = isinstance(preview, MergePreview)
        undoing = isinstance(preview, RestorePreview) and preview.undo_of is not None
        nothing_new = isinstance(preview, MergePreview) and preview.nothing_new
        offer = offer and merging
        if offer:
            self.setWindowTitle(tr("data.transfer.offer_title"))
        elif merging:
            self.setWindowTitle(tr("data.merge_title"))
        else:
            self.setWindowTitle(tr("data.undo") if undoing else tr("data.restore_title"))
        self.setStyleSheet(_STYLE)
        content = QVBoxLayout()
        content.setSpacing(12)
        self.title = QLabel()
        self.title.setObjectName("previewTitle")
        self.title.setWordWrap(True)
        content.addWidget(self.title)
        self.warning: QLabel | None = None
        self.attempts_warning: QLabel | None = None
        """A restore or undo: this computer's endgame attempts it removes."""
        self.puzzle_attempts_warning: QLabel | None = None
        """A restore or undo: this computer's rated puzzle attempts it removes."""
        self.mistakes_warning: QLabel | None = None
        """A restore or undo: this computer's mistake records it removes."""
        self.sets_table: QTableWidget | None = None
        self.refusal: QLabel | None = None
        self.accept_button: QPushButton | None = None
        self.source: dict[str, QLabel] = {}
        self.lines: list[QLabel] = []
        """Every other line shown: files, opening folders, notes."""
        self.deletions: QLabel | None = None
        """A merge: the deletions it makes here (§16.3), a warning when they remove events."""
        self.use_settings: QCheckBox | None = None
        """A merge: "Also use this file's settings", unticked."""

        manifest = preview.manifest
        if manifest is not None:
            content.addLayout(self._source(preview, clock))
        refusal = preview.refusal
        if refusal is not None:
            if merging:
                self.title.setText(tr("data.preview.merge_refused"))
            else:
                refused = tr("data.preview.undo_refused") if undoing else tr("data.preview.refused")
                self.title.setText(refused)
            self.refusal = QLabel(problem_text(refusal))
            self.refusal.setObjectName("previewRefusal")
            self.refusal.setWordWrap(True)
            self.refusal.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            content.addWidget(self.refusal)
        elif isinstance(preview, MergePreview):
            self._merge_plan(preview, clock, content, offer)
        else:
            self._plan(preview, undoing, clock, content)

        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addLayout(content)
        page_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        planned = refusal is None and not nothing_new
        if planned:
            if merging:
                action = tr("data.merge")
            else:
                action = tr("data.undo_action") if undoing else tr("data.restore")
            self.accept_button = QPushButton(action)
            self.accept_button.setObjectName("primaryButton")
            self.accept_button.clicked.connect(self.accept)
            buttons.addWidget(self.accept_button)
            self.cancel_button = QPushButton(
                tr("data.transfer.not_now") if offer else tr("common.cancel")
            )
        else:
            self.cancel_button = QPushButton(tr("common.close"))
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        # Cancel is the default, but Merge (which replaces nothing) is when there is one
        default = self.accept_button if merging and self.accept_button else self.cancel_button
        default.setDefault(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(16)
        layout.addWidget(scroll, 1)
        layout.addLayout(buttons)
        self.resize(580, 520 if planned else 300)
        default.setFocus(Qt.FocusReason.OtherFocusReason)

    @property
    def use_file_settings(self) -> bool:
        """A merge: whether "Also use this file's settings" is ticked."""
        return self.use_settings is not None and self.use_settings.isChecked()

    def _source(self, preview: RestorePreview | MergePreview, clock: Clock) -> QFormLayout:
        """Where the file comes from (§16.10 *Source*)."""
        manifest = preview.manifest
        assert manifest is not None
        device = tr("data.preview.this_computer") if preview.this_device else manifest.device.name
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(4)
        for key, label, value in (
            ("device", tr("data.preview.device"), device),
            ("exported", tr("data.preview.exported"), local_moment(manifest.created_ms, clock)),
            ("version", tr("data.preview.app_version"), manifest.app_version),
        ):
            field = QLabel(value)
            field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.source[key] = field
            form.addRow(QLabel(label), field)
        return form

    def _note(self, text: str, content: QVBoxLayout) -> None:
        note = QLabel(text)
        note.setObjectName("muted")
        note.setWordWrap(True)
        content.addWidget(note)

    def _add_lines(self, lines: Sequence[str], content: QVBoxLayout) -> None:
        for text in lines:
            label = QLabel(text)
            label.setWordWrap(True)
            self.lines.append(label)
            content.addWidget(label)

    def _plan(
        self, preview: RestorePreview, undoing: bool, clock: Clock, content: QVBoxLayout
    ) -> None:
        backup = preview.undo_of
        if backup is not None:
            when = local_moment(backup.created_ms, clock)
            if backup.kind is BackupKind.MERGE:
                self.title.setText(tr("data.preview.undo_merge", when=when))
            else:
                self.title.setText(tr("data.preview.undo_restore", when=when))
            explanation = tr("data.preview.undo_explanation")
        else:
            self.title.setText(tr("data.preview.restore", file=preview.path.name))
            explanation = tr("data.preview.restore_explanation")
        self._note(explanation, content)

        if preview.missing > 0:
            count = preview.missing
            self.warning = QLabel(
                tr("data.preview.undo_warning", count=count)
                if undoing
                else tr("data.preview.warning", count=count)
            )
            self.warning.setObjectName("previewWarning")
            self.warning.setWordWrap(True)
            content.addWidget(self.warning)

        if preview.sets:
            # per set: events and solves in the file and here, and what the restore removes
            removing = preview.missing > 0
            headers = [
                tr("data.preview.set"),
                tr("data.preview.in_backup") if undoing else tr("data.preview.in_file"),
                tr("data.preview.here"),
            ]
            if removing:
                headers.append(tr("data.preview.removed"))
            rows = []
            for set_preview in preview.sets:
                cells = [set_preview.name, _tally(set_preview.in_file), _tally(set_preview.here)]
                if removing:
                    missing = set_preview.missing
                    cells.append(str(missing) if missing else tr("data.preview.none"))
                rows.append(cells)
            content.addWidget(self._sets_table(headers, rows))

        attempts = preview.attempts
        if attempts.missing > 0:
            self.attempts_warning = QLabel(
                tr("data.preview.undo_attempts_warning", count=attempts.missing)
                if undoing
                else tr("data.preview.attempts_warning", count=attempts.missing)
            )
            self.attempts_warning.setObjectName("previewWarning")
            self.attempts_warning.setWordWrap(True)
            content.addWidget(self.attempts_warning)
        puzzles = preview.puzzle_attempts
        if puzzles.missing > 0:
            self.puzzle_attempts_warning = QLabel(
                tr("data.preview.undo_puzzle_attempts_warning", count=puzzles.missing)
                if undoing
                else tr("data.preview.puzzle_attempts_warning", count=puzzles.missing)
            )
            self.puzzle_attempts_warning.setObjectName("previewWarning")
            self.puzzle_attempts_warning.setWordWrap(True)
            content.addWidget(self.puzzle_attempts_warning)
        mistakes = preview.mistakes
        if mistakes.missing > 0:
            self.mistakes_warning = QLabel(
                tr("data.preview.undo_mistakes_warning", count=mistakes.missing)
                if undoing
                else tr("data.preview.mistakes_warning", count=mistakes.missing)
            )
            self.mistakes_warning.setObjectName("previewWarning")
            self.mistakes_warning.setWordWrap(True)
            content.addWidget(self.mistakes_warning)

        lines = file_lines(preview)
        if attempts.in_file or attempts.here:
            lines.append(
                tr("data.preview.endgame_attempts", in_file=attempts.in_file, here=attempts.here)
            )
        if puzzles.in_file or puzzles.here:
            lines.append(
                tr("data.preview.puzzle_attempts", in_file=puzzles.in_file, here=puzzles.here)
            )
        if mistakes.in_file or mistakes.here:
            lines.append(tr("data.preview.mistakes", in_file=mistakes.in_file, here=mistakes.here))
        if preview.openings is OpeningsAction.WRITE:
            lines.append(tr("data.preview.openings_replaced"))
        lines += [problem_text(note) for note in preview.notes]
        if preview.left_out:
            lines.append(tr("data.preview.left_out", count=preview.left_out))
        self._add_lines(lines, content)

    def _merge_plan(
        self, preview: MergePreview, clock: Clock, content: QVBoxLayout, offer: bool
    ) -> None:
        """What the merge adds, deletes (tombstones), replaces and leaves out (§16.10), or
        that it has nothing new; and the settings check box."""
        manifest = preview.manifest
        if preview.nothing_new:
            self.title.setText(tr("data.preview.nothing_new"))
            self._note(tr("data.preview.nothing_new_explanation"), content)
        elif offer and manifest is not None:
            when = local_moment(manifest.created_ms, clock)
            self.title.setText(tr("data.transfer.offer", device=manifest.device.name, when=when))
            self._note(tr("data.preview.merge_explanation"), content)
        else:
            self.title.setText(tr("data.preview.merge", file=preview.path.name))
            self._note(tr("data.preview.merge_explanation"), content)

        if preview.tombstones:  # each changes something: never "nothing new"
            texts = [tombstone_text(tombstone, clock) for tombstone in preview.tombstones]
            self.deletions = QLabel("\n".join([tr("data.preview.deletions"), *texts]))
            if any(tombstone.deletes for tombstone in preview.tombstones):
                self.deletions.setObjectName("previewWarning")
            self.deletions.setWordWrap(True)
            content.addWidget(self.deletions)

        lines: list[str] = []
        if not preview.nothing_new:
            if preview.sets:
                # per set: events and solves in the file and here, what the merge adds and
                # (beyond this computer's version of the set) leaves out
                headers = [
                    tr("data.preview.set"),
                    tr("data.preview.in_file"),
                    tr("data.preview.here"),
                    tr("data.preview.adds"),
                ]
                if preview.left_out:
                    headers.append(tr("data.preview.left_out_column"))
                rows = []
                for set_merge in preview.sets:
                    cells = [
                        set_merge.name,
                        _tally(set_merge.in_file),
                        _tally(set_merge.here),
                        _tally(set_merge.adds),
                    ]
                    if preview.left_out:
                        left_out = set_merge.left_out
                        cells.append(f"{left_out:,}" if left_out else tr("data.preview.none"))
                    rows.append(cells)
                content.addWidget(self._sets_table(headers, rows))
            lines += file_lines(preview)
            attempts = preview.attempts
            if attempts.in_file or attempts.here:
                lines.append(
                    tr(
                        "data.preview.endgame_attempts_merge",
                        in_file=attempts.in_file,
                        here=attempts.here,
                        adds=preview.stats.attempts_added,
                    )
                )
            puzzles = preview.puzzle_attempts
            if puzzles.in_file or puzzles.here:
                lines.append(
                    tr(
                        "data.preview.puzzle_attempts_merge",
                        in_file=puzzles.in_file,
                        here=puzzles.here,
                        adds=preview.stats.puzzle_attempts_added,
                    )
                )
            mistakes = preview.mistakes
            if mistakes.in_file or mistakes.here:
                lines.append(
                    tr(
                        "data.preview.mistakes_merge",
                        in_file=mistakes.in_file,
                        here=mistakes.here,
                        adds=preview.stats.mistakes_added,
                    )
                )
            if preview.openings is MergeOpeningsAction.REPLACE:
                lines.append(tr("data.preview.openings_newer"))
            elif preview.openings is MergeOpeningsAction.KEEP_NEWER:
                lines.append(tr("data.preview.openings_kept_newer"))
        if preview.covered:
            lines.append(tr("data.preview.covered", count=preview.covered))
        if preview.stats.attempts_covered:
            count = preview.stats.attempts_covered
            lines.append(tr("data.preview.attempts_covered", count=count))
        if preview.stats.puzzle_attempts_covered:
            count = preview.stats.puzzle_attempts_covered
            lines.append(tr("data.preview.puzzle_attempts_covered", count=count))
        if preview.stats.mistakes_covered:
            count = preview.stats.mistakes_covered
            lines.append(tr("data.preview.mistakes_covered", count=count))
        if preview.left_out:
            lines.append(tr("data.preview.merge_left_out", count=preview.left_out))
        lines += [
            problem_text(note)
            for note in preview.notes
            if note.kind is not ProblemKind.EVENTS_LEFT_OUT  # the line above says it
        ]
        self._add_lines(lines, content)

        if not preview.nothing_new:
            self.use_settings = QCheckBox(tr("data.preview.use_settings"))
            self.use_settings.setToolTip(tr("data.preview.use_settings_tip"))
            content.addWidget(self.use_settings)

    def _sets_table(self, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> QTableWidget:
        """The per-set table, the set's name stretched and the counts beside it."""
        table = QTableWidget(len(rows), len(headers))
        table.setHorizontalHeaderLabels(list(headers))
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(headers)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for row, cells in enumerate(rows):
            for column, text in enumerate(cells):
                table.setItem(row, column, QTableWidgetItem(text))
        height = table.horizontalHeader().sizeHint().height() + 2 * table.frameWidth()
        height += sum(table.rowHeight(row) for row in range(table.rowCount()))
        table.setFixedHeight(min(height, 260))
        self.sets_table = table
        return table


# --- dialogs --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MergeChoice:
    """The user chose Merge in the merge preview (§16.10)."""

    use_settings: bool = False
    """ "Also use this file's settings" was ticked."""


class SaveDialogs(Protocol):
    def choose_export(self, suggested: Path) -> Path | None:
        """Ask where to export, starting at `suggested` (folder and default name)."""
        ...

    def choose_save_file(self, folder: Path) -> Path | None:
        """Ask for a `*.wpsave` file to restore, starting in `folder`."""
        ...

    def choose_merge_file(self, folder: Path) -> Path | None:
        """Ask for another device's `*.wpsave` file to merge, starting in `folder`."""
        ...

    def confirm(self, preview: RestorePreview) -> bool:
        """Show the preview; whether the user chose Restore (or Undo). A refusal only shows."""
        ...

    def confirm_merge(self, preview: MergePreview) -> MergeChoice | None:
        """Show the merge preview; the user's choice if they chose Merge, else `None`. A refusal
        or "Nothing new in this file." only shows."""
        ...

    def offer_merge(self, preview: MergePreview) -> MergeChoice | None:
        """Offer a transfer folder file's merge with its preview (§16.14); the user's choice if
        they chose Merge, else `None` ("Not now", or the dialog closed)."""
        ...

    def choose_transfer_folder(self, folder: Path) -> Path | None:
        """Ask for the transfer folder, starting in `folder`."""
        ...


class QtSaveDialogs:
    """`SaveDialogs` as Qt file dialogs and the `PreviewDialog`, over `parent`."""

    def __init__(self, parent: QWidget, clock: Clock) -> None:
        self._parent = parent
        self._clock = clock

    def choose_export(self, suggested: Path) -> Path | None:
        name, _ = QFileDialog.getSaveFileName(
            self._parent, tr("data.export_title"), str(suggested), tr("data.file_filter")
        )
        if not name:
            return None
        path = Path(name)
        return path if path.suffix.lower() == SUFFIX else path.with_name(path.name + SUFFIX)

    def choose_save_file(self, folder: Path) -> Path | None:
        return self._open(tr("data.restore_title"), folder)

    def choose_merge_file(self, folder: Path) -> Path | None:
        return self._open(tr("data.merge_title"), folder)

    def _open(self, title: str, folder: Path) -> Path | None:
        name, _ = QFileDialog.getOpenFileName(
            self._parent, title, str(folder), tr("data.file_filter")
        )
        return Path(name) if name else None

    def confirm(self, preview: RestorePreview) -> bool:
        dialog = PreviewDialog(preview, self._clock, self._parent)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return accepted and preview.ok

    def confirm_merge(self, preview: MergePreview) -> MergeChoice | None:
        return self._merge(PreviewDialog(preview, self._clock, self._parent))

    def offer_merge(self, preview: MergePreview) -> MergeChoice | None:
        return self._merge(PreviewDialog(preview, self._clock, self._parent, offer=True))

    @staticmethod
    def _merge(dialog: PreviewDialog) -> MergeChoice | None:
        preview = dialog.preview
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        use_settings = dialog.use_file_settings
        dialog.deleteLater()
        if not accepted or not isinstance(preview, MergePreview):
            return None
        if not preview.ok or preview.nothing_new:
            return None
        return MergeChoice(use_settings)

    def choose_transfer_folder(self, folder: Path) -> Path | None:
        name = QFileDialog.getExistingDirectory(
            self._parent, tr("data.transfer.choose_title"), str(folder)
        )
        return Path(name) if name else None


# --- the transfer folder --------------------------------------------------------------------


def transfer_problem_text(problem: Problem, folder: Path | None) -> str:
    """A transfer folder problem (§16.14, §16.15): a file of the folder that was skipped is named
    first, then why."""
    text = problem_text(problem)
    path = problem.path
    if folder is None or path is None or path == folder or path.parent != folder:
        return text
    return tr("data.transfer.skipped", file=path.name) + "\n" + text


class Round(Enum):
    """Why the transfer folder is looked at (§16.14)."""

    STARTUP = "startup"
    """Offers only, each shown once the main window shows the home screen."""
    SYNC = "sync"
    """ "Sync now": offers, then this device's file is written."""


class Activity(Enum):
    """What a round of `TransferSync` is doing."""

    IDLE = "idle"
    PLANNING = "planning"
    OFFERING = "offering"
    """An offer is shown, or waits until offers may be shown (the home screen)."""
    MERGING = "merging"
    EXPORTING = "exporting"


def _always() -> bool:
    return True


class TransferSync(QObject):
    """The transfer folder's rounds (§16.14), one at a time, through `SaveFiles` (so never at
    the same time as the Data tab's operations).

    A round plans the folder in the worker (`Operation.OFFERS`; files with nothing new are
    remembered as merged there), then offers the files one at a time, oldest first, while
    `may_offer` allows (the window: on the home screen; `offer_pending` when it next shows).
    Merge merges as §16.12 (`Operation.MERGE`: the window stops the solving view and rereads
    everything after), then the rest are planned again; Not now leaves the file for the next
    round. "Sync now" then writes this device's file. Only the operations it started are its
    own; it carries on in a later turn of the event loop, after every other slot saw the
    result."""

    changed = Signal()
    """The activity, the problems or the last round's merges changed (the Data tab's status)."""

    def __init__(self, save_files: SaveFiles, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.save_files = save_files
        self._round: Round | None = None
        self._folder: Path | None = None
        self._dialogs: SaveDialogs | None = None
        self._may_offer: Callable[[], bool] = _always
        self._activity = Activity.IDLE
        self._offers: list[MergePreview] = []
        self._declined: set[Path] = set()
        """Files the user said "Not now" to, or whose merge failed, in this round."""
        self._pending: Callable[[], bool] | None = None
        """A job to start once `SaveFiles` is free again."""
        self._starting = False
        self._mine = False
        """The running operation is this round's."""
        self._result: object = None
        self._showing = False
        self._plan_problems: tuple[Problem, ...] = ()
        self._failures: tuple[Problem, ...] = ()
        self.merged_from: tuple[str, ...] = ()
        """The devices whose progress this round (or the last) merged."""
        self.last_export: ExportResult | None = None
        """The last "Sync now" export."""
        save_files.started.connect(self._on_started)
        save_files.finished.connect(self._on_finished)

    @property
    def round(self) -> Round | None:
        return self._round

    @property
    def activity(self) -> Activity:
        return self._activity

    @property
    def folder(self) -> Path | None:
        """The folder of the running round, or of the last one."""
        return self._folder

    @property
    def problems(self) -> tuple[Problem, ...]:
        """The last round's: the folder's problems, the files skipped (unreadable or refused),
        a merge or export that failed; each once (a missing folder is the scan's and the
        export's)."""
        return tuple(dict.fromkeys((*self._plan_problems, *self._failures)))

    def start(
        self,
        round: Round,
        folder: Path,
        dialogs: SaveDialogs,
        *,
        may_offer: Callable[[], bool] = _always,
    ) -> bool:
        """Start a round on `folder`; whether it started. "Sync now" while startup offers wait
        for the home screen takes them over and offers them at once."""
        if self._round is not None:
            if (
                round is Round.SYNC
                and self._round is Round.STARTUP
                and self._activity is Activity.OFFERING
                and not self._showing
                and folder == self._folder
            ):
                self._round, self._dialogs, self._may_offer = round, dialogs, may_offer
                self.changed.emit()
                QTimer.singleShot(0, self._offer_next)
                return True
            return False
        self._round, self._folder, self._dialogs, self._may_offer = (
            round,
            folder,
            dialogs,
            may_offer,
        )
        self._declined = set()
        self._plan_problems, self._failures, self.merged_from = (), (), ()
        self._plan()
        return True

    def offer_pending(self) -> None:
        """Offers may be shown again (the home screen shows): show one that waited."""
        if self._activity is Activity.OFFERING and not self._showing:
            QTimer.singleShot(0, self._offer_next)

    # -- steps ------------------------------------------------------------------------------

    def _run(self, activity: Activity, start: Callable[[], bool]) -> None:
        self._activity = activity
        self._starting = True
        try:
            started = start()
        finally:
            self._starting = False
        self._pending = None if started else start  # busy: tried again when it is free
        self.changed.emit()

    def _plan(self) -> None:
        folder, skip = self._folder, frozenset(self._declined)
        assert folder is not None
        self._run(Activity.PLANNING, lambda: self.save_files.plan_offers(folder, skip=skip))

    @Slot(object, object)
    def _on_started(self, _operation: object, _path: object) -> None:
        self._mine = self._starting

    @Slot(object, object)
    def _on_finished(self, _operation: object, result: object) -> None:
        mine, self._mine = self._mine, False
        if mine:
            self._result = result
            QTimer.singleShot(0, self._advance)
        elif self._pending is not None:
            QTimer.singleShot(0, self._retry)

    def _retry(self) -> None:
        start = self._pending
        if start is not None and self.save_files.busy is None:
            self._run(self._activity, start)

    def _advance(self) -> None:
        result, self._result = self._result, None
        if isinstance(result, TransferPlan):
            self._plan_problems = result.problems
            self._offers = list(result.offers)
            self._activity = Activity.OFFERING
            self.changed.emit()
            self._offer_next()
        elif isinstance(result, MergeResult):
            preview = result.preview
            if result.merged and preview.manifest is not None:
                self.merged_from = (*self.merged_from, preview.manifest.device.name)
            elif result.problems or not preview.nothing_new:  # the window showed why
                self._declined.add(preview.path)
                self._failures = (*self._failures, *result.problems)
            self._plan()  # the rest again: what was merged may be in them too
        elif isinstance(result, ExportResult):
            self.last_export = result
            self._failures = (*self._failures, *result.problems)
            self._end()
        else:  # the job raised (a bug, logged)
            self._failures = (*self._failures, Problem(ProblemKind.FAILED, ""))
            self._end()

    def _offer_next(self) -> None:
        if self._activity is not Activity.OFFERING or self._showing:
            return
        if not self._offers:
            folder = self._folder
            if self._round is Round.SYNC and folder is not None:
                self._run(Activity.EXPORTING, lambda: self.save_files.export_own(folder))
            else:
                self._end()
            return
        if not self._may_offer():
            return  # `offer_pending` shows it
        preview = self._offers.pop(0)
        assert self._dialogs is not None
        self._showing = True
        try:
            choice = self._dialogs.offer_merge(preview)
        finally:
            self._showing = False
        if choice is None:  # Not now: offered again next time
            self._declined.add(preview.path)
            self._offer_next()
            return
        use_settings = choice.use_settings
        self._run(
            Activity.MERGING,
            lambda: self.save_files.merge(preview.path, use_settings=use_settings),
        )

    def _end(self) -> None:
        self._round, self._dialogs, self._may_offer = None, None, _always
        self._activity, self._offers, self._pending = Activity.IDLE, [], None
        self.changed.emit()


# --- waiting on quit ------------------------------------------------------------------------


class _Outcome(QObject):
    def __init__(self, loop: QEventLoop) -> None:
        super().__init__()
        self.result: object = None
        self.done = False
        self._loop = loop

    @Slot(object)
    def take(self, result: object) -> None:
        self.result = result

    @Slot()
    def finish(self) -> None:
        self.done = True
        self._loop.quit()


_left_running: list[SaveTask] = []
"""Jobs `wait_for_job` stopped waiting for, kept until the process ends (their threads are in
`ui.threads`)."""


def wait_for_job(job: Job, timeout_ms: int) -> tuple[bool, object]:
    """Run `job` in a worker thread and wait up to `timeout_ms` for it while the window still
    paints (the export on quit, §16.14): `(True, its result)`, or `(False, None)` when it still
    runs then. It is then left to end on its own; the process waits for it (§8 Quitting)."""
    loop = QEventLoop()
    outcome = _Outcome(loop)
    task = SaveTask(job)
    task.worker.finished.connect(outcome.take)
    task.done.connect(outcome.finish)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(timeout_ms)
    task.start()
    loop.exec()
    timer.stop()
    if outcome.done:
        task.deleteLater()
        return True, outcome.result
    stop_thread(task.qthread, 0)
    _left_running.append(task)
    return False, None
