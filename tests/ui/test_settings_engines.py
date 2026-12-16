"""The settings dialog's Engines tab (SPEC.md §8 *Engines*, §12.5, §12.13): checks run in a
worker thread with fake checks, the download runs against a fake store; never a real engine."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.maia import install_commands
from chess_trainer.engines.status import MaiaStatus, StockfishStatus
from chess_trainer.i18n import tr
from chess_trainer.settings import SettingsStore
from chess_trainer.tablebase import DownloadError, NotEnoughSpace, Progress, TableFile
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.settings_dialog import CloseChoice, SettingsDialog, SettingsTab
from chess_trainer.ui.settings_engines import problem_text

SF = StockfishStatus(Path("/usr/bin/stockfish"), "Stockfish 17", True)
MAIA = MaiaStatus(Path("/opt/maia3-uci"), Path("/hf/maia3-5m.pt"))


class Checks:
    """Fake engine checks that record their calls; `gate` holds them until set."""

    def __init__(self) -> None:
        self.stockfish: Callable[[str | None], StockfishStatus | EngineProblem] = lambda p: SF
        self.maia: Callable[[str | None, int], MaiaStatus | EngineProblem] = lambda p, t: MAIA
        self.calls: list[tuple[str, str | None]] = []
        self.gate = threading.Event()
        self.gate.set()

    def check_stockfish(self, path: str | None) -> StockfishStatus | EngineProblem:
        self.gate.wait(5)
        self.calls.append(("stockfish", path))
        return self.stockfish(path)

    def check_maia(self, path: str | None, threads: int) -> MaiaStatus | EngineProblem:
        self.calls.append(("maia", path))
        return self.maia(path, threads)


class FakeStore:
    """A `TablebaseSource`: two missing files until `download` writes them."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.files = [TableFile("KQvK.rtbw", 2_000_000, "0" * 64), TableFile("KQvK.rtbz", 1, "1")]
        self.failure: Exception | None = None
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def missing_files(self) -> list[TableFile]:
        return [f for f in self.files if not (self.directory / f.name).exists()]

    def download(
        self, progress: Callable[[Progress], None], cancel: threading.Event | None = None
    ) -> None:
        self.started.set()
        progress(Progress(1_000_000, 2_000_001, "KQvK.rtbw", 1, 2))
        self.release.wait(5)
        if self.failure is not None:
            raise self.failure
        if cancel is not None and cancel.is_set():
            from chess_trainer.tablebase import DownloadCancelled

            raise DownloadCancelled
        self.directory.mkdir(parents=True, exist_ok=True)
        for f in self.files:
            (self.directory / f.name).write_bytes(b"")


def make(
    qtbot: QtBot, tmp_path: Path, checks: Checks, store: SettingsStore | None = None
) -> tuple[SettingsDialog, FakeStore]:
    fake = FakeStore(tmp_path / "tablebases")
    dialog = SettingsDialog(
        store or SettingsStore(None),
        lambda: scan_renderable(None),
        ask_close=lambda: CloseChoice.DISCARD,
        choose_engine=lambda title: "/chosen/maia3-uci",
        choose_folder=lambda title: str(tmp_path / "mine"),
        tablebases_dir=fake.directory,
        check_stockfish=checks.check_stockfish,
        check_maia=checks.check_maia,
        tablebases=lambda directory: fake,
    )
    qtbot.addWidget(dialog)
    return dialog, fake


def show_engines(qtbot: QtBot, dialog: SettingsDialog) -> None:
    dialog.show()
    dialog.show_tab(SettingsTab.ENGINES)
    qtbot.waitUntil(lambda: not dialog.engines_tab.checking)


def back_in_the_app() -> None:
    """The user comes back to the app from another one (a terminal, a file manager)."""
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)


def test_no_check_until_the_tab_is_shown(qtbot: QtBot, tmp_path: Path) -> None:
    checks = Checks()
    dialog, _ = make(qtbot, tmp_path, checks)
    dialog.show()
    assert checks.calls == []
    show_engines(qtbot, dialog)
    assert checks.calls == [("stockfish", None), ("maia", None)]
    tab = dialog.engines_tab
    assert tab.stockfish_status.text() == tr("engines.found", name="Stockfish 17", path=SF.path)
    assert tab.maia_status.text() == tr("engines.maia_verified", path=MAIA.path)


def test_problems_and_the_avx2_note_are_shown(qtbot: QtBot, tmp_path: Path) -> None:
    checks = Checks()
    checks.stockfish = lambda p: StockfishStatus(Path("/sf"), "", False)
    checks.maia = lambda p, t: EngineProblem(ProblemKind.MODEL_NOT_CACHED, "x")
    dialog, _ = make(qtbot, tmp_path, checks)
    show_engines(qtbot, dialog)
    tab = dialog.engines_tab
    found = tr("engines.found", name="sf", path=Path("/sf"))
    assert tab.stockfish_status.text() == found + "\n" + tr("engines.no_avx2")
    problem = EngineProblem(ProblemKind.MODEL_NOT_CACHED, "x")
    assert tab.maia_status.text() == problem_text(problem, "engines.maia")


