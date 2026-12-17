import importlib.util
import json
import logging
import random
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QImage, QKeySequence, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer import APP_NAME, chesscore
from chess_trainer import app as app_module
from chess_trainer.analysis import from_line
from chess_trainer.app import (
    LAZY_PAGES,
    MainWindow,
    _log_uncaught_in_thread,
    configure_logging,
    create_main_window,
    startup_error_message,
    startup_paths,
)
from chess_trainer.clock import ManualClock
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.openings import FolderStore, OpeningMode, OpeningTrainer, Pin
from chess_trainer.openings.about import FolderInfo, OpeningInfo
from chess_trainer.pieceset.folder import (
    DEFAULT_PIECE_SET,
    bundled_piece_set,
    bundled_pieces_root,
)
from chess_trainer.scheduling import HalvingStrategy, Plan
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    SetFileError,
    content_digest,
    decompress,
    dumps,
    normalize_board,
)
from chess_trainer.settings import (
    AppPaths,
    Autoplay,
    AutoplayKind,
    Settings,
    SettingsStore,
    save_settings,
)
from chess_trainer.solving import SolvePhase
from chess_trainer.stats import PuzzleFilter
from chess_trainer.storage import (
    AttemptResult,
    DigestMismatchError,
    EventStore,
    MistakeKind,
    MistakeMode,
    Mode,
    Outcome,
    PuzzleAttemptResult,
    PuzzleReason,
    Reason,
    SchemaVersionError,
    Target,
)
from chess_trainer.storage.library import read_bundled_default
from chess_trainer.storage.set_info import SetInfo
from chess_trainer.ui import settings_dialog
from chess_trainer.ui.analysis.dialogs import Unsaved
from chess_trainer.ui.board import ChessBoardWidget
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.goal_dialog import GoalChoice
from chess_trainer.ui.opening_commands import find_action
from chess_trainer.ui.opening_folder_dialog import FolderDialog
from chess_trainer.ui.opening_library import play_rect
from chess_trainer.ui.settings_dialog import CloseChoice, SettingsTab
from chess_trainer.ui.sidebar import Page
from chess_trainer.ui.stats_view import PuzzleColumn

USER_ID = uuid.UUID("05e70001-0000-4000-8000-000000000001")


ATTEMPT = AttemptResult(
    position_id=bytes(range(16)),
    target=Target.WIN,
    orientation=0,
    seed=7,
    mode=Mode.NORMAL,
    outcome=Outcome.SUCCESS,
    reason=Reason.CHANCE,
    position_rating=1200,
    user_rating=1000,
    user_moves=9,
    duration_ms=30_000,
    threshold=85,
)


def open_window(qtbot: QtBot, paths: AppPaths, clock: ManualClock) -> MainWindow:
    window = create_main_window(
        paths,
        clock=clock,
        goal_popup=lambda goal, name: GoalChoice.KEEP_GOING,
        plan=lambda request: Plan(HalvingStrategy(), request.today),
    )
    qtbot.addWidget(window)
    window.show()
    return window


def plan_and_start(window: MainWindow, set_id: uuid.UUID) -> None:
    """Plan a run for a set from its row on the home screen (it stays there), then press its
    card's Start."""
    row = window.home.row(set_id)
    assert row is not None and row.train_action.isVisible()
    row.train_action.trigger()
    assert window.current_view() is window.home  # planning never opens the set (§8)
    card = window.home.card(set_id)
    assert card is not None and card.primary_button.text() == "Start"
    card.primary_button.click()


def user_set_bytes() -> bytes:
    puzzle = Puzzle(
        normalize_board(chesscore.Board()),
        chesscore.Move.from_uci("e2e4"),
        (chesscore.Move.from_uci("e7e5"),),
    )
    return dumps(PuzzleSet(USER_ID, "Mine", ("All",), (Section("All", 0, 1),), (puzzle,)))


