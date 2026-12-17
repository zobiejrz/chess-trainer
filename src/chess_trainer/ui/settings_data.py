"""The settings dialog's Data tab: this computer's name, the save file, the transfer folder and
the danger zone. See SPEC.md §8 (Data) and §16.

*This computer* edits the device name (§16.1), saved at once when Return is pressed or the field
loses focus, never a pending edit. *Save file* exports this device's save file, restores one,
merges another device's and undoes the last restore or merge; each runs in `SaveFiles`'s worker
thread (the main window stops the solving view first and rereads everything after), while the
tab's controls are disabled and a status line says what is happening, then what was done with
any problems. The file dialogs start in the folder last used by one of them, else Restore in
`backups/` and Export and Merge in the home folder. The tab follows up only the operations it
started: the transfer folder's run through the same worker. *Transfer folder* chooses or clears
the folder and the export on quit, as pending edits of the dialog (§9.1), and "Sync now" runs a
`TransferSync` round (§16.14); its status line says when this computer last wrote its file there
and lists the folder's problems, looking again whether the folder is there whenever the tab shows
or the app becomes active (a drive plugged in or out meanwhile). *Danger zone* erases all training
history, or clears every set's mistakes (§5.4 *Mistakes*; the rated puzzles' are cleared only
here), each after a confirmation.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QGuiApplication, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.savefile import (
    BackupKind,
    Device,
    ExportResult,
    MergePreview,
    MergeResult,
    Problem,
    ProblemKind,
    RestorePreview,
    RestoreResult,
    default_name,
    folder_missing,
    last_written,
    undo_target,
)
from chess_trainer.settings import Settings
from chess_trainer.storage import EventStore
from chess_trainer.storage.sync_meta import DEVICE_NAME_MAX, DeviceNameError, check_device_name
from chess_trainer.ui.formatting import format_size
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.save_dialogs import (
    Activity,
    Operation,
    QtSaveDialogs,
    Round,
    SaveDialogs,
    SaveFiles,
    TransferSync,
    local_moment,
    problem_text,
    transfer_problem_text,
    undo_tip,
)

_log = logging.getLogger(__name__)

FOLDER_WIDTH = 360
"""Pixels of the transfer folder's path, elided in the middle beyond them."""

Confirm = Callable[[str, str, str], bool]
"""`(title, text, action)` → whether the user accepted; Cancel is the default."""


@dataclass(frozen=True, slots=True)
class DataContext:
    """What the Data tab acts on; the main window gives it."""

    store: EventStore
    """The UI thread's store: the device name."""
    save_files: SaveFiles
    dialogs: SaveDialogs | None = None
    """The file dialogs and the preview; `None`: Qt's."""
    transfer: TransferSync | None = None
    """The transfer folder's rounds (§16.14); `None`: no such section."""


def name_problem(name: str) -> str | None:
    """Why `name` is not a valid device name (§16.1), in the user's language; `None` if it is."""
    try:
        check_device_name(name)
    except DeviceNameError:
        trimmed = name.strip()
        if not trimmed:
            return tr("data.name_empty")
        if len(trimmed) > DEVICE_NAME_MAX:
            return tr("data.name_too_long", count=DEVICE_NAME_MAX)
        return tr("data.name_control")
    return None


def _label(object_name: str) -> QLabel:
    label = QLabel()
    label.setObjectName(object_name)
    label.setWordWrap(True)
    return label