def test_an_unverified_maia(qtbot: QtBot, tmp_path: Path) -> None:
    checks = Checks()
    checks.maia = lambda p, t: MaiaStatus(Path("/m"), None)
    dialog, _ = make(qtbot, tmp_path, checks)
    show_engines(qtbot, dialog)
    assert dialog.engines_tab.maia_status.text() == tr("engines.maia_unverified", path=Path("/m"))


@pytest.mark.parametrize("kind", list(ProblemKind))
def test_every_problem_has_words(kind: ProblemKind) -> None:
    text = problem_text(EngineProblem(kind, "detail"), "engines.stockfish")
    assert text and "{" not in text


def test_editing_a_path_checks_again_and_drops_stale_results(qtbot: QtBot, tmp_path: Path) -> None:
    checks = Checks()
    checks.gate.clear()
    dialog, _ = make(qtbot, tmp_path, checks)
    dialog.show()
    dialog.show_tab(SettingsTab.ENGINES)
    tab = dialog.engines_tab
    assert tab.checking and tab.stockfish_status.text() == tr("engines.checking")
    tab.stockfish_path_edit.setText("/new/stockfish")
    tab.stockfish_path_edit.editingFinished.emit()  # while the first check runs
    checks.gate.set()
    qtbot.waitUntil(lambda: not tab.checking and tab.maia_result is not None)
    assert ("stockfish", "/new/stockfish") in checks.calls
    assert checks.calls[-2:] == [("stockfish", "/new/stockfish"), ("maia", None)]
    assert dialog.draft.values.stockfish_path == "/new/stockfish" and dialog.pending


def test_the_engines_are_checked_again_each_time_the_dialog_opens(
    qtbot: QtBot, tmp_path: Path
) -> None:
    checks = Checks()
    missing = EngineProblem(ProblemKind.NOT_FOUND, "stockfish is not on PATH")
    checks.stockfish = lambda p: missing
    dialog, _ = make(qtbot, tmp_path, checks)
    show_engines(qtbot, dialog)
    tab = dialog.engines_tab
    assert tab.stockfish_status.text() == problem_text(missing, "engines.stockfish")
    checks.stockfish = lambda p: SF  # installed while the dialog was closed
    dialog.close()
    show_engines(qtbot, dialog)
    assert len(checks.calls) == 4
    assert tab.stockfish_status.text() == tr("engines.found", name="Stockfish 17", path=SF.path)
    dialog.show_tab(SettingsTab.GENERAL)
    show_engines(qtbot, dialog)  # another tab and back, the dialog open all along
    assert len(checks.calls) == 4


def test_back_in_the_app_a_missing_engine_is_checked_again(qtbot: QtBot, tmp_path: Path) -> None:
    checks = Checks()
    checks.maia = lambda p, t: EngineProblem(ProblemKind.NOT_FOUND, "maia3-uci is not on PATH")
    dialog, _ = make(qtbot, tmp_path, checks)
    show_engines(qtbot, dialog)
    tab = dialog.engines_tab
    assert tab.engine_missing
    checks.maia = lambda p, t: MAIA  # How to install's commands run in a terminal
    back_in_the_app()
    qtbot.waitUntil(lambda: not tab.checking and tab.maia_result is not None)
    assert tab.maia_status.text() == tr("engines.maia_verified", path=MAIA.path)
    assert len(checks.calls) == 4 and not tab.engine_missing
    back_in_the_app()  # nothing missing: no check
    assert not tab.checking and len(checks.calls) == 4
    dialog.show_tab(SettingsTab.GENERAL)
    checks.maia = lambda p, t: EngineProblem(ProblemKind.NOT_FOUND, "")
    tab.check()
    qtbot.waitUntil(lambda: not tab.checking and tab.maia_result is not None)
    back_in_the_app()  # the tab is not shown: checked when it is
    assert not tab.checking and len(checks.calls) == 6


def test_browse_sets_the_maia_path_and_reset_keeps_it(qtbot: QtBot, tmp_path: Path) -> None:
    store = SettingsStore(None)
    dialog, _ = make(qtbot, tmp_path, Checks(), store)
    tab = dialog.engines_tab
    tab.maia_browse_button.click()
    tab.judge_nodes_spin.setValue(300_000)
    tab.judge_threads_spin.setValue(4)
    tab.judge_hash_spin.setValue(256)
    dialog.apply()
    current = store.current
    assert current.maia_path == "/chosen/maia3-uci"
    assert (current.judge_nodes, current.judge_threads, current.judge_hash_mb) == (300_000, 4, 256)
    dialog.reset()
    assert dialog.draft.values.maia_path == "/chosen/maia3-uci"
    assert tab.judge_nodes_spin.value() == 150_000 and tab.judge_hash_spin.suffix() == " MB"


