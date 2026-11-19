"""The report view's Generate Puzzles button and dialog (SPEC.md §13.16).

The search (`generate_from_report`) is replaced by `FakeSearch`, which reports progress and
waits to be released or cancelled; the puzzles are saved into a temporary set library. No
engine runs and nothing touches the network or the real data folders.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QValidator
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.i18n import tr
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.engine_pass import EngineConfig
from chess_trainer.player_eval.http import FetchCancelled
from chess_trainer.player_eval.missed_tactics import (
    SET_NAME_PROBLEM_KEYS,
    UNAVAILABLE_KEYS,
    Candidate,
    ExtractedPuzzle,
    GeneratedPuzzles,
    PuzzleKind,
    PuzzleProgress,
    PuzzlesUnavailable,
    Unavailable,
    default_set_name,
)
from chess_trainer.player_eval.report_schema import ReportJson
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps, normalize_board
from chess_trainer.settings import AppPaths, SettingsStore
from chess_trainer.solving import Trainer
from chess_trainer.storage import EventStore, SetLibrary, SetNameProblem
from chess_trainer.storage.library import MAX_SET_NAME_LENGTH
from chess_trainer.ui.home_view import HomeView
from chess_trainer.ui.player_eval import report_view as report_view_module
from chess_trainer.ui.player_eval.puzzles_dialog import (
    GeneratePuzzlesDialog,
    SetNameValidator,
    State,
)
from chess_trainer.ui.player_eval.report_view import ReportView

FIXTURE = Path(__file__).parents[1] / "player_eval" / "fixtures" / "report_fixture.json"
DEFAULT_ID = uuid.UUID("de4a0175-0000-4000-8000-000000000000")
BOARD = chesscore.Board("r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3")
PUZZLE = Puzzle(
    normalize_board(BOARD), chesscore.Move.from_uci("g8f6"), (chesscore.Move.from_uci("h5f7"),)
)


def generated(count: int, games: int = 2) -> GeneratedPuzzles:
    """`count` puzzles: only their `puzzle` is saved, so the candidate is a stand-in."""
    item = ExtractedPuzzle(cast(Candidate, None), PUZZLE, PuzzleKind.MATE)
    return GeneratedPuzzles((item,) * count, games, count + 1)


def fixture_report() -> ReportJson:
    """The fixture report's meta without its sections: no charts to wait for."""
    report = cast(ReportJson, json.loads(FIXTURE.read_text(encoding="utf-8")))
    report["sections"] = {}
    return report


class FakeSearch:
    """Stands in for `generate_from_report`: reports `total` candidates and one checked, then
    waits for `release` (or the cancel event) and returns `result` or raises `error`."""

    def __init__(
        self, result: GeneratedPuzzles | None = None, error: Exception | None = None
    ) -> None:
        self.result = result if result is not None else generated(3)
        self.error = error
        self.total = 4
        self.release = threading.Event()
        self.cancelled = threading.Event()
        self.calls = 0

    def __call__(
        self,
        report: ReportJson,
        games: GameStore,
        analyses: AnalysisStore,
        config: EngineConfig,
        *,
        cancel: threading.Event,
        progress: Callable[[PuzzleProgress], None],
        engine_factory: object,
    ) -> GeneratedPuzzles:
        self.calls += 1
        progress(PuzzleProgress(0, self.total, 0))
        progress(PuzzleProgress(1, self.total, 0))
        while not self.release.wait(0.01):
            if cancel.is_set():
                self.cancelled.set()
                raise FetchCancelled
        if self.error is not None:
            raise self.error
        return self.result


