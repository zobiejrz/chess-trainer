"""The settings dialog's Engines tab: Stockfish, Maia-3 and the Syzygy tables. See SPEC.md §8
(*Engines*), §12.5, §12.13 and §13.10; docs/endgames/DESIGN.md §5 and §15.

Every control is a pending edit of the dialog (`edit`); the dialog shows its draft with
`show_values`. The engines are checked in a worker thread (`engines.status`) when the tab is
first shown each time the dialog opens, after their paths change, and when the app becomes active
again while the tab shows one missing (installed meanwhile, say); a result for paths no longer
shown is dropped, and results reach the widgets only through this tab's slots. The Syzygy section
counts the tables in the folder and, while the app's download folder is in use and incomplete,
offers the download (`TablebaseStore`, run in a worker thread; closing the dialog cancels it,
keeping what was fetched) and says why the last one failed. `problem_text` words an
`EngineProblem` for this tab and the endgame page.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QFontDatabase, QGuiApplication, QShowEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.engines.status import (
    MaiaStatus,
    StockfishStatus,
    check_stockfish,
    count_tables,
    syzygy_folder,
)
from chess_trainer.engines.status import check_maia as check_maia_status
from chess_trainer.engines.types import EngineProblem, ProblemKind
from chess_trainer.i18n import tr, tr_key
from chess_trainer.settings import Settings
from chess_trainer.settings.model import (
    JUDGE_HASH_MB_RANGE,
    JUDGE_NODES_RANGE,
    JUDGE_THREADS_RANGE,
    MAX_ENGINE_COUNT,
    MAX_ENGINE_DEPTH,
    MAX_ENGINE_THREADS,
)
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.threads import stop_thread

if TYPE_CHECKING:
    from chess_trainer.tablebase import Progress, TableFile

_log = logging.getLogger(__name__)

SHUTDOWN_WAIT_MS = 2000
"""How long closing the dialog waits for a cancelled download to stop."""
CHECK_WAIT_MS = 100
"""How long closing the dialog waits for an engine check (it cannot be interrupted)."""
NODES_STEP = 10_000

StockfishCheck = Callable[[str | None], StockfishStatus | EngineProblem]
"""`(engines.stockfish_path)` → the engine found, or why there is none (blocks)."""
MaiaCheck = Callable[[str | None, int], MaiaStatus | EngineProblem]
"""`(engines.maia_path, engines.judge_threads)` → the validated Maia-3, or why not (blocks)."""
Chooser = Callable[[str], str | None]
"""`(title)` → the chosen file or folder, or `None` if cancelled."""

PROBLEM_KEYS = {
    ProblemKind.NOT_FOUND: tr_key("engines.problem.not_found"),
    ProblemKind.NOT_EXECUTABLE: tr_key("engines.problem.not_executable"),
    ProblemKind.NOT_UCI: tr_key("engines.problem.not_uci"),
    ProblemKind.MISSING_OPTION: tr_key("engines.problem.missing_option"),
    ProblemKind.MODEL_NOT_CACHED: tr_key("engines.problem.model_not_cached"),
    ProblemKind.WRONG_MODEL: tr_key("engines.problem.wrong_model"),
    ProblemKind.CRASHED: tr_key("engines.problem.crashed"),
    ProblemKind.TIMEOUT: tr_key("engines.problem.timeout"),
}
INSTALL_KEYS = {
    "linux": tr_key("engines.install_linux"),
    "darwin": tr_key("engines.install_mac"),
    "win32": tr_key("engines.install_windows"),
}


def problem_text(problem: EngineProblem, engine_key: str) -> str:
    """`problem` in words; `engine_key` names the engine (`engines.stockfish`, `engines.maia`)."""
    return tr(PROBLEM_KEYS[problem.kind], engine=tr(engine_key), detail=problem.detail)


def format_mb(size: int) -> str:
    return tr("engines.size", value=f"{size / 1e6:,.0f}")


def _check_stockfish(path: str | None) -> StockfishStatus | EngineProblem:
    return check_stockfish(path)


def _check_maia(path: str | None, judge_threads: int) -> MaiaStatus | EngineProblem:
    return check_maia_status(path, judge_threads=judge_threads)


class TablebaseSource(Protocol):
    """What the tab needs of the tables (`TablebaseStore` implements it)."""

    def missing_files(self) -> list[TableFile]: ...

    def download(
        self, progress: Callable[[Progress], None], cancel: threading.Event | None = None
    ) -> None: ...


def _store(directory: Path) -> TablebaseSource | None:
    """The download folder's store with the bundled manifest; `None` (logged) if unusable."""
    from chess_trainer.tablebase import ManifestError
    from chess_trainer.tablebase.store import TablebaseStore

    try:
        return TablebaseStore(directory)
    except (ManifestError, OSError) as exc:
        _log.error("the bundled tablebase manifest is unusable: %s", exc)
        return None