def test_install_steps_with_a_copy_button(qtbot: QtBot, tmp_path: Path) -> None:
    copied: list[str] = []
    dialog, _ = make(qtbot, tmp_path, Checks())
    tab = dialog.engines_tab
    tab._copy_text = copied.append
    dialog.show()
    dialog.show_tab(SettingsTab.ENGINES)
    assert not tab.install_box.isVisible()
    tab.install_button.click()
    assert tab.install_box.isVisible()
    assert tab.install_commands.toPlainText() == "\n".join(install_commands(tab._system))
    tab.copy_button.click()
    assert copied == [tab.install_commands.toPlainText()]
    assert tab.copy_button.text() == tr("engines.copied")
    dialog.close()
    show_engines(qtbot, dialog)
    assert tab.copy_button.text() == tr("engines.copy")


def test_the_syzygy_download(qtbot: QtBot, tmp_path: Path) -> None:
    dialog, fake = make(qtbot, tmp_path, Checks())
    tab = dialog.engines_tab
    show_engines(qtbot, dialog)
    assert tab.tables_label.text() == tr("engines.no_tables", folder=fake.directory)
    assert tab.download_button.isVisible()
    assert tab.download_button.text() == tr("engines.download", size="2 MB")
    fake.release.clear()
    tab.download_button.click()
    qtbot.waitUntil(lambda: tab.progress_label.text() != "")
    assert tab.downloading and tab.progress_box.isVisible() and not tab.download_button.isVisible()
    assert tab.file_label.text() == tr("engines.file", number=1, count=2, name="KQvK.rtbw")
    with qtbot.waitSignal(dialog.tables_changed):  # the endgame page counts again (§12.14)
        fake.release.set()
    qtbot.waitUntil(lambda: not tab.downloading)
    assert not tab.download_button.isVisible() and not tab.progress_box.isVisible()
    assert tab.tables_label.text() == tr("engines.tables", count=1, pieces=3, folder=fake.directory)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (DownloadError("KQvK.rtbw: HTTP 503"), "engines.download_failed"),
        (NotEnoughSpace(3_000_000, 1_000_000), "engines.no_space"),
    ],
)
def test_a_failed_download_says_why_and_offers_a_retry(
    qtbot: QtBot, tmp_path: Path, failure: Exception, expected: str
) -> None:
    dialog, fake = make(qtbot, tmp_path, Checks())
    fake.failure = failure
    tab = dialog.engines_tab
    show_engines(qtbot, dialog)
    tab.download_button.click()
    qtbot.waitUntil(lambda: not tab.downloading)
    assert tab.failure_label.isVisible()
    if expected == "engines.no_space":
        assert tab.failure_label.text() == tr(expected, needed="3 MB", free="1 MB")
    else:
        assert tab.failure_label.text() == tr(expected, error=str(failure))
    assert tab.download_button.text() == tr("engines.retry")


def test_a_failed_download_is_shown_only_while_the_download_is_offered(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog, fake = make(qtbot, tmp_path, Checks())
    fake.failure = DownloadError("KQvK.rtbw: HTTP 503")
    tab = dialog.engines_tab
    show_engines(qtbot, dialog)
    tab.download_button.click()
    qtbot.waitUntil(lambda: not tab.downloading)
    assert tab.failure_label.isVisible()
    tab.syzygy_browse_button.click()  # the user's own tables instead
    assert not tab.failure_label.isVisible() and not tab.download_button.isVisible()
    dialog.discard()  # the app's folder again, still incomplete
    assert tab.failure_label.isVisible() and tab.download_button.text() == tr("engines.retry")
    fake.directory.mkdir(parents=True)
    for f in fake.files:  # the tables copied in by hand
        (fake.directory / f.name).write_bytes(b"")
    back_in_the_app()
    assert not tab.failure_label.isVisible() and not tab.download_button.isVisible()
    assert tab.tables_label.text() == tr("engines.tables", count=1, pieces=3, folder=fake.directory)


def test_closing_the_dialog_cancels_the_download(qtbot: QtBot, tmp_path: Path) -> None:
    dialog, fake = make(qtbot, tmp_path, Checks())
    tab = dialog.engines_tab
    show_engines(qtbot, dialog)
    fake.release.clear()
    tab.download_button.click()
    assert fake.started.wait(5)
    threading.Timer(0.2, fake.release.set).start()
    dialog.close()
    qtbot.waitUntil(lambda: not tab.downloading)
    assert fake.missing_files()  # cancelled before writing
    assert not tab.failure_label.isVisible()


def test_a_chosen_folder_offers_no_download(qtbot: QtBot, tmp_path: Path) -> None:
    dialog, _ = make(qtbot, tmp_path, Checks())
    tab = dialog.engines_tab
    show_engines(qtbot, dialog)
    tab.syzygy_browse_button.click()
    assert dialog.draft.values.syzygy_path == str(tmp_path / "mine")
    assert not tab.download_button.isVisible()
    assert tab.tables_label.text() == tr("engines.no_tables", folder=tmp_path / "mine")
