"""The endgame training page: the downloads notice, then Rated endgames and Pure Endgames
(`ui/pure_endgames_section.py`). See SPEC.md §12.14, §8; DESIGN §16 of docs/endgames/DESIGN.md.

Endgame training needs Stockfish, Maia-3 and the full Syzygy 3-4-5 set: until all three are in
place a checklist notice leads the page ("… (2 of 3 ready)", one row per download with its state)
with *Set up engines…*, and every play button on the page is disabled. The engines are checked
in a worker thread once per run, again after the engine settings change and, while one is
missing, whenever the page is shown or the app becomes active (it may have been installed
meanwhile); the tables are counted on the UI thread whenever the page is shown, the app becomes
active or the settings change.

The Rated endgames section is a title with Statistics beside it and the two-row card of the
home screen's Rated puzzles (`ui/rated_card.py`): the user's endgame rating (provisional marked,
the RD as a tooltip) and rated-endgame streak (§5.5, once there is one) with a Normal / Hard /
Harder choice (kept for the run) and a play button,
and *Practice at a fixed rating* with a spin box and a play button. Rated endgames also need the
bundled position pool, read in the same worker: one that does not read is named in the notice
with a request to reinstall. Statistics is always available.
"""

from __future__ import annotations

import enum
import logging
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QGuiApplication, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.clock import Clock
from chess_trainer.endgames import rating as glicko
from chess_trainer.endgames.picker import MODE_OFFSETS
from chess_trainer.endgames.pool import Pool, PoolProblem, load_pool
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.status import (
    MaiaStatus,
    StockfishStatus,
    TablebaseStatus,
    check_tablebases,
)
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.pure_endgames import load_positions
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.stats import Streak, rated_streak
from chess_trainer.storage import EventStore, Mode
from chess_trainer.ui import rated_card
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.board_card import card_page
from chess_trainer.ui.formatting import streak_text
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.pure_endgames_section import PositionsSource, PureEndgamesSection
from chess_trainer.ui.rated_card import CardKeys, RatedCard, label
from chess_trainer.ui.rated_card import rating_text as rating_text
from chess_trainer.ui.settings_engines import MaiaCheck, StockfishCheck, problem_text
from chess_trainer.ui.theme import BoardTheme, board_theme, default_theme
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

_STYLE = (
    rated_card.STYLE
    + """
#problem { color: palette(text); }
#statsButton { padding: 6px 12px; }
#requirementsTitle { font-weight: 600; }
#requirementName { font-weight: 600; }
#requirementMark { font-weight: 700; color: palette(placeholder-text); }
"""
    + f"""
#requirementMark[state="met"] {{ color: {GREEN}; }}
#requirementMark[state="missing"] {{ color: {BAD}; }}
"""
)


class Requirement(enum.Enum):
    """A download the endgame page needs (§12.14), in the notice's order."""

    STOCKFISH = "stockfish"
    MAIA = "maia"
    TABLES = "tables"


REQUIREMENT_NAMES = {
    Requirement.STOCKFISH: tr_key("engines.stockfish"),
    Requirement.MAIA: tr_key("engines.maia"),
    Requirement.TABLES: tr_key("endgames.page.req_tables"),
}
MARKS = {True: "✓", False: "✗", None: "…"}
"""A requirement row's mark: met, missing, being checked."""
MARK_STATES = {True: "met", False: "missing", None: "checking"}

type TablesCheck = Callable[[str | None], TablebaseStatus]
"""`(engines.syzygy_path)` → how much of the full Syzygy set that folder holds."""