class _Checker(QObject):
    """Checks both engines off the UI thread."""

    stockfish_checked = Signal(int, object)
    maia_checked = Signal(int, object)
    finished = Signal()

    def __init__(
        self,
        token: int,
        paths: tuple[str | None, str | None, int],
        check_stockfish: StockfishCheck,
        check_maia: MaiaCheck,
    ) -> None:
        super().__init__()
        self._token = token
        self._paths = paths
        self._check_stockfish = check_stockfish
        self._check_maia = check_maia

    @Slot()
    def run(self) -> None:
        stockfish, maia, judge_threads = self._paths
        try:
            self.stockfish_checked.emit(
                self._token, self._guarded(self._check_stockfish, stockfish)
            )
            found = self._guarded(lambda path: self._check_maia(path, judge_threads), maia)
            self.maia_checked.emit(self._token, found)
        finally:
            self.finished.emit()

    @staticmethod
    def _guarded(check: Callable[[str | None], object], path: str | None) -> object:
        try:
            return check(path)
        except Exception as exc:  # a bug in a check must not leave the tab checking
            _log.exception("checking an engine failed")
            return EngineProblem(ProblemKind.CRASHED, str(exc))


class _Downloader(QObject):
    """Runs the tablebase download off the UI thread."""

    progress = Signal(object)
    finished = Signal(object)
    """`None` when done or cancelled, else the failure (a `DownloadError`)."""

    def __init__(self, source: TablebaseSource, cancel: threading.Event) -> None:
        super().__init__()
        self._source = source
        self._cancel = cancel

    @Slot()
    def run(self) -> None:
        from chess_trainer.tablebase import DownloadCancelled, DownloadError

        failure: Exception | None = None
        try:
            self._source.download(self.progress.emit, self._cancel)
        except DownloadCancelled:
            pass
        except DownloadError as exc:
            failure = exc
        except Exception as exc:  # a bug must end the download, not leave the tab waiting
            _log.exception("tablebase download failed")
            failure = DownloadError(str(exc))
        self.finished.emit(failure)


