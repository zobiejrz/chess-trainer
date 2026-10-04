"""The puzzle-solving view: board on the left, info panel on the right. See SPEC.md §7, §8.

The board and the panel form one group centred in the window, the panel as tall as the board
(chess.com / lichess style).

A thin controller between `ChessBoardWidget` and the Qt-free `PuzzleSolver`: it schedules the
setup move and opponent replies after the configured delays, forwards user moves to the solver
and shows its verdicts. Every event is written by the solver through the event store; every
sound goes through `SoundService`. Delays are read from the settings when they are used, so a
settings change applies from the next step on. The solve that completes today's quota is
followed, once its last move has landed, by the daily-goal popup and its sound (once per day
per set, §8). Every text is re-rendered after a language
switch (§8.1), the status line included.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum

import chess
from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import format_day_month, tr, tr_key
from chess_puzzle_trainer.pieceset import PieceSetScan
from chess_puzzle_trainer.scheduling import CycleInProgressError
from chess_puzzle_trainer.settings import Settings, SettingsStore
from chess_puzzle_trainer.solving import (
    DailyGoal,
    PuzzleSolver,
    SolvePhase,
    Trainer,
    TrainingStatus,
    Verdict,
)
from chess_puzzle_trainer.storage import StorageError
from chess_puzzle_trainer.ui.appearance import ACCENT, BAD
from chess_puzzle_trainer.ui.board import ChessBoardWidget, SquareMark
from chess_puzzle_trainer.ui.formatting import cycle_name, format_elapsed
from chess_puzzle_trainer.ui.goal_dialog import GoalChoice, GoalPopup, qt_goal_popup
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.icons import GearButton
from chess_puzzle_trainer.ui.sound import Sound, SoundService, move_sound
from chess_puzzle_trainer.ui.theme import board_theme

_log = logging.getLogger(__name__)

PANEL_WIDTH = 320
MARGIN = 24
"""Space around the board-and-panel group."""
GAP = 16
"""Space between the board and the panel."""
TIMER_INTERVAL_MS = 100

_STYLE = f"""
#panel {{ border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }}
#setName {{ font-size: 17px; font-weight: 600; }}
#today {{ font-size: 28px; font-weight: 600; }}
#timer {{ font-size: 34px; font-weight: 600; }}
#status {{ font-size: 18px; font-weight: 600; padding: 12px; border-radius: 6px;
          background: palette(alternate-base); }}
