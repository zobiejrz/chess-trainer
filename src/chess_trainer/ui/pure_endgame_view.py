"""Playing a Pure Endgames card. See SPEC.md §12.19, §8.

The board (the puzzle view's `ChessBoardWidget`) and an info panel, laid out like the solving
view. A thin controller over the Qt-free `pure_endgames.play.Attempt`: it forwards the user's
moves and buttons and renders the attempt. Nothing is recorded: the panel's streak (positions
solved in a row without a mistake or a hint) lives in memory, from when the card was opened; a
mistake, a hint or a failed attempt breaks it, a position left unfinished does neither.

The Syzygy tables (the app's `TablebaseService`) are probed on the view's worker thread, which
opens them on the first position; requests go there as queued signals and results come back to
slots of this view with the attempt's token, so a result for an earlier attempt is dropped. The
worker hands back the user's options with every position, so a move is judged at once: a
mistake is shown and taken back as a wrong puzzle move (§7 rule 5), a sound move gets the
"correct" mark and the opponent's reply after at least the reply delay. While the opponent
thinks the user can premove (§7 rule 3a); the premove is played once the reply has landed.
After a success the next position follows by itself as the panel's autoplay says (§7 rule 6:
"On success" only after a success without a mistake or a hint, the endgames' own setting); a
failed attempt (no move keeps the win: a draw) waits for Retry or Next position. Leaving
stops the thread. A position the tables cannot judge ends in a message (logged).

Move navigation (§7.2) as on the puzzle page: four arrow buttons step through the moves played
(a `MoveHistory`); away from the live position the board takes no moves and no premoves, and the
opponent's reply first returns the board there. Hint: the first click highlights the piece of
the best move, the second adds the move as an arrow; nothing is recorded, but it breaks the
streak. The "?" button opens the card's help window (`ui/pure_endgame_help.py`), the analysis
button the position and the moves played on the analysis board (§15.6).
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QRect, QSize, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent, QKeySequence, QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.analysis import from_line
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.pure_endgames import Card, Position, PureEndgames, PureEndgamesError, Task
from chess_trainer.pure_endgames.play import (
    HOLD_MOVES,
    Attempt,
    AttemptError,
    Ending,
    Failure,
    Mistake,
    Phase,
    Tables,
    TablesError,
    TurnResult,
    prepare,
    turn,
)
from chess_trainer.settings import AutoplayKind, Settings, SettingsStore
from chess_trainer.solving.navigation import MoveHistory
from chess_trainer.stats import Streak
from chess_trainer.tablebase.service import MoveEval
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.autoplay import AutoplayBox
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.board import ChessBoardWidget, SquareMark
from chess_trainer.ui.formatting import streak_text
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import AnalysisButton, HelpButton, NavButton, NavIcon
from chess_trainer.ui.pure_endgame_help import HelpViewer, qt_help_viewer
from chess_trainer.ui.pure_endgames_section import PositionsSource, card_name
from chess_trainer.ui.solving_view import GAP, MARGIN, PANEL_WIDTH, Tone
from chess_trainer.ui.sound import Sound, SoundService, move_sound
from chess_trainer.ui.theme import board_theme
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

THREAD_WAIT_MS = 3000
"""How long leaving waits for the worker (a probe in progress finishes first)."""

_STYLE = f"""
#panel {{ border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }}
#cardName {{ font-size: 13px; font-weight: 600; color: palette(placeholder-text); }}
#task {{ font-size: 17px; font-weight: 600; }}
#status {{ font-size: 16px; font-weight: 600; padding: 10px; border-radius: 6px;
          background: palette(alternate-base); }}
