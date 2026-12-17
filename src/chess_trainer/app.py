"""Application bootstrap: data, event log, set library, main window. See SPEC.md §4, §8.

A sidebar on the left lists the pages (puzzle sets, opening training, endgame training, player
evaluation, the analysis board) and holds the settings
and help buttons; it collapses to its icons while a puzzle is on the board. The window starts
on the home screen (every set with its progress); opening a set switches to the solving view
and a set's statistics to the statistics view; both have a back button home. A puzzle's play
button in the statistics replays it in the solving view's review mode, which records nothing
and returns to the statistics as they were left (§7.1). The settings dialog opens from the
sidebar's gear or Ctrl+, (Cmd+, on macOS) and applies every change at once; its Data tab exports,
restores, merges and undoes save files in a worker thread (`SaveFiles`), after which every view
rereads the log, the sets and openings and the settings (§16.11, §16.12). With a transfer folder
set (§16.14) the window plans its offers once it first shows, offers them on the home screen and
writes this device's file there when it closes. The About dialog opens
from the sidebar's question mark. `main` installs the light/dark
appearance (§8, §9.1), the app icon and the rotating log file (§4.1), applies the configured
language and offers the language picker on first launch (§8.1), and reports a failed start (a
damaged install or database) in a message box instead of a traceback.

Only the home screen and the solving view are built at startup; every other page (and the
modules behind it: the engines, player evaluation, the tablebases) is built the first time it
is shown or asked for (`PageFactories`), so the window opens sooner (§8 Startup).
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sqlite3
import sys
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Protocol, cast

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QWidget,
)

from chess_trainer import APP_ID, APP_NAME, RELEASES_URL, __version__, chesscore
from chess_trainer.audio import BackgroundPlayer
from chess_trainer.audio.loader import Player
from chess_trainer.clock import Clock, SystemClock
from chess_trainer.i18n import set_language, tr, tr_key
from chess_trainer.openings import (
    FolderStore,
    Opening,
    OpeningLibrary,
    OpeningMode,
    OpeningTrainer,
    read_bundled_openings,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import PuzzleSet, SetFileError, loads
from chess_trainer.settings import AppPaths, Settings, SettingsStore
from chess_trainer.settings.paths import DATA_ROOT_VARIABLE, data_root
from chess_trainer.solving import FreePlay, ReviewSession, Trainer
from chess_trainer.storage import (
    DigestMismatchError,
    EventStore,
    LibraryScan,
    SchemaVersionError,
    SetEntry,
    SetLibrary,
    StorageError,
)
from chess_trainer.ui.appearance import Appearance
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.goal_dialog import GoalPopup
from chess_trainer.ui.home_view import HomeView
from chess_trainer.ui.i18n import on_language_changed
from chess_trainer.ui.icons import window_icon
from chess_trainer.ui.language_dialog import pick_language_on_first_launch
from chess_trainer.ui.opening_trail import Crumb, Place, Trail
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.plan_dialog import PlanChooser
from chess_trainer.ui.player_eval.players import PlayerRegistry
from chess_trainer.ui.set_info_dialog import InfoViewer, qt_info_viewer
from chess_trainer.ui.sidebar import Page, Sidebar
from chess_trainer.ui.solving_view import SolvingView
from chess_trainer.ui.sound import SoundBackend, SoundService
from chess_trainer.ui.threads import lingering, wait_for_lingering
from chess_trainer.ui.updates import UpdateMonitor, ask_about_updates_on_first_launch
from chess_trainer.updates import Fetch

if TYPE_CHECKING:  # the pages built on first use, and what only they need (see the module)
    from chess_trainer.analysis import Opened
    from chess_trainer.endgames import rating as glicko
    from chess_trainer.endgames.turn import SessionEngines
    from chess_trainer.engines import EngineProblem
    from chess_trainer.openings import OpeningFolder, OpeningProgress
    from chess_trainer.player_eval.http import FetchContext
    from chess_trainer.player_eval.models import Account, Platform
    from chess_trainer.player_eval.players import Validator
    from chess_trainer.player_eval.services import PlayerEvalServices
    from chess_trainer.pure_endgames.play import Tables
    from chess_trainer.savefile import Problem
    from chess_trainer.stats import HistoryRow, Streak
    from chess_trainer.storage import EndgameAttempt, Mode
    from chess_trainer.ui.about_dialog import AboutDialog
    from chess_trainer.ui.analysis.page import AnalysisPage
    from chess_trainer.ui.endgame_session_view import EndgameSessionView
    from chess_trainer.ui.endgame_stats_view import EndgameStatsView
    from chess_trainer.ui.endgame_view import EndgameView, PoolSource
    from chess_trainer.ui.history_view import HistoryView
    from chess_trainer.ui.opening_explorer import OpeningView
    from chess_trainer.ui.opening_library import LibraryPage
    from chess_trainer.ui.opening_stats_view import OpeningLineStatsView, OpeningStatsView
    from chess_trainer.ui.opening_view import OpeningFolderView
    from chess_trainer.ui.player_eval.page import PlayerEvalPage
    from chess_trainer.ui.pure_endgame_view import PureEndgameView
    from chess_trainer.ui.save_dialogs import SaveDialogs, SaveFiles, TransferSync
    from chess_trainer.ui.settings_dialog import SettingsDialog
    from chess_trainer.ui.stats_view import StatsView

_log = logging.getLogger(__name__)

LOG_MAX_BYTES = 1 << 20
LOG_BACKUPS = 3
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
EXIT_WAIT_MS = 60_000
"""How long the app waits, after its window has closed, for a worker still blocked in a
network read (SPEC §8 Quitting); twice the read timeout."""
SAVE_FILE_WAIT_MS = 5_000
"""How long closing the window waits for a running export, restore or undo before leaving it
to `finish_workers` (it is never cancelled)."""
QUIT_EXPORT_WAIT_MS = 5_000
"""How long closing the window waits for this device's file to be written to the transfer folder
(§16.14) before leaving it to finish on its own; the next export catches up."""


type PageFactory[P: QWidget] = Callable[[PieceSetScan], P]
"""Builds a page with the piece sets installed at the time."""

LAZY_PAGES = (
    "stats",
    "history",
    "openings",
    "opening_stats",
    "opening_lines",
    "opening_folder",
    "opening_library",
    "folder_library",
    "endgames",
    "endgame_session",
    "endgame_stats",
    "pure_endgame",
    "player_eval",
    "analysis",
)
"""The pages built on first use, in the order they join the window's stack."""
OPENING_PAGES = (
    "openings",
    "opening_stats",
    "opening_lines",
    "opening_folder",
    "opening_library",
    "folder_library",
)
"""The pages that mark "Opening training" in the sidebar."""


class _ShowsPieces(Protocol):
    def set_piece_sets(self, piece_sets: PieceSetScan) -> None: ...


class _ShowsProgress(Protocol):
    def update_progress(self) -> None: ...


class _Stops(Protocol):
    def shutdown(self) -> None: ...


class _Rescans(Protocol):
    def refresh(self) -> None: ...


@dataclass(frozen=True, slots=True)
class PageFactories:
    """How to build each page that is not built at startup (the module); one call each."""

    stats: PageFactory[StatsView]
    history: PageFactory[HistoryView]
    openings: PageFactory[OpeningView]
    opening_stats: PageFactory[OpeningStatsView]
    opening_lines: PageFactory[OpeningLineStatsView]
    opening_folder: PageFactory[OpeningFolderView]
    opening_library: PageFactory[LibraryPage]
    folder_library: PageFactory[LibraryPage]
    endgames: PageFactory[EndgameView]
    endgame_session: PageFactory[EndgameSessionView]
    endgame_stats: PageFactory[EndgameStatsView]
    pure_endgame: PageFactory[PureEndgameView]
    player_eval: PageFactory[PlayerEvalPage]
    analysis: PageFactory[AnalysisPage]


