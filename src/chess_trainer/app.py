"""Application bootstrap: data, event log, set library, main window. See SPEC.md §4, §8.

A sidebar on the left lists the pages (puzzle sets, opening training, endgame training, player
evaluation, the analysis board) and holds the settings
and help buttons; it collapses to its icons while a puzzle is on the board. The window starts
on the home screen (every set with its progress); opening a set switches to the solving view
and a set's statistics to the statistics view; both have a back button home. A puzzle's play
button in the statistics replays it in the solving view's review mode, which records nothing
and returns to the statistics as they were left (§7.1). The settings dialog opens from the
sidebar's gear or Ctrl+, (Cmd+, on macOS) and applies every change at once; the About dialog
from the sidebar's question mark. `main` installs the light/dark
appearance (§8, §9.1), the app icon and the rotating log file (§4.1), applies the configured
language and offers the language picker on first launch (§8.1), and reports a failed start (a
damaged install or database) in a message box instead of a traceback.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sqlite3
import sys
import threading
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from types import TracebackType

import chess
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QWidget,
)

from chess_trainer import APP_ID, APP_NAME, __version__
from chess_trainer.about import asset_credits, library_credits
from chess_trainer.analysis import Opened
from chess_trainer.audio import BackgroundPlayer
from chess_trainer.audio.loader import Player
from chess_trainer.clock import Clock, SystemClock
from chess_trainer.endgames import PositionSelector, Role
from chess_trainer.i18n import set_language, tr, tr_key
from chess_trainer.openings import (
    FolderStore,
    Opening,
    OpeningFolder,
    OpeningLibrary,
    OpeningMode,
    OpeningProgress,
    OpeningTrainer,
    RepertoirePractice,
    read_progress,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.player_eval.models import Account
from chess_trainer.player_eval.players import Validator, delete_player_data
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import PuzzleSet, SetFileError
from chess_trainer.settings import AppPaths, Settings, SettingsStore
from chess_trainer.solving import ReviewSession, Trainer
from chess_trainer.storage import (
    DigestMismatchError,
    EventStore,
    LibraryScan,
    SchemaVersionError,
    SetEntry,
    SetLibrary,
    StorageError,
)
from chess_trainer.storage.set_cache import DecodedSetCache
from chess_trainer.tablebase import ManifestError, TablebaseService, TablebaseStore
from chess_trainer.ui.about_dialog import AboutDialog
from chess_trainer.ui.analysis.page import AnalysisPage
from chess_trainer.ui.appearance import Appearance
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.endgame_session_view import EndgameSessionView
from chess_trainer.ui.endgame_stats_view import EndgameStatsView
from chess_trainer.ui.endgame_view import EndgameView
from chess_trainer.ui.goal_dialog import GoalPopup
from chess_trainer.ui.home_view import HomeView
from chess_trainer.ui.i18n import on_language_changed
from chess_trainer.ui.icons import app_icon
from chess_trainer.ui.language_dialog import pick_language_on_first_launch
from chess_trainer.ui.opening_stats_view import OpeningLineStatsView, OpeningStatsView
from chess_trainer.ui.opening_view import OpeningFolderView, OpeningView
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.plan_dialog import PlanChooser
from chess_trainer.ui.player_eval.page import PlayerEvalPage
from chess_trainer.ui.player_eval.players import PlayerRegistry
from chess_trainer.ui.settings_dialog import SettingsDialog
from chess_trainer.ui.sidebar import Page, Sidebar
from chess_trainer.ui.solving_view import SolvingView
from chess_trainer.ui.sound import SoundBackend, SoundService
from chess_trainer.ui.stats_view import StatsView
from chess_trainer.ui.threads import lingering, wait_for_lingering

_log = logging.getLogger(__name__)

LOG_MAX_BYTES = 1 << 20
LOG_BACKUPS = 3
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
EXIT_WAIT_MS = 60_000
"""How long the app waits, after its window has closed, for a worker still blocked in a
network read (SPEC §8 Quitting); twice the read timeout."""


class MainWindow(QMainWindow):
    """The sidebar beside the home screen, solving, statistics and endgame views in one window;
    owns the event store."""

    def __init__(
        self,
        home: HomeView,
        solving: SolvingView,
        stats: StatsView,
        store: EventStore,
        settings: SettingsStore,
        trainer_for: Callable[[PuzzleSet], Trainer],
        endgames: EndgameView,
        endgame_session: EndgameSessionView,
        player_eval: PlayerEvalPage,
        endgame_stats: EndgameStatsView,
        openings: OpeningView,
        opening_stats: OpeningStatsView,
        opening_lines: OpeningLineStatsView,
        opening_folder: OpeningFolderView,
        opening_trainer_for: Callable[[PuzzleSet, OpeningMode | None], OpeningTrainer],
        analysis: AnalysisPage,
        *,
        pieces_dir: Path | None = None,
        dialogs: Dialogs | None = None,
        players: PlayerRegistry | None = None,
        validate_player: Validator | None = None,
        delete_player_data: Callable[[Account], object] | None = None,
        sounds: SoundService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`pieces_dir` is the user piece-set folder (§9.2); `None` lists bundled sets only.
        `sounds` plays the settings dialog's volume preview.
        `players` is the shared player list (§13.3): pages that show players connect to its
        `changed` signal."""
        super().__init__(parent)
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self.home = home
        self.solving = solving
        self.stats = stats
        self.endgames = endgames
        self.endgame_session = endgame_session
        self.endgame_stats = endgame_stats
        self.player_eval = player_eval
        self.analysis = analysis
        self.openings = openings
        self.opening_stats = opening_stats
        self.opening_lines = opening_lines
        self.opening_folder = opening_folder
        self._opening_origin: QWidget = openings
        """The page an opening was opened from, where the solving view's back returns."""
        self._opening_trainer_for = opening_trainer_for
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
        self._stats_name = ""
        """The name of the set shown in the statistics view."""
        self._title: tuple[str, str] | None = None
        """The window title's message key and set name; `None`: the app name alone."""
        self._stack = QStackedWidget()
        self._stack.addWidget(home)
        self._stack.addWidget(solving)
        self._stack.addWidget(stats)
        self._stack.addWidget(openings)
        self._stack.addWidget(opening_stats)
        self._stack.addWidget(opening_lines)
        self._stack.addWidget(opening_folder)
        self._stack.addWidget(self.endgames)
        self._stack.addWidget(endgame_session)
        self._stack.addWidget(endgame_stats)
        self._stack.addWidget(player_eval)
        self._stack.addWidget(analysis)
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
        home.open_requested.connect(self.open_set)
        home.stats_requested.connect(self.open_stats)
        solving.home_requested.connect(self._solving_back)
        stats.home_requested.connect(self.show_home)
        stats.review_requested.connect(self.open_review)
        solving.stats_requested.connect(self.back_to_stats)
        endgame_session.back_requested.connect(self.show_endgames)
        endgames.play_requested.connect(self.open_endgame_session)
        endgames.stats_requested.connect(self.open_endgame_stats)
        endgame_stats.back_requested.connect(self.show_endgames)
        openings.train_requested.connect(self.open_opening)
        openings.folder_requested.connect(self.open_opening_folder)
        opening_folder.train_requested.connect(self.open_opening)
        opening_folder.back_requested.connect(self.show_openings)
        opening_folder.practice_requested.connect(self.open_repertoire_practice)
        openings.stats_requested.connect(self.open_opening_stats)
        opening_stats.back_requested.connect(self.show_openings)
        opening_stats.opening_requested.connect(self.open_opening_lines)
        opening_lines.back_requested.connect(self.open_opening_stats)
        player_eval.manage_players_requested.connect(self.manage_players)
        for source in (solving, endgame_session, player_eval):
            source.analysis_requested.connect(self.open_in_analysis)
        self.settings_action = QAction(self)
        self.settings_action.setShortcut(QKeySequence("Ctrl+,"))
        self.settings_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        self.settings_action.triggered.connect(self.open_settings)
        self.addAction(self.settings_action)
        self.resize(1100, 720)
        self.show_home()
        self.retranslate()
        on_language_changed(self, self.retranslate)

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
        for problem in scan.problems:
            _log.warning("piece set %s not loaded: %s", problem.name, problem.message)
        self.solving.set_piece_sets(scan)
        self.endgame_session.set_piece_sets(scan)
        self.endgames.set_piece_sets(scan)
        self.openings.set_piece_sets(scan)
        self.opening_folder.set_piece_sets(scan)
        self.player_eval.set_piece_sets(scan)
        self.analysis.set_piece_sets(scan)
        return scan

    def open_settings(self) -> SettingsDialog:
        """Show the settings dialog (one per window; raised if already open)."""
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(
                self._settings,
                self.rescan_piece_sets,
                pieces_dir=self._pieces_dir,
                erase_data=self.erase_data,
                players=self.players,
                validate_player=self._validate_player,
                delete_player_data=self._delete_player_data,
                preview_sound=self._sounds.preview if self._sounds else None,
                parent=self,
            )
        dialog = self._settings_dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def erase_data(self) -> bool:
        """Delete all training history (settings and set files are kept) and show every
        view afresh (§8); whether it worked."""
        self.solving.shutdown()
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

    def refresh_views(self) -> None:
        """Re-read the event log into every view; the current view stays (a review too)."""
        self.home.refresh()
        review, opening = self.solving.review, self.solving.opening
        if self.solving.practice is not None:
            pass  # repertoire practice reads nothing from the log (§14.8): the game goes on
        elif opening is not None:
            self.solving.set_opening(self._opening_trainer_for(opening.puzzle_set, opening.mode))
        else:
            self.solving.set_trainer(self._trainer_for(self.solving.trainer.puzzle_set))
        if review is not None:
            self.solving.start_review(review)
        elif self.current_view() is self.solving and self.solving.practice is None:
            self.solving.load_next()
        self.stats.refresh()
        self.endgames.update_scores()
        self.endgame_stats.refresh()
        self.openings.update_progress()
        self.opening_folder.update_progress()
        self.opening_stats.refresh()
        self.opening_lines.refresh()

    def open_about(self) -> AboutDialog:
        """Show the About dialog with the current credits (one per window, §8)."""
        if self._about_dialog is not None:
            self._about_dialog.close()
            self._about_dialog.deleteLater()
        library = self.home.library
        folders = [(tr("about.sets_folder"), library.sets_dir)]
        if self._pieces_dir is not None:
            folders.append((tr("about.pieces_folder"), self._pieces_dir))
        pieces = scan_renderable(self._pieces_dir).sets.values()
        dialog = self._about_dialog = AboutDialog(
            asset_credits(library.default_entry().puzzle_set, pieces),
            library_credits(),
            folders,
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
        if view in (self.endgames, self.endgame_session, self.endgame_stats):
            self.sidebar.set_current(Page.ENDGAMES)
        elif (
            view in (self.openings, self.opening_stats, self.opening_lines, self.opening_folder)
            or opening
        ):
            self.sidebar.set_current(Page.OPENINGS)
        elif view is self.player_eval:
            self.sidebar.set_current(Page.PLAYER_EVAL)
        elif view is self.analysis:
            self.sidebar.set_current(Page.ANALYSIS)
        else:
            self.sidebar.set_current(Page.PUZZLE_SETS)
        self.sidebar.set_collapsed(view is self.solving or view is self.endgame_session)

    def _leave_solving(self) -> None:
        """Stop the puzzle on the board; a review ends, a puzzle is left unfinished (§7 rule 8)."""
        if self.solving.review is not None:
            self.solving.end_review()
        self._remember_opening_mode()
        self.solving.shutdown()
        self.endgame_session.shutdown()  # a position on the board is left unfinished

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
        dialog.show_player_eval_section()
        return dialog

    def show_openings(self) -> None:
        self._leave_solving()
        self._show_view(self.openings)
        self._set_title(None)

    def open_opening_folder(self, folder: OpeningFolder) -> None:
        """Show `folder`'s page (§14.7)."""
        self.opening_folder.show_folder(folder)
        self._show_view(self.opening_folder)
        self._set_title(None)

    def open_opening_stats(self) -> None:
        """Show the opening statistics (§14.6), read afresh."""
        self._show_view(self.opening_stats)
        self._set_title(None)

    def open_opening_lines(self, opening: Opening) -> None:
        """Show `opening`'s line statistics (§14.6)."""
        self.opening_lines.show_opening(opening)
        self._show_view(self.opening_lines)
        self._set_title(None)

    def open_opening(self, opening: Opening) -> None:
        """Train `opening` in the solving view, in the mode it was last trained in (§14.5)."""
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
        self.solving.set_opening(trainer)
        origin = self.current_view()
        self._opening_origin = origin if origin is self.opening_folder else self.openings
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), opening.name)
        self.solving.load_next()

    def open_repertoire_practice(
        self, name: str, side: chess.Color, openings: Sequence[Opening]
    ) -> None:
        """Practise the repertoire of folder `name`'s `openings` (all played by `side`) from the
        first move (§14.8); the solving view's back returns to the folder's page."""
        self._leave_solving()
        sets = [opening.puzzle_set for opening in openings]
        self.solving.set_practice(RepertoirePractice(name, side, sets, self._store.clock))
        self._opening_origin = self.opening_folder
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), name)
        self.solving.load_next()

    def _remember_opening_mode(self) -> None:
        opening = self.solving.opening
        if opening is not None:
            self._opening_modes[opening.set_id] = opening.mode

    def _solving_back(self) -> None:
        """The solving view's back: to the page its set came from."""
        if self.solving.opening is not None or self.solving.practice is not None:
            if self._opening_origin is self.opening_folder:
                self._leave_solving()
                self._show_view(self.opening_folder)
                self._set_title(None)
            else:
                self.show_openings()
        else:
            self.show_home()

    def show_endgames(self) -> None:
        self._leave_solving()
        self._show_view(self.endgames)
        self._set_title(None)

    def open_endgame_stats(self) -> None:
        """Show the endgame statistics (§12.12), read afresh."""
        self._show_view(self.endgame_stats)
        self._set_title(None)

    def open_endgame_session(self, type_id: str, role: Role) -> None:
        """Play the positions of endgame type `type_id` as `role` (§12.11)."""
        self._leave_solving()
        self._show_view(self.endgame_session)
        self.endgame_session.start(type_id, role)
        entry = self.endgame_session.entry
        self._set_title(tr_key("app.title_set"), tr(entry.name_key) if entry else "")

    def open_set(self, entry: SetEntry) -> None:
        """Solve `entry`'s puzzles; it becomes the active set (§9.1)."""
        self.solving.set_trainer(self._trainer_for(entry.puzzle_set))
        active_id = None if entry.bundled else entry.set_id
        if self._settings.current.active_set_id != active_id:
            self._settings.update(active_set_id=active_id)
        self._show_view(self.solving)
        self._set_title(tr_key("app.title_set"), entry.name)
        self.solving.load_next()

    def open_stats(self, entry: SetEntry) -> None:
        """Show `entry`'s cycle and puzzle statistics (§8)."""
        self.stats.show_set(entry.puzzle_set)
        self._stats_name = entry.name
        self._show_view(self.stats)
        self._set_title(tr_key("app.title_stats"), entry.name)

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

    def closeEvent(self, event: QCloseEvent) -> None:
        settings_dialog = self._settings_dialog
        if settings_dialog is not None and not settings_dialog.confirm_close():
            event.ignore()  # the user kept pending settings open
            return
        for dialog in (self._settings_dialog, self._about_dialog):
            if dialog is not None:
                dialog.close()
        self.solving.shutdown()
        self.endgames.shutdown()
        self.endgame_session.shutdown()
        self.player_eval.shutdown()
        self.analysis.shutdown()
        self._store.close()
        super().closeEvent(event)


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
) -> MainWindow:
    """Open the user's data (or the data under `paths`) and build the main window.

    `settings` defaults to the settings file under `paths`; its language is applied first.
    `goal_popup` and `plan` replace the daily-goal popup and the plan dialog (tests).
    """
    paths = paths or AppPaths.default()
    paths.create()
    settings = settings or SettingsStore(paths.settings_file)
    set_language(settings.current.language)

    def follow_language(current: Settings) -> None:
        set_language(current.language)

    settings.subscribe(follow_language)
    store = EventStore.open(paths.database, clock or SystemClock())
    try:
        decoded = DecodedSetCache(paths.decoded_sets_dir)
        library = SetLibrary(paths.sets_dir, store, cache=decoded)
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
        home = HomeView(library, trainer_for, settings, dialogs=dialogs, plan=plan)
        stats = StatsView(store, settings)
        tablebases: TablebaseStore | None
        try:
            tablebases = TablebaseStore(paths.tablebases_dir)
        except (ManifestError, OSError) as exc:  # a packaging bug: the endgame page says so
            _log.error("the bundled tablebase manifest is unusable: %s", exc)
            tablebases = None

        def open_service() -> TablebaseService:
            if tablebases is None:
                raise FileNotFoundError("the bundled tablebase manifest is unusable")
            return tablebases.open_service()

        endgames = EndgameView(tablebases, settings, piece_sets, store.endgame_stats)
        endgame_session = EndgameSessionView(
            open_service,
            PositionSelector(store.is_featured_done),
            store.record_endgame_attempt,
            settings,
            sounds,
            piece_sets,
            clock=store.clock,
        )
        players = PlayerRegistry(settings)
        services = PlayerEvalServices.for_paths(paths, settings, store.clock)
        opening_library = OpeningLibrary(paths.openings_dir, store, cache=decoded)
        player_eval = PlayerEvalPage(
            players,
            services,
            sounds=sounds,
            piece_sets=piece_sets,
            openings=lambda: opening_library.scan().openings,
        )
        endgame_stats = EndgameStatsView(store.endgame_stats, settings)

        def opening_progress(opening: Opening) -> OpeningProgress:
            return read_progress(store, opening.set_id, opening.line_count)

        def opening_trainer_for(pset: PuzzleSet, mode: OpeningMode | None) -> OpeningTrainer:
            return OpeningTrainer(store, cycles, pset, mode=mode)

        folder_store = FolderStore(paths.opening_folders_file)
        openings = OpeningView(
            opening_library,
            opening_progress,
            settings,
            piece_sets,
            folders=folder_store,
            dialogs=dialogs,
        )
        opening_folder = OpeningFolderView(
            opening_library,
            opening_progress,
            settings,
            piece_sets,
            folders=folder_store,
            dialogs=dialogs,
        )
        opening_stats = OpeningStatsView(lambda: opening_library.scan().openings, opening_progress)
        opening_lines = OpeningLineStatsView(opening_progress, settings)
        window = MainWindow(
            home,
            solving,
            stats,
            store,
            settings,
            trainer_for,
            endgames,
            endgame_session,
            player_eval,
            endgame_stats,
            openings,
            opening_stats,
            opening_lines,
            opening_folder,
            opening_trainer_for,
            AnalysisPage(paths.analysis_dir, settings, sounds, piece_sets),
            pieces_dir=paths.pieces_dir,
            dialogs=dialogs,
            players=players,
            validate_player=services.validate,
            delete_player_data=lambda account: delete_player_data(paths, account),
            sounds=sounds,
        )
    except BaseException:
        store.close()
        raise
    return window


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


