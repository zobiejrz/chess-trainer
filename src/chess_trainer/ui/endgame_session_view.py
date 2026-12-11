"""The rated-endgames session view. See SPEC.md §12.15, §12.10, §8; DESIGN §9, §10, §16 of
docs/endgames/DESIGN.md.

The board (the puzzle view's `ChessBoardWidget`: premoves, arrows and highlights, the appearance
settings) and an info panel form one group, laid out like the solving view. A thin controller
over the Qt-free `endgames.attempt.Attempt`: it forwards the user's moves and buttons, records
each decided attempt through the event store and renders the attempt's state.

The engine work of a turn (`endgames.turn.SessionEngines`) runs on the view's worker thread,
which owns the engine processes; requests go there as queued signals and results come back to
slots of this view, each carrying the attempt's token: a result of an earlier attempt is
dropped. The reply is shown after at least the opponent reply delay. In the rated modes the
panel shows the rated-endgame streak (§5.5) under the mode line, read when the session starts and
after each recorded rated attempt. Leaving (back, another
page, closing the window) leaves the attempt (a completed one records its success), closes the
engines and stops the thread. An engine failure or an unreadable pool ends in an error page
(logged), never an exception.
"""

from __future__ import annotations

import logging
import random
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import (
    QElapsedTimer,
    QObject,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QKeySequence,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.analysis import from_endgame
from chess_trainer.clock import Clock
from chess_trainer.endgames import rating as glicko
from chess_trainer.endgames.attempt import HOLD_MOVES, Attempt, AttemptError, Phase, Serving
from chess_trainer.endgames.judge import MATE_SCORE, Check, Ending
from chess_trainer.endgames.picker import History, draw_seed, pick, target_rating
from chess_trainer.endgames.pool import Pool, PoolFileError, PoolProblem, Target
from chess_trainer.endgames.turn import SessionEngines, TurnRequest, TurnResult
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.stats import Streak, rated_streak
from chess_trainer.storage import AttemptError as RowError
from chess_trainer.storage import EndgameAttempt, EventStore, Mode, Outcome, Reason, StorageError
from chess_trainer.tablebase.service import Result
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.board import ChessBoardWidget, SquareMark
from chess_trainer.ui.endgame_view import PoolSource, pool_problem_text
from chess_trainer.ui.formatting import streak_text
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import AnalysisButton
from chess_trainer.ui.settings_engines import problem_text
from chess_trainer.ui.solving_view import GAP, MARGIN, PANEL_WIDTH, Tone
from chess_trainer.ui.sound import Sound, SoundService, move_sound
from chess_trainer.ui.theme import board_theme
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

THREAD_WAIT_MS = 3000
"""How long leaving waits for the worker to close the engines (each is killed after 2 s)."""

_STYLE = f"""
#panel {{ border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }}
#modeLine {{ font-size: 13px; font-weight: 600; color: palette(placeholder-text); }}
#task {{ font-size: 17px; font-weight: 600; }}
#status {{ font-size: 16px; font-weight: 600; padding: 10px; border-radius: 6px;
          background: palette(alternate-base); }}
#status[tone="good"] {{ color: #ffffff; background: {GREEN}; }}
#status[tone="bad"] {{ color: #ffffff; background: {BAD}; }}
#result {{ font-size: 15px; font-weight: 600; }}
#warning {{ color: {BAD}; }}
#errorTitle {{ font-size: 20px; font-weight: 600; }}
"""

type EngineFactory = Callable[[Settings], SessionEngines | EngineProblem]
"""Starts a session's engines with the settings at the time (blocking: run on the worker)."""

BACK_TO_PAGE = tr_key("endgames.session.back")
BACK_TO_STATS = tr_key("endgames.session.back_to_stats")
MODE_LINES = {
    Mode.NORMAL: tr_key("endgames.session.mode_normal"),
    Mode.HARD: tr_key("endgames.session.mode_hard"),
    Mode.HARDER: tr_key("endgames.session.mode_harder"),
}
REASONS = {
    Reason.CHANCE: tr_key("endgames.reason.chance"),
    Reason.MATE: tr_key("endgames.reason.mate"),
    Reason.HELD: tr_key("endgames.reason.held"),
    Reason.GAME_END: tr_key("endgames.reason.game_end"),
    Reason.MISTAKE: tr_key("endgames.reason.mistake"),
    Reason.HINT: tr_key("endgames.reason.hint"),
    Reason.STALL: tr_key("endgames.reason.stall"),
    Reason.DRAWN: tr_key("endgames.reason.drawn"),
}
OUTCOMES = {
    Outcome.SUCCESS: tr_key("endgames.outcome.success"),
    Outcome.FAILURE: tr_key("endgames.outcome.failure"),
}
TASKS = {
    (Target.WIN, chesscore.WHITE): tr_key("endgames.session.task_win_white"),
    (Target.WIN, chesscore.BLACK): tr_key("endgames.session.task_win_black"),
    (Target.DRAW, chesscore.WHITE): tr_key("endgames.session.task_draw_white"),
    (Target.DRAW, chesscore.BLACK): tr_key("endgames.session.task_draw_black"),
}
MISTAKES = {
    (Target.WIN, False): tr_key("endgames.session.mistake_win"),
    (Target.WIN, True): tr_key("endgames.session.mistake_win_score"),
    (Target.DRAW, False): tr_key("endgames.session.mistake_draw"),
    (Target.DRAW, True): tr_key("endgames.session.mistake_draw_score"),
}
ENDINGS = {
    Ending.CHECKMATE: tr_key("endgames.session.end_checkmate"),
    Ending.STALEMATE: tr_key("endgames.session.end_stalemate"),
    Ending.INSUFFICIENT_MATERIAL: tr_key("endgames.session.end_insufficient"),
    Ending.REPETITION: tr_key("endgames.session.end_repetition"),
    Ending.FIFTY_MOVES: tr_key("endgames.session.end_fifty"),
}


def format_change(change: int) -> str:
    """`+18`, `-5`, `±0`."""
    return "±0" if change == 0 else f"{change:+d}"


def format_score(check: Check) -> str | None:
    """The user's evaluation after a move as shown in a mistake's text: `+0.4`, `#-3` (moves);
    none for a tablebase verdict."""
    if check.mate is not None:
        moves = (abs(check.mate) + 1) // 2
        return f"#{moves}" if check.mate > 0 else f"#-{moves}"
    if check.tb is not None or abs(check.score) >= MATE_SCORE - 1000:
        return None
    return f"{check.score / 100:+.1f}"


def start_engines(settings: Settings, tablebases_dir: Path) -> SessionEngines | EngineProblem:
    """The session's engines with the user's executables and the judge settings (§12.5):
    Stockfish with the Syzygy folder when it holds tables, Maia-3's launcher, and the tablebase
    service on that folder. Blocking (Stockfish starts here): run it on the worker."""
    from chess_trainer.engines.maia import MAIA_EXECUTABLE, MaiaProcessLauncher
    from chess_trainer.engines.status import count_tables, find_executable, syzygy_folder
    from chess_trainer.engines.stockfish import STOCKFISH_EXECUTABLE, JudgeConfig, start_judge
    from chess_trainer.tablebase import TablebaseService

    stockfish = find_executable(settings.stockfish_path, STOCKFISH_EXECUTABLE)
    if isinstance(stockfish, EngineProblem):
        return stockfish
    maia = find_executable(settings.maia_path, MAIA_EXECUTABLE)
    if isinstance(maia, EngineProblem):
        return maia
    folder = syzygy_folder(settings.syzygy_path, tablebases_dir)
    syzygy = folder if count_tables(folder).tables else None
    config = JudgeConfig(
        settings.judge_threads, settings.judge_hash_mb, settings.judge_nodes, syzygy
    )
    judge = start_judge(str(stockfish), config)
    if isinstance(judge, EngineProblem):
        return judge
    launcher = MaiaProcessLauncher(str(maia), judge_threads=settings.judge_threads)
    tables = TablebaseService(syzygy) if syzygy is not None else None
    return SessionEngines(judge, launcher, tables)


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


@dataclass(frozen=True, slots=True)
class ResultLine:
    """A decided attempt's outcome and reason and, for a rated one, the rating after it and
    its change ("Success: chance reached · 1032 (+18)")."""

    outcome: Outcome
    reason: Reason
    rating: int | None = None
    change: int | None = None

    def text(self) -> str:
        outcome, reason = tr(OUTCOMES[self.outcome]), tr(REASONS[self.reason])
        if self.rating is None or self.change is None:
            return tr("endgames.session.result", outcome=outcome, reason=reason)
        return tr(
            "endgames.session.result_rated",
            outcome=outcome,
            reason=reason,
            rating=self.rating,
            change=format_change(self.change),
        )


class Page(StrEnum):
    PLAY = "play"
    ERROR = "error"


class ChanceMeter(QWidget):
    """The user's chance as a bar and a percentage, the threshold marked on it; "—" before the
    first reading (§12.15)."""

    HEIGHT = 22

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.chance: int | None = None
        """Permille, or None."""
        self.threshold = 85
        """Percent."""
        self.setMinimumHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        on_language_changed(self, self._update_tip)

    def set_values(self, chance: int | None, threshold: int) -> None:
        self.chance, self.threshold = chance, threshold
        self._update_tip()
        self.update()

    def text(self) -> str:
        return tr("endgames.session.no_chance") if self.chance is None else self._percent()

    def _percent(self) -> str:
        assert self.chance is not None
        return tr("endgames.session.percent", value=round(self.chance / 10))

    def _update_tip(self) -> None:
        self.setToolTip(tr("endgames.session.chance_tip", threshold=self.threshold))
        self.setAccessibleName(tr("endgames.session.chance_name", value=self.text()))

    def sizeHint(self) -> QSize:
        return QSize(240, self.HEIGHT)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        metrics = self.fontMetrics()
        text = self.text()
        text_width = metrics.horizontalAdvance(tr("endgames.session.percent", value=100)) + 8
        bar = QRectF(0.5, 4.5, max(10.0, self.width() - text_width - 1.0), self.height() - 9.0)
        trough = QColor(palette.color(QPalette.ColorRole.WindowText))
        trough.setAlphaF(0.12)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(trough)
        painter.drawRoundedRect(bar, 4, 4)
        if self.chance is not None:
            filled = QRectF(bar)
            filled.setWidth(bar.width() * max(0, min(1000, self.chance)) / 1000)
            painter.setBrush(QColor(GREEN))
            painter.drawRoundedRect(filled, 4, 4)
        x = bar.left() + bar.width() * self.threshold / 100
        pen = QPen(palette.color(QPalette.ColorRole.WindowText), 2)
        painter.setPen(pen)
        painter.drawLine(round(x), 1, round(x), self.height() - 1)
        painter.setPen(palette.color(QPalette.ColorRole.WindowText))
        painter.drawText(
            QRectF(bar.right() + 6, 0, text_width, self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )


class _Requests(QObject):
    """The view's requests to the worker (queued: the worker lives in its thread)."""

    start_attempt = Signal(int, object, object, object)
    """(token, seed, user rating, the start `TurnRequest`)."""
    turn = Signal(int, object)
    prepare = Signal(object)
    close = Signal()


class _EngineWorker(QObject):
    """Owns the session's engines on the worker thread; starts them on the first attempt."""

    done = Signal(int, object)
    """(token, a `TurnResult` or an `EngineProblem`)."""

    def __init__(self, factory: EngineFactory, settings: Settings) -> None:
        super().__init__()
        self._factory = factory
        self._settings = settings
        self._engines: SessionEngines | None = None

    def _get(self) -> SessionEngines | EngineProblem:
        if self._engines is None:
            started = self._factory(self._settings)
            if isinstance(started, EngineProblem):
                return started
            self._engines = started
        return self._engines

    @Slot(int, object, object, object)
    def start_attempt(self, token: int, seed: int, user_rating: int, request: TurnRequest) -> None:
        def run() -> TurnResult | EngineProblem:
            engines = self._get()
            if isinstance(engines, EngineProblem):
                return engines
            problem = engines.begin(seed, user_rating)
            return problem if problem is not None else engines.turn(request)

        self.done.emit(token, self._guarded(run))

    @Slot(int, object)
    def turn(self, token: int, request: TurnRequest) -> None:
        def run() -> TurnResult | EngineProblem:
            engines = self._get()
            return engines if isinstance(engines, EngineProblem) else engines.turn(request)

        self.done.emit(token, self._guarded(run))

    @Slot(object)
    def prepare(self, seed: int) -> None:
        engines = self._engines
        if engines is not None:
            self._guarded(lambda: engines.prepare(seed))

    @Slot()
    def close(self) -> None:
        try:
            if self._engines is not None:
                self._engines.close()
        except Exception:  # closing must end the thread whatever happens
            _log.exception("closing the endgame engines failed")
        finally:
            self._engines = None
            thread = self.thread()
            if thread is not None:
                thread.quit()

    @staticmethod
    def _guarded[T](run: Callable[[], T]) -> T | EngineProblem:
        try:
            return run()
        except Exception as exc:  # the engine code returns problems; this is a last guard
            _log.exception("an endgame turn failed")
            return EngineProblem(ProblemKind.CRASHED, str(exc))


class _WorkerThread(QThread):
    """The worker's thread; it keeps the worker and its request signals alive until it ends
    (a Python object dropped early would destroy the worker before it closes the engines)."""

    def __init__(self, worker: _EngineWorker, requests: _Requests, parent: QObject) -> None:
        super().__init__(parent)
        self.worker = worker
        self.requests = requests


class EndgameSessionView(QWidget):
    """Play rated-endgame positions one after another in a mode (§12.15)."""

    back_requested = Signal()
    """The user asked to leave the session (the attempt is left first)."""
    analysis_requested = Signal(object)
    """The position as presented and the moves played (an `Opened`, §15.6)."""
    engines_requested = Signal()
    """The error page's *Set up engines…*."""
    recorded = Signal()
    """An attempt was appended to the log (the endgame page's rating changed)."""

    def __init__(
        self,
        store: EventStore,
        pool: PoolSource,
        engines: EngineFactory,
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        clock: Clock | None = None,
        rng: random.Random | None = None,
        monotonic_ms: Callable[[], int] | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._pool_source = pool
        self._engine_factory = engines
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._clock = clock or store.clock
        self._rng = rng or random.Random()
        self._elapsed = QElapsedTimer()
        self._elapsed.start()
        self._monotonic_ms = monotonic_ms or self._elapsed.elapsed
        self._texts = Texts()
        self._pool: Pool | None = None
        self._mode = Mode.NORMAL
        """The mode of the positions Next serves (`retry` for a retry opened from the
        statistics, whose Next returns there)."""
        self._practice_rating: int | None = None
        self.attempt: Attempt | None = None
        self._token = 0
        self._next_seed: int | None = None
        self._prepared = False
        """The warm spare was asked for during the current attempt."""
        self._last_after: Check | None = None
        self._hint_level = 0
        self._result: ResultLine | None = None
        """The latest decided attempt's result line (key, parameters)."""
        self._result_is_current = False
        self._streak: Streak | None = None
        """The rated-endgame streak in a rated session; `None` in practice and retry."""
        self._error: tuple[str, dict[str, object]] = ("", {})
        self._error_engines = False
        self._after_animation: Callable[[], None] | None = None
        self._requested = QElapsedTimer()
        self._thread: _WorkerThread | None = None
        self._requests: _Requests | None = None
        """The current worker's request signals."""
        self._stale = False

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets))
        self.board.set_interactive(False)
        self.board.move_made.connect(self._on_user_move)
        self.board.animation_finished.connect(self._on_animation_finished)
        self._build_panel()
        self.board.setParent(self)
        self.panel.setParent(self)
        self.setStyleSheet(_STYLE)
        self.apply_settings(settings.current)
        unsubscribe = settings.subscribe(self.apply_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    # --- construction -------------------------------------------------------------------------

    def _button(self, key: str, slot: Callable[[], None], *, primary: bool = False) -> QPushButton:
        button = QPushButton()
        self._texts.bind(button.setText, key)
        if primary:
            button.setObjectName("primaryButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    def _back_button(self, key: str) -> BackButton:
        button = BackButton(BackLabel(key), name="")
        button.clicked.connect(self.leave)
        return button

    def _build_panel(self) -> None:
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        self.back_button = self._back_button(BACK_TO_PAGE)
        self.analysis_button = AnalysisButton()
        self.analysis_button.clicked.connect(self._request_analysis)
        header = QHBoxLayout()
        header.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        header.addStretch(1)
        header.addWidget(self.analysis_button)
        self.mode_label = _label(name="modeLine")
        self.streak_label = _label(name="muted")
        self._texts.bind(self.streak_label.setToolTip, tr_key("streak.endgame_tip"))
        self.task_label = _label(name="task")
        self.rating_label = _label(name="muted")
        self.chance_caption = _label(name="muted")
        self._texts.bind(self.chance_caption.setText, tr_key("endgames.session.chance"))
        self.chance_meter = ChanceMeter()
        self.held_label = _label()
        self.stall_label = _label(name="warning")
        self.status_label = _label(name="status")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_label = _label(name="result")
        self.hint_button = self._button(tr_key("endgames.session.hint"), self.show_hint)
        self._texts.bind(self.hint_button.setToolTip, tr_key("endgames.session.hint_tip"))
        self.take_back_button = self._button(tr_key("endgames.session.take_back"), self.take_back)
        self.next_button = self._button(
            tr_key("endgames.session.next"), self.next_position, primary=True
        )
        self.next_button.setShortcut(QKeySequence(Qt.Key.Key_Return))
        self.retry_button = self._button(tr_key("endgames.session.retry"), self.retry)

        play = QWidget()
        play_layout = QVBoxLayout(play)
        play_layout.setContentsMargins(0, 0, 0, 0)
        play_layout.setSpacing(6)
        play_layout.addLayout(header)
        play_layout.addSpacing(4)
        for widget in (self.mode_label, self.streak_label, self.task_label, self.rating_label):
            play_layout.addWidget(widget)
        play_layout.addSpacing(10)
        play_layout.addWidget(self.chance_caption)
        play_layout.addWidget(self.chance_meter)
        play_layout.addWidget(self.held_label)
        play_layout.addWidget(self.stall_label)
        play_layout.addSpacing(10)
        play_layout.addWidget(self.status_label)
        play_layout.addWidget(self.result_label)
        play_layout.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.hint_button)
        buttons.addWidget(self.take_back_button)
        play_layout.addLayout(buttons)
        play_layout.addWidget(self.next_button)
        play_layout.addWidget(self.retry_button)

        self.error_title = _label(name="errorTitle")
        self._texts.bind(self.error_title.setText, tr_key("endgames.session.error_title"))
        self.error_text = _label()
        self.error_engines_button = self._button(
            tr_key("endgames.page.set_up_engines"), self.engines_requested.emit
        )
        self.error_back_button = self._back_button(BACK_TO_PAGE)
        error = QWidget()
        error_layout = QVBoxLayout(error)
        error_layout.setContentsMargins(0, 0, 0, 0)
        error_layout.setSpacing(8)
        error_layout.addWidget(self.error_title)
        error_layout.addWidget(self.error_text)
        error_layout.addStretch(1)
        error_layout.addWidget(self.error_engines_button)
        error_layout.addWidget(self.error_back_button)

        self.pages = QStackedWidget()
        for page in (play, error):
            self.pages.addWidget(page)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.addWidget(self.pages)
        self._render()

    # --- geometry (as in the solving view) ----------------------------------------------------

    def group_rects(self) -> tuple[QRect, QRect]:
        panel_min = self.panel.minimumSizeHint().height()
        width = self.width() - 2 * MARGIN - GAP - PANEL_WIDTH
        height = self.height() - 2 * MARGIN
        side = max(self.board.minimumWidth(), min(width, height))
        left = max(MARGIN, (self.width() - side - GAP - PANEL_WIDTH) // 2)
        top = max(MARGIN, (self.height() - side) // 2)
        panel_height = max(side, min(panel_min, height))
        panel_top = max(MARGIN, top - (panel_height - side) // 2)
        return (
            QRect(left, top, side, side),
            QRect(left + side + GAP, panel_top, PANEL_WIDTH, panel_height),
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        board, panel = self.group_rects()
        self.board.setGeometry(board)
        self.panel.setGeometry(panel)
        super().resizeEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(1100, 700)

    def minimumSizeHint(self) -> QSize:
        panel = self.panel.minimumSizeHint().height()
        side = self.board.minimumWidth()
        return QSize(2 * MARGIN + side + GAP + PANEL_WIDTH, 2 * MARGIN + max(side, panel))

    # --- starting -----------------------------------------------------------------------------

    @property
    def mode(self) -> Mode:
        return self._mode

    def set_back(self, *, from_stats: bool) -> None:
        """Name where back returns: the endgame page, or the statistics for a replay."""
        key = BACK_TO_STATS if from_stats else BACK_TO_PAGE
        for button in (self.back_button, self.error_back_button):
            button.set_label(BackLabel(key))

    def start(self, mode: Mode, rating: int | None = None) -> None:
        """Play positions in `mode` (`practice`: at `rating`), beginning with the next one."""
        self.shutdown()
        self._mode, self._practice_rating = mode, rating
        self._result = None
        self._streak = self._read_streak() if mode.rated else None
        self._next_seed = None
        if self._load_pool() is not None:
            self._serve_next()

    def start_retry(self, row: EndgameAttempt) -> None:
        """Replay a recorded attempt (the statistics' Retry, §12.16): its position, orientation
        and seed, mode `retry`; Next and Back return to the statistics."""
        self.shutdown()
        self._mode, self._practice_rating = Mode.RETRY, None
        self._result = None
        self._streak = None
        self._next_seed = None
        pool = self._load_pool()
        if pool is None:
            return
        try:
            serving = Serving.retry_of(pool, row, self._settings.current.endgame_threshold)
        except PoolFileError as exc:
            self._fail(tr_key("endgames.session.error_position"), str(exc))
            return
        if serving is None:
            self._fail(tr_key("endgames.session.error_gone"), "")
            return
        self._begin(serving)

    def _read_streak(self) -> Streak:
        """The rated-endgame streak from the log (none shown when it does not read)."""
        try:
            return rated_streak(self._store.endgame_attempts())
        except sqlite3.Error, StorageError, RowError:
            _log.exception("reading the endgame streak failed")
            return Streak()

    def _load_pool(self) -> Pool | None:
        found = self._pool_source.get()
        if isinstance(found, PoolProblem):
            self._fail_with(pool_problem_text(found))
            return None
        self._pool = found
        return found

    def _serve_next(self) -> None:
        """A new position in the session's mode (§12.12)."""
        pool = self._pool
        assert pool is not None
        settings = self._settings.current
        try:
            rows = self._store.endgame_attempts()
        except (sqlite3.Error, StorageError) as exc:
            _log.exception("reading the endgame attempts failed")
            self._fail(tr_key("endgames.session.error_store"), str(exc))
            return
        if self._mode is Mode.PRACTICE and self._practice_rating is not None:
            user_rating = target = self._practice_rating
        else:
            mode = self._mode if self._mode.rated else Mode.NORMAL
            rating = glicko.current(glicko.history(rows), self._clock.now().ts_ms)
            user_rating = rating.serving
            target = target_rating(mode, user_rating)
        history = History.of(rows, settings.rollover_hour)
        today = self._clock.now().local_day(settings.rollover_hour)
        seed, self._next_seed = self._next_seed, None
        chosen = pick(pool, history, target, self._rng, today=today, seed=seed)
        if chosen is None:
            self._fail(tr_key("endgames.session.error_empty"), "")
            return
        try:
            serving = Serving.from_pool(
                pool,
                chosen.index,
                orientation=chosen.orientation,
                seed=chosen.seed,
                mode=self._mode,
                user_rating=user_rating,
                threshold=settings.endgame_threshold,
            )
        except PoolFileError as exc:
            _log.error("endgame pool record %d is invalid: %s", chosen.index, exc)
            self._fail(tr_key("endgames.session.error_position"), str(exc))
            return
        self._begin(serving)

    def _begin(self, serving: Serving) -> None:
        """Show `serving` and start its attempt: the start check (and the opponent's move, when
        it moves first) runs on the worker."""
        self._cancel_pending()
        self._result_is_current = False
        self._last_after = None
        self._hint_level = 0
        self._prepared = False
        attempt = self.attempt = Attempt(serving, self._monotonic_ms)
        self.board.set_board(attempt.board, orientation=serving.user_color)
        self.board.set_interactive(False)
        self.pages.setCurrentIndex(self._page_index(Page.PLAY))
        request = attempt.start()
        self._requested.start()
        requests = self._ensure_worker()
        requests.start_attempt.emit(self._token, serving.seed, serving.user_rating, request)
        self._update_premoves()
        self._render()

    def _ensure_worker(self) -> _Requests:
        """The worker's request signals; the worker and its thread start on first use."""
        if self._requests is not None:
            return self._requests
        worker = _EngineWorker(self._engine_factory, self._settings.current)
        requests = _Requests(self)
        thread = _WorkerThread(worker, requests, self)
        worker.moveToThread(thread)
        thread.finished.connect(worker.deleteLater)  # freed in its thread as the thread ends
        requests.start_attempt.connect(worker.start_attempt)
        requests.turn.connect(worker.turn)
        requests.prepare.connect(worker.prepare)
        requests.close.connect(worker.close)
        worker.done.connect(self._on_turn_done)
        self._thread, self._requests = thread, requests
        thread.start()
        return requests

    # --- the user's moves ---------------------------------------------------------------------

    def _on_user_move(self, move: chesscore.Move) -> None:
        attempt = self.attempt
        if attempt is None or attempt.phase is not Phase.USER_TO_MOVE:
            return
        before = attempt.board
        was_decided = attempt.decision is not None
        try:
            request = attempt.play(move)
        except AttemptError as exc:  # the board offered a move the attempt refuses: a bug
            _log.error("endgame move refused: %s", exc)
            self.board.set_board(attempt.board, orientation=attempt.user_color)
            return
        self._sounds.play(move_sound(before, move))
        self._hint_level = 0
        self.board.clear_annotations()
        self.board.clear_marks()
        self.board.set_interactive(False)
        if request is None:  # the move ended the game
            if not was_decided:
                self._decided()
            self._prepare_next()
            self._render()
            return
        self._requested.start()
        self._ensure_worker().turn.emit(self._token, request)
        self._update_premoves()
        self._render()

    # --- the worker's results -----------------------------------------------------------------

    @Slot(int, object)
    def _on_turn_done(self, token: int, result: TurnResult | EngineProblem) -> None:
        if token != self._token or self.attempt is None:
            return  # an attempt that is gone
        if isinstance(result, EngineProblem):
            self._engine_failed(result)
            return
        delay = 0
        if result.reply is not None:
            delay = max(
                0, self._settings.current.opponent_reply_delay_ms - self._requested.elapsed()
            )
        QTimer.singleShot(delay, self, lambda: self._after_delay(token, result))

    def _after_delay(self, token: int, result: TurnResult) -> None:
        if token != self._token or self.attempt is None:
            return
        self._when_board_idle(lambda: self._apply(token, result))

    def _apply(self, token: int, result: TurnResult) -> None:
        attempt = self.attempt
        if token != self._token or attempt is None:
            return
        was_decided = attempt.decision is not None
        before = attempt.board
        try:
            attempt.apply(result)
        except AttemptError as exc:  # a stale turn (a take-back meanwhile): dropped
            _log.info("endgame turn dropped: %s", exc)
            return
        self._last_after = result.after_move
        if attempt.last_move_mistake and before.move_stack:
            self.board.set_mark(before.peek().to_square, SquareMark.WRONG)
            self._sounds.play(Sound.WRONG)
        if result.reply is not None:
            self._sounds.play(move_sound(before, result.reply.move))
            self.board.play_move(result.reply.move)
        if attempt.decision is not None and not was_decided:
            self._decided()
        self._your_move()

    def _your_move(self) -> None:
        attempt = self.attempt
        if attempt is None:
            return
        self._prepare_next()
        self._render()
        if attempt.phase is Phase.USER_TO_MOVE:
            self.board.set_interactive(True)
            self._when_board_idle(self._play_premove)
        else:
            self.board.set_interactive(False)
        self._update_premoves()

    def _play_premove(self) -> None:
        attempt = self.attempt
        if attempt is not None and attempt.phase is Phase.USER_TO_MOVE:
            self.board.execute_premove()  # may be judged at once

    # --- decisions and records ----------------------------------------------------------------

    def _decided(self) -> None:
        """The outcome is decided: record it and sound it."""
        attempt = self.attempt
        assert attempt is not None and attempt.decision is not None
        self._record()
        self._sounds.play(Sound.SOLVED if attempt.decision.success else Sound.WRONG)

    def _prepare_next(self) -> None:
        """Once the attempt is complete or decided, start the next attempt's Maia process in
        the background with the next position's seed (the warm spare, DESIGN §5.1)."""
        attempt = self.attempt
        if attempt is None or self._prepared or self._mode is Mode.RETRY:
            return
        if attempt.decision is None and attempt.completed is None:
            return
        if self._next_seed is None:
            self._next_seed = draw_seed(self._rng)
        self._prepared = True
        if self._requests is not None:
            self._requests.prepare.emit(self._next_seed)

    def _record(self) -> None:
        """Append the attempt's row when it has one to hand out (once, after the decision)."""
        attempt = self.attempt
        row = attempt.record() if attempt is not None else None
        if attempt is None or row is None:
            return
        try:
            self._store.record_endgame_attempt(row)
            rows = self._store.endgame_attempts() if row.mode.rated else None
            points = () if rows is None else glicko.history(rows)
            if rows is not None:
                self._streak = rated_streak(rows)
        except (sqlite3.Error, StorageError, RowError) as exc:
            _log.exception("recording an endgame attempt failed")
            self._fail(tr_key("endgames.session.error_store"), str(exc))
            return
        decision = attempt.decision
        assert decision is not None
        last = points[-1] if points else None
        self._result = ResultLine(
            decision.outcome,
            decision.reason,
            None if last is None else last.rating.shown,
            None if last is None else last.rating.shown - last.before.shown,
        )
        self._result_is_current = True
        self.recorded.emit()

    # --- the buttons --------------------------------------------------------------------------

    def show_hint(self) -> None:
        """Level 1 highlights the piece of the judge's best move, level 2 draws the move; before
        the decision the first hint fails the attempt (§12.10)."""
        attempt = self.attempt
        if attempt is None or self._hint_level >= 2:
            return
        was_decided = attempt.decision is not None
        best = attempt.hint()
        if best is None:
            return
        self._hint_level += 1
        annotations = self.board.annotations()
        annotations.clear()
        annotations.toggle_highlight(best.from_square, AnnotationColor.YELLOW)
        if self._hint_level == 2:
            annotations.toggle_arrow(best.from_square, best.to_square, AnnotationColor.BLUE)
        self.board.update()
        if attempt.decision is not None and not was_decided:
            self._decided()
        self._prepare_next()
        self._render()

    def take_back(self) -> None:
        """After a failure: take back the user's last move and the reply before it."""
        attempt = self.attempt
        if attempt is None or not attempt.take_back():
            return
        self._last_after = None
        self._hint_level = 0
        self.board.set_board(attempt.board, orientation=attempt.user_color)
        self._your_move()

    def next_position(self) -> None:
        """Next: decides a completed attempt's success, then serves a new position (a retry
        opened from the statistics returns there)."""
        attempt = self.attempt
        if attempt is None or not attempt.can_next:
            return
        was_decided = attempt.decision is not None
        attempt.next()
        if not was_decided:
            self._record()
        if self._mode is Mode.RETRY:
            self.leave()
            return
        self._result_is_current = False
        if self._pool is not None:
            self._serve_next()

    def retry(self) -> None:
        """Retry this position: the same position, orientation and seed, mode `retry`."""
        attempt = self.attempt
        if attempt is None:
            return
        attempt.leave()
        self._record()
        self._begin(attempt.serving.retry(self._settings.current.endgame_threshold))

    def leave(self) -> None:
        """Back: leave the attempt (a completed one records its success) and the session."""
        self.shutdown()
        self.back_requested.emit()

    def _request_analysis(self) -> None:
        """The position as presented and the moves played in it (§15.6)."""
        attempt, pool = self.attempt, self._pool
        if attempt is None or pool is None:
            return
        serving = attempt.serving
        game_id = ""
        index = pool.index_of(serving.position_id)
        try:
            game_id = pool.position(index).game_id if index is not None else ""
        except PoolFileError:
            _log.warning("endgame pool record %s is invalid", index)
        played = attempt.board.move_stack
        name = tr("endgames.session.analysis_name", rating=serving.position_rating)
        self.analysis_requested.emit(
            from_endgame(serving.board, played, serving.user_color, game_id, name)
        )

    # --- failures and leaving -----------------------------------------------------------------

    def _engine_failed(self, problem: EngineProblem) -> None:
        """An engine failed mid-attempt: the attempt ends unrecorded (§12.15)."""
        _log.error("endgame engines failed: %s: %s", problem.kind.value, problem.detail)
        if self.attempt is not None:
            self.attempt.abandon()
        self._stop_worker()
        engine = (
            tr_key("engines.maia")
            if problem.kind in (ProblemKind.MODEL_NOT_CACHED, ProblemKind.WRONG_MODEL)
            else tr_key("endgames.session.an_engine")
        )
        self._error_engines = True
        self._fail_with(problem_text(problem, engine))

    def _fail(self, key: str, detail: str) -> None:
        self._error_engines = False
        self._fail_with(tr(key, detail=detail))

    def _fail_with(self, text: str) -> None:
        self._cancel_pending()
        self.board.set_interactive(False)
        self.board.set_premove_color(None)
        self._error = (text, {})
        self.pages.setCurrentIndex(self._page_index(Page.ERROR))
        self._render()

    def shutdown(self) -> None:
        """Leave the attempt on the board (a completed one records its success), close the
        engines and stop the worker thread; a pending turn's result is discarded."""
        attempt = self.attempt
        if attempt is not None:
            attempt.leave()
            self._record()
        self._cancel_pending()
        self._stop_worker()
        self.attempt = None
        self._error_engines = False
        self.board.set_interactive(False)
        self.board.set_premove_color(None)

    def _stop_worker(self) -> None:
        thread, requests = self._thread, self._requests
        self._thread = self._requests = None
        if thread is None or requests is None:
            return
        requests.close.emit()  # closes the engines, then ends the thread
        if stop_thread(thread, THREAD_WAIT_MS):  # ended: free it, or each session leaves one
            requests.deleteLater()
            thread.deleteLater()

    def _cancel_pending(self) -> None:
        self._token += 1  # results still being computed are dropped
        self._after_animation = None

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    # --- display ------------------------------------------------------------------------------

    @staticmethod
    def _page_index(page: Page) -> int:
        return list(Page).index(page)

    def apply_settings(self, settings: Settings) -> None:
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_show_legal_moves(settings.show_legal_moves)
        self.board.set_highlight_last_move(settings.highlight_last_move)
        self._update_premoves()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.board.set_theme(board_theme(self._settings.current, piece_sets))

    def _update_premoves(self) -> None:
        """Premoves for the user while the opponent thinks (§7 rule 3a)."""
        attempt = self.attempt
        playing = attempt is not None and attempt.phase in (Phase.THINKING, Phase.USER_TO_MOVE)
        if attempt is None or not playing or not self._settings.current.premoves:
            self.board.set_premove_color(None)
        else:
            self.board.set_premove_color(attempt.user_color)

    def _set_status(self, text: str, tone: Tone) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))
        if self.status_label.property("tone") != tone.value:
            self.status_label.setProperty("tone", tone.value)
            style = self.status_label.style()
            style.unpolish(self.status_label)
            style.polish(self.status_label)

    def retranslate(self) -> None:
        self._texts.apply()
        self.back_button.retranslate()
        self.error_back_button.retranslate()
        self._stale = not self.isVisible()
        if not self._stale:
            self._render()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self._stale = False
            self._render()

    def _mode_text(self, serving: Serving) -> str:
        if serving.mode is Mode.PRACTICE:
            return tr("endgames.session.mode_practice", rating=serving.user_rating)
        if serving.mode is Mode.RETRY:
            return tr("endgames.session.mode_retry")
        return tr(MODE_LINES[serving.mode])

    @staticmethod
    def _task_text(serving: Serving) -> str:
        return tr(TASKS[serving.target, serving.user_color])

    def _status(self, attempt: Attempt) -> tuple[str, Tone]:
        """The status line (§12.15)."""
        end = attempt.game_end
        if attempt.phase in (Phase.STARTING, Phase.THINKING):
            return tr("endgames.session.thinking"), Tone.NEUTRAL
        if end is not None:
            good = end.result is Result.WIN or (
                attempt.target is Target.DRAW and end.result is Result.DRAW
            )
            return tr(ENDINGS[end.ending]), Tone.GOOD if good else Tone.BAD
        if attempt.last_move_mistake:
            score = format_score(self._last_after) if self._last_after is not None else None
            return tr(MISTAKES[attempt.target, score is not None], score=score), Tone.BAD
        decision = attempt.decision
        if decision is not None and not decision.success:
            return tr("endgames.session.failed"), Tone.BAD
        if decision is None and attempt.completed is not None:
            return tr("endgames.session.complete"), Tone.GOOD
        return tr("endgames.session.your_move"), Tone.NEUTRAL

    def _render(self) -> None:
        """Every text that depends on the attempt, from its current state."""
        attempt = self.attempt
        text, _params = self._error
        self.error_text.setText(text)
        self.error_engines_button.setVisible(self._error_engines)
        if attempt is None:
            for button in (self.hint_button, self.take_back_button, self.next_button):
                button.setEnabled(False)
            self.retry_button.setEnabled(False)
            self.analysis_button.setEnabled(False)
            return
        serving = attempt.serving
        self.mode_label.setText(self._mode_text(serving))
        streak = self._streak
        self.streak_label.setText("" if streak is None else streak_text(streak))
        self.streak_label.setVisible(streak is not None)
        self.task_label.setText(self._task_text(serving))
        self.rating_label.setText(
            tr("endgames.session.position_rating", rating=serving.position_rating)
        )
        self.chance_meter.set_values(attempt.chance, serving.threshold)
        draw = serving.target is Target.DRAW
        self.held_label.setVisible(draw)
        if draw:
            self.held_label.setText(
                tr("endgames.session.held", held=attempt.held, total=HOLD_MOVES)
            )
        self.stall_label.setVisible(attempt.stall_warning)
        if attempt.stall_warning:
            self.stall_label.setText(
                tr("endgames.session.stall_warning", moves=attempt.moves_without_progress)
            )
        status, tone = self._status(attempt)
        self._set_status(status, tone)
        result = self._result
        if result is None:
            self.result_label.setText("")
        else:
            line = result.text()
            if not self._result_is_current:
                line = tr("endgames.session.previous", result=line)
            self.result_label.setText(line)
        self.result_label.setVisible(result is not None)
        user_turn = attempt.phase is Phase.USER_TO_MOVE
        best = attempt.check.best if attempt.check is not None else None
        self.hint_button.setEnabled(user_turn and best is not None and self._hint_level < 2)
        self.take_back_button.setVisible(attempt.failed)
        self.take_back_button.setEnabled(attempt.can_take_back)
        self.next_button.setEnabled(attempt.can_next)
        self.retry_button.setEnabled(True)
        self.analysis_button.setEnabled(True)

    # --- board animation ----------------------------------------------------------------------

    def _when_board_idle(self, action: Callable[[], None]) -> None:
        if self.board.is_animating():
            self._after_animation = action
        else:
            action()

    def _on_animation_finished(self) -> None:
        action, self._after_animation = self._after_animation, None
        if action is not None:
            action()