class MainWindow(QMainWindow):
    """The sidebar beside the home screen, solving, statistics and endgame views in one window;
    owns the event store. The pages of `LAZY_PAGES` are built when first shown or asked for
    (their attribute, e.g. `window.endgames`); only built pages are refreshed and shut down."""

    def __init__(
        self,
        home: HomeView,
        solving: SolvingView,
        store: EventStore,
        settings: SettingsStore,
        trainer_for: Callable[[PuzzleSet], Trainer],
        pages: PageFactories,
        opening_trainer_for: Callable[[PuzzleSet, OpeningMode | None], OpeningTrainer],
        *,
        pieces_dir: Path | None = None,
        dialogs: Dialogs | None = None,
        players: PlayerRegistry | None = None,
        validate_player: Validator | None = None,
        delete_player_data: Callable[[Account], object] | None = None,
        sounds: SoundService | None = None,
        piece_sets: PieceSetScan | None = None,
        paths: AppPaths | None = None,
        save_dialogs: SaveDialogs | None = None,
        opening_now: Callable[[uuid.UUID], PuzzleSet | None] | None = None,
        endgame_pool: Callable[[], PoolSource] | None = None,
        openings: OpeningLibrary | None = None,
        folders: FolderStore | None = None,
        show_info: InfoViewer | None = None,
        updates: UpdateMonitor | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`pieces_dir` is the user piece-set folder (§9.2); `None` lists bundled sets only.
        `paths` are the data locations the settings' Data tab exports and restores (§16); without
        them it has only the danger zone; `save_dialogs` replaces its file dialogs and preview.
        `opening_now` rescans the openings for one (by set id) after a restore or merge.
        `endgame_pool` is the pages' pool source, for the About dialog's credit (§8).
        `sounds` plays the settings dialog's volume preview. `openings` and `folders` are the
        opening files and folders whose About the solving view's "i" shows (§14.10); `show_info`
        shows an About (default: the modal dialog; the attribute of that name, for tests).
        `players` is the shared player list (§13.3): pages that show players connect to its
        `changed` signal. `piece_sets` is the scan the views were built with. `updates` checks
        for a newer release (§18): it starts when the window first shows and marks the
        sidebar's settings button when one is found; without it there is no update check."""
        super().__init__(parent)
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self.home = home
        self.solving = solving
        self._factories = pages
        self._built: dict[str, QWidget] = {}
        """The pages of `LAZY_PAGES` built so far, by name."""
        self._trail = Trail()
        """The opening training pages the user came through, where back returns (§14.9)."""
        self._opening_trainer_for = opening_trainer_for
        self._piece_sets = piece_sets or scan_renderable(pieces_dir)
        """The scan the views use (a page built later gets it too): a rescan that finds the same
        leaves them alone."""
        self._opening_modes: dict[uuid.UUID, OpeningMode] = {}
        """The mode each opening was last trained in, kept for the run of the app."""
        self.sidebar = Sidebar()
        self._store = store
        self._settings = settings
        self._trainer_for = trainer_for
        self._pieces_dir = pieces_dir
        self.players = players or PlayerRegistry(settings)
        self.players.setParent(self)
        self._validate_player = validate_player
        self._delete_player_data = delete_player_data
        self._sounds = sounds
        self._settings_dialog: SettingsDialog | None = None
        self._about_dialog: AboutDialog | None = None
        self._endgame_pool = endgame_pool
        self._paths = paths
        self._opening_now = opening_now
        self._openings = openings
        self._folders = folders
        self.show_info: InfoViewer = show_info or qt_info_viewer(self)
        self._practice_folder: OpeningFolder | None = None
        """The folder being practised (§14.8), for the solving view's About."""
        self._save_files: SaveFiles | None = None
        self._save_dialogs = save_dialogs
        self._transfer: TransferSync | None = None
        self._offer_dialogs: SaveDialogs | None = None
        self._shown = False
        """The window has shown once (the transfer folder's offers are planned then)."""
        self._updates = updates
        if updates is not None:
            updates.setParent(self)
            updates.changed.connect(self._on_updates_changed)
        self._quitting = False
        self._stats_name = ""
        """The name of the set shown in the statistics view."""
        self._stats_from_history = False
        """The statistics view was opened from the History page."""
        self._endgame_from_stats = False
        """The endgame session replays an attempt of the endgame statistics (back returns
        there)."""
        self._title: tuple[str, str] | None = None
        """The window title's message key and set name; `None`: the app name alone."""
        self._stack = QStackedWidget()
        self._stack.addWidget(home)
        self._stack.addWidget(solving)
        central = QWidget()
        central_layout = QHBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self._stack, 1)
        central_layout.insertWidget(0, self.sidebar)  # after the page in the focus chain
        self.setCentralWidget(central)
        self.sidebar.page_requested.connect(self.show_page)
        self.sidebar.settings_requested.connect(self.open_settings)
        self.sidebar.about_requested.connect(self.open_about)
        self._on_updates_changed()
        home.open_requested.connect(self.open_set)
        home.play_requested.connect(self.open_free_play)
        home.correct_requested.connect(self.open_correction)
        home.rated_requested.connect(self.open_rated_play)
        home.rated_correct_requested.connect(self.open_rated_correction)
        home.stats_requested.connect(self.open_stats)
        home.history_requested.connect(self.show_history)
        solving.home_requested.connect(self._solving_back)
        solving.stats_requested.connect(self.back_to_stats)
        solving.analysis_requested.connect(self.open_in_analysis)
        solving.info_requested.connect(self.show_solving_info)
        self.settings_action = QAction(self)
        self.settings_action.setShortcut(QKeySequence("Ctrl+,"))
        self.settings_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        self.settings_action.triggered.connect(self.open_settings)
        self.addAction(self.settings_action)
        self.resize(1100, 720)
        self.show_home()
        self.retranslate()
        on_language_changed(self, self.retranslate)

    # --- the pages built on first use --------------------------------------------------------

    def _page[P: QWidget](
        self, name: str, factory: PageFactory[P], connect: Callable[[P], object]
    ) -> P:
        """The page `name` of `LAZY_PAGES`, built (and connected) the first time."""
        page = self._built.get(name)
        if page is None:
            built = factory(self._piece_sets)
            self._built[name] = built
            self._stack.addWidget(built)
            connect(built)
            self._keep_sidebar_last()
            return built
        return cast(P, page)

    def built(self, name: str) -> QWidget | None:
        """The page `name` if it has been built, without building it."""
        return self._built.get(name)

    def _connect_stats(self, stats: StatsView) -> None:
        stats.back_requested.connect(self._stats_back)
        stats.review_requested.connect(self.open_review)

    def _connect_history(self, history: HistoryView) -> None:
        history.back_requested.connect(self.show_home)
        history.run_requested.connect(self.open_history_run)

    def _connect_openings(self, openings: OpeningView) -> None:
        openings.train_requested.connect(self.open_opening)
        openings.folder_requested.connect(self.open_opening_folder)
        openings.lines_requested.connect(self.open_opening_lines)
        openings.openings_library_requested.connect(self.open_opening_library)
        openings.folders_library_requested.connect(self.open_folder_library)

    def _connect_opening_folder(self, folder: OpeningFolderView) -> None:
        folder.train_requested.connect(self.open_opening)
        folder.folder_requested.connect(self.open_opening_folder)
        folder.lines_requested.connect(self.open_opening_lines)
        folder.back_requested.connect(self.opening_back)
        folder.practice_requested.connect(self.open_repertoire_practice)
        folder.folder_shown.connect(self._trail.rename)

    def _connect_library(self, library: LibraryPage) -> None:
        library.train_requested.connect(self.open_opening)
        library.folder_requested.connect(self.open_opening_folder)
        library.lines_requested.connect(self.open_opening_lines)
        library.back_requested.connect(self.opening_back)
        library.stats_requested.connect(self.open_opening_stats)

    def _connect_opening_stats(self, opening_stats: OpeningStatsView) -> None:
        opening_stats.back_requested.connect(self.opening_back)
        opening_stats.opening_requested.connect(self.open_opening_lines)

    def _connect_opening_lines(self, opening_lines: OpeningLineStatsView) -> None:
        opening_lines.back_requested.connect(self.opening_back)

    def _connect_endgames(self, endgames: EndgameView) -> None:
        endgames.play_requested.connect(self.open_endgame_session)
        endgames.stats_requested.connect(self.show_endgame_stats)
        endgames.pure_requested.connect(self.open_pure_endgame)
        endgames.engines_requested.connect(self.engine_settings)

    def _connect_endgame_session(self, session: EndgameSessionView) -> None:
        session.back_requested.connect(self._endgame_session_back)
        session.analysis_requested.connect(self.open_in_analysis)
        session.engines_requested.connect(self.engine_settings)
        session.recorded.connect(self._endgame_recorded)

    def _connect_pure_endgame(self, view: PureEndgameView) -> None:
        view.back_requested.connect(self.show_endgames)
        view.analysis_requested.connect(self.open_in_analysis)

    def _connect_endgame_stats(self, stats: EndgameStatsView) -> None:
        stats.back_requested.connect(self.show_endgames)
        stats.retry_requested.connect(self.open_endgame_retry)

    def _connect_player_eval(self, player_eval: PlayerEvalPage) -> None:
        player_eval.manage_players_requested.connect(self.manage_players)
        player_eval.user_agent_settings_requested.connect(self.user_agent_settings)
        player_eval.analysis_requested.connect(self.open_in_analysis)

    def _connect_nothing(self, _page: QWidget) -> None:
        """The analysis board asks the window for nothing."""

    def _keep_sidebar_last(self) -> None:
        """A page added to the stack joins the end of the focus chain; the sidebar's widgets
        go back after it, as they are for the pages built at startup."""
        chain: list[QWidget] = []
        widget = self.nextInFocusChain()
        while widget is not None and widget is not self and len(chain) < 10_000:
            chain.append(widget)
            widget = widget.nextInFocusChain()
        sidebar = self.sidebar
        # `setTabOrder` ignores widgets that take no focus (containers): only the others move
        focusable = [w for w in chain if w.focusPolicy() != Qt.FocusPolicy.NoFocus]
        side = [w for w in focusable if sidebar.isAncestorOf(w)]
        rest = [w for w in focusable if not sidebar.isAncestorOf(w)]
        if not side or not rest:
            return
        previous = rest[-1]
        for widget in side:
            QWidget.setTabOrder(previous, widget)
            previous = widget

    @property
    def stats(self) -> StatsView:
        return self._page("stats", self._factories.stats, self._connect_stats)

    @property
    def history(self) -> HistoryView:
        return self._page("history", self._factories.history, self._connect_history)

    @property
    def openings(self) -> OpeningView:
        return self._page("openings", self._factories.openings, self._connect_openings)

    @property
    def opening_stats(self) -> OpeningStatsView:
        return self._page(
            "opening_stats", self._factories.opening_stats, self._connect_opening_stats
        )

    @property
    def opening_lines(self) -> OpeningLineStatsView:
        return self._page(
            "opening_lines", self._factories.opening_lines, self._connect_opening_lines
        )

    @property
    def opening_folder(self) -> OpeningFolderView:
        return self._page(
            "opening_folder", self._factories.opening_folder, self._connect_opening_folder
        )

    @property
    def opening_library(self) -> LibraryPage:
        return self._page("opening_library", self._factories.opening_library, self._connect_library)

    @property
    def folder_library(self) -> LibraryPage:
        return self._page("folder_library", self._factories.folder_library, self._connect_library)

    @property
    def endgames(self) -> EndgameView:
        return self._page("endgames", self._factories.endgames, self._connect_endgames)

    @property
    def endgame_session(self) -> EndgameSessionView:
        return self._page(
            "endgame_session", self._factories.endgame_session, self._connect_endgame_session
        )

    @property
    def endgame_stats(self) -> EndgameStatsView:
        return self._page(
            "endgame_stats", self._factories.endgame_stats, self._connect_endgame_stats
        )

    @property
    def pure_endgame(self) -> PureEndgameView:
        return self._page("pure_endgame", self._factories.pure_endgame, self._connect_pure_endgame)

    @property
    def player_eval(self) -> PlayerEvalPage:
        return self._page("player_eval", self._factories.player_eval, self._connect_player_eval)

    @property
    def analysis(self) -> AnalysisPage:
        return self._page("analysis", self._factories.analysis, self._connect_nothing)

    @property
    def settings(self) -> SettingsStore:
        return self._settings

    def retranslate(self) -> None:
        """Show the window's own texts in the current language; reopen an open About dialog
        so its credits follow too (§8.1)."""
        self.settings_action.setText(tr("common.settings_action"))
        self._show_title()
        about = self._about_dialog
        if about is not None and about.isVisible():
            position = about.pos()
            self.open_about().move(position)

    def _set_title(self, key: str | None, name: str = "") -> None:
        self._title = None if key is None else (key, name)
        self._show_title()

    def _show_title(self) -> None:
        if self._title is None:
            self.setWindowTitle(APP_NAME)
        else:
            key, name = self._title
            self.setWindowTitle(tr(key, set=name, app=APP_NAME))

    def rescan_piece_sets(self) -> PieceSetScan:
        """Find the installed piece sets again and let the board use them (§9.2)."""
        scan = scan_renderable(self._pieces_dir)
        if scan is self._piece_sets:
            return scan  # nothing changed: the boards keep their themes and pixmaps
        self._piece_sets = scan
        for problem in scan.problems:
            _log.warning("piece set %s not loaded: %s", problem.name, problem.message)
        self.solving.set_piece_sets(scan)
        for name in (
            "endgame_session",
            "endgames",
            "endgame_stats",
            "pure_endgame",
            "openings",
            "opening_folder",
            "opening_library",
            "folder_library",
            "player_eval",
            "analysis",
        ):
            page = self.built(name)
            if page is not None:  # a page built later is built with the new scan
                cast(_ShowsPieces, page).set_piece_sets(scan)
        return scan

    def open_settings(self) -> SettingsDialog:
        """Show the settings dialog (one per window; raised if already open)."""
        if self._settings_dialog is None:
            from chess_trainer.ui.settings_data import DataContext  # on first open
            from chess_trainer.ui.settings_dialog import SettingsDialog

            save_files = self.save_files()
            self._settings_dialog = SettingsDialog(
                self._settings,
                self.rescan_piece_sets,
                pieces_dir=self._pieces_dir,
                erase_data=self.erase_data,
                clear_mistakes=self.clear_mistakes,
                data=(
                    None
                    if save_files is None
                    else DataContext(
                        self._store, save_files, self._save_dialogs, transfer=self.transfer()
                    )
                ),
                players=self.players,
                validate_player=self._validate_player,
                delete_player_data=self._delete_player_data,
                preview_sound=self._sounds.preview if self._sounds else None,
                tablebases_dir=None if self._paths is None else self._paths.tablebases_dir,
                updates=self._updates,
                parent=self,
            )
            self._settings_dialog.tables_changed.connect(self._on_tables_changed)
        dialog = self._settings_dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    @Slot()
    def _on_tables_changed(self) -> None:
        """A Syzygy download ended: the endgame page, if built, counts the tables again so a
        finished download counts at once (§12.14); unbuilt, it counts when first shown."""
        if self.built("endgames") is not None:
            self.endgames.recount_tables()

    def erase_data(self) -> bool:
        """Delete all training history (settings and set files are kept) and show every
        view afresh (§8); whether it worked."""
        self.solving.shutdown()
        self._stop_endgame_session()
        try:
            self._store.erase_history()
        except (sqlite3.Error, StorageError) as exc:
            _log.exception("erasing the training history failed")
            self._dialogs.error(
                tr("settings.erase_failed_title"), tr("settings.erase_failed", error=exc)
            )
            return False
        _log.info("training history erased")
        self.refresh_views()
        return True

    def clear_mistakes(self) -> bool:
        """Clear every set's mistakes, the rated puzzles' included (§5.4 *Mistakes*, §8): the
        home screen's counts and a correction's are read again; whether it worked."""
        try:
            self._store.clear_mistakes(None)
        except (sqlite3.Error, StorageError) as exc:
            _log.exception("clearing the mistakes failed")
            self._dialogs.error(
                tr("mistakes.clear_failed_title"), tr("mistakes.clear_failed", error=exc)
            )
            return False
        _log.info("mistakes cleared")
        self.home.show_mistakes()
        if self.solving.free_play is not None:
            self.solving.refresh_status()
        return True

    def save_files(self) -> SaveFiles | None:
        """What runs the Data tab's export, restore, merge and undo (§16), made on first use;
        `None` without data locations."""
        if self._save_files is None and self._paths is not None:
            from chess_trainer.ui.save_dialogs import SaveFiles

            paths, clock = self._paths, self._store.clock
            save_files = SaveFiles(
                paths, lambda: EventStore.open(paths.database, clock), clock, parent=self
            )
            save_files.started.connect(self._on_save_file_started)
            save_files.finished.connect(self._on_save_file_finished)
            self._save_files = save_files
        return self._save_files

    def transfer(self) -> TransferSync | None:
        """What runs the transfer folder's offers and "Sync now" (§16.14), made on first use;
        `None` without data locations."""
        save_files = self.save_files()
        if self._transfer is None and save_files is not None:
            from chess_trainer.ui.save_dialogs import TransferSync

            self._transfer = TransferSync(save_files, parent=self)
        return self._transfer

    def start_transfer_offers(self) -> bool:
        """Plan the transfer folder's offers in the worker (§16.14, §8 Startup); each is shown on
        the home screen, when it next shows if the user has left it. Whether it started."""
        folder = self._settings.current.transfer_folder
        if folder is None or self._paths is None:
            return False
        from chess_trainer.ui.save_dialogs import QtSaveDialogs, Round

        transfer = self.transfer()
        assert transfer is not None
        if self._offer_dialogs is None:
            self._offer_dialogs = self._save_dialogs or QtSaveDialogs(self, self._store.clock)
        return transfer.start(
            Round.STARTUP, Path(folder), self._offer_dialogs, may_offer=self.may_offer
        )

    def may_offer(self) -> bool:
        """Whether the transfer folder's startup offers may be shown now: on the home screen,
        never during a puzzle (§16.14)."""
        return (
            self.isVisible()
            and not self._quitting
            and self._stack.isEnabled()
            and self.current_view() is self.home
        )

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._shown:
            self._shown = True
            QTimer.singleShot(0, self.start_transfer_offers)  # once the window shows
            if self._updates is not None:
                QTimer.singleShot(0, self._updates.start)

    @Slot()
    def _on_updates_changed(self) -> None:
        """A newer release marks the settings button (§18); nothing pops up."""
        available = self._updates is not None and self._updates.update_available
        self.sidebar.settings_button.set_badge(tr_key("updates.badge") if available else None)

    @Slot(object, object)
    def _on_save_file_started(self, operation: object, _path: object) -> None:
        """Before a restore, merge or undo changes anything the solving view stops, as Erase data
        does (§16.11 step 1), and the pages wait until it is done, so nothing is recorded
        meanwhile."""
        from chess_trainer.ui.save_dialogs import Operation

        if isinstance(operation, Operation) and operation.replaces:
            self.solving.shutdown()
            self._stop_endgame_session()
            self._stack.setEnabled(False)
            self.sidebar.setEnabled(False)

    @Slot(object, object)
    def _on_save_file_finished(self, operation: object, result: object) -> None:
        """After a restore, merge or undo every view rereads everything (§16.11 step 6, §16.12),
        also after one that stopped part-way (Undo brings back the state before it); a failure
        is shown. A merge that found nothing new changed nothing, and is no failure."""
        from chess_trainer.savefile import ExportResult, MergeResult, RestoreResult
        from chess_trainer.ui.save_dialogs import Operation

        if isinstance(operation, Operation) and operation.replaces:
            self._stack.setEnabled(True)
            self.sidebar.setEnabled(True)
            if not isinstance(result, RestoreResult | MergeResult) or result.backup is not None:
                self.reload_after_restore()  # something may have changed
        if isinstance(result, RestoreResult):
            if not result.restored:
                undoing = operation is Operation.UNDO
                title = tr("data.undo_failed_title") if undoing else tr("data.restore_failed_title")
                self._dialogs.error(title, self._problems_text(result.problems))
        elif isinstance(result, MergeResult):
            if not result.merged and (result.problems or not result.preview.nothing_new):
                title = tr("data.merge_failed_title")
                self._dialogs.error(title, self._problems_text(result.problems))
        elif isinstance(result, ExportResult) and not result.ok:
            title = tr("data.export_failed_title")
            self._dialogs.error(title, self._problems_text(result.problems))

    @staticmethod
    def _problems_text(problems: Sequence[Problem]) -> str:
        from chess_trainer.ui.save_dialogs import problem_text

        return "\n\n".join(problem_text(p) for p in problems) or tr("data.problem.failed")

    def reload_after_restore(self) -> None:
        """A restore, merge or undo changed the log, the settings file and user files (§16.11
        step 6, §16.12): the settings are read again and applied, every view rereads the log and
        the sets are rescanned (the home screen), as the shown opening page rescans the openings
        (the others do when next shown)."""
        _log.info("reloading after a restore, merge or undo")
        self._settings.reload()
        self.refresh_views()
        current = self.current_view()
        for name in OPENING_PAGES:
            if (page := self.built(name)) is not None and page is current:
                cast(_Rescans, page).refresh()

    def refresh_views(self) -> None:
        """Re-read the event log into every view; the current view stays (a review too). The
        solving view takes its set's or opening's file as rescanned, which a restore or merge
        may have replaced with another version (§16.11, §16.12)."""
        scan = self.home.refresh()
        review, opening = self.solving.review, self.solving.opening
        if self.solving.free_play is not None:
            self.solving.refresh_status()  # rated puzzles' rating, mistakes left (§17.6, §7.5)
        elif self.solving.practice is not None:
            pass  # repertoire practice reads nothing from the log (§14.8)
        elif opening is not None:
            pset = opening.puzzle_set
            found = None if self._opening_now is None else self._opening_now(pset.set_id)
            self.solving.set_opening(self._opening_trainer_for(found or pset, opening.mode))
        else:
            pset = self.solving.trainer.puzzle_set
            entry = scan.get(pset.set_id)
            self.solving.set_trainer(self._trainer_for(pset if entry is None else entry.puzzle_set))
        if review is not None:
            self.solving.start_review(review)
        elif (
            self.current_view() is self.solving
            and self.solving.practice is None
            and self.solving.free_play is None
        ):
            self.solving.load_next()
        # pages not built yet read the log when they are
        if self.built("stats") is not None:
            self.stats.refresh()
        if self.built("history") is not None:
            self.history.refresh()
        if self.built("openings") is not None:
            self.openings.update_progress()
        for name in ("opening_folder", "opening_library", "folder_library"):
            if (page := self.built(name)) is not None:
                cast(_ShowsProgress, page).update_progress()
        if self.built("opening_stats") is not None:
            self.opening_stats.refresh()
        if self.built("opening_lines") is not None:
            self.opening_lines.refresh()
        if self.built("endgames") is not None:
            self.endgames.refresh()
        if self.built("endgame_stats") is not None:
            self.endgame_stats.refresh()

    def open_about(self) -> AboutDialog:
        """Show the About dialog with the current credits (one per window, §8)."""
        from chess_trainer.about import (  # on first open
            asset_credits,
            external_credits,
            library_credits,
        )
        from chess_trainer.endgames.pool import Pool
        from chess_trainer.ui.about_dialog import AboutDialog

        if self._about_dialog is not None:
            self._about_dialog.close()
            self._about_dialog.deleteLater()
        library = self.home.library
        folders = [(tr("about.sets_folder"), library.sets_dir)]
        if self._pieces_dir is not None:
            folders.append((tr("about.pieces_folder"), self._pieces_dir))
        pieces = scan_renderable(self._pieces_dir).sets.values()
        pool = self._endgame_pool().get() if self._endgame_pool is not None else None
        from chess_trainer.rated_puzzles import PoolError, load_pool

        try:
            puzzle_pool: PuzzleSet | None = load_pool().puzzle_set
        except PoolError:
            _log.exception("the rated-puzzle pool does not read: no credit")
            puzzle_pool = None
        from chess_trainer.pure_endgames import PureEndgames, PureEndgamesError, load_positions

        try:
            pure_endgames: PureEndgames | None = load_positions()
        except PureEndgamesError:
            _log.exception("the Pure Endgames positions do not read: no credit")
            pure_endgames = None
        dialog = self._about_dialog = AboutDialog(
            asset_credits(
                [entry.puzzle_set for entry in library.bundled_entries()],
                pieces,
                [loads(data) for data in read_bundled_openings()],
                pool if isinstance(pool, Pool) else None,
                puzzle_pool,
                pure_endgames,
            ),
            library_credits(),
            folders,
            external_credits(),
            parent=self,
        )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def current_view(self) -> QWidget:
        view = self._stack.currentWidget()
        assert view is not None
        return view

    def _show_view(self, view: QWidget) -> None:
        """Show `view`, mark its page in the sidebar and collapse the sidebar while a puzzle is
        on the board (§8 Navigation)."""
        self._stack.setCurrentWidget(view)
        opening = (
            view is self.solving
            and (self.solving.opening is not None or self.solving.practice is not None)
            and not self.solving.review
        )
        name = next((n for n, page in self._built.items() if page is view), None)
        if name in ("endgames", "endgame_session", "endgame_stats", "pure_endgame"):
            self.sidebar.set_current(Page.ENDGAMES)
        elif name in OPENING_PAGES or opening:
            self.sidebar.set_current(Page.OPENINGS)
        elif name == "player_eval":
            self.sidebar.set_current(Page.PLAYER_EVAL)
        elif name == "analysis":
            self.sidebar.set_current(Page.ANALYSIS)
        else:
            self.sidebar.set_current(Page.PUZZLE_SETS)
        self.sidebar.set_collapsed(
            view is self.solving or name in ("endgame_session", "pure_endgame")
        )

    def _leave_solving(self) -> None:
        """Stop the puzzle on the board; a review ends, a puzzle is left unfinished (§7 rule 8)."""
        if self.solving.review is not None:
            self.solving.end_review()
        self._remember_opening_mode()
        self.solving.shutdown()
        if self.built("endgame_session") is not None:
            self.endgame_session.shutdown()  # a position on the board is left unfinished
        if self.built("pure_endgame") is not None:
            self.pure_endgame.shutdown()  # its solver and tables stop with it

    def show_page(self, page: Page) -> None:
        """Show a sidebar page from its start: the home screen, endgame training or player
        evaluation; the analysis board as it was left."""
        if page is Page.ENDGAMES:
            self.show_endgames()
        elif page is Page.OPENINGS:
            self.show_openings()
        elif page is Page.PLAYER_EVAL:
            self.show_player_eval()
        elif page is Page.ANALYSIS:
            self.show_analysis()
        else:
            self.show_home()

    def show_player_eval(self) -> None:
        self._leave_solving()
        self._show_view(self.player_eval)
        self._set_title(None)

    def show_analysis(self) -> None:
        """The analysis board as it was left (§15.3)."""
        self._leave_solving()
        self._show_view(self.analysis)
        self._set_title(None)

    def open_in_analysis(self, opened: Opened) -> None:
        """Open `opened` on the analysis board (§15.6), unless the user keeps the current
        analysis; the view it came from is left as by its back button."""
        if self.analysis.open_opened(opened):
            self.show_analysis()

    def manage_players(self) -> SettingsDialog:
        """Open the settings at the player list (the player page's "Manage players…")."""
        dialog = self.open_settings()
        dialog.show_players()
        return dialog

    def engine_settings(self) -> SettingsDialog:
        """Open the settings at the Engines tab (the endgame pages' *Set up engines…*)."""
        dialog = self.open_settings()
        dialog.show_engines()
        return dialog

    def user_agent_settings(self) -> SettingsDialog:
        """Open the settings at the User Agent section (the player pages' Open settings)."""
        dialog = self.open_settings()
        dialog.show_user_agent()
        return dialog

    def show_openings(self) -> None:
        """The opening training page, as the bottom of a new trail (§14.9)."""
        self._trail.reset()
        self._show_crumb()

    def opening_back(self) -> None:
        """Back one place in opening training (§14.9)."""
        self._trail.back()
        self._show_crumb()

    def _go(self, crumb: Crumb) -> None:
        self._trail.go(crumb)
        self._show_crumb()

    def _show_crumb(self) -> None:
        """Show the trail's current place, its back button naming the place below it."""
        self._leave_solving()
        crumb, back = self._trail.current, self._trail.back_label()
        view: QWidget
        if crumb.place is Place.OPENINGS:
            view = self.opening_library
            self.opening_library.back_button.set_label(back)
        elif crumb.place is Place.FOLDERS:
            view = self.folder_library
            self.folder_library.back_button.set_label(back)
        elif crumb.place is Place.FOLDER and crumb.folder is not None:
            view = self.opening_folder
            self.opening_folder.back_button.set_label(back)
            self.opening_folder.show_folder(crumb.folder)
        elif crumb.place is Place.STATS:
            view = self.opening_stats
            self.opening_stats.back_button.set_label(back)
        elif crumb.place is Place.LINES and crumb.opening is not None:
            view = self.opening_lines
            self.opening_lines.back_button.set_label(back)
            self.opening_lines.show_opening(crumb.opening)
        elif crumb.place is Place.TRAINING:  # training is left by back: never shown again
            self.opening_back()
            return
        else:
            view = self.openings
        self._show_view(view)
        self._set_title(None)

    def open_opening_library(self) -> None:
        """Show the library of every opening (§14.9)."""
        self._go(Crumb(Place.OPENINGS))

    def open_folder_library(self) -> None:
        """Show the library of every folder (§14.9)."""
        self._go(Crumb(Place.FOLDERS))

    def open_opening_folder(self, folder: OpeningFolder) -> None:
        """Show `folder`'s page (§14.7)."""
        self._go(Crumb(Place.FOLDER, folder=folder))

    def open_opening_stats(self) -> None:
        """Show the opening statistics (§14.6), read afresh."""
        self._go(Crumb(Place.STATS))

    def open_opening_lines(self, opening: Opening) -> None:
        """Show `opening`'s line statistics (§14.6)."""
        self._go(Crumb(Place.LINES, opening=opening))

    def open_opening(self, opening: Opening) -> None:
        """Train `opening` in the solving view, in the mode it was last trained in (§14.5); its
        back button returns to the page it was opened from."""
        self._leave_solving()
        try:
            trainer = self._opening_trainer_for(
                opening.puzzle_set, self._opening_modes.get(opening.set_id)
            )
        except (sqlite3.Error, StorageError) as exc:
            _log.exception("reading the progress of opening %s failed", opening.name)
            self._dialogs.error(
                tr("openings.open_failed_title"), tr("openings.open_failed", error=exc)
            )
            return
        self._trail.go(Crumb(Place.TRAINING))
        self.solving.set_opening(trainer, back=self._trail.back_label())
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), opening.name)
        self.solving.load_next()

    def open_repertoire_practice(
        self, folder: OpeningFolder, side: chesscore.Color, openings: Sequence[Opening]
    ) -> None:
        """Practise the repertoire of `folder`'s `openings` (all played by `side`) from the
        first move (§14.8); the solving view's back returns to the folder's page."""
        from chess_trainer.openings import RepertoirePractice

        self._leave_solving()
        sets = [opening.puzzle_set for opening in openings]
        name = folder.name
        practice = RepertoirePractice(name, side, sets, self._store.clock)
        self._practice_folder = folder
        self._trail.go(Crumb(Place.TRAINING))
        self.solving.set_practice(practice, back=self._trail.back_label())
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), name)
        self.solving.load_next()

    def show_solving_info(self) -> None:
        """The solving view's "i" (it paused the puzzle): the About of the practised folder,
        the opening being trained or the puzzle set (§8, §14.10). Nothing if it is no longer
        loaded."""
        from chess_trainer.mistakes import to_correct
        from chess_trainer.openings.about import folder_info, opening_info
        from chess_trainer.storage.set_info import MistakesInfo, set_info

        solving = self.solving
        review, openings, folders = solving.review, self._openings, self._folders
        if review is None and solving.practice is not None:
            folder = self._practice_folder
            if folder is None or openings is None or folders is None:
                return
            current = folders.load().get(folder.id) or folder
            self.show_info(folder_info(current, openings.scan().openings, folders))
        elif review is None and solving.opening is not None:
            set_id = solving.opening.puzzle_set.set_id
            if openings is None or (found := self._loaded_opening(openings, set_id)) is None:
                _log.info("opening %s is not loaded: no About", set_id)
                return
            self.show_info(opening_info(found, openings.first_seen_ms))
        else:
            if review is not None:
                pset = review.puzzle_set
            elif solving.free_play is not None:
                pset = solving.free_play.puzzle_set
            else:
                pset = solving.trainer.puzzle_set
            library = self.home.library
            entry = library.scan().get(pset.set_id)
            if entry is None:
                _log.info("puzzle set %s is not loaded: no About", pset.set_id)
                return
            count = len(entry.puzzle_set.puzzles)
            mistakes = to_correct(self._store.mistakes(), entry.set_id, count)
            # the count without the danger zone: clearing is for the home screen (§8)
            self.show_info(set_info(entry, library.first_seen_ms, MistakesInfo(len(mistakes))))

    @staticmethod
    def _loaded_opening(openings: OpeningLibrary, set_id: uuid.UUID) -> Opening | None:
        return next((o for o in openings.scan().openings if o.set_id == set_id), None)

    def _remember_opening_mode(self) -> None:
        opening = self.solving.opening
        if opening is not None:
            self._opening_modes[opening.set_id] = opening.mode

    def _solving_back(self) -> None:
        """The solving view's back: to the page its set came from."""
        if self.solving.opening is not None or self.solving.practice is not None:
            self.opening_back()
        else:
            self.show_home()

    def show_endgames(self) -> None:
        self._leave_solving()
        self._show_view(self.endgames)
        self._set_title(None)

    def show_endgame_stats(self) -> None:
        """The endgame statistics (§12.16), read afresh."""
        self._leave_solving()
        self._show_view(self.endgame_stats)
        self._set_title(None)

    def open_endgame_session(self, mode: Mode, rating: int | None = None) -> None:
        """Play rated-endgame positions in `mode` (practice: at `rating`), §12.15."""
        self._leave_solving()
        self._endgame_from_stats = False
        self.endgame_session.set_back(from_stats=False)
        self._show_view(self.endgame_session)
        self._set_title(None)
        self.endgame_session.start(mode, rating)

    def open_pure_endgame(self, card_id: str) -> None:
        """Play a Pure Endgames card (§12.19); back returns to the endgame page."""
        self._leave_solving()
        self._show_view(self.pure_endgame)
        self._set_title(None)
        self.pure_endgame.start(card_id)

    def open_endgame_retry(self, attempt: EndgameAttempt) -> None:
        """Replay an attempt of the endgame statistics (mode `retry`); back returns there."""
        self._leave_solving()
        self._endgame_from_stats = True
        self.endgame_session.set_back(from_stats=True)
        self._show_view(self.endgame_session)
        self._set_title(None)
        self.endgame_session.start_retry(attempt)

    def _endgame_session_back(self) -> None:
        """The session's back: to the statistics for a replay opened there, else the page."""
        if self._endgame_from_stats:
            self.show_endgame_stats()
        else:
            self.show_endgames()

    def _stop_endgame_session(self) -> None:
        """Before the log is erased or replaced, an endgame attempt on the board is left (a
        completed one records its success first) and its engines stop; the session shows its
        page again when reopened."""
        if self.built("endgame_session") is not None:
            self.endgame_session.shutdown()
            if self.current_view() is self.endgame_session:
                self.show_endgames()

    def _endgame_recorded(self) -> None:
        """An attempt was recorded: the endgame page's rating follows."""
        if self.built("endgames") is not None:
            self.endgames.refresh()

    def open_set(self, entry: SetEntry) -> None:
        """Solve `entry`'s puzzles; it becomes the active set (§9.1)."""
        self.solving.set_trainer(self._trainer_for(entry.puzzle_set))
        default_id = self.home.library.default_entry().set_id
        active_id = None if entry.set_id == default_id else entry.set_id
        if self._settings.current.active_set_id != active_id:
            self._settings.update(active_set_id=active_id)
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), entry.name)
        self.solving.load_next()

    def open_free_play(self, entry: SetEntry) -> None:
        """Play `entry`'s puzzles in random order, recording only mistakes (§7.3); the active
        set stays as it is."""
        play = FreePlay(entry.puzzle_set, self._store.clock, store=self._store)
        self.solving.set_free_play(play)
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), entry.name)
        self.solving.load_next()

    def open_correction(self, entry: SetEntry) -> None:
        """Correct `entry`'s mistakes (§7.5); with none, say so and stay. The active set stays
        as it is."""
        from chess_trainer.mistakes import CorrectionPlay

        play = CorrectionPlay(entry.puzzle_set, self._store)
        if not play.outstanding():
            text = tr("mistakes.none_text", set=entry.name)
            self._dialogs.info(tr("mistakes.none_title"), text)
            return
        self.solving.set_free_play(play)
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), entry.name)
        self.solving.load_next()

    def open_rated_correction(self) -> None:
        """Correct the rated puzzles' mistakes (§7.5, §17.6); with none, say so and stay. The
        pool is taken as `open_rated_play` takes it."""
        from chess_trainer.mistakes import CorrectionPlay
        from chess_trainer.rated_puzzles import PoolError, load_pool

        try:
            pool = load_pool()
        except PoolError as exc:
            _log.exception("the rated-puzzle pool does not read")
            self._dialogs.error(tr("rated_puzzles.unavailable_title"), str(exc))
            return
        play = CorrectionPlay(pool.puzzle_set, self._store, rated_pool=True)
        if not play.outstanding():
            self._dialogs.info(tr("mistakes.none_title"), tr("mistakes.none_rated"))
            return
        self.solving.set_free_play(play)
        self._show_view(self.solving)
        self._set_title(None)
        self.solving.load_next()

    def open_rated_play(self, mode: Mode, practice_at: int | None) -> None:
        """Rated puzzles in `mode`, or practice at `practice_at` (§17.3); the active set stays
        as it is. The home screen has read the pool already (its Play waits for that), so this
        only takes it; a pool that does not read is reported here too, as a last resort."""
        from chess_trainer.rated_puzzles import PoolError, RatedPlay, load_pool

        try:
            pool = load_pool()
        except PoolError as exc:
            _log.exception("the rated-puzzle pool does not read")
            self._dialogs.error(tr("rated_puzzles.unavailable_title"), str(exc))
            return
        self.solving.set_free_play(RatedPlay(pool, self._store, mode, practice_at=practice_at))
        self._show_view(self.solving)
        self._set_title(None)
        self.solving.load_next()

    def open_stats(self, entry: SetEntry) -> None:
        """Show the cycle and puzzle statistics of `entry`'s active run (§8)."""
        from chess_trainer.ui.stats_view import BACK_HOME

        self._stats_from_history = False
        self.stats.set_back(BACK_HOME)
        self.stats.show_set(entry.puzzle_set)
        self._stats_name = entry.name
        self._show_view(self.stats)
        self._set_title(tr_key("app.title_stats"), entry.name)

    def show_history(self) -> None:
        """Show the ended training cycles (§8), read afresh."""
        self._leave_solving()
        self._show_view(self.history)
        self._set_title(tr_key("app.title_history"))

    def open_history_run(self, row: HistoryRow) -> None:
        """Show the statistics of an ended run; without its set loaded, from the log alone."""
        from chess_trainer.ui.back import BackLabel

        entry = self.home.library.scan().get(row.set_id) if row.loaded else None
        known = self._store.known_set(row.set_id)
        source = entry.puzzle_set if entry is not None else known
        if source is None:
            return
        self._stats_from_history = True
        self.stats.set_back(BackLabel(tr_key("history.back"), tr_key("history.back_tip")))
        self.stats.show_set(source, run=row.run)
        self._stats_name = row.name
        self._show_view(self.stats)
        self._set_title(tr_key("app.title_stats"), row.name)

    def _stats_back(self) -> None:
        """The statistics' back: to the History or the home screen, where they were opened."""
        if self._stats_from_history:
            self.show_history()
        else:
            self.show_home()

    def open_review(self, puzzle_index: int) -> None:
        """Replay a puzzle of the statistics' set; nothing is recorded (§7.1)."""
        puzzle_set = self.stats.puzzle_set
        assert puzzle_set is not None
        self.solving.start_review(ReviewSession(puzzle_set, puzzle_index, self._store.clock))
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_review"), self._stats_name)

    def back_to_stats(self) -> None:
        """End the review and show the statistics as they were left (tab, scroll, sort)."""
        self.solving.end_review()
        self._show_view(self.stats)
        self._set_title(tr_key("app.title_stats"), self._stats_name)

    def show_home(self) -> None:
        """Leave any puzzle unfinished (it is presented afresh next time, §7 rule 8)."""
        self._leave_solving()
        self.home.refresh()
        self._show_view(self.home)
        self._set_title(None)
        if self._transfer is not None:
            self._transfer.offer_pending()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._quitting:
            event.ignore()  # already closing: saving to the transfer folder
            return
        settings_dialog = self._settings_dialog
        if settings_dialog is not None and not settings_dialog.confirm_close():
            event.ignore()  # the user kept pending settings open
            return
        for dialog in (self._settings_dialog, self._about_dialog):
            if dialog is not None:
                dialog.close()
        self.solving.shutdown()
        self.home.rated.shutdown()  # a pool check still reading
        if self._updates is not None:
            self._updates.shutdown()  # a check still waiting for GitHub
        for name in ("endgames", "endgame_session", "pure_endgame", "player_eval", "analysis"):
            page = self.built(name)
            if page is not None:  # a page never built has nothing running
                cast(_Stops, page).shutdown()
        free = True
        if self._save_files is not None:  # never cancelled: waited for
            free = self._save_files.wait(SAVE_FILE_WAIT_MS)
        self._export_on_quit(free)
        self._store.close()
        super().closeEvent(event)

    def _export_on_quit(self, free: bool) -> None:
        """Write this device's file to the transfer folder (§16.14 Quitting) when one is set and
        `export_on_quit` is on, waiting `QUIT_EXPORT_WAIT_MS` at most; a failure is shown."""
        settings = self._settings.current
        folder, paths = settings.transfer_folder, self._paths
        if folder is None or not settings.transfer_export_on_quit or paths is None:
            return
        if not free:  # a restore or merge still runs: its state is not this device's yet
            _log.warning("not saving to the transfer folder: a save-file operation still runs")
            return
        from chess_trainer.savefile import ExportResult
        from chess_trainer.ui.save_dialogs import export_own_job, wait_for_job

        clock = self._store.clock
        job = export_own_job(
            Path(folder), paths, lambda: EventStore.open(paths.database, clock), clock
        )
        self._quitting = True
        try:
            self._stack.setEnabled(False)
            self.sidebar.setEnabled(False)
            self.statusBar().showMessage(tr("data.transfer.saving_on_quit"))
            done, result = wait_for_job(job, QUIT_EXPORT_WAIT_MS)
            if not done:
                _log.warning(
                    "saving to the transfer folder still runs after %d ms: left to finish",
                    QUIT_EXPORT_WAIT_MS,
                )
            elif isinstance(result, ExportResult) and not result.ok:
                title = tr("data.transfer.quit_failed_title")
                self._dialogs.error(title, self._problems_text(result.problems))
        finally:
            self._quitting = False