class EnginesTab(QWidget):
    """The Engines tab. `tablebases_dir` is the app's download folder (no Syzygy section
    without it); the checks, choosers, store and clipboard can be replaced (tests)."""

    tables_changed = Signal()
    """A Syzygy download ended (done, cancelled or failed): the folder's tables may differ, so
    pages that count them count again (§12.14)."""

    def __init__(
        self,
        *,
        edit: Callable[..., object],
        tablebases_dir: Path | None = None,
        choose_file: Chooser | None = None,
        choose_folder: Chooser | None = None,
        check_stockfish: StockfishCheck = _check_stockfish,
        check_maia: MaiaCheck = _check_maia,
        tablebases: Callable[[Path], TablebaseSource | None] = _store,
        copy_text: Callable[[str], object] | None = None,
        system: str = sys.platform,
    ) -> None:
        super().__init__()
        self._texts = Texts()
        self._edit = edit
        self._tablebases_dir = tablebases_dir
        self._choose_file = choose_file or self._qt_file
        self._choose_folder = choose_folder or self._qt_folder
        self._check_stockfish = check_stockfish
        self._check_maia = check_maia
        self._make_store = tablebases
        self._store: TablebaseSource | None = None
        self._copy_text = copy_text or (lambda text: QGuiApplication.clipboard().setText(text))
        self._system = system
        self._values = Settings()
        self._shown = False
        self._closing = False
        self._token = 0
        self._checked_for: tuple[str | None, str | None, int] | None = None
        self._check_thread: QThread | None = None
        self._checker: _Checker | None = None
        self.stockfish_result: StockfishStatus | EngineProblem | None = None
        self.maia_result: MaiaStatus | EngineProblem | None = None
        self._download_thread: QThread | None = None
        self._downloader: _Downloader | None = None
        self._cancel: threading.Event | None = None
        self._progress: Progress | None = None
        self._failure: Exception | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self._build_stockfish())
        layout.addWidget(_rule())
        layout.addLayout(self._build_maia())
        if tablebases_dir is not None:
            layout.addWidget(_rule())
            layout.addLayout(self._build_syzygy())
        self.retranslate()
        on_language_changed(self, self.retranslate)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self._on_application_state)

    # -- sections -------------------------------------------------------------------------------

    def _section(self, key: str) -> QLabel:
        label = QLabel()
        label.setObjectName("sectionTitle")
        self._texts.bind(label.setText, key)
        return label

    def _subsection(self, key: str) -> QLabel:
        label = QLabel()
        label.setObjectName("subsectionTitle")
        self._texts.bind(label.setText, key)
        return label

    @staticmethod
    def _muted() -> QLabel:
        label = QLabel()
        label.setObjectName("muted")
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    @staticmethod
    def _form() -> QFormLayout:
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return form

    def _row(self, form: QFormLayout, key: str, field: QWidget | QHBoxLayout | QVBoxLayout) -> None:
        label = QLabel()
        if key:
            self._texts.bind(label.setText, key)
        form.addRow(label, field)

    def _path_row(
        self, hint: str, name: str, edited: Callable[[], None], browse: Callable[[], None]
    ) -> tuple[QLineEdit, QPushButton, QHBoxLayout]:
        line_edit = QLineEdit()
        self._texts.bind(line_edit.setPlaceholderText, hint)
        self._texts.bind(line_edit.setAccessibleName, name)
        line_edit.setClearButtonEnabled(True)
        line_edit.editingFinished.connect(edited)
        button = QPushButton()
        self._texts.bind(button.setText, "engines.browse")
        button.setAutoDefault(False)
        button.clicked.connect(browse)
        row = QHBoxLayout()
        row.addWidget(line_edit, 1)
        row.addWidget(button)
        return line_edit, button, row

    def _spin(
        self, low: int, high: int, tip: str, edit: Callable[[int], object], *, auto: bool = False
    ) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(low, high)
        if auto:
            self._texts.bind(spin.setSpecialValueText, "player_eval.settings.auto")
        self._texts.bind(spin.setToolTip, tip)
        spin.valueChanged.connect(edit)
        return spin

    def _spin_rows(self, form: QFormLayout, rows: Sequence[tuple[str, QSpinBox]]) -> None:
        for key, spin in rows:
            row = QHBoxLayout()
            row.addWidget(spin)
            row.addStretch(1)
            self._row(form, key, row)

    def _build_stockfish(self) -> QVBoxLayout:
        self.stockfish_path_edit, self.stockfish_browse_button, path_row = self._path_row(
            tr_key("engines.stockfish_auto"),
            tr_key("engines.stockfish"),
            self._on_stockfish_path_edited,
            self._browse_stockfish,
        )
        self.stockfish_status = self._muted()
        path = QVBoxLayout()
        path.setSpacing(4)
        path.addLayout(path_row)
        path.addWidget(self.stockfish_status)
        form = self._form()
        self._row(form, tr_key("engines.program"), path)

        self.engine_count_spin = self._spin(
            0,
            MAX_ENGINE_COUNT,
            tr_key("player_eval.settings.engines_tip"),
            lambda n: self._edit(engine_count=n),
            auto=True,
        )
        self.engine_threads_spin = self._spin(
            0,
            MAX_ENGINE_THREADS,
            tr_key("player_eval.settings.threads_tip"),
            lambda n: self._edit(engine_threads=n),
            auto=True,
        )
        self.engine_depth_spin = self._spin(
            1,
            MAX_ENGINE_DEPTH,
            tr_key("player_eval.settings.depth_tip"),
            lambda n: self._edit(engine_depth=n),
        )
        analysis = self._form()
        self._spin_rows(
            analysis,
            [
                (tr_key("player_eval.settings.engines"), self.engine_count_spin),
                (tr_key("player_eval.settings.threads"), self.engine_threads_spin),
                (tr_key("player_eval.settings.depth"), self.engine_depth_spin),
            ],
        )

        self.judge_threads_spin = self._spin(
            *JUDGE_THREADS_RANGE,
            tr_key("engines.judge_threads_tip"),
            lambda n: self._edit(judge_threads=n),
        )
        self.judge_hash_spin = self._spin(
            *JUDGE_HASH_MB_RANGE,
            tr_key("engines.judge_hash_tip"),
            lambda n: self._edit(judge_hash_mb=n),
        )
        self._texts.bind(self.judge_hash_spin.setSuffix, "engines.mb_suffix")
        self.judge_nodes_spin = self._spin(
            *JUDGE_NODES_RANGE,
            tr_key("engines.judge_nodes_tip"),
            lambda n: self._edit(judge_nodes=n),
        )
        self.judge_nodes_spin.setSingleStep(NODES_STEP)
        self.judge_nodes_spin.setGroupSeparatorShown(True)
        rated = self._form()
        self._spin_rows(
            rated,
            [
                (tr_key("engines.judge_threads"), self.judge_threads_spin),
                (tr_key("engines.judge_hash"), self.judge_hash_spin),
                (tr_key("engines.judge_nodes"), self.judge_nodes_spin),
            ],
        )

        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("engines.stockfish")))
        column.addLayout(form)
        column.addWidget(self._subsection(tr_key("engines.analysis")))
        column.addLayout(analysis)
        column.addWidget(self._subsection(tr_key("engines.rated")))
        column.addLayout(rated)
        return column

    def _build_maia(self) -> QVBoxLayout:
        self.maia_path_edit, self.maia_browse_button, path_row = self._path_row(
            tr_key("engines.maia_auto"),
            tr_key("engines.maia"),
            self._on_maia_path_edited,
            self._browse_maia,
        )
        self.maia_status = self._muted()
        path = QVBoxLayout()
        path.setSpacing(4)
        path.addLayout(path_row)
        path.addWidget(self.maia_status)
        form = self._form()
        self._row(form, tr_key("engines.program"), path)

        self.install_button = QToolButton()
        self.install_button.setCheckable(True)
        self.install_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.install_button.setArrowType(Qt.ArrowType.RightArrow)
        self.install_button.setAutoRaise(True)
        self._texts.bind(self.install_button.setText, "engines.install")
        self.install_button.toggled.connect(self._on_install_toggled)
        self.install_intro = self._muted()
        self.install_commands = QPlainTextEdit()
        self.install_commands.setReadOnly(True)
        self.install_commands.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.install_commands.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        from chess_trainer.engines.maia import install_commands, install_target

        self.install_commands.setPlainText("\n".join(install_commands(self._system)))
        lines = self.install_commands.document().lineCount()
        metrics = self.install_commands.fontMetrics()
        self.install_commands.setFixedHeight(metrics.lineSpacing() * (lines + 1) + 12)
        self._install_target = install_target(self._system)
        self.copy_button = QPushButton()
        self._texts.bind(self.copy_button.setText, "engines.copy")
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self.copy_install_commands)
        self.install_target_label = self._muted()
        copy_row = QHBoxLayout()
        copy_row.addWidget(self.install_target_label, 1)
        copy_row.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignTop)
        self.install_box = QWidget()
        install = QVBoxLayout(self.install_box)
        install.setContentsMargins(0, 0, 0, 0)
        install.addWidget(self.install_intro)
        install.addWidget(self.install_commands)
        install.addLayout(copy_row)
        self.install_box.setVisible(False)
        note = self._muted()
        self._texts.bind(note.setText, "engines.maia_note")

        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("engines.maia")))
        column.addWidget(note)
        column.addLayout(form)
        column.addWidget(self.install_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addWidget(self.install_box)
        return column

    def _build_syzygy(self) -> QVBoxLayout:
        self.syzygy_path_edit, self.syzygy_browse_button, path_row = self._path_row(
            tr_key("engines.syzygy_default"),
            tr_key("engines.syzygy"),
            self._on_syzygy_path_edited,
            self._browse_syzygy,
        )
        self.tables_label = self._muted()
        self.download_button = QPushButton()
        self.download_button.setAutoDefault(False)
        self.download_button.clicked.connect(self.start_download)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.progress_label = self._muted()
        self.file_label = self._muted()
        self.cancel_button = QPushButton()
        self._texts.bind(self.cancel_button.setText, "common.cancel")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.cancel_download)
        self.failure_label = QLabel()
        self.failure_label.setObjectName("problems")
        self.failure_label.setWordWrap(True)
        self.progress_box = QWidget()
        progress = QVBoxLayout(self.progress_box)
        progress.setContentsMargins(0, 0, 0, 0)
        progress.setSpacing(4)
        bar_row = QHBoxLayout()
        bar_row.addWidget(self.bar, 1)
        bar_row.addWidget(self.cancel_button)
        progress.addLayout(bar_row)
        progress.addWidget(self.progress_label)
        progress.addWidget(self.file_label)
        self.progress_box.setVisible(False)
        download_row = QHBoxLayout()
        download_row.addWidget(self.download_button)
        download_row.addStretch(1)
        folder = QVBoxLayout()
        folder.setSpacing(4)
        folder.addLayout(path_row)
        folder.addWidget(self.tables_label)
        folder.addLayout(download_row)
        folder.addWidget(self.progress_box)
        folder.addWidget(self.failure_label)
        form = self._form()
        self._row(form, tr_key("engines.folder"), folder)
        note = self._muted()
        self._texts.bind(note.setText, "engines.syzygy_note")
        column = QVBoxLayout()
        column.addWidget(self._section(tr_key("engines.syzygy")))
        column.addWidget(note)
        column.addLayout(form)
        return column

    # -- the draft ------------------------------------------------------------------------------

    def show_values(self, values: Settings) -> None:
        """Show the dialog's draft (without editing it); check the engines again if their
        paths changed."""
        self._values = values
        for line_edit, text in (
            (self.stockfish_path_edit, values.stockfish_path),
            (self.maia_path_edit, values.maia_path),
            *(
                [(self.syzygy_path_edit, values.syzygy_path)]
                if self._tablebases_dir is not None
                else []
            ),
        ):
            # a path being typed is kept until editing finishes
            if not line_edit.isModified() and line_edit.text() != (text or ""):
                line_edit.setText(text or "")
        for spin, value in (
            (self.engine_count_spin, values.engine_count),
            (self.engine_threads_spin, values.engine_threads),
            (self.engine_depth_spin, values.engine_depth),
            (self.judge_threads_spin, values.judge_threads),
            (self.judge_hash_spin, values.judge_hash_mb),
            (self.judge_nodes_spin, values.judge_nodes),
        ):
            spin.setValue(value)
        if self._shown and self._wanted() != self._checked_for:
            self.check()
        self._show_syzygy()

    def _on_stockfish_path_edited(self) -> None:
        self.stockfish_path_edit.setModified(False)
        self._edit(stockfish_path=self.stockfish_path_edit.text().strip() or None)

    def _on_maia_path_edited(self) -> None:
        self.maia_path_edit.setModified(False)
        self._edit(maia_path=self.maia_path_edit.text().strip() or None)

    def _on_syzygy_path_edited(self) -> None:
        self.syzygy_path_edit.setModified(False)
        self._edit(syzygy_path=self.syzygy_path_edit.text().strip() or None)

    def _browse_stockfish(self) -> None:
        chosen = self._choose_file(tr("engines.choose_stockfish"))
        if chosen:
            self.stockfish_path_edit.setModified(False)
            self._edit(stockfish_path=chosen)

    def _browse_maia(self) -> None:
        chosen = self._choose_file(tr("engines.choose_maia"))
        if chosen:
            self.maia_path_edit.setModified(False)
            self._edit(maia_path=chosen)

    def _browse_syzygy(self) -> None:
        chosen = self._choose_folder(tr("engines.choose_syzygy"))
        if chosen:
            self.syzygy_path_edit.setModified(False)
            self._edit(syzygy_path=chosen)

    def _qt_file(self, title: str) -> str | None:
        name, _ = QFileDialog.getOpenFileName(self, title)
        return name or None

    def _qt_folder(self, title: str) -> str | None:
        return QFileDialog.getExistingDirectory(self, title) or None

    def _on_install_toggled(self, shown: bool) -> None:
        self.install_box.setVisible(shown)
        arrow = Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow
        self.install_button.setArrowType(arrow)

    def copy_install_commands(self) -> None:
        self._copy_text(self.install_commands.toPlainText())
        self.copy_button.setText(tr("engines.copied"))

    # -- engine checks --------------------------------------------------------------------------

    def _wanted(self) -> tuple[str | None, str | None, int]:
        values = self._values
        return values.stockfish_path, values.maia_path, values.judge_threads

    @property
    def checking(self) -> bool:
        return self._check_thread is not None

    @property
    def engine_missing(self) -> bool:
        """Whether the last check found a problem with either engine."""
        return isinstance(self.stockfish_result, EngineProblem) or isinstance(
            self.maia_result, EngineProblem
        )

    def check(self) -> None:
        """Check the engines of the draft's paths in a worker thread (after the running check,
        if there is one)."""
        self._token += 1
        self.stockfish_result = self.maia_result = None
        self._show_status()
        if self._check_thread is not None:
            return  # started again when it ends
        self._start_check()

    def _start_check(self) -> None:
        self._checked_for = self._wanted()
        thread = QThread(self)
        checker = _Checker(self._token, self._checked_for, self._check_stockfish, self._check_maia)
        checker.moveToThread(thread)
        thread.started.connect(checker.run)
        checker.stockfish_checked.connect(self._on_stockfish_checked)
        checker.maia_checked.connect(self._on_maia_checked)
        checker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._on_check_thread_finished)
        self._check_thread, self._checker = thread, checker
        thread.start()

    @Slot(int, object)
    def _on_stockfish_checked(self, token: int, result: StockfishStatus | EngineProblem) -> None:
        if token == self._token:
            self.stockfish_result = result
            self._show_status()

    @Slot(int, object)
    def _on_maia_checked(self, token: int, result: MaiaStatus | EngineProblem) -> None:
        if token == self._token:
            self.maia_result = result
            self._show_status()

    @Slot()
    def _on_check_thread_finished(self) -> None:
        thread, checker = self._check_thread, self._checker
        self._check_thread = self._checker = None
        if checker is not None:
            checker.deleteLater()
        if thread is not None:
            thread.deleteLater()
        if self._closing:
            return
        if self._checked_for != self._wanted() or self.maia_result is None:
            self._start_check()  # the paths changed meanwhile

    def _show_status(self) -> None:
        stockfish = self.stockfish_result
        if stockfish is None:
            text = tr("engines.checking")
        elif isinstance(stockfish, EngineProblem):
            text = problem_text(stockfish, tr_key("engines.stockfish"))
        else:
            text = tr(
                "engines.found", name=stockfish.name or stockfish.path.name, path=stockfish.path
            )
            if stockfish.avx2 is False:
                text += "\n" + tr("engines.no_avx2")
        self.stockfish_status.setText(text)
        maia = self.maia_result
        if maia is None:
            text = tr("engines.checking")
        elif isinstance(maia, EngineProblem):
            text = problem_text(maia, tr_key("engines.maia"))
        else:
            verified = tr_key("engines.maia_verified")
            key = verified if maia.verified else tr_key("engines.maia_unverified")
            text = tr(key, path=maia.path)
        self.maia_status.setText(text)

    # -- Syzygy ---------------------------------------------------------------------------------

    @property
    def downloading(self) -> bool:
        return self._download_thread is not None

    def _download_folder_in_use(self) -> bool:
        return self._tablebases_dir is not None and self._values.syzygy_path is None

    def _source(self) -> TablebaseSource | None:
        if self._store is None and self._tablebases_dir is not None:
            self._store = self._make_store(self._tablebases_dir)
        return self._store

    def _show_syzygy(self) -> None:
        download_dir = self._tablebases_dir
        if download_dir is None:
            return
        folder = syzygy_folder(self._values.syzygy_path, download_dir)
        found = count_tables(folder)
        if found.tables:
            text = tr("engines.tables", count=found.tables, pieces=found.largest, folder=folder)
        else:
            text = tr("engines.no_tables", folder=folder)
        self.tables_label.setText(text)
        missing = 0
        source = self._source() if self._download_folder_in_use() else None
        if source is not None and not self.downloading:
            missing = sum(f.size for f in source.missing_files())
        self.download_button.setVisible(bool(missing) and not self.downloading)
        key = tr_key("engines.download") if self._failure is None else tr_key("engines.retry")
        self.download_button.setText(tr(key, size=format_mb(missing)))
        self.progress_box.setVisible(self.downloading)
        # only while the download is offered: not for a folder of the user's or complete tables
        self.failure_label.setVisible(self._failure is not None and bool(missing))
        if self._failure is not None:
            self.failure_label.setText(self._failure_text(self._failure))
        progress = self._progress
        if self.downloading and progress is not None:
            self.progress_label.setText(
                tr(
                    "engines.progress",
                    done=format_mb(progress.done),
                    total=format_mb(progress.total),
                )
            )
            self.file_label.setText(
                tr("engines.file", number=progress.number, count=progress.count, name=progress.name)
            )

    @staticmethod
    def _failure_text(failure: Exception) -> str:
        from chess_trainer.tablebase import NotEnoughSpace

        if isinstance(failure, NotEnoughSpace):
            return tr(
                "engines.no_space", needed=format_mb(failure.needed), free=format_mb(failure.free)
            )
        return tr("engines.download_failed", error=str(failure))

    def start_download(self) -> None:
        source = self._source()
        if source is None or self.downloading or not self._download_folder_in_use():
            return
        self._progress = None
        self._failure = None
        self._cancel = threading.Event()
        self.bar.setValue(0)
        self.cancel_button.setEnabled(True)
        self.progress_label.setText("")
        self.file_label.setText("")
        thread = QThread(self)
        downloader = _Downloader(source, self._cancel)
        downloader.moveToThread(thread)
        thread.started.connect(downloader.run)
        downloader.progress.connect(self._on_progress)
        downloader.finished.connect(self._on_download_finished)
        downloader.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._on_download_thread_finished)
        self._download_thread, self._downloader = thread, downloader
        thread.start()
        self._show_syzygy()

    def cancel_download(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.cancel_button.setEnabled(False)

    @Slot(object)
    def _on_progress(self, progress: Progress) -> None:
        self._progress = progress
        self.bar.setValue(round(1000 * progress.done / max(1, progress.total)))
        self._show_syzygy()

    @Slot(object)
    def _on_download_finished(self, failure: Exception | None) -> None:
        self._failure = failure

    @Slot()
    def _on_download_thread_finished(self) -> None:
        thread, downloader = self._download_thread, self._downloader
        self._download_thread = self._downloader = self._cancel = None
        self._progress = None
        if downloader is not None:
            downloader.deleteLater()
        if thread is not None:
            thread.deleteLater()
        self._show_syzygy()
        self.tables_changed.emit()

    # -- life cycle -----------------------------------------------------------------------------

    def retranslate(self) -> None:
        self._texts.apply()
        self.install_intro.setText(tr(INSTALL_KEYS.get(self._system, INSTALL_KEYS["linux"])))
        self.install_target_label.setText(tr("engines.install_target", path=self._install_target))
        self._show_status()
        self._show_syzygy()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        reopened, self._closing = self._closing, False
        self.copy_button.setText(tr("engines.copy"))
        if not self._shown or reopened or (self.maia_result is None and not self.checking):
            # first shown, shown after the dialog closed (an engine may have been installed or
            # removed meanwhile), or closed while checking
            self._shown = True
            self.check()
        self._show_syzygy()

    def _on_application_state(self, state: Qt.ApplicationState) -> None:
        """Back in the app: an engine missing may have been installed meanwhile (How to
        install's commands in a terminal, say), tables copied into the folder."""
        if state != Qt.ApplicationState.ApplicationActive or not self.isVisible():
            return
        if self.engine_missing and not self.checking:
            self.check()
        self._show_syzygy()

    def shutdown(self) -> None:
        """Cancel the download (what was fetched is kept); let a running check finish alone."""
        self._closing = True
        if self._download_thread is not None:
            self.cancel_download()
            stop_thread(self._download_thread, SHUTDOWN_WAIT_MS)
        if self._check_thread is not None:
            stop_thread(self._check_thread, CHECK_WAIT_MS)


def _rule() -> QFrame:
    rule = QFrame()
    rule.setFrameShape(QFrame.Shape.HLine)
    rule.setFrameShadow(QFrame.Shadow.Plain)
    rule.setStyleSheet("color: palette(mid);")
    return rule
