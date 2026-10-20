"""The report view's **Generate Puzzles** dialog. See SPEC.md §13.16.

Modal, shown at once. When the report cannot give puzzles it says why, with **Okay** only.
Otherwise `player_eval.missed_tactics` searches in a worker thread (`FetchTask`) behind a
progress bar and **Cancel** (Escape and closing the window cancel too; the engines are closed
by the core). No puzzles: says so, with **Cancel** only. Puzzles: a file name field (empty, the
default name as placeholder; characters a set's file name refuses cannot be typed), how many
puzzles in how many games, **Cancel** and **Create** (Enter). A name the library refuses is
shown under the field; the puzzles found are kept, so Create can be pressed again without
another search.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable
from enum import Enum, auto

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr
from chess_trainer.player_eval.http import FetchContext
from chess_trainer.player_eval.missed_tactics import (
    SET_NAME_PROBLEM_KEYS,
    UNAVAILABLE_KEYS,
    GeneratedPuzzles,
    PuzzleProgress,
    PuzzlesUnavailable,
)
from chess_trainer.setfile import SetFileError
from chess_trainer.storage import SetEntry, SetLibraryError, SetNameError, StorageError
from chess_trainer.storage.library import MAX_SET_NAME_LENGTH, forbidden_in_name
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.player_eval.fetch_worker import FetchTask

_log = logging.getLogger(__name__)

DIALOG_WIDTH = 420
"""The dialog's least width in pixels: room for the file name and the counts."""

GeneratePuzzles = Callable[[threading.Event, Callable[[PuzzleProgress], None]], GeneratedPuzzles]
"""`(cancel, progress)` → the puzzles; runs in the worker thread and raises what
`generate_from_report` raises."""
SavePuzzles = Callable[[GeneratedPuzzles, str], SetEntry]
"""`(puzzles, typed name)` → the set saved; raises what `save_puzzle_set` raises."""


class SetNameValidator(QValidator):
    """Refuses what a set's file name can never hold (§4.2): `< > : " / \\ | ? *`, control
    characters and a leading dot. The rest (Windows device names, a trailing dot) is only known
    once the name is complete: Create says so."""

    def validate(self, text: str, pos: int) -> QValidator.State:
        if text.lstrip().startswith("."):
            return QValidator.State.Invalid
        if any(forbidden_in_name(char) for char in text):
            return QValidator.State.Invalid
        return QValidator.State.Acceptable


class State(Enum):
    UNAVAILABLE = auto()
    """Why there are no puzzles to look for (or why looking failed); Okay."""
    SEARCHING = auto()
    NONE_FOUND = auto()
    FOUND = auto()


class _ProgressSignals(QObject):
    """Carries the core's progress from the worker thread to the dialog's."""

    progress = Signal(object)
    """A `PuzzleProgress`."""