def active_set(scan: LibraryScan, settings: SettingsStore) -> SetEntry:
    """The configured set, or the default set if it is unset or not loadable."""
    set_id = settings.current.active_set_id
    if set_id is None:
        return scan.default
    entry = scan.get(set_id)
    if entry is None:
        _log.warning("active set %s is not available; using the default set", set_id)
        return scan.default
    return entry


def create_main_window(
    paths: AppPaths | None = None,
    *,
    clock: Clock | None = None,
    sound_backend: SoundBackend | None = None,
    dialogs: Dialogs | None = None,
    settings: SettingsStore | None = None,
    goal_popup: GoalPopup | None = None,
    plan: PlanChooser | None = None,
    save_dialogs: SaveDialogs | None = None,
    releases_url: str = "",
    update_fetch: Fetch | None = None,
) -> MainWindow:
    """Open the user's data (or the data under `paths`) and build the main window.

    `settings` defaults to the settings file under `paths`; its language is applied first.
    `goal_popup`, `plan` and `save_dialogs` replace the daily-goal popup, the plan dialog and
    the Data tab's file dialogs and preview (tests). `releases_url` is the repository the
    update check asks (§18; `main` passes `RELEASES_URL`); empty, there is no update check.
    `update_fetch` replaces its network access (tests).
    """
    paths = paths or AppPaths.default()
    paths.create()
    paths.remove_old_set_cache()
    settings = settings or SettingsStore(paths.settings_file)
    set_language(settings.current.language)

    def follow_language(current: Settings) -> None:
        set_language(current.language)

    settings.subscribe(follow_language)
    store = EventStore.open(paths.database, clock or SystemClock(), backups_dir=paths.backups_dir)
    try:
        library = SetLibrary(paths.sets_dir, store)
        scan = library.scan()
        for problem in scan.problems:
            _log.warning("puzzle set %s not loaded: %s", problem.path.name, problem.message)
        cycles = CycleManager(store, rollover_hour=settings.current.rollover_hour)
        # Subscribed before the view, so the view's refresh sees the new rollover hour.
        settings.subscribe(lambda s: setattr(cycles, "rollover_hour", s.rollover_hour))

        def trainer_for(puzzle_set: PuzzleSet) -> Trainer:
            return Trainer(store, cycles, puzzle_set)

        sounds = SoundService(lambda: settings.current, sound_backend)
        piece_sets = scan_renderable(paths.pieces_dir)
        solving = SolvingView(
            trainer_for(active_set(scan, settings).puzzle_set),
            settings,
            sounds,
            piece_sets,
            goal_popup=goal_popup,
        )

        def read_puzzle_pool() -> object:
            from chess_trainer.rated_puzzles import load_pool

            return load_pool()  # read once, in the home screen's worker thread (§17.2)

        def current_puzzle_rating() -> glicko.Rating:
            from chess_trainer.rated_puzzles import puzzle_rating

            return puzzle_rating(store.puzzle_attempts(), store.clock.now().ts_ms)

        def current_puzzle_streak() -> Streak:
            from chess_trainer.stats import rated_streak

            return rated_streak(store.puzzle_attempts())

        def mistake_counts(sizes: Mapping[uuid.UUID, int]) -> Mapping[uuid.UUID, int]:
            from chess_trainer.mistakes import counts

            return counts(store.mistakes(), sizes)

        def rated_mistakes() -> int:
            from chess_trainer.mistakes import to_correct
            from chess_trainer.rated_puzzles import load_pool

            pool = load_pool()  # read already: the section asks once its check has read it
            return len(to_correct(store.mistakes(), pool.puzzle_set.set_id, len(pool)))

        home = HomeView(
            library,
            trainer_for,
            settings,
            dialogs=dialogs,
            plan=plan,
            puzzle_rating=current_puzzle_rating,
            puzzle_streak=current_puzzle_streak,
            puzzle_pool_check=read_puzzle_pool,
            mistake_counts=mistake_counts,
            rated_mistakes=rated_mistakes,
            clear_mistakes=store.clear_mistakes,
        )
        players = PlayerRegistry(settings)
        opening_library = OpeningLibrary(paths.openings_dir, store)
        folder_store = FolderStore(paths.openings_dir)

        def opening_trainer_for(pset: PuzzleSet, mode: OpeningMode | None) -> OpeningTrainer:
            return OpeningTrainer(store, cycles, pset, mode=mode)

        def opening_now(set_id: uuid.UUID) -> PuzzleSet | None:
            found = (o for o in opening_library.scan().openings if o.set_id == set_id)
            return next((o.puzzle_set for o in found), None)

        endgame_pool = _Lazy(_endgame_pool)
        pages = _page_factories(
            paths,
            store,
            library,
            cycles,
            settings,
            sounds,
            opening_library,
            folder_store,
            players,
            _Lazy(lambda: _player_eval_services(paths, settings, store, library)),
            endgame_pool,
            dialogs,
        )
        services = pages.services

        def validate_player(platform: Platform, username: str, ctx: FetchContext) -> Account:
            return services().validate(platform, username, ctx)

        def delete_player_data(account: Account) -> object:
            from chess_trainer.player_eval.players import delete_player_data

            return delete_player_data(paths, account)

        window = MainWindow(
            home,
            solving,
            store,
            settings,
            trainer_for,
            pages.factories,
            opening_trainer_for,
            pieces_dir=paths.pieces_dir,
            dialogs=dialogs,
            players=players,
            validate_player=validate_player,
            delete_player_data=delete_player_data,
            sounds=sounds,
            piece_sets=piece_sets,
            paths=paths,
            save_dialogs=save_dialogs,
            opening_now=opening_now,
            endgame_pool=endgame_pool,
            openings=opening_library,
            folders=folder_store,
            updates=(
                UpdateMonitor(settings, store.clock, releases_url, fetch=update_fetch)
                if releases_url
                else None
            ),
        )
    except BaseException:
        store.close()
        raise
    return window


