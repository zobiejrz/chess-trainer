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
switch (§8.1), the status line included. Under the cycle line, training shows the set's streak
(§5.5), re-read after every solve, recorded wrong move and hint; a rated run (not practice)
shows the rated-puzzle streak under its rating.

Premoves (§7 rule 3a): while a puzzle is unsolved and `premoves` is on, the board takes premoves
for the user side whenever the opponent is to move. The controller executes the premove the
moment the turn passes to the user (setup move shown, opponent reply played); it then reaches
the solver like any other move, so it is judged and timed when it is played.

Review (§7.1): `start_review` replays one puzzle of a `ReviewSession` with the same board and
flow, but its solver records nothing, the training figures are hidden, and a solve neither
loads another puzzle nor checks the daily goal. "Show solution" plays the rest of the line;
"Reset" replays from the start; the back button and "Back to statistics" emit
`stats_requested`.

Free play (§7.3): `set_free_play` plays a set's puzzles in random order through a `FreePlay`.
No event is recorded, only a failure's mistake to correct: the panel hides the cycle and today's
progress, shows how far the round has got, and offers "Show solution" (a failure) and the
analysis board as in review; a solve is followed by autoplay (not after the solution was shown)
and never checks the daily goal. Rated puzzles (§17.6) and Correct mistakes (§7.5) are free play
too: `RatedPlay` shows the rating, `CorrectionPlay` how many mistakes are left and whether the
puzzle was corrected, and "All mistakes corrected!" once none is; a correction of the rated
pool, as rated play, shows no puzzle number, About or analysis board.

Autoplay (§7 rule 6): the panel's `AutoplayBox` sets when a completed puzzle or line is followed by
the next one, after the autoplay delay: "On completion" always, "On success" only when it was done
without a wrong move or a hint, "Off" never ("Next" does). Puzzles and openings each have their
own setting; a change applies to the puzzle on the board at once.

Openings (§14.5): `set_opening` trains an opening instead of a puzzle set: the panel swaps the cycle
and today's progress for a Learn / Practice toggle, the opening's two-layer progress bar (in
practice mode with the opening's practice streak, §14.5) and a line selector, numbers the line
"Opening #n of N", writes the expected move in the status line ("Your move: Nf3"; in learn mode on
every turn, in practice mode after a mistake) and never checks a daily goal. `set_practice` plays a
folder's repertoire from the first move (§14.8): the opening's panel without the toggle, progress or
selector, the move shown after a mistake, and nothing recorded.

Hints (§7 rule 9): "Hint" highlights the piece to move, a second click adds an arrow for the
move; each level is recorded as a mistake (in review nothing is recorded).

About (§8, §14.10): the "i" button left of the analysis button, in every mode, pauses the
puzzle when it can (§7.4) and emits `info_requested`; the window shows the About of the set,
the opening or the practised folder. The puzzle stays paused after the dialog closes.

Move navigation (§7.2): four arrow buttons above the controls step through the moves shown so
far (a `MoveHistory`), in training and review alike. Away from the live position the board takes
no input and no premoves; a move the controller has to play (setup, reply, revealed move) first
returns the board to the live position.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from enum import StrEnum

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QGuiApplication,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.clock import Clock
from chess_trainer.i18n import format_day_month, tr, tr_key
from chess_trainer.mistakes import CorrectionPlay
from chess_trainer.openings import (
    MOVE_NUMBER,
    LineGroup,
    OpeningMode,
    OpeningTrainer,
    RepertoirePractice,
    RepertoireSolver,
    line_groups,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.rated_puzzles import Decision, RatedPlay
from chess_trainer.scheduling import CycleInProgressError
from chess_trainer.settings import AutoplayKind, Settings, SettingsStore
from chess_trainer.solving import (
    DailyGoal,
    FreePlay,
    MoveHistory,
    PuzzleSolver,
    ReviewSession,
    SolvePhase,
    Trainer,
    TrainingStatus,
    Verdict,
)
from chess_trainer.stats import Streak
from chess_trainer.storage import Mistake, MistakeKind, StorageError
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.autoplay import AutoplayBox
from chess_trainer.ui.back import BackLabel
from chess_trainer.ui.board import ChessBoardWidget, SquareMark
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.dual_progress import DualProgressBar
from chess_trainer.ui.formatting import (
    cycle_name,
    format_elapsed,
    format_score,
    next_cycle_question,
    streak_text,
)
from chess_trainer.ui.goal_dialog import GoalChoice, GoalPopup, qt_goal_popup
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import AnalysisButton, InfoButton, NavButton, NavIcon, PauseButton
from chess_trainer.ui.rated_puzzles_section import MODE_NAMES as RATED_MODE_NAMES
from chess_trainer.ui.rated_puzzles_section import rating_text
from chess_trainer.ui.sound import Sound, SoundService, move_sound
from chess_trainer.ui.theme import board_theme
from chess_trainer.ui.widgets import GroupedComboBox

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
#status[tone="good"] {{ color: #ffffff; background: {GREEN}; }}
#status[tone="bad"] {{ color: #ffffff; background: {BAD}; }}
#modeButton {{ padding: 5px 10px; }}
#modeButton:checked {{ font-weight: 600; }}
#review {{ font-size: 13px; font-weight: 700; color: #ffffff; background: {GREEN};
          padding: 6px 10px; border-radius: 6px; }}