def main(argv: list[str] | None = None) -> int:
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    app.setDesktopFileName(APP_ID)  # Linux: matches the launcher entry from install.sh (§11)
    paths = AppPaths.default()
    moves = [move for old in AppPaths.legacy() for move in paths.adopt(old)]
    try:
        configure_logging(paths.log_file)
    except OSError as exc:
        logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
        _log.warning("cannot write the log file %s: %s", paths.log_file, exc)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_in_thread
    _log.info("%s %s starting", APP_NAME, __version__)
    for source, target, error in moves:
        if error is None:
            _log.info("moved %s to %s", source, target)
        else:
            _log.warning("cannot move %s to %s: %s", source, target, error)
    player = BackgroundPlayer(_sound_backend)  # loads while the window is built
    app.aboutToQuit.connect(player.close)
    settings = SettingsStore(paths.settings_file)
    set_language(settings.current.language)  # so a startup error is in the user's language
    try:
        window = create_main_window(paths, sound_backend=player, settings=settings)
    except Exception as exc:
        _log.exception("startup failed")
        box = QMessageBox(QMessageBox.Icon.Critical, APP_NAME, startup_error_message(exc, paths))
        box.addButton(tr("common.ok"), QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        return 1
    Appearance(app, window.settings)
    pick_language_on_first_launch(window.settings)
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