class GeneratePuzzlesDialog(QDialog):
    created = Signal(object)
    """The `SetEntry` saved; the dialog then closes."""

    def __init__(self, default_name: str, save: SavePuzzles, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._texts = Texts()
        self._save = save
        self._task: FetchTask | None = None
        self.result_puzzles: GeneratedPuzzles | None = None
        """The puzzles found: kept while the dialog is open, for Create to retry."""
        self.state = State.SEARCHING
        self._signals = _ProgressSignals(self)
        self._signals.progress.connect(self._on_progress)
        self._texts.bind(self.setWindowTitle, "player_eval.puzzles.title")
        self.setModal(True)

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.hint = QLabel()
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        self._texts.bind(self.hint.setText, "player_eval.puzzles.try_later")
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 0)  # busy until the number of candidates is known
        self.name_label = QLabel()
        self._texts.bind(self.name_label.setText, "player_eval.puzzles.file_name")
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(default_name)
        self.name_edit.setMaxLength(MAX_SET_NAME_LENGTH)
        self.name_edit.setValidator(SetNameValidator(self.name_edit))
        self.name_edit.textEdited.connect(self._clear_error)
        self.name_label.setBuddy(self.name_edit)
        self.name_error = QLabel()
        self.name_error.setObjectName("warning")
        self.name_error.setWordWrap(True)
        self.counts = QLabel()
        self.counts.setWordWrap(True)

        self.okay_button = QPushButton()
        self._texts.bind(self.okay_button.setText, "player_eval.puzzles.okay")
        self.okay_button.clicked.connect(self.accept)
        self.cancel_button = QPushButton()
        self._texts.bind(self.cancel_button.setText, "common.cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.create_button = QPushButton()
        self._texts.bind(self.create_button.setText, "player_eval.puzzles.create")
        self.create_button.setObjectName("primaryButton")
        self.create_button.clicked.connect(self.create_set)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.okay_button)
        buttons.addWidget(self.create_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(self.message)
        layout.addWidget(self.hint)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.name_label)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.name_error)
        layout.addWidget(self.counts)
        layout.addLayout(buttons)
        self.setMinimumWidth(DIALOG_WIDTH)
        self._show_state(State.SEARCHING)
        on_language_changed(self, self._texts.apply)

    # --- states --------------------------------------------------------------------------

    def _show_state(self, state: State) -> None:
        self.state = state
        found = state is State.FOUND
        self.message.setVisible(not found)
        self.hint.setVisible(state is State.UNAVAILABLE)
        self.progress_bar.setVisible(state is State.SEARCHING)
        for widget in (self.name_label, self.name_edit, self.counts):
            widget.setVisible(found)
        self.name_error.setVisible(False)
        self.okay_button.setVisible(state is State.UNAVAILABLE)
        self.cancel_button.setVisible(state is not State.UNAVAILABLE)
        self.create_button.setVisible(found)
        default = {State.UNAVAILABLE: self.okay_button, State.FOUND: self.create_button}
        for button in (self.okay_button, self.cancel_button, self.create_button):
            button.setDefault(button is default.get(state))
            button.setAutoDefault(button is default.get(state))
        if found:
            self.name_edit.setFocus()
        self.adjustSize()

    def show_unavailable(self, message: str) -> None:
        """Nothing to look for (or looking failed): `message`, "try again later", Okay."""
        self.message.setText(message)
        self._show_state(State.UNAVAILABLE)

    def start(self, generate: GeneratePuzzles, task_parent: QObject) -> FetchTask:
        """Run `generate` in a worker thread owned by `task_parent` (which outlives the
        dialog: a cancelled search winds down after it closed)."""
        signals = self._signals

        def report(progress: PuzzleProgress) -> None:
            with contextlib.suppress(RuntimeError):  # the dialog is gone
                signals.progress.emit(progress)

        def job(ctx: FetchContext) -> object:
            return generate(ctx.cancel, report)

        task = FetchTask(job, task_parent)
        task.worker.finished.connect(self._on_generated)
        task.worker.error.connect(self._on_failed)
        task.done.connect(self._on_task_done)
        self._task = task
        self.message.setText(tr("player_eval.puzzles.searching"))
        self._show_state(State.SEARCHING)
        task.start()
        return task

    @property
    def searching(self) -> bool:
        return self._task is not None

    @Slot(object)
    def _on_progress(self, progress: object) -> None:
        assert isinstance(progress, PuzzleProgress)
        if self.state is not State.SEARCHING:
            return
        self.progress_bar.setRange(0, max(progress.total, 1))
        self.progress_bar.setValue(progress.checked)
        self.message.setText(
            tr(
                "player_eval.puzzles.progress",
                count=progress.total,
                checked=progress.checked,
            )
        )

    @Slot(object)
    def _on_generated(self, result: object) -> None:
        assert isinstance(result, GeneratedPuzzles)
        if self.state is not State.SEARCHING:
            return
        if not result.puzzles:
            self.message.setText(tr("player_eval.puzzles.none_found"))
            self._show_state(State.NONE_FOUND)
            return
        self.result_puzzles = result
        self.counts.setText(
            tr(
                "player_eval.puzzles.found",
                count=len(result.puzzles),
                games=tr("player_eval.puzzles.games", count=result.games),
            )
        )
        self._show_state(State.FOUND)

    @Slot(object)
    def _on_failed(self, error: object) -> None:
        if self.state is not State.SEARCHING:
            return
        if isinstance(error, PuzzlesUnavailable):
            self.show_unavailable(tr(UNAVAILABLE_KEYS[error.reason]))
        else:
            _log.warning("generating puzzles failed: %r", error)
            self.show_unavailable(tr("player_eval.puzzles.failed", error=str(error)))

    @Slot()
    def _on_task_done(self) -> None:
        self._task = None

    # --- create / cancel -----------------------------------------------------------------

    def create_set(self) -> None:
        """Save the puzzles under the typed name (empty: the placeholder); a refused name is
        shown under the field and the puzzles are kept for another try."""
        result = self.result_puzzles
        if result is None or self.state is not State.FOUND:
            return
        try:
            entry = self._save(result, self.name_edit.text())
        except SetNameError as exc:
            self._show_error(tr(SET_NAME_PROBLEM_KEYS[exc.problem], max=MAX_SET_NAME_LENGTH))
            return
        except (SetLibraryError, SetFileError, StorageError, OSError) as exc:
            _log.warning("saving the puzzle set failed: %r", exc)
            self._show_error(tr("player_eval.puzzles.save_failed", error=str(exc)))
            return
        self.created.emit(entry)
        self.accept()

    def _show_error(self, text: str) -> None:
        self.name_error.setText(text)
        self.name_error.setVisible(True)
        self.name_edit.setFocus()

    @Slot()
    def _clear_error(self) -> None:
        self.name_error.setVisible(False)

    def cancel_search(self) -> None:
        """Stop the worker (it closes its engines); does not wait."""
        if self._task is not None:
            self._task.cancel()

    def reject(self) -> None:
        """Cancel, Escape and the window's close button: a running search is cancelled."""
        self.cancel_search()
        super().reject()