#status[tone="good"] {{ color: #ffffff; background: {ACCENT}; }}
#status[tone="bad"] {{ color: #ffffff; background: {BAD}; }}
"""


class Tone(StrEnum):
    """Colour of the status line."""

    NEUTRAL = "neutral"
    GOOD = "good"
    BAD = "bad"


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


class SolvingView(QWidget):
    """Solve the active set's puzzles in order, one presentation at a time (§7)."""

    home_requested = Signal()
    """The user asked to go back to the home screen."""
    settings_requested = Signal()
    """The user asked for the settings dialog."""

    def __init__(
        self,
        trainer: Trainer,
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        goal_popup: GoalPopup | None = None,
    ) -> None:
        """`goal_popup` shows the daily-goal popup (default: the modal `GoalDialog`)."""
        super().__init__(parent)
        self._trainer = trainer
        self._goal_popup = goal_popup or qt_goal_popup(self)
        self._pending_goal: DailyGoal | None = None
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._solver: PuzzleSolver | None = None
        self._after_animation: Callable[[], None] | None = None
        self._texts = Texts()
        self._stale = False
        """The language changed while the view was hidden."""
        self._status: tuple[str, dict[str, object], Tone] = ("", {}, Tone.NEUTRAL)
        """The status line's message key, parameters and tone; empty key: no text."""

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets))
        self.board.set_interactive(False)
        self.board.move_made.connect(self._on_user_move)
        self.board.animation_finished.connect(self._on_animation_finished)

        self._step = QTimer(self)
        """The one pending step of the current puzzle (setup, reply or auto-advance)."""
        self._step.setSingleShot(True)
        self._step_action: Callable[[], None] | None = None
        self._step.timeout.connect(self._run_step)
        self._ticker = QTimer(self)
        self._ticker.setInterval(TIMER_INTERVAL_MS)
        self._ticker.timeout.connect(self._update_timer)
        self._goal_timer = QTimer(self)
        """Shows the daily-goal popup from the event loop, not inside an animation callback."""
        self._goal_timer.setSingleShot(True)
        self._goal_timer.setInterval(0)
        self._goal_timer.timeout.connect(self._celebrate)

        self._build_panel()
        self.board.setParent(self)
        self.panel.setParent(self)
        self.setStyleSheet(_STYLE)

        self.apply_settings(settings.current)
        unsubscribe = settings.subscribe(self.apply_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    def _build_panel(self) -> None:
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        self.back_button = QPushButton()
        self._texts.bind(self.back_button.setText, "common.back_home")
        self.back_button.setObjectName("backButton")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self._texts.bind(self.back_button.setToolTip, "common.back_home_tip")
        self.back_button.clicked.connect(lambda: self.home_requested.emit())
        self.settings_button = GearButton()
        self.settings_button.clicked.connect(lambda: self.settings_requested.emit())
        self.set_label = _label(self._trainer.puzzle_set.name, "setName")
        self.cycle_label = _label(name="muted")
        self.today_label = _label(name="today")
        self.today_bar = QProgressBar()
        self.today_bar.setTextVisible(False)
        self.today_bar.setFixedHeight(6)
        self.today_note = _label(name="muted")
        self.puzzle_label = _label()
        self.section_label = _label(name="muted")
        self.status_label = _label(name="status")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.timer_label = _label(format_elapsed(0), "timer")
        self.next_button = QPushButton()
        self._texts.bind(self.next_button.setText, "solving.next")
        self.next_button.setObjectName("primaryButton")
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.setShortcut(QKeySequence(Qt.Key.Key_Return))
        self.next_button.clicked.connect(self.load_next)
        self.start_cycle_button = QPushButton()
        self.start_cycle_button.setObjectName("primaryButton")
        self.start_cycle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_cycle_button.clicked.connect(self._start_cycle)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        header.addStretch(1)
        header.addWidget(self.settings_button)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addSpacing(4)
        layout.addWidget(self.set_label)
        layout.addWidget(self.cycle_label)
        layout.addSpacing(16)
        today_caption = _label(name="caption")
        self._texts.bind(today_caption.setText, "solving.today_caption")
        layout.addWidget(today_caption)
        layout.addWidget(self.today_label)
        layout.addWidget(self.today_bar)
        layout.addWidget(self.today_note)
        layout.addSpacing(16)
        puzzle_caption = _label(name="caption")
        self._texts.bind(puzzle_caption.setText, "solving.puzzle_caption")
        layout.addWidget(puzzle_caption)
        layout.addWidget(self.puzzle_label)
        layout.addWidget(self.section_label)
        layout.addSpacing(16)
        layout.addWidget(self.status_label)
        layout.addSpacing(8)
        layout.addWidget(self.timer_label, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        layout.addWidget(self.next_button)
        layout.addWidget(self.start_cycle_button)

    # -- geometry ---------------------------------------------------------------------------

    def group_rects(self) -> tuple[QRect, QRect]:
        """Where the board and the panel go: centred together, the panel as tall as the board."""
        panel_min = self.panel.minimumSizeHint().height()
        width = self.width() - 2 * MARGIN - GAP - PANEL_WIDTH
        height = self.height() - 2 * MARGIN
        side = max(self.board.minimumWidth(), min(width, height))
        left = max(MARGIN, (self.width() - side - GAP - PANEL_WIDTH) // 2)
        top = max(MARGIN, (self.height() - side) // 2)
        panel_height = max(side, min(panel_min, height))
        panel_top = max(MARGIN, top - (panel_height - side) // 2)
        board = QRect(left, top, side, side)
        panel = QRect(left + side + GAP, panel_top, PANEL_WIDTH, panel_height)
        return board, panel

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

    # -- public -----------------------------------------------------------------------------

    @property
    def trainer(self) -> Trainer:
        return self._trainer

    def set_trainer(self, trainer: Trainer) -> None:
        """Switch to another set; call `load_next` to present its next puzzle."""
        self._cancel_pending()
        self.board.set_interactive(False)
        self._trainer = trainer
        self._solver = None
        self.set_label.setText(trainer.puzzle_set.name)
        self.refresh_status()

    @property
    def solver(self) -> PuzzleSolver | None:
        """The puzzle on the board, or `None` when there is nothing to solve."""
        return self._solver

    def apply_settings(self, settings: Settings) -> None:
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_show_legal_moves(settings.show_legal_moves)
        self.board.set_highlight_last_move(settings.highlight_last_move)
        self.refresh_status()

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1); the texts that come from the event
        log are re-read now if the view is showing, else when it is next shown."""
        self._texts.apply()
        self._stale = not self.isVisible()
        if self._stale:
            return
        self.refresh_status()
        key, params, tone = self._status
        self._set_status(key, tone, **params)
        if self._solver is not None:
            self._show_location(self._solver.puzzle_index)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self.retranslate()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        """Use a fresh scan of the installed piece sets (e.g. one was just added)."""
        self._piece_sets = piece_sets
        self.board.set_theme(board_theme(self._settings.current, piece_sets))

    def load_next(self) -> None:
        """Present the next unsolved puzzle of the cycle in set order (§7 rules 1, 7)."""
        self._cancel_pending()
        self._solver = self._trainer.next_solver()
        status = self.refresh_status()
        solver = self._solver
        self.next_button.setEnabled(False)
        self.timer_label.setText(format_elapsed(0))
        if solver is None:
            self.board.set_interactive(False)
            self.puzzle_label.setText("—")
            self.section_label.clear()
            self._set_idle_status(status)
            return
        self._show_location(solver.puzzle_index)
        self.board.set_board(solver.board(), orientation=solver.user_side)
        self.board.set_interactive(False)
        white = solver.user_side == chess.WHITE
        side = tr_key("solving.you_play_white") if white else tr_key("solving.you_play_black")
        self._set_status(side)
        self._schedule(self._settings.current.setup_move_delay_ms, self._play_setup)

    def refresh_status(self) -> TrainingStatus:
        """Re-read cycle and daily progress from the event log and show them."""
        status = self._trainer.status()
        cycle, quota = status.cycle, status.quota
        if cycle is None:
            self.cycle_label.setText(tr("home.no_plan"))
        else:
            parts = [cycle_name(cycle)]
            if status.not_started:
                parts.append(tr("solving.starts", date=format_day_month(cycle.start_day)))
            else:
                parts.append(tr("solving.due", date=format_day_month(cycle.deadline_day)))
            parts.append(tr("cycle.solved", solved=cycle.solved, total=cycle.puzzle_count))
            self.cycle_label.setText(" · ".join(parts))
        if quota is None:
            self.today_label.setText("—")
            self.today_bar.setRange(0, 1)
            self.today_bar.setValue(0)
            self.today_note.clear()
        else:
            self.today_label.setText(f"{quota.solved_today} / {quota.quota}")
            self.today_bar.setRange(0, max(1, quota.quota))
            self.today_bar.setValue(min(quota.solved_today, max(1, quota.quota)))
            self.today_note.setText(
                tr("solving.goal_reached")
                if quota.met
                else tr("solving.left_today", left=quota.left)
            )
        self.start_cycle_button.setVisible(status.can_start_cycle)  # never a new run (§8)
        if cycle is not None:
            self.start_cycle_button.setText(tr("cycle.start", cycle=cycle.program_cycle + 1))
        return status

    def shutdown(self) -> None:
        """Stop every pending step and timer (the window is closing)."""
        self._cancel_pending()
        self.board.set_interactive(False)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    # -- puzzle flow ------------------------------------------------------------------------

    def _play_setup(self) -> None:
        """Animate the opponent's setup move; the puzzle is shown once it lands (§7 rule 2)."""
        solver = self._solver
        assert solver is not None
        self._sounds.play(move_sound(solver.board(), solver.setup_move))
        self._after_animation = self._setup_shown
        self.board.play_move(solver.setup_move)

    def _setup_shown(self) -> None:
        solver = self._solver
        assert solver is not None
        try:
            solver.mark_shown()
        except StorageError as exc:
            self._storage_failed(exc)
            return
        self.board.set_interactive(True)
        self._set_status(tr_key("solving.your_move"))
        self._ticker.start()

    def _on_user_move(self, move: chess.Move) -> None:
        solver = self._solver
        if solver is None or solver.phase is not SolvePhase.USER_TO_MOVE:
            return  # not expected: the board only accepts input on the user's turn
        before = solver.board()
        try:
            verdict = solver.try_move(move)
        except StorageError as exc:
            self._storage_failed(exc)
            return
        settings = self._settings.current
        if verdict is Verdict.WRONG:
            self._sounds.play(Sound.WRONG)
            self._set_status(tr_key("solving.wrong"), Tone.BAD)
            self.board.reject_move(settings.wrong_move_display_ms)
            return
        self.board.clear_marks()
        self.board.set_mark(move.to_square, SquareMark.CORRECT)
        self.board.set_interactive(False)
        self._sounds.play(move_sound(before, move))
        if verdict is Verdict.SOLVED:
            self._solved()
            return
        self._set_status(tr_key("solving.correct"), Tone.GOOD)
        self._when_board_idle(
            lambda: self._schedule(settings.opponent_reply_delay_ms, self._play_reply)
        )

    def _play_reply(self) -> None:
        solver = self._solver
        assert solver is not None
        before = solver.board()
        reply = solver.play_opponent_reply()
        self._sounds.play(move_sound(before, reply))
        self.board.clear_marks()
        self.board.play_move(reply)
        self.board.set_interactive(True)  # input during the animation completes it first
        self._set_status(tr_key("solving.your_move"))

    def _solved(self) -> None:
        """The last move was right: `puzzle_solved` is recorded; show success (§7 rule 6)."""
        self._ticker.stop()
        self._update_timer()
        self._sounds.play(Sound.SOLVED)
        self._set_status(tr_key("solving.solved"), Tone.GOOD)
        status = self.refresh_status()
        complete = status.cycle is not None and status.cycle.complete
        self.next_button.setEnabled(not complete)
        if complete:
            self._set_idle_status(status)
        try:
            goal = self._trainer.check_daily_goal()
        except StorageError:
            _log.exception("cannot record the daily goal")  # no popup; solving goes on
            goal = None
        if goal is not None:
            self._pending_goal = goal
            self._when_board_idle(self._goal_timer.start)
        elif not complete:
            self._auto_advance()

    def _auto_advance(self) -> None:
        settings = self._settings.current
        if settings.auto_advance:
            self._when_board_idle(
                lambda: self._schedule(settings.auto_advance_delay_ms, self.load_next)
            )

    def _celebrate(self) -> None:
        """Today's quota was just met: the goal sound and popup (§8)."""
        goal, self._pending_goal = self._pending_goal, None
        if goal is None:
            return
        self._sounds.play(Sound.GOAL)
        choice = self._goal_popup(goal, self._trainer.puzzle_set.name)
        if choice is GoalChoice.DONE:
            self.home_requested.emit()
            return
        cycle = goal.status.cycle
        if cycle is not None and not cycle.complete:
            self._auto_advance()

    def _start_cycle(self) -> None:
        try:
            self._trainer.start_cycle()
        except (StorageError, CycleInProgressError) as exc:
            self._storage_failed(exc)
            return
        self.load_next()

    def _set_idle_status(self, status: TrainingStatus) -> None:
        cycle = status.cycle
        if cycle is None:
            self._set_status(tr_key("solving.plan_first"))
        elif cycle.program_complete:
            self._set_status(tr_key("solving.program_complete"), Tone.GOOD)
        else:
            self._set_status(tr_key("solving.cycle_complete"), Tone.GOOD, cycle=cycle.program_cycle)

    # -- helpers ----------------------------------------------------------------------------

    def _storage_failed(self, exc: Exception) -> None:
        """An event could not be recorded: stop the puzzle and say why."""
        self._cancel_pending()
        self.board.set_interactive(False)
        self._set_status(tr_key("solving.record_failed"), Tone.BAD, error=exc)

    def _schedule(self, delay_ms: int, action: Callable[[], None]) -> None:
        """Run `action` after `delay_ms`, replacing any pending step; 0 runs it at once."""
        self._step.stop()
        if delay_ms <= 0:
            self._step_action = None
            action()
            return
        self._step_action = action
        self._step.start(delay_ms)

    def _run_step(self) -> None:
        action, self._step_action = self._step_action, None
        if action is not None:
            action()

    def _when_board_idle(self, action: Callable[[], None]) -> None:
        """Run `action` once the board's animation queue has drained."""
        if self.board.is_animating():
            self._after_animation = action
        else:
            action()

    def _on_animation_finished(self) -> None:
        action, self._after_animation = self._after_animation, None
        if action is not None:
            action()

    def _cancel_pending(self) -> None:
        self._step.stop()
        self._step_action = None
        self._after_animation = None
        self._ticker.stop()
        self._goal_timer.stop()
        self._pending_goal = None

    def _update_timer(self) -> None:
        if self._solver is not None:
            elapsed = self._solver.elapsed_ms(self._trainer.clock.now())
            self.timer_label.setText(format_elapsed(elapsed))

    def _show_location(self, puzzle_index: int) -> None:
        location = self._trainer.locate(puzzle_index)
        self.puzzle_label.setText(
            tr("solving.position", number=location.index + 1, count=location.count)
        )
        self.section_label.setText(
            tr(
                "solving.section",
                section=location.section.label,
                number=location.index_in_section + 1,
            )
        )

    def _set_status(self, key: str, tone: Tone = Tone.NEUTRAL, /, **params: object) -> None:
        """Show message `key` in the status line; it is re-rendered after a language switch."""
        self._status = (key, params, tone)
        self.status_label.setText(tr(key, **params) if key else "")
        if self.status_label.property("tone") != tone.value:
            self.status_label.setProperty("tone", tone.value)
            style = self.status_label.style()
            style.unpolish(self.status_label)
            style.polish(self.status_label)

    def status_text(self) -> str:
        return self.status_label.text()