#status[tone="good"] {{ color: #ffffff; background: {GREEN}; }}
#status[tone="bad"] {{ color: #ffffff; background: {BAD}; }}
"""

type TablesFactory = Callable[[Settings], Tables | str]
"""Opens the user's Syzygy tables with the settings at the time, or says why it cannot (run on
the worker)."""

TASKS = {
    (Task.WIN, chesscore.WHITE): tr_key("pure_endgames.session.task_win_white"),
    (Task.WIN, chesscore.BLACK): tr_key("pure_endgames.session.task_win_black"),
    (Task.DRAW, chesscore.WHITE): tr_key("pure_endgames.session.task_draw_white"),
    (Task.DRAW, chesscore.BLACK): tr_key("pure_endgames.session.task_draw_black"),
}
ENDINGS = {
    Ending.CHECKMATE: tr_key("pure_endgames.session.end_checkmate"),
    Ending.PROMOTED: tr_key("pure_endgames.session.end_promoted"),
    Ending.HELD: tr_key("pure_endgames.session.end_held"),
    Ending.DRAWN: tr_key("pure_endgames.session.end_drawn"),
}
FAILURES = {
    Failure.REPETITION: tr_key("pure_endgames.session.failed_repetition"),
    Failure.FIFTY_MOVES: tr_key("pure_endgames.session.failed_fifty_moves"),
    Failure.NO_WIN: tr_key("pure_endgames.session.failed_no_win"),
}
MISTAKES = {
    Mistake.LOST_WIN: tr_key("pure_endgames.session.mistake_lost_win"),
    Mistake.STALEMATE: tr_key("pure_endgames.session.mistake_stalemate"),
    Mistake.FIFTY_MOVES: tr_key("pure_endgames.session.mistake_fifty_moves"),
    Mistake.REPETITION: tr_key("pure_endgames.session.mistake_repetition"),
    Mistake.LOSING: tr_key("pure_endgames.session.mistake_losing"),
}


def open_tables(settings: Settings, tablebases_dir: Path) -> Tables | str:
    """The Syzygy folder of the settings (§12.5) as a `TablebaseService`, or why it does not
    open."""
    from chess_trainer.engines.status import syzygy_folder
    from chess_trainer.tablebase.service import TablebaseService

    folder = syzygy_folder(settings.syzygy_path, tablebases_dir)
    try:
        return TablebaseService(folder)
    except OSError as exc:
        return str(exc)


class _Requests(QObject):
    """The view's requests to the worker (queued: the worker lives in its thread)."""

    prepare = Signal(int, object)
    """(token, the starting board)."""
    turn = Signal(int, object, object)
    """(token, the board after the user's move, a seed)."""
    close = Signal()


class _TablesWorker(QObject):
    """Owns the tables on the worker thread; opens them on the first request."""

    prepared = Signal(int, object)
    """(token, the user's options or why the tables cannot judge, as text)."""
    turned = Signal(int, object)
    """(token, a `TurnResult` or why the tables cannot judge, as text)."""

    def __init__(self, factory: TablesFactory, settings: Settings) -> None:
        super().__init__()
        self._factory = factory
        self._settings = settings
        self._tables: Tables | None = None

    def _get(self) -> Tables:
        if self._tables is None:
            opened = self._factory(self._settings)
            if isinstance(opened, str):
                raise TablesError(opened)
            self._tables = opened
        return self._tables

    @Slot(int, object)
    def prepare(self, token: int, board: chesscore.Board) -> None:
        self.prepared.emit(token, self._guarded(lambda: prepare(self._get(), board)))

    @Slot(int, object, object)
    def turn(self, token: int, board: chesscore.Board, seed: int) -> None:
        rng = random.Random(seed)
        self.turned.emit(token, self._guarded(lambda: turn(self._get(), board, rng)))

    @Slot()
    def close(self) -> None:
        try:
            close = getattr(self._tables, "close", None)
            if close is not None:
                close()
        except Exception:  # closing must end the thread whatever happens
            _log.exception("closing the tables failed")
        finally:
            self._tables = None
            thread = self.thread()
            if thread is not None:
                thread.quit()

    @staticmethod
    def _guarded[T](run: Callable[[], T]) -> T | str:
        try:
            return run()
        except TablesError as exc:
            _log.error("the tables cannot judge a pure endgame: %s", exc)
            return str(exc)
        except Exception as exc:  # a last guard: the view shows a message, never a traceback
            _log.exception("a pure endgame probe failed")
            return str(exc)


class _WorkerThread(QThread):
    """The worker's thread; it keeps the worker and its request signals alive until it ends."""

    def __init__(self, worker: _TablesWorker, requests: _Requests, parent: QObject) -> None:
        super().__init__(parent)
        self.worker = worker
        self.requests = requests


def _label(name: str | None = None) -> QLabel:
    label = QLabel()
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