class _Lazy[T]:
    """A value made the first time it is asked for (`__call__`), then kept."""

    def __init__(self, make: Callable[[], T]) -> None:
        self._make: Callable[[], T] | None = make
        self._value: T | None = None

    def __call__(self) -> T:
        if self._make is not None:
            self._value, self._make = self._make(), None
        return cast(T, self._value)


def _player_eval_services(
    paths: AppPaths, settings: SettingsStore, store: EventStore, library: SetLibrary
) -> PlayerEvalServices:
    from chess_trainer.player_eval.services import PlayerEvalServices

    return PlayerEvalServices.for_paths(paths, settings, store.clock, library)


def _endgame_pool() -> PoolSource:
    """The bundled rated-endgames pool (§12.6), read when first asked for."""
    from importlib import resources

    from chess_trainer.ui.endgame_view import PoolSource

    bundled = resources.files("chess_trainer").joinpath("resources", "endgames", "pool.wpend")
    return PoolSource(Path(str(bundled)))


@dataclass(frozen=True, slots=True)
class _Pages:
    factories: PageFactories
    services: _Lazy[PlayerEvalServices]


def _page_factories(
    paths: AppPaths,
    store: EventStore,
    library: SetLibrary,
    cycles: CycleManager,
    settings: SettingsStore,
    sounds: SoundService,
    opening_library: OpeningLibrary,
    folder_store: FolderStore,
    players: PlayerRegistry,
    services: _Lazy[PlayerEvalServices],
    endgame_pool: _Lazy[PoolSource],
    dialogs: Dialogs | None,
) -> _Pages:
    """How to build every page of `LAZY_PAGES`; each imports its modules when it is built."""

    def opening_progress(opening: Opening) -> OpeningProgress:
        from chess_trainer.openings import read_progress

        return read_progress(store, opening.set_id, opening.line_count)

    def stats(_pieces: PieceSetScan) -> StatsView:
        from chess_trainer.ui.stats_view import StatsView

        return StatsView(store, settings)

    def history(_pieces: PieceSetScan) -> HistoryView:
        from chess_trainer.stats import build_history
        from chess_trainer.ui.history_view import HistoryView

        def rows() -> list[HistoryRow]:
            loaded = {entry.set_id for entry in library.scan().sets}
            openings = {opening.set_id for opening in opening_library.scan().openings}
            return build_history(store, cycles, loaded=loaded, openings=openings)

        def delete(row: HistoryRow) -> None:
            cycles.delete_run(row.set_id, row.run)

        return HistoryView(rows, delete, dialogs=dialogs)

    def opening_view(pieces: PieceSetScan) -> OpeningView:
        from chess_trainer.ui.opening_explorer import OpeningView

        return OpeningView(
            opening_library,
            opening_progress,
            settings,
            pieces,
            folders=folder_store,
            dialogs=dialogs,
        )

    def openings_library_page(pieces: PieceSetScan) -> LibraryPage:
        from chess_trainer.ui.opening_library import LibraryKind, LibraryPage

        return LibraryPage(
            LibraryKind.OPENINGS,
            opening_library,
            opening_progress,
            settings,
            pieces,
            folders=folder_store,
            dialogs=dialogs,
        )

    def folders_library_page(pieces: PieceSetScan) -> LibraryPage:
        from chess_trainer.ui.opening_library import LibraryKind, LibraryPage

        return LibraryPage(
            LibraryKind.FOLDERS,
            opening_library,
            opening_progress,
            settings,
            pieces,
            folders=folder_store,
            dialogs=dialogs,
        )

    def opening_folder(pieces: PieceSetScan) -> OpeningFolderView:
        from chess_trainer.ui.opening_view import OpeningFolderView

        return OpeningFolderView(
            opening_library,
            opening_progress,
            settings,
            pieces,
            folders=folder_store,
            dialogs=dialogs,
        )

    def opening_stats(_pieces: PieceSetScan) -> OpeningStatsView:
        from chess_trainer.ui.opening_stats_view import OpeningStatsView

        return OpeningStatsView(lambda: opening_library.scan().openings, opening_progress)

    def opening_lines(_pieces: PieceSetScan) -> OpeningLineStatsView:
        from chess_trainer.ui.opening_stats_view import OpeningLineStatsView

        return OpeningLineStatsView(opening_progress, settings)

    def endgames(pieces: PieceSetScan) -> EndgameView:
        from chess_trainer.ui.endgame_view import EndgameView

        return EndgameView(
            store,
            settings,
            endgame_pool(),
            tablebases_dir=paths.tablebases_dir,
            piece_sets=pieces,
        )

    def endgame_session(pieces: PieceSetScan) -> EndgameSessionView:
        from chess_trainer.ui.endgame_session_view import EndgameSessionView, start_engines

        def engines(current: Settings) -> SessionEngines | EngineProblem:
            return start_engines(current, paths.tablebases_dir)

        return EndgameSessionView(store, endgame_pool(), engines, settings, sounds, pieces)

    def endgame_stats(_pieces: PieceSetScan) -> EndgameStatsView:
        from chess_trainer.ui.endgame_stats_view import EndgameStatsView

        return EndgameStatsView(store, settings, endgame_pool())

    def pure_endgame(pieces: PieceSetScan) -> PureEndgameView:
        from chess_trainer.pure_endgames import load_positions
        from chess_trainer.ui.pure_endgame_view import PureEndgameView, open_tables

        def tables(current: Settings) -> Tables | str:
            return open_tables(current, paths.tablebases_dir)

        return PureEndgameView(load_positions, tables, settings, sounds, pieces)

    def player_eval(pieces: PieceSetScan) -> PlayerEvalPage:
        from chess_trainer.ui.player_eval.page import PlayerEvalPage

        return PlayerEvalPage(
            players,
            services(),
            sounds=sounds,
            piece_sets=pieces,
            openings=lambda: opening_library.scan().openings,
        )

    def analysis(pieces: PieceSetScan) -> AnalysisPage:
        from chess_trainer.ui.analysis.page import AnalysisPage

        return AnalysisPage(paths.analysis_dir, settings, sounds, pieces)

    factories = PageFactories(
        stats=stats,
        history=history,
        openings=opening_view,
        opening_stats=opening_stats,
        opening_lines=opening_lines,
        opening_folder=opening_folder,
        opening_library=openings_library_page,
        folder_library=folders_library_page,
        endgames=endgames,
        endgame_session=endgame_session,
        endgame_stats=endgame_stats,
        pure_endgame=pure_endgame,
        player_eval=player_eval,
        analysis=analysis,
    )
    return _Pages(factories, services)