"""


class Tone(StrEnum):
    """Colour of the status line."""

    NEUTRAL = "neutral"
    GOOD = "good"
    BAD = "bad"


def rated_progress(play: RatedPlay) -> str:
    """Rated puzzles' panel line: the puzzles played, then the latest decision with the rating
    and its change, then in a rated mode the rated-puzzle streak (§17.6)."""
    lines = [tr("rated_puzzles.progress", count=play.played)]
    decision = play.decision
    if decision is not None:
        success = decision.attempt.success
        if play.rated:
            key = tr_key("rated_puzzles.solved") if success else tr_key("rated_puzzles.failed")
            change = f"{decision.change:+d}"
            lines.append(tr(key, rating=rating_text(decision.after), change=change))
        else:
            solved = tr_key("rated_puzzles.practice_solved")
            lines.append(tr(solved if success else tr_key("rated_puzzles.practice_failed")))
    if play.rated:  # practice neither extends nor breaks it (§5.5)
        lines.append(streak_text(play.streak()))
    return "\n".join(lines)


def correction_progress(play: CorrectionPlay) -> str:
    """Correct mistakes' panel line: the mistakes left, then whether the latest decided puzzle
    was corrected (§7.5)."""
    lines = [tr("mistakes.left", count=play.remaining)]
    decision = play.decision
    if decision is not None:
        corrected = decision.kind is MistakeKind.CORRECTED
        lines.append(tr(tr_key("mistakes.corrected") if corrected else tr_key("mistakes.not_yet")))
    return "\n".join(lines)


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


BACK_HOME = BackLabel(tr_key("common.back_home"), tr_key("common.back_home_tip"))
BACK_OPENINGS = BackLabel(tr_key("openings.back"), tr_key("openings.back_tip"))
Solver = PuzzleSolver | RepertoireSolver
"""What can be on the board: a puzzle or opening line, or a game of repertoire practice."""
PRACTICE_CAPTIONS = {
    chesscore.WHITE: tr_key("openings.repertoire.caption_white"),
    chesscore.BLACK: tr_key("openings.repertoire.caption_black"),
}
MODE_NAMES = {
    OpeningMode.LEARN: tr_key("openings.mode.learn"),
    OpeningMode.PRACTICE: tr_key("openings.mode.practice"),
}
MODE_TIPS = {
    OpeningMode.LEARN: tr_key("openings.mode.learn_tip"),
    OpeningMode.PRACTICE: tr_key("openings.mode.practice_tip"),
}


class SolvingView(QWidget):
    """Solve the active set's puzzles in order, one presentation at a time (§7)."""

    home_requested = Signal()
    """The user asked to go back to the home screen."""
    stats_requested = Signal()
    """In review: the user asked to go back to the statistics."""
    analysis_requested = Signal(object)
    """In review: the puzzle's moves so far, to open on the analysis board (an `Opened`)."""
    info_requested = Signal()
    """The "i" button: show the About of what is being solved (the puzzle is paused first)."""

    def __init__(
        self,
        trainer: Trainer,
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        goal_popup: GoalPopup | None = None,
        confirm: Callable[[str, str, str], bool] | None = None,
    ) -> None:
        """`goal_popup` shows the daily-goal popup (default: the modal `GoalDialog`); `confirm`
        asks before the next cycle starts (`Dialogs.confirm`; default: a Qt message box)."""
        super().__init__(parent)
        self._trainer = trainer
        self._opening: OpeningTrainer | None = None
        """The opening being trained (§14.5); `None` while training `_trainer`'s set."""
        self._line_rows: dict[int, int] = {}
        """The line selector's row of each of the opening's lines (by line index)."""
        self._line_moves: dict[int, str] = {}
        """Each line's moves after its group's, as the selector shows them."""
        self._line_headers: dict[int, LineGroup] = {}
        """The line selector's header rows: the group each one heads."""
        self._practice: RepertoirePractice | None = None
        """The repertoire being practised (§14.8); then `_opening` is `None`."""
        self._back = BACK_HOME
        """The back button's text and tooltip while training."""
        self._goal_popup = goal_popup or qt_goal_popup(self)
        self._confirm = confirm or QtDialogs(self).confirm
        self._pending_goal: DailyGoal | None = None
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._solver: Solver | None = None
        self._review: ReviewSession | None = None
        """The puzzle being reviewed; `None` while training."""
        self._free_play: FreePlay | None = None
        """The set being played freely (§7.3); `None` while training."""
        self._revealing = False
        """In review: the rest of the solution is being played (§7.1)."""
        self._halted = False
        """Recording failed: the puzzle on the board takes no more moves."""
        self._history: MoveHistory | None = None
        """The moves shown so far in this presentation, and which position is shown (§7.2)."""
        self._live_interactive = False
        """Whether the board takes moves at the live position (it never does elsewhere)."""
        self._navigated_solved = False
        """The user stepped through the solved puzzle: no auto-advance from it (§7.2)."""
        self._autoplay_due = False
        """The puzzle is done and only autoplay decides whether the next one follows."""
        self._after_animation: Callable[[], None] | None = None
        self._paused = False
        """The board is hidden and the time stopped (§7.4)."""
        self._resume_step: tuple[int, Callable[[], None]] | None = None
        """The step pending when paused: its remaining delay and action."""
        self._resume_ticker = False
        self._pause_disabled: list[QWidget] = []
        """The controls the pause disabled, enabled again on resume."""
        self._texts = Texts()
        self._stale = False
        """The language changed while the view was hidden."""
        self._status: tuple[str, dict[str, object], Tone] = ("", {}, Tone.NEUTRAL)
        self._rollover_hour: int | None = None
        """The rollover hour the shown progress was read with (§6.1)."""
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
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self._on_application_state)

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
        self.back_button.setObjectName("backButton")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self.back_button.clicked.connect(self._go_back)
        self.review_label = _label(name="review")
        self.review_note = _label(name="muted")
        self.set_label = _label(self._trainer.puzzle_set.name, "setName")
        self.cycle_label = _label(name="muted")
        self.streak_label = _label(name="muted")
        self._texts.bind(self.streak_label.setToolTip, "streak.training_tip")
        self.practice_label = _label(name="muted")
        self.today_label = _label(name="today")
        self.today_bar = QProgressBar()
        self.today_bar.setTextVisible(False)
        self.today_bar.setFixedHeight(6)
        self.today_note = _label(name="muted")
        self.mode_buttons: dict[OpeningMode, QPushButton] = {}
        self._mode_group = QButtonGroup(self)
        modes = QHBoxLayout()
        modes.setContentsMargins(0, 8, 0, 0)
        modes.setSpacing(0)
        for mode in OpeningMode:
            mode_button = QPushButton()
            mode_button.setObjectName("modeButton")
            mode_button.setCheckable(True)
            mode_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._texts.bind(mode_button.setText, MODE_NAMES[mode])
            self._texts.bind(mode_button.setToolTip, MODE_TIPS[mode])
            mode_button.clicked.connect(
                lambda _checked=False, mode=mode: self.set_opening_mode(mode)
            )
            self._mode_group.addButton(mode_button)
            self.mode_buttons[mode] = mode_button
            modes.addWidget(mode_button)
        modes.addStretch(1)
        self.opening_bar = DualProgressBar()
        self.opening_progress_label = _label(name="muted")
        self.opening_streak_label = _label(name="muted")
        self._texts.bind(self.opening_streak_label.setToolTip, "streak.opening_tip")
        self.line_combo = GroupedComboBox(wrap_before=MOVE_NUMBER)
        self.line_combo.setSizeAdjustPolicy(
            GroupedComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.line_combo.setMinimumContentsLength(12)
        self.line_combo.activated.connect(self._on_line_chosen)
        line_caption = _label(name="caption")
        self._texts.bind(line_caption.setText, "openings.line_caption")
        self.opening_box = QWidget()
        opening_layout = QVBoxLayout(self.opening_box)
        opening_layout.setContentsMargins(0, 0, 0, 0)
        opening_layout.setSpacing(6)
        opening_layout.addLayout(modes)
        opening_layout.addSpacing(8)
        opening_layout.addWidget(self.opening_bar)
        opening_layout.addWidget(self.opening_progress_label)
        opening_layout.addWidget(self.opening_streak_label)
        opening_layout.addSpacing(8)
        opening_layout.addWidget(line_caption)
        opening_layout.addWidget(self.line_combo)
        self.puzzle_label = _label()
        self.section_label = _label(name="muted")
        self.rating_label = _label(name="muted")
        self.status_label = _label(name="status")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.timer_label = _label(format_elapsed(0), "timer")
        self.pause_button = PauseButton()
        self.pause_button.clicked.connect(self.toggle_pause)
        self.next_button = QPushButton()
        self._texts.bind(self.next_button.setText, "solving.next")
        self.next_button.setObjectName("primaryButton")
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.setShortcut(QKeySequence(Qt.Key.Key_Return))
        self.next_button.clicked.connect(self.load_next)
        self.hint_button = QPushButton()
        self._texts.bind(self.hint_button.setText, "solving.hint")
        self._texts.bind(self.hint_button.setToolTip, "solving.hint_tip")
        self.hint_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hint_button.clicked.connect(self.show_hint)
        self.start_cycle_button = QPushButton()
        self.start_cycle_button.setObjectName("primaryButton")
        self.start_cycle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_cycle_button.clicked.connect(self._start_cycle)
        self.show_solution_button = QPushButton()
        self._texts.bind(self.show_solution_button.setText, "review.show_solution")
        self._texts.bind(self.show_solution_button.setToolTip, "review.show_solution_tip")
        self.show_solution_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_solution_button.clicked.connect(self.show_solution)
        self.reset_button = QPushButton()
        self._texts.bind(self.reset_button.setText, "review.reset")
        self._texts.bind(self.reset_button.setToolTip, "review.reset_tip")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.clicked.connect(self.reset_review)
        self.stats_button = QPushButton()
        self._texts.bind(self.stats_button.setText, "review.back_to_stats")
        self.stats_button.setObjectName("primaryButton")
        self.stats_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stats_button.clicked.connect(lambda: self.stats_requested.emit())
        self.autoplay_box = AutoplayBox(self._settings, AutoplayKind.PUZZLES)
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

        self.info_button = InfoButton()
        self.info_button.clicked.connect(self.show_info)
        self.analysis_button = AnalysisButton()
        self.analysis_button.clicked.connect(self._request_analysis)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        header.addStretch(1)
        header.addWidget(self.info_button)
        header.addWidget(self.analysis_button)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addSpacing(4)
        layout.addWidget(self.review_label)
        layout.addWidget(self.review_note)
        layout.addWidget(self.set_label)
        layout.addWidget(self.cycle_label)
        layout.addWidget(self.streak_label)
        layout.addWidget(self.practice_label)
        layout.addWidget(self.opening_box)
        today_caption = _label(name="caption")
        self._texts.bind(today_caption.setText, "solving.today_caption")
        today = QWidget()
        today_layout = QVBoxLayout(today)
        today_layout.setContentsMargins(0, 16, 0, 0)
        today_layout.setSpacing(6)
        today_layout.addWidget(today_caption)
        today_layout.addWidget(self.today_label)
        today_layout.addWidget(self.today_bar)
        today_layout.addWidget(self.today_note)
        layout.addWidget(today)
        layout.addSpacing(16)
        self.puzzle_caption = _label(name="caption")
        self._texts.bind(self.puzzle_caption.setText, "solving.puzzle_caption")
        layout.addWidget(self.puzzle_caption)
        layout.addWidget(self.puzzle_label)
        layout.addWidget(self.section_label)
        layout.addWidget(self.rating_label)
        layout.addSpacing(16)
        layout.addWidget(self.status_label)
        layout.addSpacing(8)
        timer_row = QHBoxLayout()
        timer_row.setSpacing(12)
        timer_row.addStretch(1)
        timer_row.addWidget(self.timer_label)
        timer_row.addWidget(self.pause_button)
        timer_row.addStretch(1)
        layout.addLayout(timer_row)
        layout.addStretch(1)
        layout.addLayout(navigation)
        layout.addWidget(self.hint_button)
        layout.addWidget(self.next_button)
        layout.addWidget(self.start_cycle_button)
        layout.addWidget(self.show_solution_button)
        layout.addWidget(self.reset_button)
        layout.addWidget(self.stats_button)
        layout.addSpacing(6)
        layout.addWidget(self.autoplay_box)
        self._today = today
        self._update_pause()
        self._apply_mode()
        self._update_nav()

    def _nav_buttons(self) -> tuple[NavButton, NavButton, NavButton, NavButton]:
        return (self.first_button, self.previous_button, self.forward_button, self.last_button)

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

    def set_trainer(self, trainer: Trainer, *, back: BackLabel = BACK_HOME) -> None:
        """Switch to another set; call `load_next` to present its next puzzle. `back` names the
        back button's text and tooltip (an opening returns to opening training, §14.5)."""
        self._back = back
        self._cancel_pending()
        self._set_interactive(False)
        self._trainer = trainer
        self._opening = None
        self._practice = None
        self._free_play = None
        self._solver = None
        self._set_history(None)
        self._leave_review()
        self._update_premoves()
        self._apply_mode()
        self.refresh_status()

    @property
    def opening(self) -> OpeningTrainer | None:
        """The opening being trained (§14.5), or `None` while training a puzzle set."""
        return self._opening

    def set_opening(self, opening: OpeningTrainer, *, back: BackLabel = BACK_OPENINGS) -> None:
        """Train `opening` (§14.5); call `load_next` to present its next line."""
        self._back = back
        self._cancel_pending()
        self._set_interactive(False)
        self._opening = opening
        self._practice = None
        self._free_play = None
        self._solver = None
        self._set_history(None)
        self._leave_review()
        self._update_premoves()
        self._fill_line_combo(opening)
        self._apply_mode()
        self.refresh_status()

    @property
    def practice(self) -> RepertoirePractice | None:
        """The repertoire being practised (§14.8), or `None`."""
        return self._practice

    def set_practice(
        self, practice: RepertoirePractice, *, back: BackLabel = BACK_OPENINGS
    ) -> None:
        """Practise `practice`'s repertoire (§14.8); call `load_next` to start a game."""
        self._back = back
        self._cancel_pending()
        self._set_interactive(False)
        self._opening = None
        self._practice = practice
        self._free_play = None
        self._solver = None
        self._set_history(None)
        self._leave_review()
        self._update_premoves()
        self._apply_mode()
        self.refresh_status()

    @property
    def free_play(self) -> FreePlay | None:
        """The set being played freely (§7.3), or `None`."""
        return self._free_play

    def set_free_play(self, free_play: FreePlay, *, back: BackLabel = BACK_HOME) -> None:
        """Play `free_play`'s puzzles in random order, recording nothing (§7.3); call
        `load_next` to present the first."""
        self._back = back
        self._cancel_pending()
        self._set_interactive(False)
        self._opening = None
        self._practice = None
        self._free_play = free_play
        if isinstance(free_play, RatedPlay | CorrectionPlay):
            free_play.on_decided = self._play_decided
        self._solver = None
        self._set_history(None)
        self._leave_review()
        self._update_premoves()
        self._apply_mode()
        self.refresh_status()

    def set_opening_mode(self, mode: OpeningMode) -> None:
        """Switch the opening's mode; the line on the board is left unfinished (§14.5)."""
        opening = self._opening
        if opening is None:
            return
        opening.set_mode(mode)
        self._show_opening_mode()
        self.load_next()

    def _fill_line_combo(self, opening: OpeningTrainer) -> None:
        """The selector's rows: the lines grouped under their shared moves (§14.5); the texts come
        with the progress (`_refresh_opening`)."""
        combo = self.line_combo
        combo.clear()
        self._line_rows.clear()
        self._line_moves.clear()
        self._line_headers.clear()
        for group in line_groups(opening.puzzle_set.puzzles):
            if group.moves or combo.count():  # a first group sharing no move needs no header
                self._line_headers[combo.count()] = group
                combo.add_header("")
            for label in group.lines:
                self._line_rows[label.index] = combo.count()
                self._line_moves[label.index] = label.moves
                combo.addItem("", label.index)
        combo.setCurrentIndex(self._line_rows.get(0, -1))

    def _on_line_chosen(self, row: int) -> None:
        index = self.line_combo.itemData(row)
        if isinstance(index, int):
            self.choose_line(index)

    def choose_line(self, index: int) -> None:
        """Present line `index` of the opening in the current mode (the line selector)."""
        opening = self._opening
        if opening is None or not 0 <= index < opening.line_count:
            return
        self._leave_review()
        self._present(opening.solver_for(index))

    @property
    def solver(self) -> PuzzleSolver | None:
        """The puzzle on the board, or `None` when there is nothing to solve (or a game of
        repertoire practice is on the board: `practice_game`)."""
        return self._solver if isinstance(self._solver, PuzzleSolver) else None

    @property
    def practice_game(self) -> RepertoireSolver | None:
        """The game of repertoire practice on the board (§14.8), or `None`."""
        return self._solver if isinstance(self._solver, RepertoireSolver) else None

    @property
    def review(self) -> ReviewSession | None:
        """The puzzle being reviewed, or `None` while training."""
        return self._review

    def start_review(self, session: ReviewSession) -> None:
        """Replay `session`'s puzzle from the start; nothing is recorded (§7.1)."""
        self._review = session
        self._apply_mode()
        self._present(session.new_solver())

    def reset_review(self) -> None:
        """Replay the reviewed puzzle from the pre-setup position."""
        if self._review is not None:
            self._present(self._review.new_solver())

    def end_review(self) -> None:
        """Stop reviewing; call `load_next` to train again."""
        self._cancel_pending()
        self._set_interactive(False)
        self._solver = None
        self._set_history(None)
        self._leave_review()
        self._update_premoves()

    @property
    def history(self) -> MoveHistory | None:
        """The moves shown so far in the puzzle on the board (§7.2)."""
        return self._history

    def go_to_first(self) -> None:
        """Show the puzzle's pre-setup position (§7.2)."""
        self._navigate(0)

    def go_back(self) -> None:
        """Show the position one ply earlier (§7.2)."""
        if self._history is not None:
            self._navigate(self._history.shown_ply - 1)

    def go_forward(self) -> None:
        """Show the position one ply later (§7.2)."""
        if self._history is not None:
            self._navigate(self._history.shown_ply + 1)

    def go_to_live(self) -> None:
        """Show the live position: the current ply, or the end of a solved puzzle (§7.2)."""
        if self._history is not None:
            self._navigate(self._history.live_ply)

    def show_hint(self) -> None:
        """Level 1 highlights the piece to move, level 2 adds the move as an arrow; each level
        is recorded as a mistake (§7 rule 9). The board's other annotations are cleared."""
        solver = self._solver
        if solver is None or not self._can_hint():
            return
        try:
            hint = solver.hint()
        except (sqlite3.Error, StorageError) as exc:
            self._storage_failed(exc)
            return
        annotations = self.board.annotations()
        annotations.clear()
        annotations.toggle_highlight(hint.square, AnnotationColor.YELLOW)
        if hint.level >= 2:
            annotations.toggle_arrow(hint.square, hint.move.to_square, AnnotationColor.BLUE)
        self.board.update()
        self._mistake_recorded()  # a hint is a recorded mistake (§7 rule 9)

    def show_solution(self) -> None:
        """In review and free play: play the rest of the line, both sides, at the normal pace
        (§7.1, §7.3)."""
        solver = self._solver
        if not self._unrecorded() or solver is None or self._revealing:
            return
        if solver.phase is SolvePhase.SOLVED:
            return
        if self._free_play is not None:
            # showing the solution fails the puzzle, before its setup move too (§7.3, §17.3)
            try:
                self._free_play.forfeit(solver.elapsed_ms(self._clock().now()))
            except (sqlite3.Error, StorageError) as exc:
                self._storage_failed(exc)
                return
        self._revealing = True
        self._set_interactive(False)
        self._update_premoves()
        self._update_review_buttons()
        self._set_status(tr_key("review.showing_solution"))
        if solver.phase is SolvePhase.USER_TO_MOVE:
            self._when_board_idle(self._reveal_user_move)
        elif solver.phase is SolvePhase.AWAITING_SETUP and self._step_action is not None:
            self._schedule(0, self._play_setup)  # not started yet: no need to wait for it
        # Otherwise the setup move or the opponent's reply is under way and continues it.

    def apply_settings(self, settings: Settings) -> None:
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_show_legal_moves(settings.show_legal_moves)
        self.board.set_highlight_last_move(settings.highlight_last_move)
        self._update_premoves()
        if settings.rollover_hour != self._rollover_hour:  # the only setting progress depends on
            self._rollover_hour = settings.rollover_hour
            self.refresh_status()

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1); the texts that come from the event
        log are re-read now if the view is showing, else when it is next shown."""
        self._texts.apply()
        self._mode_texts()
        self._update_pause()
        self._stale = not self.isVisible()
        if self._stale:
            return
        if self._review is None:
            self.refresh_status()
        key, params, tone = self._status
        self._set_status(key, tone, **params)
        if self._solver is not None:
            self._show_location()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self.retranslate()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        """Use a fresh scan of the installed piece sets (e.g. one was just added)."""
        self._piece_sets = piece_sets
        self.board.set_theme(board_theme(self._settings.current, piece_sets))

    def load_next(self) -> None:
        """Present the next unsolved puzzle of the cycle in set order (§7 rules 1, 7), or free
        play's next puzzle (§7.3); ends a review."""
        self._leave_review()
        opening, practice = self._opening, self._practice
        if self._free_play is not None:
            self._present(self._free_play.next_solver())
        elif practice is not None:
            self._present(practice.next_solver())
        else:
            self._present(opening.next_solver() if opening else self._trainer.next_solver())

    def _present(self, solver: Solver | None) -> None:
        """Show `solver`'s puzzle from the pre-setup position and schedule its setup move."""
        self._cancel_pending()
        self._solver = solver
        self._update_pause()
        self._set_history(None if solver is None else MoveHistory(solver.board()))
        self._halted = False
        self._revealing = False
        self._navigated_solved = False
        self._update_premoves()
        self._update_review_buttons()
        self.next_button.setEnabled(False)
        self.timer_label.setText(format_elapsed(0))
        if self._review is None:
            status = self.refresh_status()
            if solver is None:
                self._set_interactive(False)
                self.puzzle_label.setText("—")
                self.section_label.clear()
                self.rating_label.hide()
                self._set_idle_status(status)
                return
            if self._opening is not None and isinstance(solver, PuzzleSolver):
                self.line_combo.setCurrentIndex(self._line_rows[solver.puzzle_index])
        assert solver is not None
        self._show_location()
        self.board.set_board(solver.board(), orientation=solver.user_side)
        self._set_interactive(False)
        white = solver.user_side == chesscore.WHITE
        side = tr_key("solving.you_play_white") if white else tr_key("solving.you_play_black")
        self._set_status(side)
        # without a setup move (repertoire practice as White, §14.8) the user moves at once
        delay = self._settings.current.setup_move_delay_ms if solver.setup_move else 0
        self._schedule(delay, self._play_setup)

    def refresh_status(self) -> TrainingStatus | None:
        """Re-read cycle and daily progress from the event log and show them; for an opening
        its progress instead (and `None`), for repertoire practice its lines and for free play
        its round (and `None`)."""
        if self._free_play is not None:
            self._refresh_free_play()
            return None
        if self._practice is not None:
            self._refresh_practice()
            return None
        if self._opening is not None:
            self._refresh_opening()
            return None
        status = self._trainer.status()
        cycle, quota = status.cycle, status.quota
        if cycle is None:
            self.cycle_label.setText(
                tr("solving.run_finished") if status.finished else tr("home.no_plan")
            )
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
        # Never a new run (§8), and never from a review (§7.1).
        self.start_cycle_button.setVisible(status.can_start_cycle and self._review is None)
        if cycle is not None:
            self.start_cycle_button.setText(tr("cycle.start", cycle=cycle.program_cycle + 1))
        self._refresh_streak()
        return status

    def _refresh_streak(self) -> None:
        """Show the set's training streak as the event log has it (§5.5, §8)."""
        self.streak_label.setText(streak_text(self._trainer.streak()))

    def shutdown(self) -> None:
        """Stop every pending step and timer (the window is closing)."""
        self._cancel_pending()
        self._set_interactive(False)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    # -- puzzle flow ------------------------------------------------------------------------

    def _play_setup(self) -> None:
        """Animate the opponent's setup move; the puzzle is shown once it lands (§7 rule 2)."""
        solver = self._solver
        assert solver is not None
        self._go_live()
        move = solver.setup_move
        if move is None:  # the user moves first (§14.8)
            self._setup_shown()
            return
        self._sounds.play(move_sound(solver.board(), move))
        self._after_animation = self._setup_shown
        self._record_shown(move)
        self.board.play_move(move)

    def _setup_shown(self) -> None:
        solver = self._solver
        assert solver is not None
        try:
            solver.mark_shown()
        except (sqlite3.Error, StorageError) as exc:
            self._storage_failed(exc)
            return
        self._ticker.start()
        if self._revealing:
            self._continue_reveal()
            return
        self._set_interactive(True)
        self._show_your_move()
        self.board.execute_premove()  # last: it may be judged at once

    def _on_user_move(self, move: chesscore.Move) -> None:
        solver = self._solver
        if solver is None or solver.phase is not SolvePhase.USER_TO_MOVE:
            return  # not expected: the board only accepts input on the user's turn
        before = solver.board()
        try:
            verdict = solver.try_move(move)
        except (sqlite3.Error, StorageError) as exc:
            self._storage_failed(exc)
            return
        settings = self._settings.current
        if verdict is Verdict.WRONG:
            self._sounds.play(Sound.WRONG)
            if self._opening is not None or self._practice is not None:  # §14.5, §14.8
                self._show_your_move(mistake=True)
            else:
                self._set_status(tr_key("solving.wrong"), Tone.BAD)
            self._mistake_recorded()
            self.board.reject_move(settings.wrong_move_display_ms)
            return
        self._record_shown(move)
        self.board.clear_marks()
        self.board.set_mark(move.to_square, SquareMark.CORRECT)
        self._set_interactive(False)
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
        self._go_live()
        before = solver.board()
        reply = solver.play_opponent_reply()
        self._sounds.play(move_sound(before, reply))
        self.board.clear_marks()
        self._record_shown(reply)
        self.board.play_move(reply)
        if self._revealing:
            self._continue_reveal()
            return
        self._set_interactive(True)  # input during the animation completes it first
        self._show_your_move()
        self.board.execute_premove()  # last: it may be judged at once

    def _reveal_user_move(self) -> None:
        """Show solution: play the user's next solution move as if it were made (§7.1)."""
        solver = self._solver
        assert solver is not None and self._unrecorded()
        move = solver.expected_move
        assert move is not None
        self._go_live()
        before = solver.board()
        verdict = solver.try_move(move)  # a review solver records nothing
        self._sounds.play(move_sound(before, move))
        self.board.clear_marks()
        self._record_shown(move)
        self.board.play_move(move)
        if verdict is Verdict.SOLVED:
            self._solved()
            return
        delay = self._settings.current.opponent_reply_delay_ms
        self._when_board_idle(lambda: self._schedule(delay, self._play_reply))

    def _continue_reveal(self) -> None:
        """Show solution: the user's next move follows after the reply delay."""
        delay = self._settings.current.opponent_reply_delay_ms
        self._when_board_idle(lambda: self._schedule(delay, self._reveal_user_move))

    def _solved(self) -> None:
        """The last move was right: `puzzle_solved` is recorded; show success (§7 rule 6).
        A review records nothing and stays on the puzzle (§7.1); free play records nothing and
        moves on, unless the solution was shown (§7.3)."""
        self._ticker.stop()
        self._update_timer()
        self._update_premoves()
        self._update_pause()
        if self._unrecorded():
            revealed, self._revealing = self._revealing, False
            if not revealed:
                self._sounds.play(Sound.SOLVED)
            if revealed:
                self._set_status(tr_key("review.solution_shown"))
            else:
                self._set_status(tr_key("solving.solved"), Tone.GOOD)
            self._update_review_buttons()
            if self._review is None:  # free play
                correction = self._free_play
                if isinstance(correction, CorrectionPlay) and correction.remaining == 0:
                    self._set_idle_status(None)  # the last one corrected: nothing follows
                    return
                self.next_button.setEnabled(True)
                if not revealed:
                    self._auto_advance()
            return
        self._sounds.play(Sound.SOLVED)
        practice = self._practice is not None
        done = tr_key("openings.repertoire.complete") if practice else tr_key("solving.solved")
        self._set_status(done, Tone.GOOD)
        status = self.refresh_status()
        if status is None:  # an opening or practice: no cycle and no daily goal (§14.5, §14.8)
            self.next_button.setEnabled(True)
            self._auto_advance()
            return
        # the run's last planned cycle: the run has ended and has no cycle any more (§6.2)
        complete = status.cycle is None or status.cycle.complete
        self.next_button.setEnabled(not complete)
        if complete:
            self._set_idle_status(status)
        try:
            goal = self._trainer.check_daily_goal()
        except sqlite3.Error, StorageError:
            _log.exception("cannot record the daily goal")  # no popup; solving goes on
            goal = None
        if goal is not None:
            self._pending_goal = goal
            self._when_board_idle(self._goal_timer.start)
        elif not complete:
            self._auto_advance()

    def _auto_advance(self) -> None:
        """The puzzle is done and nothing else holds it: autoplay decides (§7 rule 6)."""
        self._autoplay_due = True
        self._when_board_idle(self._autoplay)

    def _autoplay(self) -> None:
        """Schedule the next puzzle after the delay if autoplay says so for this one."""
        solver = self._solver
        if not self._autoplay_due or self._navigated_solved or solver is None:
            return
        settings = self._settings.current
        perfect = solver.wrong_attempts == 0 and solver.hints_used == 0
        if settings.autoplay(self._autoplay_kind()).plays_next(perfect=perfect):
            self._schedule(settings.auto_advance_delay_ms, self.load_next)

    def _autoplay_changed(self) -> None:
        """The user chose another autoplay: a done puzzle follows the new choice at once."""
        if not self._autoplay_due or self.board.is_animating():
            return  # nothing waits for it, or `_autoplay` runs once the board is idle
        self._step.stop()
        self._step_action = None
        self._autoplay()

    def _autoplay_kind(self) -> AutoplayKind:
        """Openings and repertoire practice have their own autoplay (§14.5, §14.8)."""
        opening = self._opening is not None or self._practice is not None
        return AutoplayKind.OPENINGS if opening else AutoplayKind.PUZZLES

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
        cycle = self._trainer.status().cycle
        if cycle is not None and not self._confirm(
            *next_cycle_question(self._trainer.puzzle_set.name, cycle)
        ):
            return
        try:
            self._trainer.start_cycle()
        except (sqlite3.Error, StorageError, CycleInProgressError) as exc:
            self._storage_failed(exc)
            return
        self.load_next()

    def _set_idle_status(self, status: TrainingStatus | None) -> None:
        if self._free_play is not None:  # only a correction ends (§7.5)
            self._set_status(tr_key("mistakes.all_corrected"), Tone.GOOD)
            return
        if status is None:  # an opening in learn mode with every line learned
            self._set_status(tr_key("openings.all_learned"), Tone.GOOD)
            return
        cycle = status.cycle
        if status.finished:
            self._set_status(tr_key("solving.program_complete"), Tone.GOOD)
        elif cycle is None:
            self._set_status(tr_key("solving.plan_first"))
        else:
            self._set_status(tr_key("solving.cycle_complete"), Tone.GOOD, cycle=cycle.program_cycle)

    # -- helpers ----------------------------------------------------------------------------

    def _storage_failed(self, exc: Exception) -> None:
        """An event could not be recorded: stop the puzzle and say why."""
        self._cancel_pending()
        self._halted = True
        self._update_pause()
        self._update_premoves()
        self._set_interactive(False)
        self._set_status(tr_key("solving.record_failed"), Tone.BAD, error=exc)

    def _go_back(self) -> None:
        if self._review is not None:
            self.stats_requested.emit()
        else:
            self.home_requested.emit()

    def _unrecorded(self) -> bool:
        """A review or free play is on the board: nothing is recorded (§7.1, §7.3)."""
        return self._review is not None or self._free_play is not None

    def _training(self) -> bool:
        """Woodpecker training of `_trainer`'s set: no review, free play or opening."""
        return not self._unrecorded() and self._opening is None and self._practice is None

    def _mistake_recorded(self) -> None:
        """A wrong move or a hint was recorded: it breaks the training streak, or an opening's
        practice streak (§5.5)."""
        if self._training():
            self._refresh_streak()
        elif self._opening is not None and not self._unrecorded():
            self._show_opening_streak(self._opening.progress().streak)

    def _leave_review(self) -> None:
        if self._review is not None:
            self._review = None
            self._revealing = False
            self._apply_mode()

    def _apply_mode(self) -> None:
        """Show the panel for training, a review (§7.1) or free play (§7.3)."""
        reviewing = self._review is not None
        free = self._free_play is not None and not reviewing
        practice = self._practice is not None and not reviewing
        opening = (self._opening is not None and not reviewing) or practice
        # review and free play never touch the cycle or the quota (§7.1, §7.3); an opening has
        # neither (§14.5)
        training = not reviewing and not opening and not free
        self.cycle_label.setVisible(training)
        self.streak_label.setVisible(training)
        self._today.setVisible(training)
        self.next_button.setVisible(not reviewing)
        self.puzzle_caption.setVisible(not opening)
        self.puzzle_label.setVisible(not practice)
        self.section_label.setVisible(not opening)
        self.opening_box.setVisible(opening and not practice)
        self.practice_label.setVisible(practice or free)
        play = self._free_play
        pool = isinstance(play, CorrectionPlay) and play.rated_pool
        rated = (isinstance(play, RatedPlay) or pool) and not reviewing
        for widget in (self.review_label, self.review_note, self.analysis_button):
            widget.setVisible(reviewing or free)
        self.review_note.setVisible(reviewing or (free and not isinstance(play, RatedPlay)))
        self.analysis_button.setVisible(reviewing or (free and not rated))
        # a pool puzzle's place in the pool means nothing to the user; the pool has no About
        self.puzzle_caption.setVisible(not opening and not rated)
        self.puzzle_label.setVisible(not practice and not rated)
        self.section_label.setVisible(not opening and not rated)
        self.info_button.setVisible(not rated)
        self.reset_button.setVisible(reviewing)
        self.autoplay_box.setVisible(not reviewing)  # a review never moves on (§7.1)
        self.autoplay_box.set_kind(self._autoplay_kind())
        if not training:
            self.start_cycle_button.hide()
        if not reviewing:
            self.stats_button.hide()
            if not free:
                self.show_solution_button.hide()
        if self._review is not None:
            name = self._review.puzzle_set.name
        elif self._free_play is not None:
            name = self._free_play.name
        elif self._practice is not None:
            name = self._practice.name
        elif self._opening is not None:
            name = self._opening.puzzle_set.name
        else:
            name = self._trainer.puzzle_set.name
        self.set_label.setText(name)
        self._mode_texts()
        self._update_review_buttons()

    def _set_back_text(self, text: str, tip: str) -> None:
        # `setText` replaces the shortcut with the text's mnemonic (none, as "&" is escaped)
        self.back_button.setText(text.replace("&", "&&"))
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self.back_button.setToolTip(tip)

    def _mode_texts(self) -> None:
        """The texts that depend on the mode, in the current language."""
        review = self._review
        if review is None:
            self._set_back_text(self._back.text(), self._back.tip())
            opening = self._opening is not None or self._practice is not None
            self.next_button.setText(
                tr(tr_key("openings.next") if opening else tr_key("solving.next"))
            )
            play = self._free_play
            if isinstance(play, RatedPlay):
                if play.practice_at is not None:
                    text = tr("rated_puzzles.label_practice", rating=play.practice_at)
                else:
                    text = tr("rated_puzzles.label_rated", mode=tr(RATED_MODE_NAMES[play.mode]))
                self.review_label.setText(text)
            elif isinstance(play, CorrectionPlay):
                pool = play.rated_pool
                self.review_label.setText(
                    tr(tr_key("mistakes.label_rated") if pool else tr_key("mistakes.label"))
                )
                self.review_note.setText(tr("mistakes.note"))
            elif play is not None:
                self.review_label.setText(tr("free_play.label"))
                self.review_note.setText(tr("free_play.note"))
            return
        self._set_back_text(tr("review.back"), tr("review.back_tip"))
        self.review_note.setText(tr("review.note"))
        self.review_label.setText(
            tr("review.label", number=review.puzzle_index + 1, set=review.puzzle_set.name)
        )

    def show_info(self) -> None:
        """Pause the puzzle if it can be (§7.4), then ask for the About of the set, opening or
        folder (§14.10); only the pause button resumes."""
        self.pause()
        self.info_requested.emit()

    def _request_analysis(self) -> None:
        """In review and free play: the moves shown so far (§7.2) from the pre-setup position
        (§15.6)."""
        from chess_trainer.analysis import from_line  # PGN and the analysis code: when asked

        history, solver = self._history, self.solver
        if self._review is not None:
            puzzle_set, index = self._review.puzzle_set, self._review.puzzle_index
        elif self._free_play is not None and solver is not None:
            puzzle_set, index = self._free_play.puzzle_set, solver.puzzle_index
        else:
            return
        if history is None:
            return
        number = index + 1
        name = tr("analysis.puzzle_name", set=puzzle_set.name, number=number)
        self.analysis_requested.emit(
            from_line(
                history.board(0),
                history.moves,
                history.shown_ply,
                self.board.orientation(),
                name,
                event=puzzle_set.name,
                round_number=number,
            )
        )

    def _update_review_buttons(self) -> None:
        """In review and free play: Show solution while unsolved; in review, Back to statistics
        once solved."""
        if not self._unrecorded():
            return
        solver = self._solver
        solved = solver is not None and solver.phase is SolvePhase.SOLVED
        self.show_solution_button.setVisible(solver is not None and not solved)
        self.show_solution_button.setEnabled(solver is not None and not self._revealing)
        self.stats_button.setVisible(solved and self._review is not None)

    def _update_premoves(self) -> None:
        """Offer premoves for the user side while the puzzle on the board is unsolved."""
        solver = self._solver
        if (
            solver is None
            or solver.phase is SolvePhase.SOLVED
            or self._revealing
            or self._halted
            or self._browsing()
            or not self._settings.current.premoves
        ):
            self.board.set_premove_color(None)
        else:
            self.board.set_premove_color(solver.user_side)

    # -- move navigation (§7.2) -------------------------------------------------------------

    def _set_interactive(self, interactive: bool) -> None:
        """Whether the board takes moves at the live position; away from it, it never does."""
        self._live_interactive = interactive
        if not self._browsing():
            self.board.set_interactive(interactive)
        self._update_hint()

    def _can_hint(self) -> bool:
        """A hint is offered while the user is to move at the live position (§7 rule 9)."""
        solver = self._solver
        return (
            solver is not None
            and solver.phase is SolvePhase.USER_TO_MOVE
            and self._live_interactive
            and not self._browsing()
            and not self._halted
            and not self._revealing
        )

    def _update_hint(self) -> None:
        self.hint_button.setEnabled(self._can_hint())

    def _browsing(self) -> bool:
        """An earlier position than the live one is shown."""
        return self._history is not None and not self._history.at_live

    def _set_history(self, history: MoveHistory | None) -> None:
        self._history = history
        self._update_nav()

    def _record_shown(self, move: chesscore.Move) -> None:
        """`move` is being played on the board at the live position."""
        assert self._history is not None and self._history.at_live
        self._history.push(move)
        self._update_nav()

    def _navigate(self, ply: int) -> None:
        """Show the position after `ply` moves, with the sound of the move stepped over."""
        history, solver = self._history, self._solver
        if history is None or solver is None:
            return
        self.board.finish_animations()  # may land a pending move and extend the history
        if self._history is not history:
            return  # finishing it advanced to the next puzzle
        ply = max(0, min(ply, history.live_ply))
        shown = history.shown_ply
        if ply == shown:
            return
        if solver.phase is SolvePhase.SOLVED:
            self._navigated_solved = True  # looking back at a solved puzzle: no auto-advance
            self._step.stop()
            self._step_action = None
        if ply < shown:
            move = history.moves[ply]
            self._sounds.play(move_sound(history.board(ply), move))
        else:
            move = history.moves[ply - 1]
            self._sounds.play(move_sound(history.board(ply - 1), move))
        self.board.clear_marks()
        self._step_board(ply, animate=abs(ply - shown) == 1)
        self.board.set_interactive(self._live_interactive and history.at_live)
        self._update_premoves()
        self._update_nav()

    def _go_live(self) -> None:
        """Return the board to the live position at once, before the controller plays on it."""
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
        """Take back or replay moves on the board from the shown ply to `ply`; programmatic
        moves keep the annotations (§8)."""
        history = self._history
        assert history is not None
        shown = history.shown_ply
        history.go(ply)
        for _ in range(shown - ply):
            self.board.undo_move(animate=animate)
        for move in history.moves[shown:ply]:
            self.board.play_move(move, animate=animate)

    def _update_nav(self) -> None:
        """Back buttons while an earlier position exists, forward ones until the live one."""
        history = self._history
        back = history is not None and history.can_go_back
        forward = history is not None and history.can_go_forward
        self.first_button.setEnabled(back)
        self.previous_button.setEnabled(back)
        self.forward_button.setEnabled(forward)
        self.last_button.setEnabled(forward)
        self._update_hint()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.board.premove() is not None:
            self.board.cancel_premove()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """A right-click anywhere in the view cancels the premove (the board does its own)."""
        if event.button() == Qt.MouseButton.RightButton:
            self.board.cancel_premove()
        super().mousePressEvent(event)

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
        self._autoplay_due = False
        self._ticker.stop()
        self._goal_timer.stop()
        self._pending_goal = None
        self._resume_step = None
        self._resume_ticker = False
        if self._paused:  # a new puzzle, a failure or leaving the page: no longer paused
            self._paused = False
            self.board.set_paused(False)
            self._enable_after_pause()
        self._update_pause()

    def _clock(self) -> Clock:
        if self._review is not None:
            return self._review.clock
        if self._free_play is not None:
            return self._free_play.clock
        if self._practice is not None:
            return self._practice.clock
        if self._opening is not None:
            return self._opening.clock
        return self._trainer.clock

    def _update_timer(self) -> None:
        if self._solver is not None:
            elapsed = self._solver.elapsed_ms(self._clock().now())
            self.timer_label.setText(format_elapsed(elapsed))

    # -- pause (§7.4) -----------------------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self._paused

    def _can_pause(self) -> bool:
        """A puzzle on the board and not solved; also before its setup move."""
        solver = self._solver
        return solver is not None and solver.phase is not SolvePhase.SOLVED and not self._halted

    def toggle_pause(self) -> None:
        if self._paused:
            self.resume()
        else:
            self.pause()

    def pause(self) -> None:
        """Hide the board and stop the time and the pending step (§7.4)."""
        if self._paused or not self._can_pause():
            return
        self.board.cancel_premove()
        self.board.finish_animations()  # may land the setup move or a reply and schedule a step
        solver = self._solver
        if solver is None or not self._can_pause():
            return
        self._paused = True
        if self._step_action is not None and self._step.isActive():
            self._resume_step = (max(0, self._step.remainingTime()), self._step_action)
        self._step.stop()
        self._step_action = None
        self._resume_ticker = self._ticker.isActive()
        self._ticker.stop()
        solver.pause(self._clock().now())
        self._update_timer()
        self.board.set_paused(True)
        controls: list[QWidget] = [
            self.hint_button,
            self.next_button,
            self.show_solution_button,
            self.reset_button,
            self.line_combo,
            self.analysis_button,
            *self._nav_buttons(),
            *self.mode_buttons.values(),
        ]
        self._pause_disabled = [control for control in controls if control.isEnabled()]
        for control in self._pause_disabled:
            control.setEnabled(False)
        self._update_pause()

    def resume(self) -> None:
        """Show the board again and go on where the pause stopped (§7.4)."""
        if not self._paused:
            return
        self._paused = False
        if self._solver is not None:
            self._solver.resume(self._clock().now())
        self.board.set_paused(False)
        self._enable_after_pause()
        self._update_pause()
        if self._resume_ticker:
            self._ticker.start()
        self._resume_ticker = False
        step, self._resume_step = self._resume_step, None
        if step is not None:
            self._schedule(*step)

    def _enable_after_pause(self) -> None:
        for control in self._pause_disabled:
            control.setEnabled(True)
        self._pause_disabled = []

    def _update_pause(self) -> None:
        paused = self._paused
        self.pause_button.set_paused(paused)
        self.pause_button.setEnabled(paused or self._can_pause())
        if paused:
            self.pause_button.setToolTip(tr("solving.resume_tip"))
            self.pause_button.setAccessibleName(tr("solving.resume"))
        else:
            self.pause_button.setToolTip(tr("solving.pause_tip"))
            self.pause_button.setAccessibleName(tr("solving.pause"))

    def _on_application_state(self, state: Qt.ApplicationState) -> None:
        """Minimised or another application active: pause (§7.4)."""
        if state != Qt.ApplicationState.ApplicationActive and self.isVisible():
            self.pause()

    def _show_location(self) -> None:
        """Where the puzzle on the board is in its set; nothing for repertoire practice."""
        review, opening, solver = self._review, self._opening, self._solver
        if not isinstance(solver, PuzzleSolver):
            self.section_label.clear()
            self.rating_label.hide()
            return
        puzzle_index = solver.puzzle_index
        if review is None and opening is not None:
            self.puzzle_label.setText(
                tr("openings.position", number=puzzle_index + 1, count=opening.line_count)
            )
            self.section_label.clear()
            self.rating_label.hide()
            return
        if review is not None:
            location = review.locate()
        elif self._free_play is not None:
            location = self._free_play.locate(puzzle_index)
        else:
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
        rating = solver.puzzle.rating
        self.rating_label.setVisible(rating is not None)
        if rating is not None:
            self.rating_label.setText(tr("solving.rating", rating=rating))

    # -- openings (§14.5) -------------------------------------------------------------------

    def _refresh_opening(self) -> None:
        """Show the opening's mode, progress and line list as the event log has them."""
        opening = self._opening
        assert opening is not None
        self._show_opening_mode()
        progress = opening.progress()
        self.opening_bar.set_values(progress.learn, progress.practice)
        self.opening_progress_label.setText(
            tr(
                "openings.panel_progress",
                learned=progress.learned_count,
                count=opening.line_count,
                score=format_score(progress.practice),
            )
        )
        self._show_opening_streak(progress.streak)
        for line in progress.lines:
            key = (
                tr_key("openings.line_item_learned")
                if line.learned
                else tr_key("openings.line_item")
            )
            moves = self._line_moves[line.index]
            text = tr(key, number=line.index + 1, moves=moves)
            self.line_combo.setItemText(self._line_rows[line.index], text)
        for row, group in self._line_headers.items():
            continued = group.branch != group.moves
            text = (
                tr("openings.line_group_continued", moves=group.branch)
                if continued
                else group.moves
            )
            self.line_combo.setItemText(row, text)

    def _refresh_practice(self) -> None:
        practice = self._practice
        assert practice is not None
        key = PRACTICE_CAPTIONS[practice.side]
        caption = tr(key, count=practice.line_count)
        self.practice_label.setText(f"{caption}\n{tr('openings.repertoire.note')}")

    def _refresh_free_play(self) -> None:
        free_play = self._free_play
        assert free_play is not None
        if isinstance(free_play, RatedPlay):
            self.practice_label.setText(rated_progress(free_play))
            return
        if isinstance(free_play, CorrectionPlay):
            self.practice_label.setText(correction_progress(free_play))
            return
        self.practice_label.setText(
            tr("free_play.progress", played=free_play.played, count=free_play.count)
        )

    def _play_decided(self, _decision: Decision | Mistake) -> None:
        """A rated puzzle was decided, or a mistake corrected or not: show the new rating
        (§17.6), or the mistakes left (§7.5)."""
        if self._free_play is not None:
            self._refresh_free_play()

    def _show_opening_mode(self) -> None:
        if self._opening is not None:
            self.mode_buttons[self._opening.mode].setChecked(True)
            practice = self._opening.mode is OpeningMode.PRACTICE
            self.opening_streak_label.setVisible(practice)

    def _show_opening_streak(self, streak: Streak) -> None:
        """The opening's practice streak (§14.5), shown in practice mode."""
        self.opening_streak_label.setText(streak_text(streak))

    def _show_your_move(self, *, mistake: bool = False) -> None:
        """ "Your move", or for an opening "Your move: Nf3" when the move is shown (§14.5): in
        learn mode on every turn, in practice mode and repertoire practice after a mistake (kept
        in the wrong colour)."""
        solver, opening = self._solver, self._opening
        move = None if solver is None else solver.expected_move
        learn = opening is not None and opening.mode is OpeningMode.LEARN
        shown = learn or (mistake and (opening is not None or self._practice is not None))
        if self._review is None and shown and solver is not None and move is not None:
            san = solver.board().san(move)
            self._set_status(
                tr_key("openings.your_move"), Tone.BAD if mistake else Tone.NEUTRAL, move=san
            )
        else:
            self._set_status(tr_key("solving.your_move"))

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