def set_property(widget: QWidget, name: str, value: str) -> None:
    """Set a style property and re-apply the style sheet if it changed."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)


CONTENT_WIDTH = 720
"""The column of sections (as wide as the home screen's)."""
SECTION_SPACING = 24
RATED_ROW_SCALE = 2
"""The rated row is this many times as tall as its content needs (it leads the page)."""
CHECK_WAIT_MS = 100
"""How long closing the window waits for a running check (it ends on its own, ≤ 30 s)."""

MODES = rated_card.MODES
KEYS = CardKeys(
    name=tr_key("endgames.page.card_title"),
    caption=tr_key("endgames.page.rating_caption"),
    rating_tip=tr_key("endgames.page.rating_tip"),
    rating_tip_provisional=tr_key("endgames.page.rating_tip_provisional"),
    mode_tips={
        Mode.NORMAL: tr_key("endgames.page.normal_tip"),
        Mode.HARD: tr_key("endgames.page.hard_tip"),
        Mode.HARDER: tr_key("endgames.page.harder_tip"),
    },
    mode_tip_params={mode: {"offset": MODE_OFFSETS[mode]} for mode in MODES},
    play=tr_key("endgames.page.play"),
    practice_title=tr_key("endgames.page.practice_title"),
    practice_hint=tr_key("endgames.page.practice_hint"),
    practice_rating_tip=tr_key("endgames.page.practice_rating_tip"),
    practice=tr_key("endgames.page.practice"),
)


class PoolSource:
    """The bundled position pool, read the first time it is asked for (from any thread) and
    then kept; a pool that does not read is a `PoolProblem`, logged once (§12.6, §12.14)."""

    def __init__(self, path: Path, load: Callable[[Path], Pool | PoolProblem] = load_pool) -> None:
        self.path = path
        self._load = load
        self._lock = threading.Lock()
        self._found: Pool | PoolProblem | None = None

    def get(self) -> Pool | PoolProblem:
        with self._lock:
            if self._found is None:
                found = self._load(self.path)
                if isinstance(found, PoolProblem):
                    _log.error("the endgame pool %s does not read: %s", found.path, found.detail)
                self._found = found
            return self._found

    @property
    def loaded(self) -> Pool | PoolProblem | None:
        """The pool if it has been read already (without reading it)."""
        with self._lock:
            return self._found


def rating_and_streak(store: EventStore, clock: Clock) -> tuple[glicko.Rating, Streak]:
    """The user's endgame rating now (§12.11) and rated-endgame streak (§5.5), from the attempt
    rows."""
    rows = store.endgame_attempts()
    return glicko.current(glicko.history(rows), clock.now().ts_ms), rated_streak(rows)


def pool_problem_text(problem: PoolProblem) -> str:
    return tr("endgames.page.pool_unavailable", detail=problem.detail)


type Checked = Pool | PoolProblem | StockfishStatus | MaiaStatus | EngineProblem


class _Checker(QObject):
    """Reads the pool and checks both engines off the UI thread."""

    pool_checked = Signal(int, object)
    stockfish_checked = Signal(int, object)
    maia_checked = Signal(int, object)
    finished = Signal()

    def __init__(
        self,
        token: int,
        wanted: tuple[str | None, str | None, int],
        pool: PoolSource,
        check_stockfish: StockfishCheck,
        check_maia: MaiaCheck,
    ) -> None:
        super().__init__()
        self._token = token
        self._wanted = wanted
        self._pool = pool
        self._check_stockfish = check_stockfish
        self._check_maia = check_maia

    @Slot()
    def run(self) -> None:
        stockfish, maia, judge_threads = self._wanted
        try:
            self.pool_checked.emit(self._token, self._guarded(self._pool.get))
            self.stockfish_checked.emit(
                self._token, self._guarded(lambda: self._check_stockfish(stockfish))
            )
            self.maia_checked.emit(
                self._token, self._guarded(lambda: self._check_maia(maia, judge_threads))
            )
        finally:
            self.finished.emit()

    @staticmethod
    def _guarded(check: Callable[[], Checked]) -> Checked:
        try:
            return check()
        except Exception as exc:  # a bug in a check must not leave the page checking
            _log.exception("checking rated endgames failed")
            return EngineProblem(ProblemKind.CRASHED, str(exc))


def _check_stockfish(path: str | None) -> StockfishStatus | EngineProblem:
    from chess_trainer.engines.status import check_stockfish

    return check_stockfish(path)


def _check_maia(path: str | None, judge_threads: int) -> MaiaStatus | EngineProblem:
    from chess_trainer.engines.status import check_maia

    return check_maia(path, judge_threads=judge_threads)


class EndgameView(QWidget):
    """The endgame page: its sections, first Rated endgames (§12.14)."""

    play_requested = Signal(object, object)
    """(`Mode`, the practice rating or `None`): open the session (§12.15)."""
    stats_requested = Signal()
    pure_requested = Signal(str)
    """The id of a Pure Endgames card to play (§12.19)."""
    engines_requested = Signal()
    """*Set up engines…*: open the settings dialog's Engines tab."""

    def __init__(
        self,
        store: EventStore,
        settings: SettingsStore,
        pool: PoolSource,
        parent: QWidget | None = None,
        *,
        clock: Clock | None = None,
        check_stockfish: StockfishCheck | None = None,
        check_maia: MaiaCheck | None = None,
        check_tables: TablesCheck | None = None,
        tablebases_dir: Path | None = None,
        positions: PositionsSource = load_positions,
        piece_sets: PieceSetScan | None = None,
    ) -> None:
        """`check_stockfish`, `check_maia` and `check_tables` replace the real checks (tests);
        `tablebases_dir` is the app's tablebase download folder (§12.13); `positions` reads the
        Pure Endgames positions; `piece_sets` the installed piece sets for the thumbnails (the
        default look without)."""
        super().__init__(parent)
        self._positions = positions
        self._piece_sets = piece_sets
        download_dir = tablebases_dir if tablebases_dir is not None else Path("tablebases")
        self._check_tables = check_tables or (lambda path: check_tablebases(path, download_dir))
        self.tables_result: TablebaseStatus | None = None
        self._store = store
        self._settings = settings
        self._pool = pool
        self._clock = clock or store.clock
        self._check_stockfish = check_stockfish or _check_stockfish
        self._check_maia = check_maia or _check_maia
        self._texts = Texts()
        self._token = 0
        self._check_thread: QThread | None = None
        self._checker: _Checker | None = None
        self._checked_for: tuple[str | None, str | None, int] | None = None
        self._closing = False
        self.pool_result: Pool | PoolProblem | None = None
        self.stockfish_result: StockfishStatus | EngineProblem | None = None
        self.maia_result: MaiaStatus | EngineProblem | None = None
        self.rating = glicko.Rating()
        self.streak = Streak()
        self._build()
        self.setStyleSheet(_STYLE)
        unsubscribe = settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self._on_application_state)
        self.refresh()

    # --- construction -------------------------------------------------------------------------

    def _build(self) -> None:
        # The Rated endgames section: title + Statistics, the notice, the card.
        self.title_label = label("title")
        self.title_label.setWordWrap(False)  # one line, so Statistics stays beside it
        self._texts.bind(self.title_label.setText, "endgames.page.title")
        self.stats_button = QPushButton()
        self.stats_button.setObjectName("statsButton")
        self.stats_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stats_button.setAutoDefault(False)
        self._texts.bind(self.stats_button.setText, "endgames.page.statistics")
        self._texts.bind(self.stats_button.setToolTip, "endgames.page.statistics_tip")
        self.stats_button.clicked.connect(self.stats_requested.emit)
        header = QHBoxLayout()
        header.addWidget(self.title_label, 1)
        header.addWidget(self.stats_button)

        # The downloads notice at the top of the page: a headline and one row per download.
        self.notice = QFrame()
        self.notice.setObjectName("notice")
        self.requirements_label = label("requirementsTitle")
        self.requirement_rows: dict[Requirement, tuple[QLabel, QLabel, QLabel]] = {}
        rows = QGridLayout()
        rows.setHorizontalSpacing(10)
        rows.setVerticalSpacing(6)
        rows.setColumnStretch(2, 1)
        for index, requirement in enumerate(Requirement):
            mark, name, state = label("requirementMark"), label("requirementName"), label("muted")
            mark.setWordWrap(False)
            name.setWordWrap(False)
            self._texts.bind(name.setText, REQUIREMENT_NAMES[requirement])
            rows.addWidget(mark, index, 0, Qt.AlignmentFlag.AlignTop)
            rows.addWidget(name, index, 1, Qt.AlignmentFlag.AlignTop)
            rows.addWidget(state, index, 2)
            self.requirement_rows[requirement] = (mark, name, state)
        self.requirements = QWidget()
        self.requirements.setLayout(rows)
        self.status_label = label("problem")
        """The pool's problem, when it does not read (rated endgames only)."""
        self.engines_button = QPushButton()
        self.engines_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.engines_button.setAutoDefault(False)
        self._texts.bind(self.engines_button.setText, "endgames.page.set_up_engines")
        self.engines_button.clicked.connect(self.engines_requested.emit)
        notice = QVBoxLayout(self.notice)
        notice.setContentsMargins(18, 14, 18, 14)
        notice.setSpacing(10)
        notice.addWidget(self.requirements_label)
        notice.addWidget(self.requirements)
        notice.addWidget(self.status_label)
        notice.addWidget(self.engines_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.card = RatedCard(KEYS)
        self.card.rated_row.installEventFilter(self)
        self.rating_label = self.card.rating_label
        self.streak_label = self.card.streak_label
        self._texts.bind(self.streak_label.setToolTip, "streak.endgame_tip")
        self.mode_buttons = self.card.mode_buttons
        self.play_button = self.card.play_button
        self.practice_spin = self.card.practice_spin
        self.practice_button = self.card.practice_button
        self.play_button.clicked.connect(self.play)
        self.practice_button.clicked.connect(self.practice)

        self.rated_section = QWidget()
        rated = QVBoxLayout(self.rated_section)
        rated.setContentsMargins(0, 0, 0, 0)
        rated.setSpacing(12)
        rated.addLayout(header)
        rated.addSpacing(4)
        rated.addWidget(self.card)

        # The page: a centred column of sections (more follow Rated endgames), scrolling.
        self.scroll_area, column = card_page()
        column_widget = column.parentWidget()
        assert column_widget is not None
        column_widget.setMaximumWidth(CONTENT_WIDTH)
        column.setSpacing(0)
        self.sections = QVBoxLayout()
        """The page's sections, top to bottom; add one with `add_section`."""
        self.sections.setSpacing(SECTION_SPACING)
        self.sections.addWidget(self.notice)
        self.sections.addWidget(self.rated_section)
        self.pure_section = PureEndgamesSection(self._positions, self._theme())
        self.pure_section.play_requested.connect(self.pure_requested)
        self.sections.addWidget(self.pure_section)
        column.addLayout(self.sections)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Keep the rated row `RATED_ROW_SCALE` times its natural height for its width."""
        row = self.card.rated_row
        if watched is row and event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            layout = row.layout()
            if layout is not None:
                natural = layout.totalHeightForWidth(row.width())
                if natural <= 0:
                    natural = layout.sizeHint().height()
                row.setMinimumHeight(RATED_ROW_SCALE * natural)
        return super().eventFilter(watched, event)

    def add_section(self, section: QWidget) -> None:
        """Add a section below the others (the page's style applies to it)."""
        self.sections.addWidget(section)

    # --- state ----------------------------------------------------------------------------------

    @property
    def mode(self) -> Mode:
        """The chosen rated mode (kept for the run)."""
        return self.card.mode

    @property
    def checking(self) -> bool:
        return self._check_thread is not None

    def requirement_met(self, requirement: Requirement) -> bool | None:
        """Whether a download is in place (`None` while it is checked)."""
        if requirement is Requirement.STOCKFISH:
            found: object = self.stockfish_result
            return None if found is None else isinstance(found, StockfishStatus)
        if requirement is Requirement.MAIA:
            found = self.maia_result
            return None if found is None else isinstance(found, MaiaStatus)
        tables = self.tables_result
        return None if tables is None else tables.complete

    @property
    def downloads_ready(self) -> bool:
        """Stockfish, Maia-3 and the full Syzygy set are in place: every play button on the
        page may be offered (§12.14)."""
        return all(self.requirement_met(r) is True for r in Requirement)

    @property
    def ready(self) -> bool:
        """The downloads are in place and the pool reads: Play and Practice are offered."""
        return self.downloads_ready and isinstance(self.pool_result, Pool)

    @property
    def engine_missing(self) -> bool:
        """Whether the last check found a problem with either engine."""
        return isinstance(self.stockfish_result, EngineProblem) or isinstance(
            self.maia_result, EngineProblem
        )

    def _wanted(self) -> tuple[str | None, str | None, int]:
        current = self._settings.current
        return current.stockfish_path, current.maia_path, current.judge_threads

    def check_tables(self) -> None:
        """Count the Syzygy files again (on the UI thread: one `stat` per file)."""
        try:
            self.tables_result = self._check_tables(self._settings.current.syzygy_path)
        except Exception:  # a broken manifest is a packaging bug: logged, tables missing
            _log.exception("checking the Syzygy tables failed")
            self.tables_result = TablebaseStatus(Path(), 0, 0)

    @Slot()
    def recount_tables(self) -> None:
        """A Syzygy download ended while the page may be showing (the settings dialog is not
        modal): count the tables again and show the result at once (§12.14)."""
        self.check_tables()
        self._show_status()

    def refresh(self) -> None:
        """Read the rating and the streak again (after an attempt, Erase data, a restore or
        merge)."""
        try:
            self.rating, self.streak = rating_and_streak(self._store, self._clock)
        except Exception:  # a damaged log must not break the page; the log says why
            _log.exception("reading the endgame rating failed")
            self.rating, self.streak = glicko.Rating(), Streak()
        self.card.show_rating(self.rating)
        self._show_streak()
        self.pure_section.set_rating(self.rating.shown)

    def _on_settings(self, _settings: Settings) -> None:
        self.pure_section.set_theme(self._theme())
        self.check_tables()
        self._show_status()
        if self._checked_for is not None and self._checked_for != self._wanted():
            if self.isVisible():
                self.check()
            else:
                self._checked_for = None  # checked again when next shown

    # --- the check ------------------------------------------------------------------------------

    def check(self) -> None:
        """Read the pool and check the engines of the current settings in a worker thread (after
        the running check, if there is one)."""
        self._token += 1
        self.stockfish_result = self.maia_result = None
        self._checked_for = self._wanted()
        self.check_tables()
        self._show_status()
        if self._check_thread is None:
            self._start_check()

    def _start_check(self) -> None:
        self._checked_for = self._wanted()
        thread = QThread(self)
        checker = _Checker(
            self._token, self._checked_for, self._pool, self._check_stockfish, self._check_maia
        )
        checker.moveToThread(thread)
        thread.started.connect(checker.run)
        checker.pool_checked.connect(self._on_pool_checked)
        checker.stockfish_checked.connect(self._on_stockfish_checked)
        checker.maia_checked.connect(self._on_maia_checked)
        checker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._on_check_thread_finished)
        self._check_thread, self._checker = thread, checker
        thread.start()

    @Slot(int, object)
    def _on_pool_checked(self, token: int, result: Pool | PoolProblem | EngineProblem) -> None:
        if isinstance(result, EngineProblem):  # the guard caught a bug
            result = PoolProblem(self._pool.path, result.detail)
        self.pool_result = result
        self._show_status()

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
        if self.maia_result is None:  # the settings changed meanwhile
            self._start_check()
        self._show_status()

    # --- display --------------------------------------------------------------------------------

    def _requirement_state(self, requirement: Requirement) -> str:
        if requirement is Requirement.TABLES:
            tables = self.tables_result
            if tables is None:
                return tr("endgames.page.req_checking")
            if tables.complete:
                return tr("endgames.page.req_tables_complete", total=tables.total)
            return tr("endgames.page.req_tables_count", present=tables.present, total=tables.total)
        found = self.stockfish_result if requirement is Requirement.STOCKFISH else self.maia_result
        if found is None:
            return tr("endgames.page.req_checking")
        if isinstance(found, EngineProblem):
            return problem_text(found, REQUIREMENT_NAMES[requirement])
        if isinstance(found, StockfishStatus):
            return tr("endgames.page.req_stockfish_found", name=found.name)
        return tr("endgames.page.req_found")

    def _show_status(self) -> None:
        pool = self.pool_result
        met = {r: self.requirement_met(r) for r in Requirement}
        checking = any(m is None for m in met.values())
        ready_count = sum(m is True for m in met.values())
        missing = not checking and ready_count < len(Requirement)
        downloads = not all(m is True for m in met.values())
        if checking:
            self.requirements_label.setText(tr("endgames.page.requirements_checking"))
        else:
            self.requirements_label.setText(
                tr("endgames.page.requirements_title", ready=ready_count, total=len(Requirement))
            )
        for requirement, (mark, _name, state) in self.requirement_rows.items():
            value = met[requirement]
            mark.setText(MARKS[value])
            set_property(mark, "state", MARK_STATES[value])
            state.setText(self._requirement_state(requirement))
        self.requirements_label.setVisible(downloads)
        self.requirements.setVisible(downloads)
        problem = isinstance(pool, PoolProblem)
        self.status_label.setText(pool_problem_text(pool) if isinstance(pool, PoolProblem) else "")
        self.status_label.setVisible(problem)
        self.notice.setVisible(downloads or problem)
        self.engines_button.setVisible(missing)
        ready = self.ready
        self.play_button.setEnabled(ready)
        self.practice_button.setEnabled(ready)
        for button in self.mode_buttons.values():
            button.setEnabled(not problem)
        self.pure_section.set_playable(self.downloads_ready)

    def retranslate(self) -> None:
        self._texts.apply()
        self._show_status()
        self._show_streak()

    def _show_streak(self) -> None:
        """The streak line under the caption, once there has been a streak (§12.14)."""
        self.card.show_streak(streak_text(self.streak) if self.streak.best > 0 else None)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._closing = False
        self.refresh()
        self.check_tables()  # a download may have finished meanwhile
        self._show_status()
        if self._checked_for is None or (
            not self.checking and (self.maia_result is None or self.engine_missing)
        ):
            # first shown, the settings changed, closed while checking, or an engine was missing
            # (it may have been installed meanwhile)
            self.check()

    def _on_application_state(self, state: Qt.ApplicationState) -> None:
        """Back in the app: an engine missing may have been installed meanwhile, tables copied
        into the folder."""
        if state != Qt.ApplicationState.ApplicationActive or not self.isVisible():
            return
        self.check_tables()
        self._show_status()
        if self.engine_missing and not self.checking:
            self.check()

    # --- actions --------------------------------------------------------------------------------

    def play(self) -> None:
        """Open the session in the chosen rated mode."""
        if self.ready:
            self.play_requested.emit(self.mode, None)

    def practice(self) -> None:
        """Open a practice session at the spin box's rating (nothing is rated)."""
        if self.ready:
            self.play_requested.emit(Mode.PRACTICE, self.card.practice_value)

    def _theme(self) -> BoardTheme:
        if self._piece_sets is None:
            return default_theme()
        return board_theme(self._settings.current, self._piece_sets)

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        """The installed piece sets changed: the thumbnails are painted again."""
        self._piece_sets = piece_sets
        self.pure_section.set_theme(self._theme())

    def shutdown(self) -> None:
        """Let a running check end on its own (it holds no resource the window needs)."""
        self._closing = True
        if self._check_thread is not None:
            stop_thread(self._check_thread, CHECK_WAIT_MS)