class Env:
    def __init__(self, tmp_path: Path, store: EventStore, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths = AppPaths.under(tmp_path)
        engine = tmp_path / "stockfish"
        engine.write_text("", encoding="utf-8")  # found, never started
        self.settings = SettingsStore(None)
        self.settings.update(stockfish_path=str(engine))
        self.library = SetLibrary(
            tmp_path / "sets",
            store,
            bundled=lambda: (
                dumps(
                    PuzzleSet(DEFAULT_ID, "Default", ("All",), (Section("All", 0, 1),), (PUZZLE,))
                ),
            ),
        )
        self.library.scan()
        self.opened_analyses: list[AnalysisStore] = []
        self.services = PlayerEvalServices(
            paths=self.paths,
            settings=self.settings,
            clock=store.clock,
            validate=lambda platform, username, ctx: None,  # type: ignore[arg-type,return-value]
            profiles=None,  # type: ignore[arg-type]
            fetch_profile=None,  # type: ignore[arg-type]
            adapter=lambda platform: None,  # type: ignore[arg-type,return-value]
            games=GameStore.for_paths(self.paths),
            open_analyses=self._open_analyses,
            check_user_agent=lambda: None,
            set_library=self.library,
        )
        self.search = FakeSearch()
        monkeypatch.setattr(report_view_module, "generate_from_report", self._search)

    def _open_analyses(self) -> AnalysisStore:
        store = AnalysisStore(None)
        self.opened_analyses.append(store)
        return store

    def _search(self, *args: Any, **kwargs: Any) -> GeneratedPuzzles:
        return self.search(*args, **kwargs)


@pytest.fixture
def env(tmp_path: Path, store: EventStore, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, store, monkeypatch)


@pytest.fixture
def view(qtbot: QtBot, env: Env) -> Iterator[ReportView]:
    widget = ReportView(services=env.services)
    qtbot.addWidget(widget)
    widget.show()
    report = fixture_report()
    with qtbot.waitSignal(widget.charts_ready, timeout=30_000):
        widget.show_report(uuid.uuid4(), report)
    yield widget
    env.search.release.set()  # a search still waiting ends
    widget.shutdown()


def open_dialog(view: ReportView) -> GeneratePuzzlesDialog:
    view.puzzles_button.click()
    dialog = view.puzzle_dialog
    assert dialog is not None and dialog.isVisible() and dialog.isModal()
    return dialog


def visible_buttons(dialog: GeneratePuzzlesDialog) -> list[QPushButton]:
    buttons = (dialog.okay_button, dialog.cancel_button, dialog.create_button)
    return [button for button in buttons if button.isVisible()]


def found_dialog(
    qtbot: QtBot, view: ReportView, env: Env, state: State = State.FOUND
) -> GeneratePuzzlesDialog:
    """The dialog once the search has ended in `state`."""
    dialog = open_dialog(view)
    env.search.release.set()
    qtbot.waitUntil(lambda: dialog.state is state)
    return dialog


def user_set_names(env: Env) -> list[str]:
    return [entry.puzzle_set.name for entry in env.library.scan().sets if entry.path is not None]


# --- the button and why not ----------------------------------------------------------------


def test_button_always_enabled(qtbot: QtBot, view: ReportView, env: Env) -> None:
    assert view.puzzles_button.text() == tr("player_eval.puzzles.button")
    assert view.puzzles_button.isEnabled()
    view.report_busy = lambda: True
    env.settings.update(stockfish_path=None)
    report = fixture_report()
    report["meta"]["engine"] = None
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(uuid.uuid4(), report)
    assert view.puzzles_button.isEnabled()
    assert ReportView().puzzles_button.isEnabled()  # no services: it says why when clicked


@pytest.mark.parametrize("why", ["no_engine_analysis", "no_engine", "busy", "no_analysed_games"])
def test_unavailable_says_why_with_okay_only(
    qtbot: QtBot, view: ReportView, env: Env, tmp_path: Path, why: str
) -> None:
    if why == "no_engine_analysis":
        report = fixture_report()
        report["meta"]["engine"] = None
        with qtbot.waitSignal(view.charts_ready, timeout=30_000):
            view.show_report(uuid.uuid4(), report)
        expected = tr(UNAVAILABLE_KEYS[Unavailable.NO_ENGINE_ANALYSIS])
    elif why == "no_engine":
        env.settings.update(stockfish_path=str(tmp_path / "missing"))
        expected = tr(UNAVAILABLE_KEYS[Unavailable.NO_ENGINE])
    elif why == "busy":
        view.report_busy = lambda: True
        expected = tr("player_eval.puzzles.busy")
    else:
        env.search.error = PuzzlesUnavailable(Unavailable.NO_ANALYSED_GAMES)
        env.search.release.set()
        expected = tr(UNAVAILABLE_KEYS[Unavailable.NO_ANALYSED_GAMES])
    dialog = open_dialog(view)
    qtbot.waitUntil(lambda: dialog.state is State.UNAVAILABLE)
    assert dialog.message.text() == expected
    assert dialog.hint.isVisible() and dialog.hint.text() == tr("player_eval.puzzles.try_later")
    assert visible_buttons(dialog) == [dialog.okay_button]
    assert dialog.okay_button.isDefault()
    assert not dialog.progress_bar.isVisible() and not dialog.name_edit.isVisible()
    assert env.search.calls == (1 if why == "no_analysed_games" else 0)
    dialog.okay_button.click()
    assert not dialog.isVisible()
    assert view.puzzle_dialog is None
    qtbot.waitUntil(lambda: not view.generating)


def test_no_services_says_no_engine(qtbot: QtBot) -> None:
    view = ReportView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(uuid.uuid4(), fixture_report())
    dialog = open_dialog(view)
    assert dialog.state is State.UNAVAILABLE
    assert dialog.message.text() == tr(UNAVAILABLE_KEYS[Unavailable.NO_ENGINE])
    dialog.reject()


def test_engine_failure_is_shown_with_okay(qtbot: QtBot, view: ReportView, env: Env) -> None:
    env.search.error = RuntimeError("boom")
    env.search.release.set()
    dialog = open_dialog(view)
    qtbot.waitUntil(lambda: dialog.state is State.UNAVAILABLE)
    assert dialog.message.text() == tr("player_eval.puzzles.failed", error="boom")
    assert visible_buttons(dialog) == [dialog.okay_button]


# --- searching -----------------------------------------------------------------------------


def test_progress_then_results(qtbot: QtBot, view: ReportView, env: Env) -> None:
    dialog = open_dialog(view)
    assert dialog.state is State.SEARCHING
    assert visible_buttons(dialog) == [dialog.cancel_button]
    qtbot.waitUntil(lambda: dialog.progress_bar.value() == 1)
    assert (dialog.progress_bar.minimum(), dialog.progress_bar.maximum()) == (0, 4)
    assert dialog.progress_bar.isVisible()
    assert dialog.message.text() == tr("player_eval.puzzles.progress", count=4, checked=1)

    env.search.release.set()
    qtbot.waitUntil(lambda: dialog.state is State.FOUND)
    assert not dialog.progress_bar.isVisible() and not dialog.message.isVisible()
    assert dialog.name_label.isVisible()
    assert dialog.name_label.text() == tr("player_eval.puzzles.file_name")
    assert dialog.name_edit.isVisible() and dialog.name_edit.text() == ""
    assert dialog.name_edit.placeholderText() == default_set_name(fixture_report())
    assert dialog.counts.text() == tr(
        "player_eval.puzzles.found", count=3, games=tr("player_eval.puzzles.games", count=2)
    )
    assert dialog.counts.text() == "3 puzzles identified in 2 games"
    assert visible_buttons(dialog) == [dialog.cancel_button, dialog.create_button]
    assert dialog.create_button.isDefault() and not dialog.cancel_button.isDefault()
    assert not dialog.name_error.isVisible()
    qtbot.waitUntil(lambda: not view.generating)
    assert len(env.opened_analyses) == 1  # opened for the search (and closed after it)


@pytest.mark.parametrize("how", ["cancel", "escape", "close"])
def test_cancel_mid_search_stops_the_worker(
    qtbot: QtBot, view: ReportView, env: Env, how: str
) -> None:
    dialog = open_dialog(view)
    qtbot.waitUntil(lambda: dialog.progress_bar.value() == 1)
    assert view.generating
    if how == "cancel":
        dialog.cancel_button.click()
    elif how == "escape":
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    else:
        dialog.close()
    assert not dialog.isVisible()
    assert env.search.cancelled.wait(5)
    qtbot.waitUntil(lambda: not view.generating)
    assert view.puzzle_dialog is None
    assert user_set_names(env) == []


def test_leaving_the_report_cancels(qtbot: QtBot, view: ReportView, env: Env) -> None:
    dialog = open_dialog(view)
    qtbot.waitUntil(lambda: dialog.progress_bar.value() == 1)
    view.shutdown()  # ← Reports, another report, or closing the window
    assert env.search.cancelled.is_set()
    assert not dialog.isVisible() and view.puzzle_dialog is None
    qtbot.waitUntil(lambda: not view.generating)


def test_no_puzzles_has_only_cancel(qtbot: QtBot, view: ReportView, env: Env) -> None:
    env.search.result = generated(0)
    dialog = found_dialog(qtbot, view, env, State.NONE_FOUND)
    assert dialog.message.text() == tr("player_eval.puzzles.none_found")
    assert visible_buttons(dialog) == [dialog.cancel_button]
    assert not dialog.name_edit.isVisible() and not dialog.progress_bar.isVisible()
    dialog.cancel_button.click()
    assert user_set_names(env) == []


# --- the name and Create -------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["", "   "])
def test_empty_name_uses_the_default(qtbot: QtBot, view: ReportView, env: Env, typed: str) -> None:
    dialog = found_dialog(qtbot, view, env)
    QTest.keyClicks(dialog.name_edit, typed)
    with qtbot.waitSignal(view.puzzles_created) as created:
        dialog.create_button.click()
    default = default_set_name(fixture_report())
    assert user_set_names(env) == [default]
    (entry,) = created.args
    assert entry.path.name == f"{default}.wpset"
    assert len(entry.puzzle_set.puzzles) == 3
    assert not dialog.isVisible() and view.puzzle_dialog is None
    assert view.save_status.text() == tr("player_eval.puzzles.created", name=default, count=3)


def test_validator_blocks_forbidden_characters(qtbot: QtBot, view: ReportView, env: Env) -> None:
    dialog = found_dialog(qtbot, view, env)
    edit = dialog.name_edit
    assert edit.maxLength() == MAX_SET_NAME_LENGTH
    QTest.keyClicks(edit, 'a<b>c:d"e/f\\g|h?i*j')
    assert edit.text() == "abcdefghij"
    edit.clear()
    QTest.keyClicks(edit, ".hidden")
    assert edit.text() == "hidden"
    edit.clear()
    QTest.keyClicks(edit, "x" * (MAX_SET_NAME_LENGTH + 5))
    assert len(edit.text()) == MAX_SET_NAME_LENGTH
    validator = SetNameValidator()
    assert validator.validate("tab\there", 0) == QValidator.State.Invalid
    assert validator.validate("bell\x07", 0) == QValidator.State.Invalid
    assert validator.validate(" .x", 0) == QValidator.State.Invalid
    assert validator.validate("v1.2 mine.", 0) == QValidator.State.Acceptable
    dialog.reject()


def test_refused_name_then_retry_without_searching_again(
    qtbot: QtBot, view: ReportView, env: Env
) -> None:
    dialog = found_dialog(qtbot, view, env)
    QTest.keyClicks(dialog.name_edit, "con")
    dialog.create_button.click()
    assert dialog.isVisible() and dialog.state is State.FOUND
    assert dialog.name_error.isVisible()
    expected = tr(SET_NAME_PROBLEM_KEYS[SetNameProblem.RESERVED], max=MAX_SET_NAME_LENGTH)
    assert dialog.name_error.text() == expected
    assert user_set_names(env) == []

    dialog.name_edit.clear()
    QTest.keyClicks(dialog.name_edit, "Trailing.")
    dialog.create_button.click()
    assert dialog.name_error.text() == tr(SET_NAME_PROBLEM_KEYS[SetNameProblem.TRAILING_DOT])
    QTest.keyClick(dialog.name_edit, Qt.Key.Key_Backspace)  # editing hides the message
    assert not dialog.name_error.isVisible()
    QTest.keyClicks(dialog.name_edit, " set")
    with qtbot.waitSignal(view.puzzles_created):
        dialog.create_button.click()
    assert user_set_names(env) == ["Trailing set"]
    assert env.search.calls == 1


def test_taken_name_is_numbered_in_the_status(qtbot: QtBot, view: ReportView, env: Env) -> None:
    for _ in range(2):
        env.search.release.clear()
        dialog = found_dialog(qtbot, view, env)
        QTest.keyClicks(dialog.name_edit, "Mine")
        with qtbot.waitSignal(view.puzzles_created):
            dialog.create_button.click()
        qtbot.waitUntil(lambda: not view.generating)
    assert sorted(user_set_names(env)) == ["Mine", "Mine (2)"]
    assert view.save_status.text() == tr("player_eval.puzzles.created", name="Mine (2)", count=3)
    assert view.save_status.text() == "Created “Mine (2)” (3 puzzles)"


def test_enter_creates(qtbot: QtBot, view: ReportView, env: Env) -> None:
    dialog = found_dialog(qtbot, view, env)
    QTest.keyClicks(dialog.name_edit, "Keyed")
    with qtbot.waitSignal(view.puzzles_created):
        QTest.keyClick(dialog.name_edit, Qt.Key.Key_Return)
    assert user_set_names(env) == ["Keyed"]


def test_escape_cancels_the_results(qtbot: QtBot, view: ReportView, env: Env) -> None:
    dialog = found_dialog(qtbot, view, env)
    QTest.keyClicks(dialog.name_edit, "Unsaved")
    QTest.keyClick(dialog.name_edit, Qt.Key.Key_Escape)
    assert not dialog.isVisible() and view.puzzle_dialog is None
    assert user_set_names(env) == []
    assert view.save_status.text() == ""


def test_new_set_is_listed_without_a_restart(
    qtbot: QtBot, view: ReportView, env: Env, store: EventStore
) -> None:
    cycles = CycleManager(store)
    home = HomeView(
        env.library, lambda puzzle_set: Trainer(store, cycles, puzzle_set), env.settings
    )
    qtbot.addWidget(home)
    home.refresh()
    home.show()
    dialog = found_dialog(qtbot, view, env)
    with qtbot.waitSignal(view.puzzles_created) as created:
        dialog.create_button.click()
    (entry,) = created.args
    qtbot.waitUntil(lambda: home.row(entry.set_id) is not None, timeout=5_000)
    home.close()