def configure_logging(log_file: Path, logger: logging.Logger | None = None) -> logging.Handler:
    """Log to `log_file`, rotated at `LOG_MAX_BYTES` with `LOG_BACKUPS` old files (§4.1).

    Warnings also go to stderr when there is one (a windowed frozen build has none).
    """
    logger = logger or logging.getLogger()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logger.addHandler(handler)
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        console.setFormatter(logging.Formatter(LOG_FORMAT))
        logger.addHandler(console)
    logger.setLevel(logging.INFO)
    return handler


def _log_uncaught(
    kind: type[BaseException], value: BaseException, tb: TracebackType | None
) -> None:
    """`sys.excepthook`: an exception escaping a Qt slot goes to the log, not just stderr."""
    _log.critical("uncaught exception", exc_info=(kind, value, tb))


def _log_uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    """`threading.excepthook`: an exception ending a worker thread goes to the log too (a
    windowed frozen build has no stderr to print it to)."""
    if issubclass(args.exc_type, SystemExit):
        return
    name = args.thread.name if args.thread is not None else "?"
    _log.critical(
        "uncaught exception in thread %s",
        name,
        exc_info=(args.exc_type, args.exc_value or args.exc_type(), args.exc_traceback),
    )


def startup_error_message(exc: BaseException, paths: AppPaths) -> str:
    """What to tell the user when the app cannot start."""
    if isinstance(exc, SetFileError | DigestMismatchError):
        return tr("startup.damaged_set", app=APP_NAME, details=exc)
    if isinstance(exc, SchemaVersionError):
        return tr("startup.newer_database", app=APP_NAME, path=paths.database, details=exc)
    if isinstance(exc, sqlite3.DatabaseError):
        return tr("startup.damaged_database", app=APP_NAME, path=paths.database, details=exc)
    if isinstance(exc, OSError):
        return tr("startup.data_folder", app=APP_NAME, details=exc)
    return tr("startup.failed", app=APP_NAME, details=f"{type(exc).__name__}: {exc}")


