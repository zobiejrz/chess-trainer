"""The endgame session view: one position against the tablebases. See SPEC.md §12.11, §8.

The board (the same `ChessBoardWidget` as the puzzle view: premoves, arrows and highlights, the
appearance settings) and an info panel form one group, laid out like the solving view. A thin
controller over the Qt-free `EndgameSession`: it forwards the user's moves, shows its verdicts,
and asks it for the opponent's reply, which is computed on a worker thread (the board takes no
input meanwhile, apart from premoves) and shown after at least `MIN_REPLY_DELAY_MS`.

A wrong move is shown in red, named ("That move draws" / "That move loses"), taken back, and
must be retried; "Show why" draws the opponent's refuting reply as an arrow for a moment. Hints
come in two levels (the piece, then the piece and its move as an arrow; a featured position's own
text comes with the piece) and each level counts as a mistake.
The position ends in a summary with "Next position", "Retry this position" and "Back"; a
position the tablebases cannot judge ends in an error with "Back" and a log entry.
"""

from __future__ import annotations

import logging
import random
import sqlite3
from collections.abc import Callable
from enum import StrEnum

import chess
from PySide6.QtCore import (
    QElapsedTimer,
    QObject,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QCloseEvent, QKeySequence, QResizeEvent, QShowEvent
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

from chess_trainer.analysis import from_line
from chess_trainer.clock import Clock, SystemClock
from chess_trainer.endgames import (
    Attempt,
    Choice,
    EndgameEntry,
    EndgameFile,
    EndgameSession,
    Goal,
    GoalKind,
    Outcome,
    Phase,
    PositionSelector,
    ReplyRequest,
    Role,
    SessionError,
    Summary,
    Verdict,
    choose_reply,
    load_endgame,
    load_index,
)
from chess_trainer.i18n import DEFAULT_LANGUAGE, current_language, tr, tr_key, translator
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.storage import StorageError
from chess_trainer.tablebase import TablebaseService
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.board import ChessBoardWidget, SquareMark
from chess_trainer.ui.formatting import format_elapsed
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import AnalysisButton
from chess_trainer.ui.solving_view import GAP, MARGIN, PANEL_WIDTH, Tone
from chess_trainer.ui.sound import Sound, SoundService, move_sound
from chess_trainer.ui.theme import board_theme

_log = logging.getLogger(__name__)

MIN_REPLY_DELAY_MS = 300
"""The opponent never answers faster than this, however quickly the tablebases do."""
WHY_DISPLAY_MS = 3500
"""How long the refuting reply's arrow stays on the board."""
TIMER_INTERVAL_MS = 100
THREAD_WAIT_MS = 5000

_STYLE = f"""
#panel {{ border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }}
#endgameName {{ font-size: 17px; font-weight: 600; }}
#timer {{ font-size: 34px; font-weight: 600; }}
#status {{ font-size: 18px; font-weight: 600; padding: 12px; border-radius: 6px;
          background: palette(alternate-base); }}
#status[tone="good"] {{ color: #ffffff; background: {GREEN}; }}
#status[tone="bad"] {{ color: #ffffff; background: {BAD}; }}
#resultTitle {{ font-size: 20px; font-weight: 600; }}
"""

Catalog = Callable[[str], tuple[EndgameEntry, EndgameFile]]


def bundled_catalog(type_id: str) -> tuple[EndgameEntry, EndgameFile]:
    """The index entry and positions of an endgame type from the package's resources."""
    for entry in load_index():
        if entry.id == type_id:
            return entry, load_endgame(entry)
    raise LookupError(f"unknown endgame type {type_id!r}")


def describe_material(material: str) -> str:
    """`KQvKR` → `K+Q vs K+R`."""
    white, black = material.split("v")
    return tr("endgames.session.material", white="+".join(white), black="+".join(black))


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


class Page(StrEnum):
    PLAY = "play"
    RESULT = "result"
    ERROR = "error"


class _ReplySignals(QObject):
    done = Signal(int, object)
    """(generation, the move, `None` for no move, or the exception that stopped it)."""


class _ReplyTask(QRunnable):
    """Computes the opponent's reply off the UI thread."""

    def __init__(
        self,
        generation: int,
        service: TablebaseService,
        request: ReplyRequest,
        signals: _ReplySignals,
    ) -> None:
        super().__init__()
        self._generation = generation
        self._service = service
        self._request = request
        self._signals = signals

    def run(self) -> None:
        result: object
        try:
            result = choose_reply(
                self._service,
                self._request.board,
                self._request.role,
                random.Random(self._request.seed),
            )
        except Exception as exc:  # reported to the UI thread, which shows the error
            result = exc
        self._signals.done.emit(self._generation, result)


def _has_message(key: str) -> bool:
    keys = translator().keys
    return key in keys(current_language().code) or key in keys(DEFAULT_LANGUAGE)


class EndgameSessionView(QWidget):
    """Play one endgame position after another of an endgame type and role (§12.11)."""

    back_requested = Signal()
    """The user asked to leave the session."""
    analysis_requested = Signal(object)
    """The position and the moves played, to open on the analysis board (an `Opened`)."""

    def __init__(
        self,
        service: Callable[[], TablebaseService],
        selector: PositionSelector,
        record: Callable[[str, Role, Attempt], object],
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        clock: Clock | None = None,
        catalog: Catalog = bundled_catalog,
        rng: random.Random | None = None,
    ) -> None:
        """`service` opens the tablebases (once, on the first position); `record` adds a
        finished position to the statistics (§12.12)."""
        super().__init__(parent)
        self._open_service = service
        self._service: TablebaseService | None = None
        self._selector = selector
        self._record = record
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._clock = clock or SystemClock()
        self._catalog = catalog
        self._rng = rng or random.Random()
        self._texts = Texts()
        self._entry: EndgameEntry | None = None
        self._endgame: EndgameFile | None = None
        self._role: Role | None = None
        self._choice: Choice | None = None
        self.session: EndgameSession | None = None
        self._last_mistake: chess.Move | None = None
        self._hint_key: str | None = None
        self._status: tuple[str, dict[str, object], Tone] = ("", {}, Tone.NEUTRAL)
        self._error: tuple[str, dict[str, object]] = ("", {})
        self._generation = 0
        self._thinking = False
        self._after_animation: Callable[[], None] | None = None
        self._requested = QElapsedTimer()
        self._stale = False

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets))
        self.board.set_interactive(False)
        self.board.move_made.connect(self._on_user_move)
        self.board.animation_finished.connect(self._on_animation_finished)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._signals = _ReplySignals(self)
        self._signals.done.connect(self._on_reply_computed)
        self._ticker = QTimer(self)
        self._ticker.setInterval(TIMER_INTERVAL_MS)
        self._ticker.timeout.connect(self._update_timer)
        self._why_timer = QTimer(self)
        self._why_timer.setSingleShot(True)
        self._why_timer.timeout.connect(self._clear_why)
        self._why_arrow: tuple[chess.Square, chess.Square] | None = None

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

    def _back_button(self, key: str) -> QPushButton:
        """A plain button (not the `#backButton` link) with the platform Back shortcut."""
        button = BackButton(BackLabel(key), name="")
        button.clicked.connect(self.back_requested.emit)
        return button

    def _build_panel(self) -> None:
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        # playing
        self.back_button = self._back_button(tr_key("endgames.session.back_to_endgames"))
        self.name_label = _label(name="endgameName")
        self.task_label = _label()
        self.goal_label = _label()
        self.moves_label = _label(name="muted")
        self.status_label = _label(name="status")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label = _label(name="muted")
        self.timer_label = _label(format_elapsed(0), "timer")
        self.hint_button = self._button(tr_key("endgames.session.hint"), self.show_hint)
        self.why_button = self._button(tr_key("endgames.session.show_why"), self.show_why)
        self.resign_button = self._button(tr_key("endgames.session.resign"), self.resign)
        play = QWidget()
        play_layout = QVBoxLayout(play)
        play_layout.setContentsMargins(0, 0, 0, 0)
        play_layout.setSpacing(6)
        self.analysis_button = AnalysisButton()
        self.analysis_button.clicked.connect(self._request_analysis)
        header = QHBoxLayout()
        header.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        header.addStretch(1)
        header.addWidget(self.analysis_button)
        play_layout.addLayout(header)
        play_layout.addSpacing(4)
        for widget in (self.name_label, self.task_label, self.goal_label, self.moves_label):
            play_layout.addWidget(widget)
        play_layout.addSpacing(16)
        play_layout.addWidget(self.status_label)
        play_layout.addWidget(self.hint_label)
        play_layout.addSpacing(8)
        play_layout.addWidget(self.timer_label, 0, Qt.AlignmentFlag.AlignHCenter)
        play_layout.addStretch(1)
        for button in (self.hint_button, self.why_button, self.resign_button):
            play_layout.addWidget(button)

        # the summary
        self.result_title = _label(name="resultTitle")
        self.result_text = _label()
        self.accuracy_label = _label()
        self.hints_label = _label()
        self.time_label = _label()
        self.result_moves_label = _label()
        self.next_button = self._button(
            tr_key("endgames.session.next"), self.next_position, primary=True
        )
        self.next_button.setShortcut(QKeySequence(Qt.Key.Key_Return))
        self.retry_button = self._button(tr_key("endgames.session.retry"), self.retry)
        self.result_back_button = self._back_button(tr_key("endgames.session.back"))
        result = QWidget()
        result_layout = QVBoxLayout(result)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_layout.setSpacing(6)
        self.result_analysis_button = AnalysisButton()
        self.result_analysis_button.clicked.connect(self._request_analysis)
        result_header = QHBoxLayout()
        result_header.addWidget(self.result_title, 1)
        result_header.addWidget(self.result_analysis_button, 0, Qt.AlignmentFlag.AlignTop)
        result_layout.addLayout(result_header)
        for widget in (
            self.result_text,
            self.accuracy_label,
            self.hints_label,
            self.time_label,
            self.result_moves_label,
        ):
            result_layout.addWidget(widget)
        result_layout.addStretch(1)
        for button in (self.next_button, self.retry_button, self.result_back_button):
            result_layout.addWidget(button)

        # an error
        self.error_title = _label(name="resultTitle")
        self._texts.bind(self.error_title.setText, tr_key("endgames.session.error_title"))
        self.error_text = _label()
        self.error_back_button = self._back_button(tr_key("endgames.session.back"))
        error = QWidget()
        error_layout = QVBoxLayout(error)
        error_layout.setContentsMargins(0, 0, 0, 0)
        error_layout.setSpacing(8)
        error_layout.addWidget(self.error_title)
        error_layout.addWidget(self.error_text)
        error_layout.addStretch(1)
        error_layout.addWidget(self.error_back_button)

        self.pages = QStackedWidget()
        for page in (play, result, error):
            self.pages.addWidget(page)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.addWidget(self.pages)
        self._update_buttons()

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

    def _request_analysis(self) -> None:
        """The position as presented and the moves played in it (§15.6)."""
        session, entry = self.session, self._entry
        if session is None:
            return
        name = tr(entry.name_key) if entry is not None else ""
        self.analysis_requested.emit(
            from_line(
                session.picked.board,
                session.history,
                len(session.history),
                self.board.orientation(),
                name,
            )
        )

    @property
    def entry(self) -> EndgameEntry | None:
        """The endgame type being played."""
        return self._entry

    # --- starting positions -------------------------------------------------------------------

    def start(self, type_id: str, role: Role) -> None:
        """Play endgame type `type_id` as `role`, beginning with its next position."""
        self.shutdown()
        self._role = role
        try:
            self._entry, self._endgame = self._catalog(type_id)
            self._service = self._service or self._open_service()
            choice = self._selector.next(self._endgame, role)
        except (LookupError, OSError, ValueError) as exc:
            self._fail(tr_key("endgames.session.error_load"), exc)
            return
        self._begin(choice)

    def next_position(self) -> None:
        """Another position of the same type and role (the shuffle bag, §12.11)."""
        if self._endgame is None or self._role is None:
            return
        try:
            choice = self._selector.next(self._endgame, self._role)
        except LookupError as exc:
            self._fail(tr_key("endgames.session.error_load"), exc)
            return
        self._begin(choice)

    def retry(self) -> None:
        """The same position again, as it was shown (same flip and colours)."""
        if self._choice is not None:
            self._begin(self._choice)

    def _begin(self, choice: Choice) -> None:
        self._cancel_pending()
        self._choice = choice
        assert self._service is not None
        try:
            self.session = EndgameSession(self._service, choice.picked, self._clock, self._rng)
        except SessionError as exc:
            self._fail(tr_key("endgames.session.error_unsupported"), exc)
            return
        session = self.session
        self._last_mistake = None
        self._hint_key = None
        self._set_status("", Tone.NEUTRAL)
        self.board.set_board(session.board, orientation=session.user_color)
        self.board.clear_marks()
        self._update_premoves()
        self.pages.setCurrentIndex(self._page_index(Page.PLAY))
        self._ticker.start()
        self._render()
        self._update_timer()
        if session.phase is Phase.USER_TO_MOVE:
            self._your_move()
        else:
            self._think()

    # --- the user's moves ---------------------------------------------------------------------

    def _your_move(self) -> None:
        self._thinking = False
        self.board.set_interactive(True)
        self._set_status(tr_key("endgames.session.your_move"), Tone.NEUTRAL)
        self._update_buttons()
        self.board.execute_premove()  # last: it may be judged at once

    def _on_user_move(self, move: chess.Move) -> None:
        session = self.session
        if session is None or session.phase is not Phase.USER_TO_MOVE:
            return
        before = session.board.copy(stack=False)
        try:
            report = session.try_move(move)
        except SessionError as exc:
            self._fail(tr_key("endgames.session.error_unsupported"), exc)
            return
        self._clear_why()
        if report.verdict is not Verdict.CORRECT:
            self._last_mistake = move
            self._sounds.play(Sound.WRONG)
            key = (
                tr_key("endgames.session.draws")
                if report.verdict is Verdict.DRAWS
                else tr_key("endgames.session.loses")
            )
            self._set_status(tr_key(key), Tone.BAD)
            self.board.reject_move(self._settings.current.wrong_move_display_ms)
            self._update_buttons()
            return
        self._last_mistake = None
        self._hint_key = None
        self.hint_label.setText("")
        self.board.clear_marks()
        self.board.set_mark(move.to_square, SquareMark.CORRECT)
        self.board.set_interactive(False)
        self._sounds.play(move_sound(before, move))
        self._render()
        if session.over:
            self._when_board_idle(self._finish)
        else:
            self._set_status(tr_key("endgames.session.correct"), Tone.GOOD)
            self._think()

    # --- the opponent's reply -----------------------------------------------------------------

    def _think(self) -> None:
        """Compute the reply on the worker thread; the board takes no input meanwhile."""
        session, service = self.session, self._service
        assert session is not None and service is not None
        self._thinking = True
        self.board.set_interactive(False)
        self._update_premoves()
        self._update_buttons()
        self._set_status(tr_key("endgames.session.thinking"), Tone.NEUTRAL)
        generation = self._generation
        self._requested.start()
        self._pool.start(_ReplyTask(generation, service, session.reply_request(), self._signals))

    def _on_reply_computed(self, generation: int, result: object) -> None:
        if generation != self._generation or self.session is None:
            return  # a position that is gone
        if isinstance(result, Exception):
            self._fail(tr_key("endgames.session.error_unsupported"), result)
            return
        delay = max(0, self._reply_delay() - self._requested.elapsed())
        move = result if isinstance(result, chess.Move) else None
        QTimer.singleShot(delay, lambda: self._after_delay(generation, move))

    def _reply_delay(self) -> int:
        return max(MIN_REPLY_DELAY_MS, self._settings.current.opponent_reply_delay_ms)

    def _after_delay(self, generation: int, move: chess.Move | None) -> None:
        if generation != self._generation or self.session is None:
            return
        self._when_board_idle(lambda: self._play_reply(generation, move))

    def _play_reply(self, generation: int, move: chess.Move | None) -> None:
        session = self.session
        if generation != self._generation or session is None:
            return
        if move is None:
            self._fail(tr_key("endgames.session.error_unsupported"), SessionError("no_reply"))
            return
        before = session.board.copy(stack=False)
        session.apply_reply(move)
        self._sounds.play(move_sound(before, move))
        self.board.clear_marks()
        self.board.play_move(move)
        self._thinking = False
        if session.over:
            self._when_board_idle(self._finish)
            return
        self._update_premoves()
        self._your_move()

    # --- hints and explanations ---------------------------------------------------------------

    def show_hint(self) -> None:
        """Level 1: the piece to move (and the position's text); level 2: the piece and its move
        as an arrow."""
        session = self.session
        if session is None or self._thinking:
            return
        try:
            hint = session.hint()
        except SessionError as exc:
            self._fail(tr_key("endgames.session.error_unsupported"), exc)
            return
        if hint is None:
            return
        annotations = self.board.annotations()
        annotations.clear()
        if hint.text_key is not None and _has_message(hint.text_key):
            self._hint_key = hint.text_key
        if hint.square is not None:
            annotations.toggle_highlight(hint.square, AnnotationColor.YELLOW)
        if hint.move is not None:
            annotations.toggle_arrow(
                hint.move.from_square, hint.move.to_square, AnnotationColor.BLUE
            )
        self.board.update()
        self._render()

    def show_why(self) -> None:
        """Draw the opponent's refuting reply to the last wrong move, briefly."""
        session, move = self.session, self._last_mistake
        if session is None or move is None or self._thinking or session.over:
            return
        try:
            reply = session.refutation(move)
        except SessionError as exc:
            self._fail(tr_key("endgames.session.error_unsupported"), exc)
            return
        if reply is None:
            return
        self._clear_why()
        self._why_arrow = (reply.from_square, reply.to_square)
        self.board.annotations().toggle_arrow(
            reply.from_square, reply.to_square, AnnotationColor.RED
        )
        self.board.update()
        self._why_timer.start(WHY_DISPLAY_MS)

    def _clear_why(self) -> None:
        self._why_timer.stop()
        arrow, self._why_arrow = self._why_arrow, None
        if arrow is not None and arrow in self.board.annotations().arrows:
            self.board.annotations().toggle_arrow(*arrow, AnnotationColor.RED)
            self.board.update()

    def resign(self) -> None:
        session = self.session
        if session is None or session.over:
            return
        self._cancel_pending()
        session.resign()
        self._finish()

    # --- the end ------------------------------------------------------------------------------

    def _finish(self) -> None:
        session = self.session
        if session is None or not session.over:
            return
        self._thinking = False
        self._ticker.stop()
        self.board.set_interactive(False)
        self.board.set_premove_color(None)
        self._clear_why()
        self.board.clear_annotations()
        summary = session.summary()
        if summary.outcome is Outcome.SUCCESS:
            self._sounds.play(Sound.SOLVED)

        else:
            self._sounds.play(Sound.WRONG)
        self._record_attempt(summary)
        self.pages.setCurrentIndex(self._page_index(Page.RESULT))
        self._render()
        self.next_button.setFocus()

    def _record_attempt(self, summary: Summary) -> None:
        """Add the finished position to the statistics; a storage problem is logged and the
        summary still shown (the figures of this one position are then lost)."""
        session, choice = self.session, self._choice
        if session is None or choice is None:
            return
        featured = choice.fingerprint if choice.featured else None
        try:
            self._record(choice.type_id, session.role, summary.attempt(featured))
        except (sqlite3.Error, StorageError):
            _log.exception("could not record the endgame statistics")

    def _fail(self, key: str, exc: Exception) -> None:
        """The position cannot go on (a tablebase gap, unreadable data): say so and log it."""
        _log.error("endgame session stopped: %s", exc, exc_info=exc)
        self._cancel_pending()
        self._ticker.stop()
        self.board.set_interactive(False)
        self._error = (key, {"detail": str(exc)})
        self.pages.setCurrentIndex(self._page_index(Page.ERROR))
        self._render()

    def shutdown(self) -> None:
        """Drop the position on the board (it is left unfinished) and stop the worker."""
        self._cancel_pending()
        self._pool.waitForDone(THREAD_WAIT_MS)
        self._ticker.stop()
        self.session = None
        self.board.set_interactive(False)

    def _cancel_pending(self) -> None:
        self._generation += 1  # replies still being computed are discarded
        self._thinking = False
        self._after_animation = None
        self._why_timer.stop()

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
        session = self.session
        if session is None or session.over or not self._settings.current.premoves:
            self.board.set_premove_color(None)
        else:
            self.board.set_premove_color(session.user_color)

    def _update_buttons(self) -> None:
        session = self.session
        playing = session is not None and not session.over
        self.hint_button.setEnabled(playing and not self._thinking)
        self.resign_button.setEnabled(playing)
        self.why_button.setVisible(self._last_mistake is not None)
        self.why_button.setEnabled(playing and not self._thinking)

    def _set_status(self, key: str, tone: Tone, /, **params: object) -> None:
        self._status = (key, params, tone)
        self.status_label.setText(tr(key, **params) if key else "")
        self.status_label.setVisible(bool(key))
        if self.status_label.property("tone") != tone.value:
            self.status_label.setProperty("tone", tone.value)
            style = self.status_label.style()
            style.unpolish(self.status_label)
            style.polish(self.status_label)

    def retranslate(self) -> None:
        self._texts.apply()
        self._stale = not self.isVisible()
        if self._stale:
            return
        key, params, tone = self._status
        self._set_status(key, tone, **params)
        self._render()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self.retranslate()

    def _goal_text(self, goal: Goal) -> str:
        if goal.kind is GoalKind.MATE:
            return tr("endgames.session.goal_mate")
        if goal.kind is GoalKind.PROMOTE:
            return tr("endgames.session.goal_promote")
        if goal.kind is GoalKind.CONVERT:
            assert goal.material is not None
            return tr("endgames.session.goal_convert", material=describe_material(goal.material))
        return tr("endgames.session.goal_hold", count=goal.moves)

    def _moves_text(self, session: EndgameSession) -> str:
        if session.goal.kind is GoalKind.HOLD:
            return tr(
                "endgames.session.moves_of", moves=session.user_moves, total=session.goal.moves
            )
        if session.budget is not None:
            return tr("endgames.session.moves_of", moves=session.user_moves, total=session.budget)
        return tr("endgames.session.moves", count=session.user_moves)

    def _render(self) -> None:
        """Every text that depends on the position, from the current state."""
        entry, session = self._entry, self.session
        self.name_label.setText(tr(entry.name_key) if entry is not None else "")
        if session is not None:
            self.task_label.setText(
                tr(
                    tr_key("endgames.session.task_win")
                    if session.role is Role.ATTACK
                    else tr_key("endgames.session.task_draw")
                )
            )
            self.goal_label.setText(self._goal_text(session.goal))
            self.moves_label.setText(self._moves_text(session))
            self.hint_label.setText(tr(self._hint_key) if self._hint_key else "")
            self.hint_label.setVisible(bool(self._hint_key))
            if session.over:
                self._render_result(session.summary())
        key, params = self._error
        self.error_text.setText(tr(key, **params) if key else "")
        self._update_buttons()

    def _render_result(self, summary: Summary) -> None:
        if summary.outcome is Outcome.SUCCESS:
            self.result_title.setText(tr("endgames.session.solved"))
            self.result_text.setText("")
        elif summary.outcome is Outcome.OUT_OF_MOVES:
            self.result_title.setText(tr("endgames.session.out_of_moves"))
            self.result_text.setText(
                tr(
                    "endgames.session.out_of_moves_why",
                    optimal=summary.optimal_length,
                    budget=summary.budget,
                )
            )
        else:
            self.result_title.setText(tr("endgames.session.resigned"))
            self.result_text.setText(tr("endgames.session.resigned_why"))
        self.result_text.setVisible(bool(self.result_text.text()))
        accuracy = summary.accuracy
        self.accuracy_label.setText(
            tr("endgames.session.accuracy", percent=round(100 * accuracy))
            if accuracy is not None
            else tr("endgames.session.accuracy_none")
        )
        self.hints_label.setText(tr("endgames.session.hints_used", count=summary.hints_used))
        self.time_label.setText(
            tr("endgames.session.time", time=format_elapsed(summary.elapsed_ms))
        )
        if summary.goal.kind is GoalKind.HOLD:
            moves = tr(
                "endgames.session.moves_held", moves=summary.user_moves, total=summary.goal.moves
            )
        else:
            moves = tr(
                "endgames.session.moves_vs_optimal",
                moves=summary.user_moves,
                optimal=summary.optimal_length,
            )
        self.result_moves_label.setText(moves)

    def _update_timer(self) -> None:
        if self.session is not None:
            self.timer_label.setText(format_elapsed(self.session.elapsed_ms()))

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