class DataTab(QWidget):
    """The Data tab's sections; without a `DataContext` only the danger zone (and without
    `erase_data` and `clear_mistakes` not even that). `edit` makes pending edits of the dialog
    (`transfer_folder`, `transfer_export_on_quit`); the dialog shows its draft with
    `show_transfer`."""

    def __init__(
        self,
        data: DataContext | None,
        *,
        erase_data: Callable[[], object] | None,
        confirm: Confirm,
        edit: Callable[..., object] | None = None,
        clear_mistakes: Callable[[], object] | None = None,
    ) -> None:
        super().__init__()
        self._texts = Texts()
        self._data = data
        self._erase_data = erase_data
        self._clear_mistakes = clear_mistakes
        self._confirm = confirm
        self._edit = edit
        self._dialogs: SaveDialogs | None = None
        self._folder: Path | None = None
        """The folder last chosen in one of the file dialogs, in this run."""
        self._starting = False
        self._own = False
        """The running operation is one this tab started (not the transfer folder's)."""
        self._values = Settings()
        """The dialog's draft: the transfer folder settings shown."""
        self._saved = Settings()
        """The saved settings: "Sync now" uses the saved folder."""
        self._looked: tuple[tuple[Path, str], bool, int | None] | None = None
        """Of the saved folder and the device name: whether the folder is there and
        `last_written`; looked at when the tab shows, the app becomes active or a round changes
        something (not on every edit of the dialog)."""
        if data is not None:
            self._dialogs = data.dialogs or QtSaveDialogs(self, data.store.clock)

        self.computer = QWidget()
        self.computer.setLayout(self._build_computer())
        self.save_file = QWidget()
        self.save_file.setLayout(self._build_save_file())
        self.transfer = QWidget()
        self.transfer.setLayout(self._build_transfer())
        self.danger = QWidget()
        self.danger.setLayout(self._build_danger_zone())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        for section in (self.computer, self.save_file, self.transfer, self.danger):
            layout.addWidget(section)
        layout.addStretch(1)
        self.computer.setVisible(data is not None)
        self.save_file.setVisible(data is not None)
        self.transfer.setVisible(data is not None and data.transfer is not None)
        self.danger.setVisible(erase_data is not None or clear_mistakes is not None)
        for row, button, action in (
            (self.erase_row, self.erase_button, erase_data),
            (self.clear_mistakes_row, self.clear_mistakes_button, clear_mistakes),
        ):
            row.setVisible(action is not None)
            button.setVisible(action is not None)

        if data is not None:
            data.save_files.started.connect(self._on_started)
            data.save_files.finished.connect(self._on_finished)
            if data.transfer is not None:
                data.transfer.changed.connect(self._on_transfer_changed)
                app = QGuiApplication.instance()
                if isinstance(app, QGuiApplication):
                    app.applicationStateChanged.connect(self._on_application_state)
            self.refresh()
            if data.save_files.busy is not None:
                self._set_enabled(False)
        on_language_changed(self, self.retranslate)

    # -- sections ---------------------------------------------------------------------------

    def _section(self, key: str, object_name: str = "sectionTitle") -> QLabel:
        label = QLabel()
        label.setObjectName(object_name)
        self._texts.bind(label.setText, key)
        return label

    def _button(self, key: str, tip: str | None, slot: Callable[[], None]) -> QPushButton:
        button = QPushButton()
        button.setAutoDefault(False)
        self._texts.bind(button.setText, key)
        if tip is not None:
            self._texts.bind(button.setToolTip, tip)
        button.clicked.connect(slot)
        return button

    def _build_computer(self) -> QVBoxLayout:
        self.name_problem = _label("problems")
        self.name_problem.hide()
        self.name_edit = QLineEdit()
        self.name_edit.setMinimumWidth(240)
        self._texts.bind(self.name_edit.setAccessibleName, "data.name")
        self.name_edit.editingFinished.connect(self.save_name)
        self.name_edit.textEdited.connect(self.name_problem.hide)
        note = _label("muted")
        self._texts.bind(note.setText, "data.name_note")
        field = QVBoxLayout()
        field.setSpacing(4)
        row = QHBoxLayout()
        row.addWidget(self.name_edit)
        row.addStretch(1)
        field.addLayout(row)
        field.addWidget(self.name_problem)
        field.addWidget(note)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        name_label = QLabel()
        self._texts.bind(name_label.setText, "data.name")
        form.addRow(name_label, field)
        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("data.this_computer")))
        column.addLayout(form)
        return column

    def _build_save_file(self) -> QVBoxLayout:
        self.export_button = self._button(
            tr_key("data.export"), tr_key("data.export_tip"), self.export
        )
        self.restore_button = self._button(
            tr_key("data.restore_button"), tr_key("data.restore_tip"), self.restore
        )
        self.merge_button = self._button(
            tr_key("data.merge_button"), tr_key("data.merge_tip"), self.merge
        )
        self.undo_button = self._button(tr_key("data.undo"), None, self.undo)
        buttons = QHBoxLayout()
        for button in (
            self.export_button,
            self.restore_button,
            self.merge_button,
            self.undo_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        note = _label("muted")
        self._texts.bind(note.setText, "data.save_file_note")
        self.status_label = _label("muted")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.hide()
        self.problems_label = _label("problems")
        self.problems_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.problems_label.hide()
        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("data.save_file")))
        column.addWidget(note)
        column.addLayout(buttons)
        column.addWidget(self.status_label)
        column.addWidget(self.problems_label)
        return column

    def _build_transfer(self) -> QVBoxLayout:
        self.transfer_folder_label = QLabel()
        self.transfer_folder_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.choose_folder_button = self._button(
            tr_key("data.transfer.choose"), tr_key("data.transfer.choose_tip"), self.choose_folder
        )
        self.clear_folder_button = self._button(
            tr_key("data.transfer.clear"), tr_key("data.transfer.clear_tip"), self.clear_folder
        )
        self.export_on_quit_box = QCheckBox()
        self._texts.bind(self.export_on_quit_box.setText, "data.transfer.export_on_quit")
        self.export_on_quit_box.toggled.connect(self._on_export_on_quit)
        self.sync_button = self._button(
            tr_key("data.transfer.sync_now"), tr_key("data.transfer.sync_now_tip"), self.sync_now
        )
        note = _label("muted")
        self._texts.bind(note.setText, "data.transfer.note")
        folder_row = QHBoxLayout()
        folder_label = QLabel()
        self._texts.bind(folder_label.setText, "data.transfer.folder")
        folder_row.addWidget(folder_label)
        folder_row.addWidget(self.transfer_folder_label, 1)
        folder_row.addWidget(self.choose_folder_button)
        folder_row.addWidget(self.clear_folder_button)
        sync_row = QHBoxLayout()
        sync_row.addWidget(self.export_on_quit_box)
        sync_row.addStretch(1)
        sync_row.addWidget(self.sync_button)
        self.transfer_status = _label("muted")
        self.transfer_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.transfer_status.hide()
        self.transfer_problems = _label("problems")
        self.transfer_problems.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.transfer_problems.hide()
        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("data.transfer.title")))
        column.addWidget(note)
        column.addLayout(folder_row)
        column.addLayout(sync_row)
        column.addWidget(self.transfer_status)
        column.addWidget(self.transfer_problems)
        return column

    def _build_danger_zone(self) -> QVBoxLayout:
        self.erase_row, self.erase_button = self._danger_row(
            tr_key("settings.erase_note"), tr_key("settings.erase"), self.erase_data
        )
        self.clear_mistakes_row, self.clear_mistakes_button = self._danger_row(
            tr_key("settings.clear_mistakes_note"),
            tr_key("settings.clear_mistakes"),
            self.clear_mistakes,
        )
        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("settings.danger_zone"), "dangerTitle"))
        column.addWidget(self.clear_mistakes_row)
        column.addWidget(self.erase_row)
        return column

    def _danger_row(
        self, note_key: str, action_key: str, action: Callable[[], object]
    ) -> tuple[QWidget, QPushButton]:
        """A note and its red button."""
        note = _label("muted")
        self._texts.bind(note.setText, note_key)
        button = QPushButton()
        button.setObjectName("dangerButton")
        button.setAutoDefault(False)
        self._texts.bind(button.setText, action_key)
        button.clicked.connect(lambda _checked=False: action())
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(note, 1)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        return row, button

    # -- state ------------------------------------------------------------------------------

    def retranslate(self) -> None:
        self._texts.apply()
        if self._data is not None:
            self._show_undo()
        self.show_transfer(self._values, self._saved)

    def refresh(self) -> None:
        """Show the device name (unless it is being edited), whether Undo is possible and the
        transfer folder's status."""
        data = self._data
        if data is None:
            return
        if not self.name_edit.hasFocus():
            self.name_edit.setText(data.store.device_name)
            self.name_problem.hide()
        self._show_undo()
        self._looked = None
        self._show_transfer_status()

    def _show_undo(self) -> None:
        assert self._data is not None
        save_files = self._data.save_files
        target = undo_target(save_files.paths.backups_dir)
        self.undo_button.setToolTip(undo_tip(target, save_files.clock))
        self.undo_button.setEnabled(target is not None and save_files.busy is None)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    @property
    def busy(self) -> bool:
        return self._data is not None and self._data.save_files.busy is not None

    def _set_enabled(self, enabled: bool) -> None:
        for widget in (
            self.name_edit,
            self.export_button,
            self.restore_button,
            self.merge_button,
            self.choose_folder_button,
            self.erase_button,
            self.clear_mistakes_button,
        ):
            widget.setEnabled(enabled)
        if enabled:
            self._show_undo()
        else:
            self.undo_button.setEnabled(False)
        self._show_transfer_buttons()

    def _show_status(self, text: str, problems: tuple[Problem, ...] = ()) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))
        lines = [problem_text(problem) for problem in problems]
        self.problems_label.setText("\n\n".join(lines))
        self.problems_label.setVisible(bool(lines))

    # -- the device name --------------------------------------------------------------------

    def save_name(self) -> None:
        """Save the name typed (§16.1); an invalid one shows its problem and is not saved."""
        data = self._data
        if data is None:
            return
        text = self.name_edit.text()
        problem = name_problem(text)
        if problem is None:
            try:
                if text.strip() != data.store.device_name:
                    data.store.device_name = text
            except DeviceNameError:  # the rules above are the store's: should not happen
                problem = tr("data.name_control")
        if problem is not None:
            self.name_problem.setText(problem)
            self.name_problem.show()
            return
        self.name_problem.hide()
        self.name_edit.setText(data.store.device_name)

    # -- save files -------------------------------------------------------------------------

    def _start(self, start: Callable[[], bool]) -> None:
        """Start one of this tab's operations; the slots below follow up only those."""
        self._starting = True
        try:
            start()
        finally:
            self._starting = False

    def _start_folder(self, default: Path) -> Path:
        if self._folder is not None:
            return self._folder
        return default if default.is_dir() else Path.home()

    def export(self) -> None:
        """Ask where (with the default name, §16.9), then export in the worker."""
        data, dialogs = self._data, self._dialogs
        if data is None or dialogs is None or self.busy:
            return
        today = data.store.clock.now().local_time().date()
        name = default_name(data.store.device_name, today)
        chosen = dialogs.choose_export(self._start_folder(Path.home()) / name)
        if chosen is None:
            return
        self._folder = chosen.parent
        self._start(lambda: data.save_files.export(chosen))

    def restore(self) -> None:
        """Ask for a save file, then read and plan its restore in the worker (§16.10)."""
        data, dialogs = self._data, self._dialogs
        if data is None or dialogs is None or self.busy:
            return
        chosen = dialogs.choose_save_file(self._start_folder(data.save_files.paths.backups_dir))
        if chosen is None:
            return
        self._folder = chosen.parent
        self._start(lambda: data.save_files.preview_restore(chosen))

    def merge(self) -> None:
        """Ask for another device's save file, then read and plan its merge in the worker
        (§16.10, §16.12)."""
        data, dialogs = self._data, self._dialogs
        if data is None or dialogs is None or self.busy:
            return
        chosen = dialogs.choose_merge_file(self._start_folder(Path.home()))
        if chosen is None:
            return
        self._folder = chosen.parent
        self._start(lambda: data.save_files.preview_merge(chosen))

    def undo(self) -> None:
        """Plan "Undo last restore or merge" in the worker, then preview it (§16.13)."""
        if self._data is not None and not self.busy:
            self._start(self._data.save_files.preview_undo)

    @Slot(object, object)
    def _on_started(self, operation: object, path: object) -> None:
        assert isinstance(operation, Operation)
        self._own = self._starting
        if self._own:
            self._show_busy(operation, path if isinstance(path, Path) else None)
        else:  # the transfer folder's: its status line says what it does
            self._set_enabled(False)

    def _show_busy(self, operation: Operation, path: Path | None) -> None:
        self._set_enabled(False)
        name = "" if path is None else path.name
        match operation:
            case Operation.EXPORT:
                self._show_status(tr("data.status.exporting", file=name))
            case Operation.PREVIEW:
                self._show_status(tr("data.status.reading", file=name) if name else "")
            case Operation.RESTORE:
                self._show_status(tr("data.status.restoring", file=name))
            case Operation.MERGE:
                self._show_status(tr("data.status.merging", file=name))
            case Operation.UNDO:
                self._show_status(tr("data.status.undoing"))

    @Slot(object, object)
    def _on_finished(self, operation: object, result: object) -> None:
        own, self._own = self._own, False
        self._set_enabled(True)
        if not own:  # never this tab's previews or dialogs for another's operation
            return
        if isinstance(result, ExportResult):
            self._show_exported(result)
        elif isinstance(result, RestorePreview):
            self._show_status("")
            self._confirm_preview(result)
        elif isinstance(result, MergePreview):
            self._show_status("")
            self._confirm_merge(result)
        elif isinstance(result, RestoreResult):
            self._show_restored(operation is Operation.UNDO, result)
        elif isinstance(result, MergeResult):
            self._show_merged(result)
        else:  # the job raised (a bug, logged)
            self._show_status(tr("data.problem.failed"))

    def _show_exported(self, result: ExportResult) -> None:
        if result.path is not None and result.size is not None:
            text = tr("data.status.exported", file=str(result.path), size=format_size(result.size))
        else:
            text = tr("data.status.export_failed")
        self._show_status(text, result.problems)

    def _confirm_preview(self, preview: RestorePreview) -> None:
        """Show the preview; on Restore (or Undo) run it, which plans again (§16.11)."""
        data, dialogs = self._data, self._dialogs
        if data is None or dialogs is None or not dialogs.confirm(preview) or not preview.ok:
            return
        if preview.undo_of is not None:
            self._start(data.save_files.undo)
        else:
            self._start(lambda: data.save_files.restore(preview.path))

    def _confirm_merge(self, preview: MergePreview) -> None:
        """Show the merge preview; on Merge run it, which plans again (§16.12). A refusal and
        "Nothing new in this file." only show, and write nothing (no backup either)."""
        data, dialogs = self._data, self._dialogs
        if data is None or dialogs is None:
            return
        choice = dialogs.confirm_merge(preview)
        if choice is None or not preview.ok or preview.nothing_new:
            return
        use_settings = choice.use_settings
        self._start(lambda: data.save_files.merge(preview.path, use_settings=use_settings))

    def _show_merged(self, result: MergeResult) -> None:
        manifest = result.preview.manifest
        if result.merged:
            if manifest is None or result.preview.this_device:
                text = tr("data.status.merged_here")
            else:
                text = tr("data.status.merged", device=manifest.device.name)
        elif result.preview.nothing_new and not result.problems:  # by the time it ran
            text = tr("data.status.nothing_new", file=result.preview.path.name)
        else:
            text = tr("data.status.merge_failed")
        self._show_status(text, result.problems)

    def _show_restored(self, undoing: bool, result: RestoreResult) -> None:
        assert self._data is not None
        clock = self._data.save_files.clock
        manifest = result.preview.manifest
        if not result.restored:
            text = tr("data.status.undo_failed") if undoing else tr("data.status.restore_failed")
        elif undoing:
            backup = result.preview.undo_of
            when = "" if backup is None else local_moment(backup.created_ms, clock)
            if backup is not None and backup.kind is BackupKind.MERGE:
                text = tr("data.status.undone_merge", when=when)
            else:
                text = tr("data.status.undone_restore", when=when)
        elif manifest is None or result.preview.this_device:
            text = tr("data.status.restored_here")
        else:
            text = tr("data.status.restored", device=manifest.device.name)
        self._show_status(text, result.problems)

    # -- the transfer folder ----------------------------------------------------------------

    def show_transfer(self, values: Settings, saved: Settings) -> None:
        """Show the draft's transfer folder settings (`values`); "Sync now" uses `saved`'s
        folder. Called by the dialog whenever its draft is shown."""
        self._values, self._saved = values, saved
        folder = values.transfer_folder
        label = self.transfer_folder_label
        if folder is None:
            label.setText(tr("data.transfer.not_set"))
            label.setToolTip("")
        else:
            metrics = label.fontMetrics()
            label.setText(metrics.elidedText(folder, Qt.TextElideMode.ElideMiddle, FOLDER_WIDTH))
            label.setToolTip(folder)
        if self.export_on_quit_box.isChecked() != values.transfer_export_on_quit:
            self.export_on_quit_box.setChecked(values.transfer_export_on_quit)
        self._show_transfer_status()

    def _saved_folder(self) -> Path | None:
        folder = self._saved.transfer_folder
        return None if folder is None else Path(folder)

    def _show_transfer_buttons(self) -> None:
        data = self._data
        free = data is not None and data.save_files.busy is None
        self.clear_folder_button.setEnabled(free and self._values.transfer_folder is not None)
        transfer = None if data is None else data.transfer
        waiting = (
            transfer is not None
            and transfer.round is Round.STARTUP
            and transfer.activity is Activity.OFFERING
        )
        idle = transfer is not None and (transfer.round is None or waiting)
        self.sync_button.setEnabled(free and idle and self._saved_folder() is not None)

    def _look(self, folder: Path) -> tuple[bool, int | None]:
        """Whether `folder` is there, and when this computer last wrote its file to it."""
        assert self._data is not None
        store = self._data.store
        device = Device(store.device_id, store.device_name)
        key = (folder, device.name)
        if self._looked is None or self._looked[0] != key:
            self._looked = key, folder.is_dir(), last_written(folder, device)
        return self._looked[1], self._looked[2]

    @Slot()
    def _on_transfer_changed(self) -> None:
        self._looked = None  # a round may have written this device's file
        self._show_transfer_status()

    def _on_application_state(self, state: Qt.ApplicationState) -> None:
        """Back in the app: the transfer folder's drive may have been plugged in or out."""
        if state == Qt.ApplicationState.ApplicationActive and self.isVisible():
            self._looked = None
            self._show_transfer_status()

    def _show_transfer_status(self) -> None:
        """When this computer last wrote its file to the saved folder, what a round is doing,
        and the last round's problems, except that whether the folder is there is looked at
        afresh (§8 Data, §16.14)."""
        self._show_transfer_buttons()
        data = self._data
        if data is None or data.transfer is None:
            return
        transfer, folder = data.transfer, self._saved_folder()
        found, written = (False, None) if folder is None else self._look(folder)
        match transfer.activity:
            case Activity.PLANNING:
                text = tr("data.transfer.status.looking")
            case Activity.OFFERING:
                text = tr("data.transfer.status.offering")
            case Activity.MERGING:
                text = tr("data.transfer.status.merging")
            case Activity.EXPORTING:
                text = tr("data.transfer.status.saving")
            case Activity.IDLE if folder is None:
                text = ""
            case Activity.IDLE:
                lines = []
                if transfer.folder == folder and transfer.merged_from:
                    names = ", ".join(transfer.merged_from)
                    lines.append(tr("data.transfer.status.merged", devices=names))
                if written is not None:
                    when = local_moment(written, data.save_files.clock)
                    lines.append(tr("data.transfer.status.written", when=when))
                elif found:  # a folder that is not there says so in its problem
                    lines.append(tr("data.transfer.status.never_written"))
                text = "\n".join(lines)
        self.transfer_status.setText(text)
        self.transfer_status.setVisible(bool(text))
        shown = transfer.problems if folder is not None and transfer.folder == folder else ()
        shown = tuple(p for p in shown if p.kind is not ProblemKind.FOLDER_MISSING)
        if folder is not None and not found:
            shown = (folder_missing(folder), *shown)
        problems = [transfer_problem_text(p, folder) for p in shown]
        self.transfer_problems.setText("\n\n".join(problems))
        self.transfer_problems.setVisible(bool(problems))

    def choose_folder(self) -> None:
        """Ask for the transfer folder: a pending edit (§9.1)."""
        dialogs, edit = self._dialogs, self._edit
        if dialogs is None or edit is None:
            return
        current = self._values.transfer_folder
        start = Path(current) if current is not None and Path(current).is_dir() else Path.home()
        chosen = dialogs.choose_transfer_folder(start)
        if chosen is None:
            return
        try:
            edit(transfer_folder=str(chosen.absolute()))
        except ValueError:  # beyond what the setting holds (§9.1)
            _log.warning("not a transfer folder the settings can hold: %s", chosen)

    def clear_folder(self) -> None:
        """No transfer folder: a pending edit (§9.1)."""
        if self._edit is not None:
            self._edit(transfer_folder=None)

    def _on_export_on_quit(self, checked: bool) -> None:
        if self._edit is not None:
            self._edit(transfer_export_on_quit=checked)

    def sync_now(self) -> None:
        """Offer the other devices' files in the saved folder, then write this device's
        (§16.14)."""
        data, dialogs, folder = self._data, self._dialogs, self._saved_folder()
        if data is None or data.transfer is None or dialogs is None or folder is None:
            return
        if not self.busy:
            data.transfer.start(Round.SYNC, folder, dialogs)

    # -- danger zone ------------------------------------------------------------------------

    def erase_data(self) -> None:
        """Ask "Are you sure?" (Cancel by default), then erase the training history."""
        if self._erase_data is None or self.busy:
            return
        if self._confirm(tr("settings.erase"), tr("settings.erase_text"), tr("settings.erase")):
            self._erase_data()

    def clear_mistakes(self) -> None:
        """Ask "Are you sure?" (Cancel by default), then clear every set's mistakes, the rated
        puzzles' included (§5.4 *Mistakes*)."""
        if self._clear_mistakes is None or self.busy:
            return
        title = tr("settings.clear_mistakes")
        if self._confirm(title, tr("settings.clear_mistakes_text"), title):
            self._clear_mistakes()