class PureEndgameView(QWidget):
    """Play one card's positions, one after another (§12.19)."""

    back_requested = Signal()
    analysis_requested = Signal(object)
    """The position as served and the moves played (an `Opened`, §15.6)."""

    def __init__(
        self,
        positions: PositionsSource,
        tables: TablesFactory,
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        rng: random.Random | None = None,
        help_viewer: HelpViewer | None = None,
    ) -> None:
        """`tables` opens the Syzygy tables; `help_viewer` replaces the modal help window
        (tests)."""
        super().__init__(parent)
        self._positions_source = positions
        self._tables_factory = tables
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._rng = rng or random.Random()
        self._texts = Texts()
        self.card: Card | None = None
        self.attempt: Attempt | None = None
        self._first_options: tuple[MoveEval, ...] | None = None
        """The current position's first options (Retry reuses them)."""
        self._error: str | None = None
        self._token = 0
        self._thread: _WorkerThread | None = None
        self._requests: _Requests | None = None
        self._after_animation: Callable[[], None] | None = None
        self._help_viewer = help_viewer or qt_help_viewer(self)
        self._history: MoveHistory | None = None
        """The moves on the board from the position's start (§7.2)."""
        self._live_interactive = False
        """Whether the board takes moves at the live position."""
        self._hint_level = 0
        self._correct = False
        """The user's last move stood and the reply is pending ("Correct")."""
        self._navigated_solved = False
        """The user navigated after the success: no auto-advance (§7.2 rule 5)."""
        self._autoplay_due = False
        """The position is won or held and only autoplay decides whether the next one follows."""
        self.streak = Streak()
        """Positions solved in a row since the card was opened (§12.19); never recorded."""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._pending: Callable[[], None] | None = None

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets))
        self.board.set_interactive(False)
        self.board.move_made.connect(self._on_user_move)
        self.board.animation_finished.connect(self._on_animation_finished)
        self._timer.timeout.connect(self._run_pending)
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

    def _build_panel(self) -> None:
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.back_button = BackButton(BackLabel(tr_key("pure_endgames.session.back")), name="")
        self.back_button.clicked.connect(self.leave)
        self.analysis_button = AnalysisButton()
        self.analysis_button.clicked.connect(self.request_analysis)
        self.help_button = HelpButton()
        self._texts.bind(self.help_button.setToolTip, "pure_endgames.session.help_tip")
        self._texts.bind(self.help_button.setAccessibleName, "pure_endgames.session.help_tip")
        self.help_button.clicked.connect(self.show_help)
        self.name_label = _label("cardName")
        self.task_label = _label("task")
        self.progress_label = _label("muted")
        self.streak_label = _label("muted")
        self._texts.bind(self.streak_label.setToolTip, "streak.pure_tip")
        self.status_label = _label("status")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.retry_button = self._button(tr_key("pure_endgames.session.retry"), self.retry)
        self.next_button = self._button(
            tr_key("pure_endgames.session.next"), self.next_position, primary=True
        )
        self.next_button.setShortcut(QKeySequence(Qt.Key.Key_Return))
        self.hint_button = self._button(tr_key("pure_endgames.session.hint"), self.show_hint)
        self._texts.bind(self.hint_button.setToolTip, "pure_endgames.session.hint_tip")
        self.autoplay_box = AutoplayBox(self._settings, AutoplayKind.ENDGAMES)
        self.autoplay_box.chosen.connect(self._autoplay_changed)
        self.first_button = NavButton(NavIcon.FIRST)
        self.first_button.setShortcut(QKeySequence(Qt.Key.Key_Home))
        self.first_button.clicked.connect(self.go_to_first)
        self.previous_button = NavButton(NavIcon.PREVIOUS)
        self.previous_button.setShortcut(QKeySequence(Qt.Key.Key_Left))
        self.previous_button.setAutoRepeat(True)
        self.previous_button.clicked.connect(self.go_back)
        self.forward_button = NavButton(NavIcon.NEXT)
        self.forward_button.setShortcut(QKeySequence(Qt.Key.Key_Right))
        self.forward_button.setAutoRepeat(True)
        self.forward_button.clicked.connect(self.go_forward)
        self.last_button = NavButton(NavIcon.LAST)
        self.last_button.setShortcut(QKeySequence(Qt.Key.Key_End))
        self.last_button.clicked.connect(self.go_to_live)
        navigation = QHBoxLayout()
        navigation.setContentsMargins(0, 0, 0, 4)
        navigation.setSpacing(4)
        navigation.addStretch(1)
        for button in self._nav_buttons():
            navigation.addWidget(button)
        navigation.addStretch(1)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        top.addStretch(1)
        top.addWidget(self.analysis_button, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.help_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        layout.addSpacing(4)
        layout.addWidget(self.name_label)
        layout.addWidget(self.task_label)
        layout.addWidget(self.progress_label)
        layout.addWidget(self.streak_label)
        layout.addSpacing(10)
        layout.addWidget(self.status_label)
        layout.addStretch(1)
        layout.addLayout(navigation)
        layout.addWidget(self.hint_button)
        buttons = QHBoxLayout()
        buttons.addWidget(self.retry_button)
        buttons.addStretch(1)
        buttons.addWidget(self.next_button)
        layout.addLayout(buttons)
        layout.addSpacing(6)
        layout.addWidget(self.autoplay_box)
        self._render()

    def _nav_buttons(self) -> tuple[NavButton, NavButton, NavButton, NavButton]:
        return (self.first_button, self.previous_button, self.forward_button, self.last_button)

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

    def start(self, card_id: str) -> None:
        """Play `card_id`'s positions, from a random one."""
        try:
            positions: PureEndgames = self._positions_source()
            card = positions.card(card_id)
        except (PureEndgamesError, KeyError) as exc:
            _log.error("pure endgame card %s cannot be played: %s", card_id, exc)
            self._show_error(str(exc))
            return
        self.card = card
        self.streak = Streak()
        self._serve(self._pick(card))

    def _pick(self, card: Card) -> Position:
        current = self.attempt.position if self.attempt is not None else None
        choices = [p for p in card.positions if p is not current] or list(card.positions)
        return self._rng.choice(choices)

    def _new_attempt(self, position: Position) -> Attempt:
        assert self.card is not None
        self._cancel_pending()
        self._error = None
        self._token += 1
        self._correct = False
        self._navigated_solved = False
        self._autoplay_due = False
        self.attempt = Attempt(self.card, position)
        return self.attempt

    def _serve(self, position: Position) -> None:
        attempt = self._new_attempt(position)
        self._first_options = None
        self._show_attempt()
        self._ensure_worker().prepare.emit(self._token, attempt.board.copy())
        self._render()

    def _show_attempt(self) -> None:
        attempt = self.attempt
        assert attempt is not None
        self._after_animation = None
        self.board.set_board(attempt.board, orientation=attempt.trainee)
        self.board.clear_annotations()
        self.board.clear_marks()
        self._history = MoveHistory(chesscore.Board(attempt.position.fen))
        for move in attempt.board.move_stack:
            self._history.push(move)
        self._hint_level = 0
        self._set_interactive(attempt.phase is Phase.YOUR_MOVE)

    def _ensure_worker(self) -> _Requests:
        if self._requests is not None:
            return self._requests
        worker = _TablesWorker(self._tables_factory, self._settings.current)
        requests = _Requests(self)
        thread = _WorkerThread(worker, requests, self)
        worker.moveToThread(thread)
        thread.finished.connect(worker.deleteLater)  # freed in its thread as the thread ends
        requests.prepare.connect(worker.prepare)
        requests.turn.connect(worker.turn)
        requests.close.connect(worker.close)
        worker.prepared.connect(self._on_prepared)
        worker.turned.connect(self._on_turned)
        self._thread, self._requests = thread, requests
        thread.start()
        return requests

    # --- the worker's results -----------------------------------------------------------------

    @Slot(int, object)
    def _on_prepared(self, token: int, result: tuple[MoveEval, ...] | str) -> None:
        attempt = self.attempt
        if token != self._token or attempt is None:
            return
        if isinstance(result, str):
            self._show_error(result)
            return
        self._first_options = result
        attempt.ready(result)
        self._after_move()

    @Slot(int, object)
    def _on_turned(self, token: int, result: TurnResult | str) -> None:
        if token != self._token or self.attempt is None:
            return
        if isinstance(result, str):
            self._show_error(result)
            return
        delay = self._settings.current.opponent_reply_delay_ms
        self._when_board_idle(lambda: self._schedule(delay, lambda: self._apply(token, result)))

    def _apply(self, token: int, result: TurnResult) -> None:
        attempt = self.attempt
        if token != self._token or attempt is None:
            return
        self._go_live()
        before = attempt.board.copy()
        try:
            attempt.apply(result)
        except AttemptError as exc:
            _log.error("pure endgame turn refused: %s", exc)
            self._show_error(str(exc))
            return
        reply = attempt.board.peek()
        self._correct = False
        self._sounds.play(move_sound(before, reply))
        self.board.clear_marks()
        self.board.play_move(reply)
        if self._history is not None:
            self._history.push(reply)
        self._after_move()

    # --- the user's moves ---------------------------------------------------------------------

    def _on_user_move(self, move: chesscore.Move) -> None:
        attempt = self.attempt
        if attempt is None or attempt.phase is not Phase.YOUR_MOVE:
            return
        try:
            mistake = attempt.judge(move)
        except AttemptError as exc:  # the board offered a move the attempt refuses: a bug
            _log.error("pure endgame move refused: %s", exc)
            self._show_attempt()
            return
        self.board.clear_annotations()
        self._hint_level = 0
        if mistake is not None:  # shown, then taken back, as a wrong puzzle move (§7 rule 5)
            attempt.take_back(mistake)
            self._count(hit=False)
            self._sounds.play(Sound.WRONG)
            self.board.reject_move(self._settings.current.wrong_move_display_ms)
            self._render()
            return
        before = attempt.board.copy()
        request = attempt.play(move)
        self._sounds.play(move_sound(before, move))
        if self._history is not None:
            self._history.push(move)
        self.board.clear_marks()
        self._set_interactive(False)
        if request is None:
            self._after_move()
            return
        self.board.set_mark(move.to_square, SquareMark.CORRECT)
        self._correct = True
        self._ensure_worker().turn.emit(self._token, request, self._rng.getrandbits(32))
        self._render()

    def _after_move(self) -> None:
        attempt = self.attempt
        if attempt is None:
            return
        self._set_interactive(attempt.phase is Phase.YOUR_MOVE)
        self._render()
        if attempt.phase is Phase.SUCCESS:
            if attempt.perfect:
                self._count(hit=True)
            self._sounds.play(Sound.SOLVED)
            self._auto_advance()
        elif attempt.phase is Phase.FAILED:  # a draw: the user retries or moves on
            self._count(hit=False)
            self._sounds.play(Sound.WRONG)
        elif attempt.phase is Phase.YOUR_MOVE:
            self._when_board_idle(self._play_premove)

    def _play_premove(self) -> None:
        attempt = self.attempt
        if attempt is not None and attempt.phase is Phase.YOUR_MOVE:
            self.board.execute_premove()  # may be judged at once

    def _count(self, *, hit: bool) -> None:
        """One more outcome for the session's streak (§12.19), shown at once."""
        self.streak = self.streak.then(hit)
        self._show_streak()

    def _auto_advance(self) -> None:
        """The position is won or held: autoplay decides (§7 rule 6)."""
        self._autoplay_due = True
        token = self._token
        self._when_board_idle(lambda: self._autoplay(token))

    def _autoplay(self, token: int) -> None:
        """Schedule the next position after the delay if autoplay says so for this success."""
        attempt = self.attempt
        if token != self._token or attempt is None:
            return
        if not self._autoplay_due or self._navigated_solved:
            return
        settings = self._settings.current
        if settings.autoplay_endgames.plays_next(perfect=attempt.perfect):
            self._schedule(
                settings.auto_advance_delay_ms,
                lambda: self.next_position() if token == self._token else None,
            )

    def _autoplay_changed(self) -> None:
        """The user chose another autoplay: a success follows the new choice at once."""
        if not self._autoplay_due or self.board.is_animating():
            return  # nothing waits for it, or `_autoplay` runs once the board is idle
        self._cancel_pending()
        self._autoplay(self._token)

    # --- buttons ------------------------------------------------------------------------------

    def show_hint(self) -> None:
        """First click: highlight the piece of the best move; second: add the move as an
        arrow."""
        attempt = self.attempt
        if attempt is None or not self._can_hint():
            return
        move = attempt.hint()
        if move is None:
            return
        self._hint_level = min(2, self._hint_level + 1)
        self._count(hit=False)
        annotations = self.board.annotations()
        annotations.clear()
        annotations.toggle_highlight(move.from_square, AnnotationColor.YELLOW)
        if self._hint_level >= 2:
            annotations.toggle_arrow(move.from_square, move.to_square, AnnotationColor.BLUE)
        self.board.update()
        self._update_nav()

    def _can_hint(self) -> bool:
        """While the user is to move at the live position, until the move is shown."""
        attempt = self.attempt
        return (
            attempt is not None
            and self._error is None
            and attempt.phase is Phase.YOUR_MOVE
            and bool(attempt.options)
            and self._live_interactive
            and not self._browsing()
            and self._hint_level < 2
        )

    def show_help(self) -> None:
        """The card's help window (modal)."""
        if self.card is not None:
            self._help_viewer(self.card, board_theme(self._settings.current, self._piece_sets))

    def request_analysis(self) -> None:
        """The position as served and the moves played in it, on the analysis board (§15.6)."""
        attempt, card = self.attempt, self.card
        if attempt is None or card is None:
            return
        played = list(attempt.board.move_stack)
        name = tr("pure_endgames.session.analysis_name", name=card_name(card))
        self.analysis_requested.emit(
            from_line(
                chesscore.Board(attempt.position.fen),
                played,
                len(played),
                attempt.trainee,
                name,
            )
        )

    def go_to_first(self) -> None:
        """Show the position's start (§7.2)."""
        self._navigate(0)

    def go_back(self) -> None:
        if self._history is not None:
            self._navigate(self._history.shown_ply - 1)

    def go_forward(self) -> None:
        if self._history is not None:
            self._navigate(self._history.shown_ply + 1)

    def go_to_live(self) -> None:
        if self._history is not None:
            self._navigate(self._history.live_ply)

    def retry(self) -> None:
        """The same position again (its first options are known: no probe)."""
        attempt, options = self.attempt, self._first_options
        if attempt is None or self.card is None:
            return
        if options is None:
            self._serve(attempt.position)
            return
        self._new_attempt(attempt.position).ready(options)
        self._show_attempt()
        self._render()

    def next_position(self) -> None:
        if self.card is not None:
            self._serve(self._pick(self.card))

    def leave(self) -> None:
        self.shutdown()
        self.back_requested.emit()

    def shutdown(self) -> None:
        """Drop the position and stop the worker."""
        self._cancel_pending()
        self._token += 1
        self.attempt = None
        self._first_options = None
        self._after_animation = None
        self._history = None
        self._hint_level = 0
        self._correct = False
        self._autoplay_due = False
        self._set_interactive(False)
        thread, requests = self._thread, self._requests
        self._thread = self._requests = None
        if thread is not None and requests is not None:
            requests.close.emit()
            if stop_thread(thread, THREAD_WAIT_MS):  # ended: free it, or each card leaves one
                requests.deleteLater()
                thread.deleteLater()
        self._render()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    # --- timing -------------------------------------------------------------------------------

    def _schedule(self, delay_ms: int, action: Callable[[], None]) -> None:
        self._pending = action
        self._timer.start(max(0, delay_ms))

    def _run_pending(self) -> None:
        action, self._pending = self._pending, None
        if action is not None:
            action()

    def _cancel_pending(self) -> None:
        self._timer.stop()
        self._pending = None

    # --- display ------------------------------------------------------------------------------

    def apply_settings(self, settings: Settings) -> None:
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_show_legal_moves(settings.show_legal_moves)
        self.board.set_highlight_last_move(settings.highlight_last_move)
        self._update_premoves()

    def _update_premoves(self) -> None:
        """Premoves for the user while the opponent thinks (§7 rule 3a)."""
        attempt = self.attempt
        playing = (
            attempt is not None
            and self._error is None
            and attempt.phase in (Phase.PREPARING, Phase.THINKING, Phase.YOUR_MOVE)
            and not self._browsing()
        )
        if attempt is None or not playing or not self._settings.current.premoves:
            self.board.set_premove_color(None)
        else:
            self.board.set_premove_color(attempt.trainee)

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.board.set_theme(board_theme(self._settings.current, piece_sets))

    def _show_error(self, detail: str) -> None:
        self._cancel_pending()
        self._token += 1
        self._error = detail
        self._set_interactive(False)
        self._render()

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
        self._render()

    def _show_streak(self) -> None:
        self.streak_label.setText(streak_text(self.streak))
        self.streak_label.setVisible(self.card is not None and self._error is None)

    def progress_text(self) -> str:
        attempt = self.attempt
        if attempt is None:
            return ""
        if attempt.task is Task.DRAW:
            return tr("pure_endgames.session.held", held=attempt.trainee_moves, total=HOLD_MOVES)
        return tr("pure_endgames.session.moves", count=attempt.trainee_moves)

    def status(self) -> tuple[str, Tone]:
        """The status line (§12.19)."""
        attempt = self.attempt
        if self._error is not None:
            return tr("pure_endgames.session.error", detail=self._error), Tone.BAD
        if attempt is None:
            return "", Tone.NEUTRAL
        if attempt.phase is Phase.PREPARING:
            return tr("pure_endgames.session.preparing"), Tone.NEUTRAL
        if attempt.ending is not None:
            return tr(ENDINGS[attempt.ending]), Tone.GOOD
        if attempt.failure is not None:
            return tr(FAILURES[attempt.failure]), Tone.BAD
        if self._correct:
            return tr("pure_endgames.session.correct"), Tone.GOOD
        if attempt.mistake is not None:
            return tr(MISTAKES[attempt.mistake]), Tone.BAD
        return tr("pure_endgames.session.your_move"), Tone.NEUTRAL

    def _render(self) -> None:
        attempt = self.attempt
        card = self.card
        self.name_label.setText(card_name(card) if card is not None else "")
        if attempt is not None:
            self.task_label.setText(tr(TASKS[attempt.task, attempt.trainee]))
        self.task_label.setVisible(attempt is not None)
        self.progress_label.setText(self.progress_text())
        self.progress_label.setVisible(attempt is not None and self._error is None)
        self._show_streak()
        text, tone = self.status()
        self._set_status(text, tone)
        self.retry_button.setEnabled(attempt is not None and self._error is None)
        self.next_button.setEnabled(card is not None)
        self.help_button.setEnabled(card is not None)
        self.analysis_button.setEnabled(attempt is not None)
        self._update_premoves()
        self._update_nav()
        if attempt is not None and attempt.phase is Phase.SUCCESS and self.next_button.isVisible():
            self.next_button.setFocus()
        elif (
            attempt is not None and attempt.phase is Phase.FAILED and self.retry_button.isVisible()
        ):
            self.retry_button.setFocus()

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

    # --- move navigation (§7.2) ---------------------------------------------------------------

    def _set_interactive(self, interactive: bool) -> None:
        """Whether the board takes moves at the live position; away from it, it never does."""
        self._live_interactive = interactive
        self.board.set_interactive(interactive and not self._browsing())
        self._update_nav()

    def _browsing(self) -> bool:
        """An earlier position than the live one is shown."""
        return self._history is not None and not self._history.at_live

    def _navigate(self, ply: int) -> None:
        """Show the position after `ply` moves, with the sound of the move stepped over."""
        history = self._history
        if history is None:
            return
        self.board.finish_animations()  # may apply a reply that waited for it
        if self._history is not history:
            return
        ply = max(0, min(ply, history.live_ply))
        shown = history.shown_ply
        if ply == shown:
            return
        if self.attempt is not None and self.attempt.phase is Phase.SUCCESS:
            self._navigated_solved = True
            self._cancel_pending()
        if ply < shown:
            self._sounds.play(move_sound(history.board(ply), history.moves[ply]))
        else:
            self._sounds.play(move_sound(history.board(ply - 1), history.moves[ply - 1]))
        self._step_board(ply, animate=abs(ply - shown) == 1)
        self.board.set_interactive(self._live_interactive and history.at_live)
        self._update_premoves()
        self._update_nav()

    def _go_live(self) -> None:
        """Return the board to the live position at once, before a move is played on it."""
        if not self._browsing():
            return
        assert self._history is not None
        pending, self._after_animation = self._after_animation, None
        self.board.finish_animations()
        self._step_board(self._history.live_ply, animate=False)
        self._after_animation = pending
        self.board.set_interactive(self._live_interactive)
        self._update_premoves()
        self._update_nav()

    def _step_board(self, ply: int, *, animate: bool) -> None:
        """Take back or replay moves on the board from the shown ply to `ply`."""
        history = self._history
        assert history is not None
        shown = history.shown_ply
        history.go(ply)
        for _ in range(shown - ply):
            self.board.undo_move(animate=animate)
        for move in history.moves[shown:ply]:
            self.board.play_move(move, animate=animate)

    def _update_nav(self) -> None:
        """Back buttons while an earlier position exists, forward ones until the live one; the
        hint while it can be given."""
        history = self._history
        back = history is not None and history.can_go_back
        forward = history is not None and history.can_go_forward
        self.first_button.setEnabled(back)
        self.previous_button.setEnabled(back)
        self.forward_button.setEnabled(forward)
        self.last_button.setEnabled(forward)
        self.hint_button.setEnabled(self._can_hint())