def test_main_window_opens_on_the_home_screen(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    assert window.windowTitle() == APP_NAME
    assert window.current_view() is window.home
    assert window.home.cards() == []  # no training cycles yet
    default, _endgames = window.home.rows()
    assert default.entry.bundled and default.train_action.isVisible()
    assert paths.database.is_file() and paths.sets_dir.is_dir()
    window.close()  # closes the event store


SMALL_POOL = Path(__file__).resolve().parent / "data" / "endgame_pool" / "small.wpend"
NO_STOCKFISH = EngineProblem(ProblemKind.NOT_FOUND, "stockfish is not on PATH")


@pytest.fixture(autouse=True)
def fake_endgame_engines(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Rated endgames in these tests: the small test pool, engine checks that find no Stockfish
    (or, `checks["ok"] = True`, both engines), all Syzygy tables (or `checks["tables"]` of
    them) and the engine fakes for a session; never a real engine."""
    from fakes import FakeJudge, FakeMaiaLauncher

    from chess_trainer.endgames.turn import SessionEngines
    from chess_trainer.engines.status import MaiaStatus, StockfishStatus, TablebaseStatus
    from chess_trainer.ui import endgame_session_view, endgame_view

    checks: dict[str, object] = {"ok": False}

    def check_stockfish(_path: str | None) -> StockfishStatus | EngineProblem:
        return (
            StockfishStatus(Path("stockfish"), "Stockfish", True) if checks["ok"] else NO_STOCKFISH
        )

    def check_maia(_path: str | None, _threads: int) -> MaiaStatus:
        return MaiaStatus(Path("maia3-uci"), None)

    def start_engines(_settings: object, _tablebases: Path) -> SessionEngines:
        return SessionEngines(FakeJudge(), FakeMaiaLauncher())

    def check_tables(_path: str | None, _download_dir: Path) -> TablebaseStatus:
        found = checks.get("tables", 290)
        assert isinstance(found, int)
        return TablebaseStatus(Path("tables"), found, 290)

    monkeypatch.setattr(endgame_view, "check_tablebases", check_tables)
    monkeypatch.setattr(endgame_view, "_check_stockfish", check_stockfish)
    monkeypatch.setattr(endgame_view, "_check_maia", check_maia)
    monkeypatch.setattr(endgame_session_view, "start_engines", start_engines)
    monkeypatch.setattr(app_module, "_endgame_pool", lambda: endgame_view.PoolSource(SMALL_POOL))
    return checks


def endgame_checked(qtbot: QtBot, window: MainWindow) -> None:
    page = window.endgames
    qtbot.waitUntil(lambda: not page.checking and page.maia_result is not None, timeout=5000)


def users_turn(qtbot: QtBot, window: MainWindow) -> None:
    from chess_trainer.endgames.attempt import Phase

    session = window.endgame_session
    qtbot.waitUntil(
        lambda: session.attempt is not None and session.attempt.phase is Phase.USER_TO_MOVE,
        timeout=5000,
    )


def test_the_endgame_page_names_a_missing_engine_and_opens_the_engines_tab(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock, fake_endgame_engines: dict[str, object]
) -> None:
    fake_endgame_engines["tables"] = 0
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    window.sidebar.page_buttons[Page.ENDGAMES].click()
    assert window.current_view() is window.endgames
    page = window.endgames
    endgame_checked(qtbot, window)
    from chess_trainer.ui.endgame_view import Requirement

    assert "Stockfish was not found" in page.requirement_rows[Requirement.STOCKFISH][2].text()
    assert not page.play_button.isEnabled()
    page.engines_button.click()
    dialog = window.open_settings()
    assert dialog.tabs.currentIndex() == settings_dialog.SettingsTab.ENGINES.value
    # the Syzygy section knows the download folder (§12.13)
    assert dialog.engines_tab._tablebases_dir == paths.tablebases_dir
    assert page.tables_result is not None and page.tables_result.present == 0
    # a download ends in the dialog while the page stays shown behind it: counted at once
    fake_endgame_engines["tables"] = 290
    dialog.engines_tab.tables_changed.emit()
    assert page.tables_result.present == 290
    dialog.close()
    window.close()


def test_an_endgame_session_opens_collapses_the_sidebar_and_back_returns_to_the_page(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock, fake_endgame_engines: dict[str, object]
) -> None:
    fake_endgame_engines["ok"] = True
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    window.show_endgames()
    endgame_checked(qtbot, window)
    window.endgames.play_button.click()
    assert window.current_view() is window.endgame_session
    assert window.sidebar.collapsed and window.sidebar.current_page() is Page.ENDGAMES
    users_turn(qtbot, window)
    assert window.endgame_session.mode_label.text() == "Rated · Normal"
    window.endgame_session.back_button.click()
    assert window.current_view() is window.endgames and not window.sidebar.collapsed
    window.close()


def test_the_endgame_statistics_open_from_the_page_and_retry_returns_there(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    from chess_trainer.endgames.pool import Pool, load_pool

    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    pool = load_pool(SMALL_POOL)
    assert isinstance(pool, Pool)
    window._store.record_endgame_attempt(
        AttemptResult(
            position_id=pool.position_id(0),
            target=Target.WIN if pool.task(0).target == 0 else Target.DRAW,
            orientation=0,
            seed=5,
            mode=Mode.NORMAL,
            outcome=Outcome.FAILURE,
            reason=Reason.MISTAKE,
            position_rating=pool.rating(0),
            user_rating=1000,
            user_moves=3,
            duration_ms=9000,
            threshold=85,
        )
    )
    window.show_endgames()
    window.endgames.stats_button.click()
    stats = window.endgame_stats
    assert window.current_view() is stats
    assert window.sidebar.current_page() is Page.ENDGAMES
    assert stats.stats is not None and stats.stats.rated.attempts == 1
    button, _attempt = stats.retry_buttons[0]
    button.click()
    assert window.current_view() is window.endgame_session
    users_turn(qtbot, window)
    session = window.endgame_session
    assert session.attempt is not None and session.attempt.serving.mode is Mode.RETRY
    assert session.back_button.text() == "← Endgame statistics"
    session.back_button.click()
    assert window.current_view() is stats
    stats.back_button.click()
    assert window.current_view() is window.endgames
    window.close()


def test_leaving_an_endgame_session_through_the_sidebar_drops_the_position(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    window.open_endgame_session(Mode.PRACTICE, 1200)
    users_turn(qtbot, window)
    assert window.endgame_session.mode_label.text() == "Practice · 1200"
    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()
    assert window.current_view() is window.home
    assert window.endgame_session.attempt is None
    window.close()


class AllWinTables:
    """Tables where the side to move wins with every move (for opening a pure endgame)."""

    def classify_moves(self, board: chesscore.Board) -> list[object]:
        from chess_trainer.tablebase.service import MoveEval, Result

        return [MoveEval(move, Result.WIN, 10) for move in board.legal_moves]


def test_a_pure_endgame_opens_from_the_page_and_back_returns_there(
    qtbot: QtBot,
    tmp_path: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    fake_endgame_engines: dict[str, object],
) -> None:
    from chess_trainer.pure_endgames.play import Phase as PurePhase
    from chess_trainer.ui import pure_endgame_view

    monkeypatch.setattr(pure_endgame_view, "open_tables", lambda *_args: AllWinTables())
    fake_endgame_engines["ok"] = True
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    window.show_endgames()
    endgame_checked(qtbot, window)
    card = next(c for c in window.endgames.pure_section.cards if c.card.id == "kqk")
    card.play_button.click()
    view = window.pure_endgame
    assert window.current_view() is view
    assert window.sidebar.collapsed and window.sidebar.current_page() is Page.ENDGAMES
    qtbot.waitUntil(
        lambda: view.attempt is not None and view.attempt.phase is PurePhase.YOUR_MOVE,
        timeout=10000,
    )
    assert view.name_label.text() == "Queen vs King"
    view.back_button.click()
    assert window.current_view() is window.endgames and not window.sidebar.collapsed
    assert view.attempt is None
    window.open_pure_endgame("krk")
    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()
    assert window.current_view() is window.home
    assert view.attempt is None
    window.close()


def test_start_opens_the_solving_view_and_back_returns_home(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    default, _endgames = window.home.rows()
    plan_and_start(window, default.entry.set_id)
    assert window.current_view() is window.solving
    assert window.windowTitle() == f"{default.entry.name} — {APP_NAME}"
    solver = window.solving.solver
    assert solver is not None and solver.puzzle_index == 0
    window.solving.back_button.click()
    assert window.current_view() is window.home
    assert not window.solving.board.is_interactive()
    [card] = window.home.cards()
    assert card.primary_button.text() == "Start"  # nothing solved yet
    assert card.cycle_label.text().startswith("Cycle 1 of 6")
    window.close()


def test_sidebar_switches_pages_and_collapses_during_a_puzzle(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    sidebar = window.sidebar
    assert sidebar.isVisible() and not sidebar.collapsed
    assert sidebar.current_page() is Page.PUZZLE_SETS
    sidebar.page_buttons[Page.ENDGAMES].click()
    assert window.current_view() is window.endgames
    assert sidebar.current_page() is Page.ENDGAMES and not sidebar.collapsed
    assert window.windowTitle() == APP_NAME
    sidebar.page_buttons[Page.PUZZLE_SETS].click()
    assert window.current_view() is window.home

    default, _endgames = window.home.rows()
    plan_and_start(window, default.entry.set_id)
    assert window.current_view() is window.solving
    assert sidebar.isVisible() and sidebar.collapsed  # icons only during a puzzle
    assert sidebar.current_page() is Page.PUZZLE_SETS
    sidebar.page_buttons[Page.ENDGAMES].click()  # leaves the puzzle unfinished
    assert window.current_view() is window.endgames and not sidebar.collapsed
    assert not window.solving.board.is_interactive()

    window.show_home()
    window.home.cards()[0].stats_button.click()
    assert window.current_view() is window.stats
    assert sidebar.current_page() is Page.PUZZLE_SETS and not sidebar.collapsed
    sidebar.page_buttons[Page.PUZZLE_SETS].click()
    assert window.current_view() is window.home
    window.close()


def test_opening_a_set_makes_it_active(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    (paths.sets_dir / "mine.wpset").write_bytes(user_set_bytes())
    window = open_window(qtbot, paths, clock)
    plan_and_start(window, USER_ID)
    assert window.solving.trainer.set_id == USER_ID
    assert window.solving.set_label.text() == "Mine"
    assert SettingsStore(paths.settings_file).current.active_set_id == USER_ID
    window.solving.back_button.click()
    mine = window.home.card(USER_ID)
    assert mine is not None and mine.property("active") is True
    plan_and_start(window, window.home.rows()[0].entry.set_id)  # stored as `null`
    assert SettingsStore(paths.settings_file).current.active_set_id is None
    window.close()


def test_a_second_bundled_set_is_stored_by_id(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    default, endgames = (row.entry for row in window.home.rows())
    assert default.bundled and endgames.bundled
    plan_and_start(window, endgames.set_id)
    assert SettingsStore(paths.settings_file).current.active_set_id == endgames.set_id
    window.close()
    reopened = open_window(qtbot, paths, clock)
    assert reopened.solving.trainer.set_id == endgames.set_id
    reopened.close()


def test_unknown_active_set_falls_back_to_default(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    SettingsStore(paths.settings_file).update(active_set_id=uuid.uuid4())
    window = open_window(qtbot, paths, clock)
    default, _endgames = window.home.rows()
    assert window.solving.trainer.set_id == default.entry.set_id
    window.close()


def test_statistics_view_and_back(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    default, _endgames = window.home.rows()
    plan_and_start(window, default.entry.set_id)
    window.solving.back_button.click()
    [card] = window.home.cards()
    card.stats_button.click()
    assert window.current_view() is window.stats
    assert window.windowTitle() == f"{default.entry.name} statistics — {APP_NAME}"
    assert window.stats.selected_cycle == 1
    assert window.stats.cycle_table.rowCount() == 1
    window.stats.back_button.click()
    assert window.current_view() is window.home
    assert window.windowTitle() == APP_NAME
    window.close()


def test_settings_dialog_opens_once_and_applies_on_apply(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    dialog = window.open_settings()
    assert dialog.isVisible()
    window.sidebar.settings_button.click()
    assert window.open_settings() is dialog
    before = window.solving.board.theme().light
    dialog.swatches[1].click()
    assert window.solving.board.theme().light == before  # pending
    dialog.apply_button.click()
    assert window.solving.board.theme().light == dialog.swatches[1].preset.colours.light
    assert (
        SettingsStore(paths.settings_file).current.board_theme
        == window.settings.current.board_theme
    )
    window.close()
    assert not dialog.isVisible()


def test_settings_shortcut_and_sidebar_gear(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    assert window.settings_action.shortcut().toString() == "Ctrl+,"
    window.settings_action.trigger()
    dialog = window.open_settings()
    dialog.close()
    window.sidebar.settings_button.click()
    assert dialog.isVisible()
    window.close()


def test_pages_are_built_when_first_shown(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    assert all(window.built(name) is None for name in LAZY_PAGES)  # only home and solving
    window.show_page(Page.ENDGAMES)
    assert window.current_view() is window.built("endgames") is window.endgames
    assert {n for n in LAZY_PAGES if window.built(n) is not None} == {"endgames"}
    assert window.sidebar.current_page() is Page.ENDGAMES
    window.refresh_views()  # pages not built yet are left for later
    assert {n for n in LAZY_PAGES if window.built(n) is not None} == {"endgames"}
    window.close()


def test_the_sidebar_stays_last_in_the_focus_chain(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """A page built later is tabbed through before the sidebar, like those built at startup
    (widgets a page adds afterwards, such as cards, come last as they always did)."""
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    for name in ("analysis", "openings", "endgames"):
        page = getattr(window, name)  # built, not shown yet

        def tab_stops() -> list[QWidget]:
            chain: list[QWidget] = []
            widget = window.nextInFocusChain()
            while widget is not None and widget is not window:
                if widget.focusPolicy() != Qt.FocusPolicy.NoFocus:
                    chain.append(widget)
                widget = widget.nextInFocusChain()
            return chain

        stops = tab_stops()
        sidebar = [i for i, w in enumerate(stops) if window.sidebar.isAncestorOf(w)]
        built = [i for i, w in enumerate(stops) if page.isAncestorOf(w)]
        assert sidebar and built and max(built) < min(sidebar), name
    window.close()


def test_a_page_built_after_a_rescan_gets_the_new_piece_sets(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    shutil.copytree(
        Path(str(bundled_pieces_root().joinpath("cburnett"))), paths.pieces_dir / "copy"
    )
    scan = window.rescan_piece_sets()
    assert "copy" in scan.sets
    window.settings.update(piece_set="copy")
    window.show_page(Page.ANALYSIS)
    assert window.analysis.board.theme().piece_set.id == "copy"
    window.close()


def test_an_unchanged_rescan_leaves_the_boards_alone(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    theme = window.solving.board.theme()
    assert window.rescan_piece_sets() is window.rescan_piece_sets()
    assert window.solving.board.theme() is theme  # pixmaps kept, not drawn again
    window.close()


def test_piece_sets_installed_while_running_can_be_chosen(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    dialog = window.open_settings()
    shutil.copytree(
        Path(str(bundled_pieces_root().joinpath("cburnett"))), paths.pieces_dir / "copy"
    )
    dialog.reload_piece_sets()
    assert dialog.piece_set_ids()[-1] == "copy"
    dialog.piece_combo.activated.emit(len(dialog.piece_set_ids()) - 1)
    dialog.apply()
    assert window.settings.current.piece_set == "copy"
    assert window.solving.board.theme().piece_set.id == "copy"
    window.close()


def test_a_setting_naming_the_removed_mpchess_set_starts_with_the_default(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """mpchess (GPL) is no longer bundled. A settings file that still names it starts the app
    with the default pieces on the boards, the settings dialog shows that default as for any
    set that is not installed, and nothing rewrites the setting (§8, §9.1, §9.2)."""
    paths = AppPaths.under(tmp_path)
    save_settings(paths.settings_file, Settings(piece_set="mpchess"))
    written = paths.settings_file.read_bytes()
    window = open_window(qtbot, paths, clock)
    default = bundled_piece_set()
    assert window.settings.current.piece_set == "mpchess"
    assert window.rescan_piece_sets().problems == ()
    window.show_page(Page.ANALYSIS)
    for board in (window.solving.board, window.analysis.board):
        assert board.theme().piece_set == default
        assert not board.grab().isNull()

    dialog = window.open_settings()
    assert "mpchess" not in dialog.piece_set_ids()
    assert dialog.piece_combo.currentData() == DEFAULT_PIECE_SET
    assert dialog.piece_info.text() == f"by {default.author} · {default.license}"
    assert dialog.preview.theme().piece_set == default
    assert dialog.piece_problems.isHidden() and not dialog.pending
    text = window.open_about().credits.toPlainText()
    assert "Pieces: Cburnett" in text and "MPChess" not in text
    window.close()
    assert paths.settings_file.read_bytes() == written


def test_a_user_piece_set_named_mpchess_is_used(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """A user folder named mpchess (how a user gets the set back) no longer collides with a
    bundled id: it loads as a user set, and the setting naming it picks it (§9.2)."""
    paths = AppPaths.under(tmp_path)
    folder = paths.pieces_dir / "mpchess"
    shutil.copytree(Path(str(bundled_pieces_root().joinpath("cburnett"))), folder)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest_text = json.dumps({**manifest, "name": "MPChess"})
    (folder / "manifest.json").write_text(manifest_text, encoding="utf-8")
    save_settings(paths.settings_file, Settings(piece_set="mpchess"))
    window = open_window(qtbot, paths, clock)
    piece_set = window.solving.board.theme().piece_set
    assert (piece_set.id, piece_set.name, piece_set.bundled) == ("mpchess", "MPChess", False)
    assert window.rescan_piece_sets().problems == ()

    dialog = window.open_settings()
    assert dialog.piece_combo.currentData() == "mpchess"
    assert dialog.piece_combo.currentText() == "MPChess (installed)"
    assert dialog.piece_problems.isHidden()
    assert "Pieces: MPChess" in window.open_about().credits.toPlainText()
    window.close()


def test_closing_the_window_asks_about_pending_settings(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [CloseChoice.CANCEL, CloseChoice.DISCARD]
    monkeypatch.setattr(settings_dialog, "qt_ask_close", lambda parent: lambda: answers.pop(0))
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    dialog = window.open_settings()
    dialog.sound_box.click()
    assert not window.close()  # cancelled: the window stays
    assert window.isVisible() and dialog.isVisible() and dialog.pending
    assert window.close()
    assert answers == [] and window.settings.current.sound_enabled


def test_erase_data_clears_history_and_refreshes_views(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    (paths.sets_dir / "mine.wpset").write_bytes(user_set_bytes())
    window = open_window(qtbot, paths, clock)
    window.settings.update(sound_enabled=False)
    plan_and_start(window, USER_ID)
    assert window.current_view() is window.solving
    assert window.solving.solver is not None

    assert window.erase_data()
    assert window.solving.solver is None
    assert window.solving.status_text() == "Plan your cycles on the home screen to begin"
    window.show_home()
    assert window.home.cards() == []  # no history: no training cycles
    mine = window.home.row(USER_ID)
    assert mine is not None and mine.train_action.isVisible()
    assert (paths.sets_dir / "mine.wpset").is_file()  # set files are kept
    assert not SettingsStore(paths.settings_file).current.sound_enabled  # so are settings
    window.close()


def test_erase_data_also_erases_the_endgame_attempts(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    store = window._store
    store.record_endgame_attempt(ATTEMPT)
    assert len(store.endgame_attempts()) == 1
    assert window.erase_data()
    assert store.endgame_attempts() == []
    window.close()


def test_settings_erase_button_erases_through_the_window(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    erased: list[bool] = []
    monkeypatch.setattr(window, "erase_data", lambda: erased.append(True))
    monkeypatch.setattr(QtDialogs, "confirm", lambda self, title, text, action: True)
    dialog = window.open_settings()
    assert not dialog.erase_button.isHidden()
    dialog.erase_button.click()
    assert erased == [True]
    window.close()


def test_about_dialog_lists_assets_libraries_and_folders(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    window = open_window(qtbot, paths, clock)
    window.sidebar.help_button.click()
    dialog = window.open_about()  # reopening replaces the first one
    text = dialog.credits.toPlainText()
    for expected in ("WP Puzzle Set", "CC0-1.0", "Cburnett", "Kenney", "platformdirs"):
        assert expected in text
    # the endgame pool from its metadata, and the engines the app runs but does not ship (§8)
    assert "Rated endgame positions — 500 positions from Lichess games" in text
    for expected in ("database.lichess.org", "Stockfish", "Maia-3", "AGPL-3.0", "Syzygy"):
        assert expected in text
    assert str(paths.sets_dir) in dialog.folders_label.text()
    assert str(paths.pieces_dir) in dialog.folders_label.text()
    window.close()
    assert not dialog.isVisible()


def test_configure_logging_writes_the_log_file(tmp_path: Path) -> None:
    log_file = tmp_path / "log" / "trainer.log"
    logger = logging.getLogger("test_configure_logging")
    handler = configure_logging(log_file, logger)
    try:
        logger.info("hello %s", "log")
        handler.flush()
        assert "INFO test_configure_logging: hello log" in log_file.read_text(encoding="utf-8")
    finally:
        for h in list(logger.handlers):
            logger.removeHandler(h)
            h.close()


def test_an_exception_ending_a_worker_thread_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(threading, "excepthook", _log_uncaught_in_thread)

    def fail() -> None:
        raise RuntimeError("worker boom")

    def leave() -> None:
        raise SystemExit

    with caplog.at_level(logging.CRITICAL, logger="chess_trainer.app"):
        for target, name in ((fail, "failing-worker"), (leave, "leaving-worker")):
            thread = threading.Thread(target=target, name=name)
            thread.start()
            thread.join()
    (record,) = caplog.records  # SystemExit ends a thread quietly, as without the hook
    assert record.getMessage() == "uncaught exception in thread failing-worker"
    assert record.exc_info is not None and "worker boom" in str(record.exc_info[1])


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (SetFileError("bad magic"), "built-in puzzle set is damaged"),
        (DigestMismatchError("changed"), "built-in puzzle set is damaged"),
        (SchemaVersionError("v9"), "newer version"),
        (sqlite3.DatabaseError("file is not a database"), "cannot be opened"),
        (PermissionError("denied"), "cannot read or write its data folder"),
        (RuntimeError("boom"), "RuntimeError: boom"),
    ],
)
def test_startup_error_messages(tmp_path: Path, exc: Exception, expected: str) -> None:
    message = startup_error_message(exc, AppPaths.under(tmp_path))
    assert expected in message and str(exc) in message


def test_a_data_root_holds_every_location_and_nothing_is_moved(tmp_path: Path) -> None:
    """CHESS_TRAINER_DATA_ROOT (SPEC §4.1, dev only): a second "device" on one machine."""
    paths, root, moves = startup_paths({"CHESS_TRAINER_DATA_ROOT": str(tmp_path / "device-b")})
    assert root == tmp_path / "device-b"
    assert paths == AppPaths.under(root)
    assert moves == []  # the old app name's folders are left alone


def test_a_data_root_is_a_separate_device(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    devices = []
    for name in ("device-a", "device-b"):
        paths, _, _ = startup_paths({"CHESS_TRAINER_DATA_ROOT": str(tmp_path / name)})
        open_window(qtbot, paths, clock).close()
        assert paths.database.is_file() and paths.database.is_relative_to(tmp_path / name)
        with EventStore.open(paths.database, clock) as store:
            devices.append(store.device_id)
    assert devices[0] != devices[1]


def test_startup_removes_the_old_decoded_set_cache(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """SPEC §4.1, §4.2: sets are decoded when loaded; the cache earlier versions kept goes, a
    file it did not write stays."""
    paths = AppPaths.under(tmp_path)
    folder = paths.cache_dir / "sets"
    folder.mkdir(parents=True)
    entry = folder / f"{content_digest(decompress(read_bundled_default())).hex()}.json"
    entry.write_text("{}", encoding="utf-8")
    foreign = folder / "notes.txt"
    foreign.write_text("mine", encoding="utf-8")
    window = open_window(qtbot, paths, clock)
    assert not entry.exists() and foreign.read_text(encoding="utf-8") == "mine"
    default, _endgames = window.home.rows()
    assert default.entry.bundled
    window.close()
    assert sorted(path.name for path in paths.cache_dir.iterdir()) == ["sets"]


def test_corrupt_database_fails_startup_with_a_database_error(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    paths.database.write_bytes(b"this is not an sqlite database" * 100)
    with pytest.raises(sqlite3.DatabaseError) as info:
        create_main_window(paths, clock=clock)
    assert str(paths.database) in startup_error_message(info.value, paths)


def test_icon_script_cuts_the_drawing_to_rounded_corners(tmp_path: Path) -> None:
    script = Path(__file__).parent.parent / "scripts" / "build_app_icon.py"
    spec = importlib.util.spec_from_file_location("build_app_icon", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path / "icon.png"
    assert module.main(["--size", "64", "-o", str(out)]) == 0
    image = QImage(str(out))
    assert (image.width(), image.height()) == (64, 64)
    assert {image.pixel(x, y) >> 24 for x in (0, 63) for y in (0, 63)} == {0}  # clipped
    assert image.pixel(1, 32) >> 24 == 0xFF  # an edge's middle is kept
    assert image.pixel(32, 60) >> 24 == 0xFF  # the white base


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


def click_square(board: ChessBoardWidget, square: chesscore.Square) -> None:
    click_at(board, QPointF(board.square_rect(square).center()))


def make_move(window: MainWindow, uci: str) -> None:
    move = chesscore.Move.from_uci(uci)
    click_square(window.solving.board, move.from_square)
    click_square(window.solving.board, move.to_square)


def database_dump(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def test_a_full_review_session_leaves_the_database_unchanged(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    (paths.sets_dir / "mine.wpset").write_bytes(user_set_bytes())
    window = open_window(qtbot, paths, clock)
    window.settings.update(
        animation_ms=0,
        setup_move_delay_ms=0,
        opponent_reply_delay_ms=0,
        wrong_move_display_ms=0,
        autoplay_puzzles=Autoplay.OFF,
        sound_enabled=False,
    )
    plan_and_start(window, USER_ID)
    make_move(window, "a7a6")  # missed, then solved: one row in the Puzzles tab
    make_move(window, "e7e5")
    solver = window.solving.solver
    assert solver is not None and solver.phase is SolvePhase.SOLVED
    window.solving.back_button.click()
    mine = window.home.card(USER_ID)
    assert mine is not None
    mine.stats_button.click()
    stats = window.stats
    stats.tabs.setCurrentIndex(1)
    stats.puzzle_table.sortByColumn(PuzzleColumn.PUZZLE, Qt.SortOrder.AscendingOrder)
    stats.set_puzzle_filter(PuzzleFilter.MISSED)
    before = database_dump(paths.database)

    clock.advance(seconds=5)
    table = stats.puzzle_table
    cell = table.visualRect(table.model().index(0, PuzzleColumn.PLAY)).center()
    click_at(table.viewport(), QPointF(cell))
    assert window.current_view() is window.solving
    assert window.windowTitle() == f"Mine review — {APP_NAME}"
    solving = window.solving
    assert solving.review is not None and solving.review_label.text() == "Review · #1 · Mine"
    make_move(window, "a7a6")  # wrong: shown, then taken back
    assert solving.status_text() == "Wrong — try again"
    clock.advance(seconds=5)
    make_move(window, "e7e5")
    assert solving.status_text() == "Solved"
    assert solving.solver is not None and solving.solver.puzzle_index == 0  # no next puzzle
    solving.reset_button.click()
    solving.show_solution_button.click()
    assert solving.status_text() == "Solution shown"
    solving.stats_button.click()

    assert window.current_view() is stats
    assert stats.tabs.currentIndex() == 1
    assert stats.puzzle_table.horizontalHeader().sortIndicatorSection() == PuzzleColumn.PUZZLE
    assert stats.filter_combo.currentData() == PuzzleFilter.MISSED
    assert stats.puzzle_proxy.puzzle_indices() == [0]
    assert database_dump(paths.database) == before
    window.close()


def mistakes_dump(path: Path) -> list[str]:
    """The database without the mistakes log and the counter its rows take numbers from."""
    return [
        line
        for line in database_dump(path)
        if 'INSERT INTO "mistakes"' not in line
        and 'INSERT INTO "sync_meta"' not in line
        and "'mistakes'" not in line  # its sqlite_sequence row
    ]


def test_free_play_records_only_mistakes(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    (paths.sets_dir / "mine.wpset").write_bytes(user_set_bytes())
    window = open_window(qtbot, paths, clock)
    window.settings.update(
        animation_ms=0,
        setup_move_delay_ms=0,
        opponent_reply_delay_ms=0,
        wrong_move_display_ms=0,
        autoplay_puzzles=Autoplay.OFF,
        sound_enabled=False,
    )
    before = database_dump(paths.database)
    row = window.home.row(USER_ID)
    assert row is not None
    row.play_button.click()

    solving = window.solving
    assert window.current_view() is solving
    assert window.windowTitle() == f"Mine — {APP_NAME}"
    assert window.sidebar.current_page() is Page.PUZZLE_SETS and window.sidebar.collapsed
    assert solving.free_play is not None and solving.review is None
    assert solving.review_label.text() == "Free play" and solving.review_note.isVisible()
    assert not solving.cycle_label.isVisible() and not solving.start_cycle_button.isVisible()
    assert solving.practice_label.text() == "1 of 1 puzzle this round"
    assert solving.back_button.text() == "← Puzzle sets"
    assert solving.show_solution_button.isVisible() and not solving.reset_button.isVisible()
    make_move(window, "a7a6")
    assert solving.status_text() == "Wrong — try again"
    make_move(window, "e7e5")
    assert solving.status_text() == "Solved"
    assert solving.next_button.isEnabled() and not solving.show_solution_button.isVisible()
    solving.next_button.click()  # a new round: the set's only puzzle again
    assert solving.free_play.round == 2
    solving.show_solution_button.click()
    assert solving.status_text() == "Solution shown"

    solving.back_button.click()
    assert window.current_view() is window.home
    assert window.home.cards() == []  # playing never starts a run
    store = window._store
    assert [(m.kind, m.puzzle_index, m.mode) for m in store.mistakes()] == [
        (MistakeKind.MISSED, 0, MistakeMode.FREE_PLAY)  # the wrong move, then Show solution
    ] * 2
    assert mistakes_dump(paths.database) == [
        line for line in before if 'INSERT INTO "sync_meta"' not in line
    ]  # no events, no attempts
    row = window.home.row(USER_ID)
    assert row is not None and row.correct_action.text() == "Correct mistakes (1)"
    assert SettingsStore(paths.settings_file).current.active_set_id is None
    window.close()


def test_correcting_a_sets_mistakes_from_the_home_screen(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    (paths.sets_dir / "mine.wpset").write_bytes(user_set_bytes())
    dialogs = YesDialogs()
    window = create_main_window(
        paths, clock=clock, dialogs=dialogs, goal_popup=lambda goal, name: GoalChoice.KEEP_GOING
    )
    qtbot.addWidget(window)
    window.show()
    window.settings.update(
        animation_ms=0,
        setup_move_delay_ms=0,
        opponent_reply_delay_ms=0,
        wrong_move_display_ms=0,
        autoplay_puzzles=Autoplay.OFF,
        sound_enabled=False,
    )
    home = window.home
    row = home.row(USER_ID)
    assert row is not None and row.correct_action.text() == "Correct mistakes"
    row.correct_action.trigger()  # nothing to correct: a popup, and the screen stays
    assert dialogs.questions == ["You have no mistakes to correct in “Mine”."]
    assert window.current_view() is home

    window._store.record_mistake(MistakeKind.MISSED, USER_ID, 0, MistakeMode.TRAINING)
    window.show_home()
    row = home.row(USER_ID)
    assert row is not None and row.correct_action.text() == "Correct mistakes (1)"
    row.correct_action.trigger()
    solving = window.solving
    assert window.current_view() is solving
    assert window.windowTitle() == f"Mine — {APP_NAME}"
    assert solving.review_label.text() == "Correct mistakes"
    assert solving.practice_label.text() == "1 mistake left"
    make_move(window, "e7e5")
    assert solving.status_text() == "All mistakes corrected!"
    assert not solving.next_button.isEnabled()
    solving.back_button.click()
    assert window.current_view() is home
    row = home.row(USER_ID)
    assert row is not None and row.correct_action.text() == "Correct mistakes"  # read again
    assert home.cards() == [] and SettingsStore(paths.settings_file).current.active_set_id is None
    window.close()


def test_correcting_the_rated_puzzles_from_the_home_screen(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    from chess_trainer.rated_puzzles import load_pool

    dialogs = YesDialogs()
    window = create_main_window(AppPaths.under(tmp_path), clock=clock, dialogs=dialogs)
    qtbot.addWidget(window)
    window.show()
    window.settings.update(animation_ms=0, setup_move_delay_ms=0, opponent_reply_delay_ms=0)
    home = window.home
    qtbot.waitUntil(lambda: home.rated.pool_ready is True)  # read in a worker thread
    assert home.rated.correct_hint.text() == "Nothing to correct"
    home.rated.correct_button.click()
    assert dialogs.questions == ["You have no mistakes to correct in the rated puzzles."]
    assert window.current_view() is home

    pool = load_pool()
    store = window._store
    store.record_mistake(MistakeKind.MISSED, pool.puzzle_set.set_id, 5, MistakeMode.RATED)
    window.show_home()
    assert home.rated.correct_hint.text() == "1 to correct"
    home.rated.correct_button.click()
    solving = window.solving
    assert window.current_view() is solving
    assert solving.review_label.text() == "Correct mistakes · Rated puzzles"
    solver = solving.solver
    assert solver is not None and solver.puzzle_index == 5
    assert not solving.info_button.isVisible() and not solving.analysis_button.isVisible()
    solving.show_solution_button.click()  # a failure: it stays
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.SOLVED)
    assert solving.practice_label.text() == "1 mistake left\nNot yet: it comes back later"
    assert store.puzzle_attempts() == []  # no rating
    solving.back_button.click()
    assert home.rated.correct_hint.text() == "1 to correct"
    window.close()


def test_rated_puzzles_from_the_home_screen(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    window.settings.update(animation_ms=0, setup_move_delay_ms=0, opponent_reply_delay_ms=0)
    home = window.home
    assert not home.cycles_empty.isHidden() and home.rated.rating_label.text() == "1000?"
    qtbot.waitUntil(lambda: home.rated.pool_ready is True)  # read in a worker thread
    home.rated.play_button.click()
    solving = window.solving
    assert window.current_view() is solving
    assert solving.review_label.text() == "Rated puzzles · Normal"
    solver = solving.solver
    assert solver is not None and 900 <= (solver.puzzle.rating or 0) <= 1100
    solving.show_solution_button.click()  # a failure, as a hint
    qtbot.waitUntil(lambda: bool(window._store.puzzle_attempts()))
    [attempt] = window._store.puzzle_attempts()
    assert attempt.rated and not attempt.success
    solving.back_button.click()
    assert window.current_view() is home
    assert home.rated.rating.shown < 1000  # the home screen reads the new rating
    assert home.rated.streak_label.isHidden()  # a failure: no streak yet
    window._store.record_puzzle_attempt(
        PuzzleAttemptResult(
            pool_id=attempt.pool_id,
            puzzle_index=attempt.puzzle_index,
            mode=Mode.NORMAL,
            outcome=Outcome.SUCCESS,
            reason=PuzzleReason.SOLVED,
            puzzle_rating=attempt.puzzle_rating,
            user_rating=attempt.user_rating,
            duration_ms=1000,
        )
    )
    home.refresh()
    assert not home.rated.streak_label.isHidden()
    assert home.rated.streak_label.text() == "Streak 1 · best 1"  # read from the log
    window.close()


class YesDialogs:
    """Confirms everything and records what was asked."""

    def __init__(self) -> None:
        self.questions: list[str] = []

    def choose_set_file(self) -> None:
        return None

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.questions.append(text)
        return True

    def error(self, title: str, text: str) -> None:
        raise AssertionError(text)

    def info(self, title: str, text: str) -> None:
        self.questions.append(text)


def test_an_ended_run_moves_to_the_history(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    (paths.sets_dir / "mine.wpset").write_bytes(user_set_bytes())
    dialogs = YesDialogs()
    window = create_main_window(
        paths,
        clock=clock,
        dialogs=dialogs,
        goal_popup=lambda goal, name: GoalChoice.KEEP_GOING,
        plan=lambda request: Plan(HalvingStrategy(), request.today),
    )
    qtbot.addWidget(window)
    window.show()
    window.settings.update(
        animation_ms=0,
        setup_move_delay_ms=0,
        opponent_reply_delay_ms=0,
        wrong_move_display_ms=0,
        autoplay_puzzles=Autoplay.OFF,
        sound_enabled=False,
    )
    plan_and_start(window, USER_ID)
    make_move(window, "e7e5")
    window.solving.back_button.click()
    mine = window.home.card(USER_ID)
    assert mine is not None
    mine.delete_action.trigger()  # confirmed
    assert window.home.card(USER_ID) is None and window.home.row(USER_ID) is not None

    window.home.history_button.click()
    history = window.history
    assert window.current_view() is history
    assert window.windowTitle() == f"History — {APP_NAME}"
    assert window.sidebar.current_page() is Page.PUZZLE_SETS
    [row] = history.rows()
    assert (row.name, row.status.value, row.loaded) == ("Mine", "deleted", True)
    assert history.texts()[0][3:6] == ["1 / 6", "Deleted", "100%"]  # its one puzzle solved
    history.open_row(0)
    stats = window.stats
    assert window.current_view() is stats and stats.back_button.text() == "← History"
    assert stats.report is not None and stats.report.run == 1
    assert not stats.puzzle_table.isColumnHidden(PuzzleColumn.PLAY)  # the set is loaded
    stats.back_button.click()
    assert window.current_view() is history

    (paths.sets_dir / "mine.wpset").unlink()  # removed by hand: statistics without replay
    history.refresh()
    history.open_row(0)
    assert stats.puzzle_set is None and stats.puzzle_table.isColumnHidden(PuzzleColumn.PLAY)
    stats.back_button.click()

    history.delete_button(0).click()  # confirmed: the run's data is gone
    assert history.rows() == [] and history.empty_label.isVisible()
    conn = sqlite3.connect(paths.database)
    try:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone() == (0,)
    finally:
        conn.close()
    history.back_button.click()
    assert window.current_view() is window.home
    window.close()


def test_player_evaluation_page(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    window = open_window(qtbot, AppPaths.under(tmp_path), clock)
    window.sidebar.page_buttons[Page.PLAYER_EVAL].click()
    assert window.current_view() is window.player_eval
    assert window.sidebar.current_page() is Page.PLAYER_EVAL and not window.sidebar.collapsed
    assert window.player_eval.onboarding  # no players yet: no network either

    dialog = window.manage_players()
    assert dialog.isVisible() and dialog.player_list is not None
    assert dialog.current_tab() is SettingsTab.PLAYERS
    assert dialog.player_list.isVisible()
    assert dialog.player_list.players == ()
    dialog.close()
    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()
    assert window.current_view() is window.home


def test_analysis_page(qtbot: QtBot, tmp_path: Path, clock: ManualClock) -> None:
    paths = AppPaths.under(tmp_path)
    SettingsStore(paths.settings_file).update(stockfish_path=str(tmp_path / "no-engine"))
    window = open_window(qtbot, paths, clock)
    assert paths.analysis_dir.is_dir()
    window.sidebar.page_buttons[Page.ANALYSIS].click()
    analysis = window.analysis
    assert window.current_view() is analysis and window.sidebar.current_page() is Page.ANALYSIS
    analysis.board.play_move(chesscore.Move.from_uci("e2e4"), animate=False)
    analysis.board.move_made.emit(chesscore.Move.from_uci("e2e4"))
    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()
    window.sidebar.page_buttons[Page.ANALYSIS].click()
    assert analysis.path == (0,)  # kept while other pages showed (§15.3)

    opened = from_line(
        chesscore.Board(), [chesscore.Move.from_uci("d2d4")], 1, chesscore.BLACK, "x"
    )
    analysis._dialogs = Mock(ask_unsaved=Mock(return_value=Unsaved.CANCEL))
    window.show_home()
    window.open_in_analysis(opened)  # the user keeps the changed analysis
    assert window.current_view() is window.home
    analysis._dialogs = Mock(ask_unsaved=Mock(return_value=Unsaved.DISCARD))
    window.open_in_analysis(opened)
    assert window.current_view() is analysis and analysis.board.orientation() == chesscore.BLACK
    window.close()
    assert (paths.analysis_dir / ".autosave.pgn").read_text(encoding="utf-8").endswith("1. d4 *\n")


OPENING_ID = uuid.UUID("09e70001-0000-4000-8000-000000000001")


def black_line(sans: str) -> Puzzle:
    """A line for Black from the initial position, e.g. `"e4 e5"`."""
    board = chesscore.Board()
    moves = [board.push_san(san) for san in sans.split()]
    return Puzzle(chesscore.Board(), moves[0], tuple(moves[1:]))


def opening_window(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock, lines: tuple[Puzzle, ...] | None = None
) -> MainWindow:
    """A window with one opening for Black of `lines` (default two: 1.e4 e5 and 1.d4 d5)."""
    paths = AppPaths.under(tmp_path)
    paths.create()
    if lines is None:
        lines = (black_line("e4 e5"), black_line("d4 d5"))
    side = {"opening.side": "black"}
    sections = (Section("All", 0, len(lines)),)
    opening = PuzzleSet(OPENING_ID, "Open game", ("All",), sections, lines, side)
    (paths.openings_dir / "open.wpset").write_bytes(dumps(opening))
    FolderStore(paths.openings_dir).pin(Pin.opening(OPENING_ID))  # on the opening page
    window = open_window(qtbot, paths, clock)
    window.settings.update(
        animation_ms=0,
        setup_move_delay_ms=0,
        opponent_reply_delay_ms=0,
        wrong_move_display_ms=0,
        autoplay_puzzles=Autoplay.OFF,
        autoplay_openings=Autoplay.OFF,
        sound_enabled=False,
    )
    return window


def play_row(window: MainWindow, name: str, side: chesscore.Color = chesscore.BLACK) -> None:
    """Click the play button of the opening page's row `name`, listed for `side`."""
    page = window.openings
    page.set_side(side)
    rect = page.list.visualRect(page.model.index(page.row_of(name), 0))
    QTest.mouseClick(
        page.list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        play_rect(rect).center(),
    )


def test_an_opening_trains_in_learn_mode_and_returns_to_its_page(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = opening_window(qtbot, tmp_path, clock)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    assert window.current_view() is window.openings
    assert window.sidebar.current_page() is Page.OPENINGS and not window.sidebar.collapsed
    window.openings.set_side(chesscore.BLACK)
    assert window.openings.row_names()[:2] == ["[Pinned]", "Open game"]
    [item] = [i for i in window.openings.items if i.name == "Open game"]
    assert (item.learn, item.practice) == (0, 0)

    play_row(window, "Open game")  # no run yet: a hidden one is started, a line comes at once
    solving = window.solving
    assert window.current_view() is solving
    assert window.sidebar.current_page() is Page.OPENINGS and window.sidebar.collapsed
    assert solving.back_button.text() == "← Opening training"
    assert window.windowTitle() == f"Open game — {APP_NAME}"
    assert window.settings.current.active_set_id is None  # openings never become active
    # no cycle, quota or puzzle number: the mode, the progress and the line selector instead
    assert solving.opening_box.isVisible() and solving.mode_buttons[OpeningMode.LEARN].isChecked()
    assert not solving.cycle_label.isVisible() and not solving.start_cycle_button.isVisible()
    assert not solving.puzzle_caption.isVisible() and not solving.section_label.isVisible()
    assert solving.puzzle_label.text() == "Opening #1 of 2"
    assert solving.next_button.text() == "Next line"
    assert solving.opening_progress_label.text() == "Learned 0 / 2 · Practice 0%"
    assert [solving.line_combo.itemText(i) for i in range(2)] == ["#1 · 1. e4 e5", "#2 · 1. d4 d5"]
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    assert solving.status_text() == "Your move: e5"  # learn mode shows the move
    assert not solving.board.annotations()  # as text, nothing drawn on the board
    make_move(window, "e7e5")
    assert solving.status_text() == "Solved"
    solving.next_button.click()  # the window's next line, least recently shown
    assert solving.puzzle_label.text() == "Opening #2 of 2"

    solving.back_button.click()
    assert window.current_view() is window.openings
    window.openings.all_openings_button.click()  # the statistics are in the openings library
    window.opening_library.stats_button.click()
    assert window.current_view() is window.opening_stats
    assert window.opening_stats.back_button.text() == "← Openings"
    assert window.sidebar.current_page() is Page.OPENINGS
    names = [opening.name for opening in window.opening_stats.openings]
    bundled = ["Alien Gambit", "Counter Damiano Defense", "Halloween Gambit"]
    assert names == [*bundled, "Open game"]  # the bundled openings too
    window.opening_stats.table.cellClicked.emit(names.index("Open game"), 0)
    assert window.current_view() is window.opening_lines
    assert window.opening_lines.back_button.text() == "← Opening statistics"
    assert window.opening_lines.texts()[0][:3] == ["1", "1. e4 e5", "1"]
    window.opening_lines.back_button.click()
    assert window.current_view() is window.opening_stats
    window.opening_stats.back_button.click()
    assert window.current_view() is window.opening_library
    window.opening_library.back_button.click()
    assert window.current_view() is window.openings

    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()  # a puzzle set goes home again
    [default, *_] = window.home.rows()
    window.open_set(default.entry)
    assert solving.back_button.text() == "← Puzzle sets" and solving.cycle_label.isVisible()
    assert not solving.opening_box.isVisible() and solving.next_button.text() == "Next puzzle"
    assert window.sidebar.current_page() is Page.PUZZLE_SETS
    window.close()


def test_openings_and_puzzles_have_their_own_autoplay(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = opening_window(qtbot, tmp_path, clock)
    window.settings.update(autoplay_openings=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Open game")
    solving = window.solving
    box = solving.autoplay_box
    assert box.isVisible() and box.kind is AutoplayKind.OPENINGS
    assert box.combo.currentText() == "On completion"
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    assert solving.puzzle_label.text() == "Opening #1 of 2"
    make_move(window, "e7e5")
    qtbot.waitUntil(lambda: solving.puzzle_label.text() == "Opening #2 of 2")  # autoplay

    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()
    [default, *_] = window.home.rows()
    window.open_set(default.entry)
    assert (box.kind, box.combo.currentText()) == (AutoplayKind.PUZZLES, "Off")
    box.combo.activated.emit(1)  # On success: the puzzles' setting only
    assert window.settings.current.autoplay_puzzles is Autoplay.SUCCESS
    assert window.settings.current.autoplay_openings is Autoplay.COMPLETION
    window.close()


def test_an_opening_folder_opens_its_page_and_training_returns_to_it(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§14.9: Opening training, Folders, a folder, training: back goes one level at a time,
    each back button naming the place it returns to."""
    window = opening_window(qtbot, tmp_path, clock)
    FolderStore(AppPaths.under(tmp_path).openings_dir).create("Weekend", [OPENING_ID])
    window.sidebar.page_buttons[Page.OPENINGS].click()
    window.openings.all_folders_button.click()
    library = window.folder_library
    assert window.current_view() is library
    assert window.sidebar.current_page() is Page.OPENINGS
    assert library.back_button.text() == "← Opening training"
    library.activate_row(library.row_of("Weekend"))
    folder_page = window.opening_folder
    assert window.current_view() is folder_page
    assert window.sidebar.current_page() is Page.OPENINGS
    assert folder_page.title_label.text() == "Weekend"
    assert folder_page.back_button.text() == "← Folders"
    back = QKeySequence(QKeySequence.StandardKey.Back)
    assert folder_page.back_button.shortcut() == back  # the platform Back shortcut too
    [opening_card] = folder_page.cards
    opening_card.train_button.click()
    assert window.current_view() is window.solving
    assert window.solving.back_button.text() == "← Weekend"
    assert window.solving.back_button.shortcut() == back
    window.solving.back_button.click()
    assert window.current_view() is folder_page
    assert folder_page.back_button.text() == "← Folders"
    folder_page.back_button.click()
    assert window.current_view() is library
    library.back_button.click()
    assert window.current_view() is window.openings

    play_row(window, "Open game")  # from the opening page: back to it
    assert window.solving.back_button.text() == "← Opening training"
    window.solving.back_button.click()
    assert window.current_view() is window.openings
    window.close()


def test_the_openings_library_trains_and_shows_statistics_one_level_up(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§14.9: training or a row's "Statistics" from the openings library returns to it; the
    sidebar starts a new trail."""
    window = opening_window(qtbot, tmp_path, clock)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    window.openings.all_openings_button.click()
    library = window.opening_library
    assert window.current_view() is library
    library.activate_row(library.row_of("Open game"))
    assert window.solving.back_button.text() == "← Openings"
    window.solving.back_button.click()
    assert window.current_view() is library
    menu = library.menu_for_row(library.row_of("Open game"))
    assert menu is not None
    statistics = find_action(menu, "Statistics")
    assert statistics is not None
    statistics.trigger()
    assert window.current_view() is window.opening_lines
    assert window.opening_lines.back_button.text() == "← Openings"
    window.opening_lines.back_button.click()
    assert window.current_view() is library
    window.sidebar.page_buttons[Page.OPENINGS].click()
    assert window.current_view() is window.openings
    window.openings.all_openings_button.click()
    library.stats_button.click()
    window.opening_stats.back_button.click()  # a new trail: back to the library, then the page
    assert window.current_view() is library
    library.back_button.click()
    assert window.current_view() is window.openings
    window.close()


def test_an_opening_folder_is_renamed_and_deleted_from_its_page(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§14.7: "Edit folder" renames the folder; "Delete folder" asks, removes it and goes back
    to the opening page, which no longer lists it; the opening stays."""
    window = opening_window(qtbot, tmp_path, clock)
    folders = FolderStore(AppPaths.under(tmp_path).openings_dir)
    folders.create("Weekend", [OPENING_ID])
    window.sidebar.page_buttons[Page.OPENINGS].click()
    window.open_opening_folder(folders.load().folders[0])
    folder_page = window.opening_folder

    def rename() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, FolderDialog)
        dialog.name_edit.setText("Club")
        dialog.accept_button.click()

    QTimer.singleShot(0, rename)
    folder_page.edit_button.click()
    assert folder_page.title_label.text() == "Club"
    assert [f.name for f in folders.load().folders] == ["Club"]

    def confirm() -> None:
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        [delete] = [b for b in box.buttons() if b.text() == "Delete folder"]
        delete.click()

    def delete() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, FolderDialog)
        QTimer.singleShot(0, confirm)
        dialog.delete_button.click()

    QTimer.singleShot(0, delete)
    folder_page.edit_button.click()
    assert folders.load().folders == ()
    assert window.current_view() is window.openings
    assert window.openings.all_folders_button.text() == "All folders (0)"
    window.openings.set_side(chesscore.BLACK)
    assert window.openings.row_names() == ["[Pinned]", "Open game"]
    window.close()


def test_repertoire_practice_plays_a_folder_from_the_first_move_and_records_nothing(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§14.8: "Play as Black" plays the folder's Black lines with the opponent's moves chosen at
    random; "Play as White" lets the user move first; back returns to the folder's page, and
    nothing reaches the event log or the openings' progress."""
    window = opening_window(qtbot, tmp_path, clock)
    paths = AppPaths.under(tmp_path)
    white_id = uuid.UUID("09e70001-0000-4000-8000-000000000002")
    after_e4 = chesscore.Board()
    after_e4.push_uci("e2e4")
    white_line = Puzzle(
        after_e4, chesscore.Move.from_uci("e7e5"), (chesscore.Move.from_uci("g1f3"),)
    )
    italian = PuzzleSet(
        white_id,
        "Italian",
        ("All",),
        (Section("All", 0, 1),),
        (white_line,),
        {"opening.side": "white"},
    )
    (paths.openings_dir / "italian.wpset").write_bytes(dumps(italian))
    weekend = FolderStore(paths.openings_dir).create("Weekend", [OPENING_ID, white_id])
    FolderStore(paths.openings_dir).pin(Pin.folder(weekend.id))
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Weekend")
    folder_page = window.opening_folder
    before = database_dump(paths.database)

    folder_page.play_buttons[chesscore.BLACK].click()
    solving = window.solving
    assert window.current_view() is solving
    assert window.sidebar.current_page() is Page.OPENINGS and window.sidebar.collapsed
    assert window.windowTitle() == f"Weekend — {APP_NAME}"
    assert solving.set_label.text() == "Weekend" and solving.next_button.text() == "Next line"
    assert solving.back_button.text() == "← Weekend"
    assert solving.practice_label.isVisible() and solving.practice_label.text() == (
        "Repertoire as Black · 2 lines\nPractice only: nothing is recorded"
    )
    assert not solving.opening_box.isVisible() and not solving.puzzle_label.isVisible()
    assert not solving.cycle_label.isVisible() and not solving.start_cycle_button.isVisible()
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    game = solving.practice_game
    assert game is not None and game.setup_move is not None and solving.solver is None
    answer, san = {"e2e4": ("e7e5", "e5"), "d2d4": ("d7d5", "d5")}[game.setup_move.uci()]
    assert solving.status_text() == "Your move"  # no help up front
    make_move(window, "a7a6")
    assert solving.status_text() == f"Your move: {san}"  # shown after a mistake
    make_move(window, answer)
    assert solving.status_text() == "End of the line" and solving.next_button.isEnabled()
    solving.next_button.click()
    assert solving.practice_game is not game
    solving.back_button.click()
    assert window.current_view() is folder_page

    folder_page.play_buttons[chesscore.WHITE].click()  # the user moves first: no setup move
    game = solving.practice_game
    assert game is not None and game.setup_move is None
    assert solving.board.is_interactive() and solving.status_text() == "Your move"
    make_move(window, "e2e4")
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    assert solving.board.board().peek() == chesscore.Move.from_uci("e7e5")
    make_move(window, "g1f3")
    assert solving.status_text() == "End of the line"
    solving.back_button.click()
    assert window.current_view() is folder_page

    assert database_dump(paths.database) == before
    assert [c.progress_label.text() for c in folder_page.cards] == ["0% / 0%", "0% / 0%"]
    window.close()


def test_the_info_button_shows_the_folder_opening_or_set_and_keeps_the_pause(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§8, §14.10: the solving view's "i" shows the practised folder in repertoire practice,
    the opening in opening training and the set in puzzle training; the puzzle stays paused."""
    window = opening_window(qtbot, tmp_path, clock)
    paths = AppPaths.under(tmp_path)
    shown: list[object] = []
    window.show_info = shown.append
    weekend = FolderStore(paths.openings_dir).create("Weekend", [OPENING_ID])
    FolderStore(paths.openings_dir).pin(Pin.folder(weekend.id))
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Weekend")
    window.opening_folder.play_buttons[chesscore.BLACK].click()
    solving = window.solving
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    solving.info_button.click()
    [folder] = shown
    assert isinstance(folder, FolderInfo)
    assert (folder.folder_id, folder.name, folder.loaded, folder.black_lines) == (
        weekend.id,
        "Weekend",
        1,
        2,
    )
    assert solving.paused and solving.board.is_paused()

    solving.back_button.click()
    window.opening_folder.back_button.click()
    play_row(window, "Open game")
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    solving.info_button.click()
    opening = shown[-1]
    assert isinstance(opening, OpeningInfo)
    assert opening.name == "Open game" and opening.set.technical.set_id == OPENING_ID
    assert solving.paused
    solving.pause_button.click()
    assert not solving.paused and solving.board.is_interactive()
    solving.back_button.click()

    window.sidebar.page_buttons[Page.PUZZLE_SETS].click()
    default = window.home.rows()[0].entry
    plan_and_start(window, default.set_id)
    solving.info_button.click()
    puzzle_set = shown[-1]
    assert isinstance(puzzle_set, SetInfo)
    assert puzzle_set.name == default.name and puzzle_set.technical.bundled
    assert puzzle_set.mistakes is not None  # the count, without the danger zone (§8)
    assert puzzle_set.mistakes.to_correct == 0 and puzzle_set.mistakes.clear is None
    assert solving.paused
    window.close()


def test_practice_shows_the_move_only_after_a_mistake_and_the_selector_picks_a_line(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = opening_window(qtbot, tmp_path, clock)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Open game")
    solving = window.solving
    solving.mode_buttons[OpeningMode.PRACTICE].click()
    assert solving.opening is not None and solving.opening.mode is OpeningMode.PRACTICE
    solving.choose_line(1)
    assert solving.puzzle_label.text() == "Opening #2 of 2"
    assert solving.line_combo.currentIndex() == 1
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    assert solving.status_text() == "Your move"  # practice: no help up front
    make_move(window, "a7a6")
    assert solving.status_text() == "Your move: d5"  # shown after the mistake
    assert solving.status_label.property("tone") == "bad"
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    make_move(window, "d7d5")
    assert solving.status_text() == "Solved"
    assert solving.opening_progress_label.text() == "Learned 0 / 2 · Practice 0%"  # a mistake

    solving.back_button.click()  # the mode is kept for the next time
    play_row(window, "Open game")
    assert solving.mode_buttons[OpeningMode.PRACTICE].isChecked()
    window.close()


def test_the_opening_panel_shows_the_practice_streak_in_practice_mode(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§14.5, §5.5: a clean practice line extends the streak, a mistake breaks it at once; learn
    mode hides it."""
    window = opening_window(qtbot, tmp_path, clock)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Open game")  # learn mode
    solving = window.solving
    streak = solving.opening_streak_label
    assert not streak.isVisibleTo(solving)
    solving.mode_buttons[OpeningMode.PRACTICE].click()
    assert streak.isVisibleTo(solving) and streak.text() == "Streak 0 · best 0"
    assert streak.toolTip().startswith("Lines of this opening played in a row in practice")
    solving.choose_line(1)
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    make_move(window, "d7d5")
    assert solving.status_text() == "Solved"
    assert streak.text() == "Streak 1 · best 1"
    solving.choose_line(1)
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    make_move(window, "a7a6")
    assert streak.text() == "Streak 0 · best 1"  # the recorded mistake breaks it at once
    solving.mode_buttons[OpeningMode.LEARN].click()
    assert not streak.isVisibleTo(solving)
    window.close()


class DrawRecorder(random.Random):
    """A seeded random source that records each practice draw: its weights and the line."""

    def __init__(self) -> None:
        super().__init__(3)
        self.draws: list[tuple[dict[int, float], int]] = []

    def choices(self, population, weights=None, *, cum_weights=None, k=1):  # type: ignore[no-untyped-def]
        assert weights is not None
        picked = super().choices(population, weights, cum_weights=cum_weights, k=k)
        weighted = {line.index: round(w, 6) for line, w in zip(population, weights, strict=True)}
        self.draws.append((weighted, picked[0].index))
        return picked


def test_practice_draws_weak_and_unpractised_lines_more_often(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    """§14.5: practice draws each line by its practice weight, read from the log."""
    lines = (black_line("e4 e5"), black_line("d4 d5"), black_line("c4 c5"))
    window = opening_window(qtbot, tmp_path, clock, lines)
    rng = DrawRecorder()
    make_trainer = window._opening_trainer_for

    def seeded(pset: PuzzleSet, mode: OpeningMode | None) -> OpeningTrainer:
        trainer = make_trainer(pset, mode)
        trainer._rng = rng
        return trainer

    window._opening_trainer_for = seeded
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Open game")  # learn mode: line 1
    solving = window.solving
    solving.mode_buttons[OpeningMode.PRACTICE].click()  # nothing practised: equal weights
    assert rng.draws[-1][0] == {1: 6.0, 2: 6.0}  # never the line just on the board
    assert solving.puzzle_label.text() == f"Opening #{rng.draws[-1][1] + 1} of 3"

    for index, (wrong, right) in enumerate((("", "e7e5"), ("", "d7d5"), ("a7a6", "c7c5"))):
        solving.choose_line(index)
        qtbot.waitUntil(lambda: solving.board.is_interactive())
        if wrong:
            make_move(window, wrong)
            qtbot.waitUntil(lambda: solving.board.is_interactive())
        make_move(window, right)
        assert solving.status_text() == "Solved"
    clock.advance(days=7)
    solving.next_button.click()  # two clean lines a week ago, the last one missed
    weights, picked = rng.draws[-1]
    assert weights == {0: 0.4, 1: 0.4}  # the line just played is left out
    assert solving.puzzle_label.text() == f"Opening #{picked + 1} of 3"
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    make_move(window, "e7e5" if picked == 0 else "d7d5")
    solving.next_button.click()
    assert rng.draws[-1][0] == {1 - picked: 0.4, 2: 2.4}  # weak and a week old: 6x the chance
    window.close()


def test_the_line_selector_groups_lines_under_their_shared_moves(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    open_game = tuple(black_line(f"e4 e5 Nf3 {m}") for m in ("Nc6", "d6", "Nf6", "f5", "Qe7"))
    queens = tuple(black_line(f"d4 d5 c4 {m}") for m in ("e6", "c6", "dxc4", "Nf6", "e5"))
    window = opening_window(qtbot, tmp_path, clock, open_game + queens)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Open game")
    solving = window.solving
    combo = solving.line_combo
    assert [combo.itemText(row) for row in range(combo.count())] == [
        "1. e4 e5 2. Nf3",
        "#1 · 2...Nc6",
        "#2 · 2...d6",
        "#3 · 2...Nf6",
        "#4 · 2...f5",
        "#5 · 2...Qe7",
        "1. d4 d5 2. c4",
        "#6 · 2...e6",
        "#7 · 2...c6",
        "#8 · 2...dxc4",
        "#9 · 2...Nf6",
        "#10 · 2...e5",
    ]
    assert combo.is_header(0) and combo.is_header(6)
    assert solving.puzzle_label.text() == "Opening #1 of 10" and combo.currentIndex() == 1
    combo.activated.emit(8)  # a row: its line
    assert solving.puzzle_label.text() == "Opening #7 of 10" and combo.currentIndex() == 8
    combo.activated.emit(6)  # a header: nothing
    assert solving.puzzle_label.text() == "Opening #7 of 10"
    window.close()


def test_a_hint_in_an_opening_counts_as_a_mistake(
    qtbot: QtBot, tmp_path: Path, clock: ManualClock
) -> None:
    window = opening_window(qtbot, tmp_path, clock)
    window.sidebar.page_buttons[Page.OPENINGS].click()
    play_row(window, "Open game")
    solving = window.solving
    solving.mode_buttons[OpeningMode.PRACTICE].click()
    solving.choose_line(1)
    qtbot.waitUntil(lambda: solving.board.is_interactive())
    assert solving.hint_button.isVisible() and solving.hint_button.isEnabled()
    solving.hint_button.click()
    assert solving.board.annotations().highlights.keys() == {chesscore.D7}
    assert solving.status_text() == "Your move"  # the move itself is not given away
    make_move(window, "d7d5")
    assert solving.status_text() == "Solved"
    assert solving.opening_progress_label.text() == "Learned 0 / 2 · Practice 0%"  # a mistake
    assert solving.opening_streak_label.text() == "Streak 0 · best 0"  # no streak either
    window.close()