def _sound_backend() -> Player | None:
    """The miniaudio player, or `None` (silent) if the bundled sounds cannot be loaded (§8).
    Runs in `BackgroundPlayer`'s thread: miniaudio is imported here, not at startup."""
    try:
        from chess_trainer.audio.player import AudioPlayer

        return AudioPlayer.bundled()
    except Exception:
        _log.exception("cannot load the bundled sounds; sounds are off")
        return None


def startup_paths(
    environ: Mapping[str, str],
) -> tuple[AppPaths, Path | None, list[tuple[Path, Path, OSError | None]]]:
    """The data locations (SPEC §4.1), the dev-only data root if one is set, and the moves of
    the old app name's folders: none under a data root, which replaces every location."""
    root = data_root(environ)
    if root is not None:
        return AppPaths.under(root), root, []
    paths = AppPaths.default()
    return paths, None, [move for old in AppPaths.legacy() for move in paths.adopt(old)]


def main(argv: list[str] | None = None) -> int:
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(window_icon())
    app.setDesktopFileName(APP_ID)  # Linux: matches the launcher entry from install.sh (§11)
    paths, root, moves = startup_paths(os.environ)
    try:
        configure_logging(paths.log_file)
    except OSError as exc:
        logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
        _log.warning("cannot write the log file %s: %s", paths.log_file, exc)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_in_thread
    _log.info("%s %s starting", APP_NAME, __version__)
    if root is not None:
        _log.info("data root %s (from %s, for development)", root, DATA_ROOT_VARIABLE)
    for source, target, error in moves:
        if error is None:
            _log.info("moved %s to %s", source, target)
        else:
            _log.warning("cannot move %s to %s: %s", source, target, error)
    player = BackgroundPlayer(_sound_backend)  # loads while the window is built
    app.aboutToQuit.connect(player.close)
    settings = SettingsStore(paths.settings_file)
    set_language(settings.current.language)  # so a startup error is in the user's language
    # before the window: styling widgets that already exist would polish every one again
    Appearance(app, settings)
    try:
        window = create_main_window(
            paths, sound_backend=player, settings=settings, releases_url=RELEASES_URL
        )
    except Exception as exc:
        _log.exception("startup failed")
        box = QMessageBox(QMessageBox.Icon.Critical, APP_NAME, startup_error_message(exc, paths))
        box.addButton(tr("common.ok"), QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        return 1
    pick_language_on_first_launch(window.settings)
    if RELEASES_URL:  # asked in the language just picked, before anything is checked (§18)
        ask_about_updates_on_first_launch(window.settings)
    window.show()
    code = app.exec()
    return finish_workers(code)


def finish_workers(code: int) -> int:
    """Let workers that outlived the window end before the process does (SPEC §8 Quitting).

    Qt aborts the process if a running thread is destroyed at exit; a thread that is still
    running after `EXIT_WAIT_MS` is left behind by exiting at once instead."""
    if lingering():
        _log.info("waiting for %d worker thread(s) to stop", lingering())
    if not wait_for_lingering(EXIT_WAIT_MS):
        _log.error("%d worker thread(s) did not stop; exiting without cleanup", lingering())
        logging.shutdown()
        os._exit(code)
    return code
