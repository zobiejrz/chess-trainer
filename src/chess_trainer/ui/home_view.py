"""The home screen: training cycles, rated puzzles, then every puzzle set, plus set management.

See SPEC.md §4.2, §8 and §17.6. "Training cycles" has a card for each set with an active run
(Woodpecker training): its current cycle, the day of the cycle, today's quota and progress, its
training streak (§5.5), a start/continue button, and a menu to edit the plan or delete the run; the
section is always shown, with a hint in place of the cards while no set has an active run, and
"History" beside its title opens the ended runs. "Rated puzzles" (`RatedPuzzlesSection`) follows
it, with a row to correct the rated puzzles' mistakes. "Puzzle sets" lists every loadable set as a
row with a play button (free play, §7.3) and a menu to correct its mistakes (§7.5, with how many
there are), plan a training cycle or remove the set (which ends its run). Both menus end with
"About", the set's About dialog, which shows the set's mistakes and can clear them. Sets are
imported and removed here; the sets folder is watched so files dropped in or deleted by hand show
up at once. Cycle and quota figures come from the Qt-free `Trainer`; files go through
`SetLibrary`; the mistake counts come from the caller's source, read once per refresh."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import QFile, QFileSystemWatcher, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QKeySequence, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.endgames import rating as glicko
from chess_trainer.i18n import format_day_month, tr, tr_key
from chess_trainer.scheduling import (
    CycleInProgressError,
    CycleState,
    PlanError,
    RunInProgressError,
)
from chess_trainer.setfile import PuzzleSet, SetFileError
from chess_trainer.settings import SettingsStore
from chess_trainer.solving import Trainer, TrainingStatus
from chess_trainer.stats import Streak
from chess_trainer.storage import (
    ArchiveReason,
    LibraryScan,
    SetEntry,
    SetLibrary,
    SetLibraryError,
    SetProblem,
    StorageError,
)
from chess_trainer.storage.set_info import MistakesInfo, set_info
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.formatting import cycle_name, next_cycle_question, streak_text
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import PlayButton
from chess_trainer.ui.plan_dialog import PlanChooser, PlanRequest, qt_plan_chooser
from chess_trainer.ui.rated_puzzles_section import (
    CorrectSource,
    PoolCheck,
    RatedPuzzlesSection,
    RatingSource,
    StreakSource,
)
from chess_trainer.ui.set_info_dialog import InfoViewer, qt_info_viewer

_log = logging.getLogger(__name__)

type MistakeCounts = Callable[[Mapping[uuid.UUID, int]], Mapping[uuid.UUID, int]]
"""Given each set's puzzle count, how many puzzles each has to correct (§5.4 *Mistakes*)."""

CONTENT_WIDTH = 720
RESCAN_DELAY_MS = 250
"""Folder changes arrive in bursts (copy, rename); rescan once they settle."""

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#setCard, #problem, #setTable { border: 1px solid palette(mid); border-radius: 8px;
                                background: palette(base); }
#setCard[active="true"] { border: 2px solid palette(highlight); }
#setName { font-size: 16px; font-weight: 600; }
#ratingValue { font-size: 22px; font-weight: 600; }
#segment { padding: 3px 10px; font-size: 12px; border: 1px solid palette(mid);
           border-left: none; border-radius: 0; background: palette(base);
           color: palette(placeholder-text); }
#segment:hover { color: palette(text); }
#segment:checked { background: palette(midlight); color: palette(text); font-weight: 600; }
#segment[position="first"] { border-left: 1px solid palette(mid);
                             border-top-left-radius: 6px; border-bottom-left-radius: 6px; }
#segment[position="last"] { border-top-right-radius: 6px; border-bottom-right-radius: 6px; }
#setRow { background: transparent; }
#setRow[first="false"] { border-top: 1px solid palette(mid); }
#rowName { font-size: 15px; }
#statsButton { padding: 8px 12px; }
#menuButton { font-size: 18px; padding: 2px 8px; }
#menuButton::menu-indicator { image: none; }
"""


class _Cancelled(Exception):
    """The user declined a step of a multi-step action."""


def move_to_trash(path: Path) -> bool:
    """Move `path` to the OS trash (§4.2); `False` if the platform cannot."""
    return QFile(str(path)).moveToTrash()


# --- card texts (pure, so they are easy to test) -------------------------------------------


def cycle_text(status: TrainingStatus) -> str:
    cycle = status.cycle
    if cycle is None:
        return ""
    solved = tr("cycle.solved", solved=cycle.solved, total=cycle.puzzle_count)
    return f"{cycle_name(cycle)} · {solved}"


def day_text(status: TrainingStatus) -> str:
    """Days elapsed in the cycle against its length, when it starts, or how it ended."""
    cycle, day = status.cycle, status.cycle_day
    if cycle is None or day is None:
        return ""
    if status.not_started:
        return tr("home.starts_on", date=format_day_month(cycle.start_day))
    if cycle.complete:
        return tr("home.cycle_complete", cycle=cycle.program_cycle)
    text = tr("home.day", day=day, length=cycle.length_days)
    overdue = day - cycle.length_days
    if overdue > 0:
        text += " · " + tr("home.overdue", count=overdue)
    return text


def today_text(status: TrainingStatus) -> str:
    quota = status.quota
    if quota is None or status.not_started:
        return ""
    if status.cycle is not None and status.cycle.complete:
        return ""
    if quota.met:
        return tr("home.today_met", solved=quota.solved_today, quota=quota.quota)
    return tr("home.today_left", solved=quota.solved_today, quota=quota.quota, left=quota.left)


def primary_text(status: TrainingStatus) -> str:
    """The card's main action: start or continue solving, or the run's next cycle."""
    cycle = status.cycle
    if cycle is None:
        return ""
    if cycle.complete:
        return tr("cycle.start", cycle=cycle.program_cycle + 1)
    if status.not_started:
        return tr("home.start_early")
    if cycle.solved == 0:
        return tr("home.start")
    return tr("home.continue")


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


# --- widgets -------------------------------------------------------------------------------


def _source(entry: SetEntry) -> str:
    """The set's size and where it comes from: "3 puzzles · Built-in set"."""
    count = len(entry.puzzle_set.puzzles)
    source = tr("home.built_in") if entry.bundled else (entry.path.name if entry.path else "")
    return f"{tr('home.puzzle_count', count=count)} · {source}"


def _menu_button(menu: QMenu) -> QToolButton:
    button = QToolButton()
    button.setObjectName("menuButton")
    button.setText("⋯")
    button.setToolTip(tr("home.more_actions"))
    button.setAutoRaise(True)
    button.setMenu(menu)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    return button


class SetCard(QFrame):
    """A set under "Training cycles": its run, cycle, today's progress and its training streak
    (§8; the streak is hidden until the set has one)."""

    def __init__(
        self,
        entry: SetEntry,
        status: TrainingStatus,
        *,
        active: bool,
        streak: Streak | None = None,
    ) -> None:
        super().__init__()
        self.entry = entry
        self.status = status
        self.streak = streak or Streak()
        self.setObjectName("setCard")
        self.setProperty("active", active)

        self.name_label = _label(entry.name, "setName")
        self.meta_label = _label(_source(entry), "muted")
        self.cycle_label = _label(cycle_text(status))
        self.day_label = _label(day_text(status))
        self.today_label = _label(today_text(status))
        self.today_bar = QProgressBar()
        self.today_bar.setObjectName("todayBar")
        self.today_bar.setTextVisible(False)
        self.today_bar.setFixedHeight(6)
        quota = status.quota
        target = max(1, quota.quota) if quota is not None else 1
        self.today_bar.setRange(0, target)
        self.today_bar.setValue(min(target, quota.solved_today) if quota is not None else 0)
        if not self.today_label.text():
            self.today_bar.hide()
            self.today_label.hide()
        self.streak_label = _label(streak_text(self.streak), "muted")
        self.streak_label.setToolTip(tr("streak.training_tip"))
        if self.streak.best == 0:  # no streak yet
            self.streak_label.hide()

        self.primary_button = QPushButton(primary_text(status))
        self.primary_button.setObjectName("primaryButton")
        self.primary_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_button.setAutoDefault(True)
        self.stats_button = QPushButton(tr("home.statistics"))
        self.stats_button.setObjectName("statsButton")
        self.stats_button.setToolTip(tr("home.statistics_tip"))
        if status.not_started and status.cycle is not None:
            start = format_day_month(status.cycle.start_day)
            self.primary_button.setToolTip(tr("home.start_early_tip", date=start))

        self.menu = QMenu(self)
        self.edit_plan_action = self.menu.addAction(tr("home.edit_plan_action"))
        self.delete_action = self.menu.addAction(tr("home.delete_action"))
        self.menu.addSeparator()
        self.about_action = self.menu.addAction(tr("set_info.action"))
        self.menu_button = _menu_button(self.menu)

        details = QVBoxLayout()
        details.setSpacing(4)
        details.addWidget(self.name_label)
        details.addWidget(self.meta_label)
        details.addSpacing(8)
        details.addWidget(self.cycle_label)
        details.addWidget(self.day_label)
        details.addWidget(self.today_label)
        details.addWidget(self.today_bar)
        details.addWidget(self.streak_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        buttons.addWidget(self.stats_button)
        buttons.addWidget(self.primary_button)
        buttons.addWidget(self.menu_button)

        layout = QGridLayout(self)
        layout.setContentsMargins(18, 16, 12, 16)
        layout.setHorizontalSpacing(16)
        layout.addLayout(details, 0, 0)
        layout.addLayout(buttons, 0, 1, Qt.AlignmentFlag.AlignTop)
        layout.setColumnStretch(0, 1)


class SetRow(QFrame):
    """A set under "Puzzle sets": its name, a play button (free play, §7.3) and a menu to correct
    its `mistakes` (§7.5), plan a training cycle, remove the set or show its About (§8). `first`
    leaves out the line above the row."""

    def __init__(
        self, entry: SetEntry, status: TrainingStatus, *, first: bool, mistakes: int = 0
    ) -> None:
        super().__init__()
        self.entry = entry
        self.setObjectName("setRow")
        self.setProperty("first", first)
        self.name_label = _label(entry.name, "rowName")
        self.name_label.setToolTip(_source(entry))
        self.play_button = PlayButton()
        self.play_button.setToolTip(tr("home.play_tip"))
        self.play_button.setAccessibleName(tr("home.play_name", set=entry.name))

        self.menu = QMenu(self)
        self.correct_action = self.menu.addAction("")
        self.show_mistakes(mistakes)
        self.menu.addSeparator()
        self.train_action = self.menu.addAction(tr("home.train_action"))
        self.train_action.setVisible(status.needs_plan)  # one run per set at a time
        self.remove_action = self.menu.addAction(tr("home.remove_action"))
        self.remove_action.setEnabled(not entry.bundled)
        if entry.bundled:
            self.remove_action.setText(tr("home.remove_built_in"))
        self.menu.addSeparator()
        self.about_action = self.menu.addAction(tr("set_info.action"))
        self.menu_button = _menu_button(self.menu)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 8, 12, 8)
        layout.setSpacing(8)
        layout.addWidget(self.name_label, 1)
        layout.addWidget(self.play_button)
        layout.addWidget(self.menu_button)

    def show_mistakes(self, count: int) -> None:
        """ "Correct mistakes (n)", or without a count at 0."""
        self.mistakes = count
        self.correct_action.setText(tr("home.correct_action", count=count))


class ProblemRow(QFrame):
    """A file in the sets folder that is not loaded, with the reason (§4.2)."""

    def __init__(self, problem: SetProblem) -> None:
        super().__init__()
        self.problem = problem
        self.setObjectName("problem")
        self.name_label = _label(problem.path.name, "setName")
        self.message_label = _label(problem.message, "muted")
        self.remove_button = QPushButton(tr("home.remove_problem"))
        layout = QGridLayout(self)
        layout.setContentsMargins(18, 12, 12, 12)
        layout.addWidget(self.name_label, 0, 0)
        layout.addWidget(self.message_label, 1, 0)
        layout.addWidget(self.remove_button, 0, 1, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.setColumnStretch(0, 1)


class HomeView(QWidget):
    """Training cycles and every set; training a set emits `open_requested(SetEntry)`, playing
    it freely `play_requested(SetEntry)`, correcting its mistakes `correct_requested(SetEntry)`,
    its statistics `stats_requested(SetEntry)`, the History button `history_requested`. The
    cards and rows are rebuilt after a language switch."""

    open_requested = Signal(object)
    play_requested = Signal(object)
    correct_requested = Signal(object)
    """`SetEntry`: correct the set's mistakes (§7.5)."""
    stats_requested = Signal(object)
    history_requested = Signal()
    rated_requested = Signal(object, object)
    """`(Mode, practice rating or None)`: a run of rated puzzles (§17.6)."""
    rated_correct_requested = Signal()
    """Correct the rated puzzles' mistakes (§7.5, §17.6)."""

    def __init__(
        self,
        library: SetLibrary,
        trainer_for: Callable[[PuzzleSet], Trainer],
        settings: SettingsStore,
        *,
        dialogs: Dialogs | None = None,
        trash: Callable[[Path], bool] = move_to_trash,
        plan: PlanChooser | None = None,
        show_info: InfoViewer | None = None,
        puzzle_rating: RatingSource | None = None,
        puzzle_streak: StreakSource | None = None,
        puzzle_pool_check: PoolCheck | None = None,
        mistake_counts: MistakeCounts | None = None,
        rated_mistakes: CorrectSource | None = None,
        clear_mistakes: Callable[[uuid.UUID], object] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`plan` shows the plan dialog (default: the modal `PlanDialog`), `show_info` a set's
        About (default: the modal `SetInfoDialog`), `puzzle_rating` the user's puzzle rating
        (default: the start rating), `puzzle_streak` the rated-puzzle streak (default: none
        shown), `puzzle_pool_check` reads the rated-puzzle pool in a worker thread (default:
        none, Play offered at once). `mistake_counts` counts the sets' puzzles to correct and
        `rated_mistakes` the rated pool's (default: none); `clear_mistakes` clears one set's
        (`EventStore.clear_mistakes`; without it the About has no Clear button)."""
        super().__init__(parent)
        self._plan = plan or qt_plan_chooser(self)
        self._show_info = show_info or qt_info_viewer(self)
        self._library = library
        self._trainer_for = trainer_for
        self._settings = settings
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self._trash = trash
        self._mistake_counts = mistake_counts
        self._clear_mistakes = clear_mistakes
        self._mistakes: Mapping[uuid.UUID, int] = {}
        """Each set's puzzles to correct, as last read."""
        self._cards: list[SetCard] = []
        self._set_rows: list[SetRow] = []
        self._problems: list[ProblemRow] = []
        self._stale = False
        """The language changed while the screen was hidden."""

        self._texts = Texts()
        self.cycles_title = _label(name="title")
        self._texts.bind(self.cycles_title.setText, "home.cycles_title")
        self.history_button = QPushButton()
        self._texts.bind(self.history_button.setText, "home.history")
        self._texts.bind(self.history_button.setToolTip, "home.history_tip")
        self.history_button.clicked.connect(lambda: self.history_requested.emit())
        cycles_header = QHBoxLayout()
        cycles_header.addWidget(self.cycles_title, 1)
        cycles_header.addWidget(self.history_button)
        self.cycles_empty = _label(name="muted")
        self._texts.bind(self.cycles_empty.setText, "home.cycles_empty")
        self.rated = RatedPuzzlesSection(
            puzzle_rating or glicko.Rating,
            puzzle_pool_check,
            streak_source=puzzle_streak,
            correct_source=rated_mistakes,
        )
        self.rated.play_requested.connect(self.rated_requested)
        self.rated.correct_requested.connect(self.rated_correct_requested)
        self.sets_title = _label(name="title")
        self._texts.bind(self.sets_title.setText, "home.title")
        self.import_button = QPushButton()
        self._texts.bind(self.import_button.setText, "home.import")
        self.import_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Open))
        self._texts.bind(self.import_button.setToolTip, "home.import_tip")
        self.import_button.clicked.connect(self.import_set)
        header = QHBoxLayout()
        header.addWidget(self.sets_title, 1)
        header.addWidget(self.import_button)

        self._list = QVBoxLayout()
        self._list.setSpacing(12)
        self.sets_table = QFrame()
        self.sets_table.setObjectName("setTable")
        self._row_list = QVBoxLayout(self.sets_table)
        self._row_list.setContentsMargins(0, 0, 0, 0)
        self._row_list.setSpacing(0)
        self.problems_caption = _label(name="caption")
        self._texts.bind(self.problems_caption.setText, "home.not_loaded")
        self._problem_list = QVBoxLayout()
        self._problem_list.setSpacing(8)

        column = QWidget()
        column.setMaximumWidth(CONTENT_WIDTH)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(24, 24, 24, 24)
        column_layout.setSpacing(12)
        self.cycles_section = QWidget()
        cycles = QVBoxLayout(self.cycles_section)
        cycles.setContentsMargins(0, 0, 0, 24)
        cycles.setSpacing(12)
        cycles.addLayout(cycles_header)
        cycles.addSpacing(4)
        cycles.addWidget(self.cycles_empty)
        cycles.addLayout(self._list)
        column_layout.addWidget(self.cycles_section)
        column_layout.addWidget(self.rated)
        column_layout.addSpacing(24)
        column_layout.addLayout(header)
        column_layout.addSpacing(4)
        column_layout.addWidget(self.sets_table)
        column_layout.addSpacing(12)
        column_layout.addWidget(self.problems_caption)
        column_layout.addLayout(self._problem_list)
        column_layout.addStretch(1)

        content = QWidget()
        centre = QHBoxLayout(content)
        centre.setContentsMargins(0, 0, 0, 0)
        centre.addStretch(1)
        centre.addWidget(column, 100)
        centre.addStretch(1)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setWidget(content)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)
        self.setStyleSheet(_STYLE)

        # The sets folder is watched so hand-made changes show up (§4.2).
        self._rescan = QTimer(self)
        self._rescan.setSingleShot(True)
        self._rescan.setInterval(RESCAN_DELAY_MS)
        self._rescan.timeout.connect(self._changed_on_disk)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _path: self._rescan.start())
        on_language_changed(self, self.retranslate)

    # -- public -----------------------------------------------------------------------------

    @property
    def library(self) -> SetLibrary:
        return self._library

    def cards(self) -> list[SetCard]:
        return list(self._cards)

    def card(self, set_id: uuid.UUID) -> SetCard | None:
        return next((card for card in self._cards if card.entry.set_id == set_id), None)

    def rows(self) -> list[SetRow]:
        return list(self._set_rows)

    def row(self, set_id: uuid.UUID) -> SetRow | None:
        return next((row for row in self._set_rows if row.entry.set_id == set_id), None)

    def problem_rows(self) -> list[ProblemRow]:
        return list(self._problems)

    def refresh(self) -> LibraryScan:
        """Rescan the sets folder and rebuild every card and row from the event log."""
        self._rescan.stop()
        scan = self._library.scan()
        sets_dir = str(self._library.sets_dir)
        if sets_dir not in self._watcher.directories():
            self._watcher.addPath(sets_dir)

        active_id = self._settings.current.active_set_id
        active = scan.get(active_id) if active_id is not None else None
        active = active or scan.default
        focused = self.focusWidget()
        had_focus = focused is not None and self.isAncestorOf(focused)
        for widget in (*self._cards, *self._set_rows, *self._problems):
            widget.hide()
            widget.deleteLater()
        trainers = [self._trainer_for(entry.puzzle_set) for entry in scan.sets]
        statuses = [trainer.status() for trainer in trainers]
        self._cards = [
            self._make_card(entry, status, entry is active, trainer.streak())
            for entry, status, trainer in zip(scan.sets, statuses, trainers, strict=True)
            if status.cycle is not None  # an active run: Woodpecker training (§8)
        ]
        for card in self._cards:
            self._list.addWidget(card)
        self.cycles_empty.setVisible(not self._cards)
        self.rated.refresh()
        self._mistakes = self._read_mistakes(scan.sets)
        self._set_rows = [
            self._make_row(entry, status, first=number == 0)
            for number, (entry, status) in enumerate(zip(scan.sets, statuses, strict=True))
        ]
        for set_row in self._set_rows:
            self._row_list.addWidget(set_row)
        self._problems = [self._make_problem_row(problem) for problem in scan.problems]
        for row in self._problems:
            self._problem_list.addWidget(row)
        self.problems_caption.setVisible(bool(self._problems))
        if had_focus or self.isVisible():
            self._focus(active.set_id)
        return scan

    def _read_mistakes(self, entries: Sequence[SetEntry]) -> Mapping[uuid.UUID, int]:
        """Each set's puzzles to correct, in one read of the log (§5.4 *Mistakes*)."""
        if self._mistake_counts is None:
            return {}
        try:
            return self._mistake_counts({e.set_id: len(e.puzzle_set.puzzles) for e in entries})
        except Exception:  # a damaged log must not break the page; the log says why
            _log.exception("reading the mistakes failed")
            return {}

    def show_mistakes(self) -> None:
        """Read the sets' puzzles to correct again and show them in the menus (and the rated
        row's), without rebuilding the rows."""
        self._mistakes = self._read_mistakes([row.entry for row in self._set_rows])
        for row in self._set_rows:
            row.show_mistakes(self._mistakes.get(row.entry.set_id, 0))
        self.rated.refresh()

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1); rebuilds the cards and rows now if
        the screen is showing, else when it is next shown."""
        self._texts.apply()
        self._stale = not self.isVisible()
        if not self._stale and (self._set_rows or self._problems):
            self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self.retranslate()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        if self._rescan.isActive():  # the folder changed: read it when shown again
            self._rescan.stop()
            self._stale = True

    def _changed_on_disk(self) -> None:
        if self.isVisible():
            self.refresh()
        else:  # a hidden screen (or a closed window, its event log closed) reads nothing
            self._stale = True

    def import_set(self) -> None:
        """Ask for a `.wpset` file, validate it and copy it into the sets folder (§4.2)."""
        path = self._dialogs.choose_set_file()
        if path is None:
            return
        try:
            entry = self._library.add(path)
        except (sqlite3.Error, SetFileError, SetLibraryError, StorageError, OSError) as exc:
            self._dialogs.error(
                tr("home.import_failed_title"),
                tr("home.import_failed", file=path.name, error=exc),
            )
            return
        self.refresh()
        self._focus(entry.set_id)

    # -- actions ----------------------------------------------------------------------------

    def _make_card(
        self, entry: SetEntry, status: TrainingStatus, active: bool, streak: Streak
    ) -> SetCard:
        card = SetCard(entry, status, active=active, streak=streak)
        card.primary_button.clicked.connect(lambda: self._primary(card))
        card.stats_button.clicked.connect(lambda: self.stats_requested.emit(card.entry))
        card.edit_plan_action.triggered.connect(lambda: self.edit_plan(card.entry))
        card.delete_action.triggered.connect(lambda: self.delete_cycle(card.entry))
        card.about_action.triggered.connect(lambda: self.show_about(card.entry))
        return card

    def _make_row(self, entry: SetEntry, status: TrainingStatus, *, first: bool) -> SetRow:
        row = SetRow(entry, status, first=first, mistakes=self._mistakes.get(entry.set_id, 0))
        row.play_button.clicked.connect(lambda: self.play_requested.emit(row.entry))
        row.correct_action.triggered.connect(lambda: self.correct_requested.emit(row.entry))
        row.train_action.triggered.connect(lambda: self.plan_run(row.entry))
        row.remove_action.triggered.connect(lambda: self._remove(row.entry))
        row.about_action.triggered.connect(lambda: self.show_about(row.entry))
        return row

    def _make_problem_row(self, problem: SetProblem) -> ProblemRow:
        row = ProblemRow(problem)
        row.remove_button.clicked.connect(lambda: self._remove(problem))
        return row

    def _primary(self, card: SetCard) -> None:
        cycle = card.status.cycle
        if card.status.can_start_cycle and cycle is not None:
            self._start_cycle(card.entry, cycle)
        else:
            self.open_requested.emit(card.entry)

    def show_about(self, entry: SetEntry) -> None:
        """Show the set's About (§8), with its mistakes and their Clear button."""
        clear = None if self._clear_mistakes is None else (lambda: self.clear_mistakes(entry))
        mistakes = MistakesInfo(self._mistakes.get(entry.set_id, 0), clear)
        self._show_info(set_info(entry, self._library.first_seen_ms, mistakes))

    def clear_mistakes(self, entry: SetEntry) -> bool:
        """Clear the set's mistakes (the About asked first, §8) and show the new counts;
        whether it worked."""
        if self._clear_mistakes is None:
            return False
        try:
            self._clear_mistakes(entry.set_id)
        except (sqlite3.Error, StorageError) as exc:
            self._dialogs.error(
                tr("mistakes.clear_failed_title"), tr("mistakes.clear_failed", error=exc)
            )
            return False
        self.show_mistakes()
        return True

    def plan_run(self, entry: SetEntry) -> bool:
        """Plan a new run in the plan dialog and record it; the set is then ready on the home
        screen (never opened straight away, §8). Whether a run was planned."""
        trainer = self._trainer_for(entry.puzzle_set)
        today = trainer.status_day()
        plan = self._plan(PlanRequest(entry.name, len(entry.puzzle_set.puzzles), today))
        if plan is None:
            return False
        try:
            trainer.start_run(plan)
        except (sqlite3.Error, StorageError, RunInProgressError, PlanError) as exc:
            self._dialogs.error(tr("home.plan_failed_title"), str(exc))
            self.refresh()
            return False
        self.refresh()
        self._focus(entry.set_id)
        return True

    def delete_cycle(self, entry: SetEntry) -> bool:
        """Confirm, then end the active run as deleted: its card goes, the set stays under
        Puzzle sets and the run is listed in the History (§8). Whether it was deleted."""
        if not self._dialogs.confirm(
            tr("home.delete_cycle_title"),
            tr("home.delete_cycle_text", set=entry.name),
            tr("home.delete_cycle_confirm"),
        ):
            return False
        try:
            self._trainer_for(entry.puzzle_set).archive_run(ArchiveReason.DELETED)
        except (sqlite3.Error, StorageError) as exc:
            self._dialogs.error(tr("home.delete_cycle_failed_title"), str(exc))
            self.refresh()
            return False
        self.refresh()
        return True

    def edit_plan(self, entry: SetEntry) -> bool:
        """Change the plan for the current and remaining cycles of the active run."""
        trainer = self._trainer_for(entry.puzzle_set)
        status = trainer.status()
        cycle = status.cycle
        if cycle is None or status.quota is None:
            return False
        request = PlanRequest(
            entry.name,
            cycle.puzzle_count,
            status.quota.day,
            strategy=cycle.strategy,
            start_day=cycle.start_day,
            first_editable=cycle.program_cycle,
            editing=True,
        )
        plan = self._plan(request)
        if plan is None or plan.strategy == cycle.strategy:
            return False
        # The current cycle is complete and the new plan ends with it: saving completes the
        # run (§6.2), which cannot be undone, so ask first.
        ends_run = cycle.complete and plan.strategy.planned_cycles <= cycle.program_cycle
        if ends_run and not self._dialogs.confirm(
            tr("home.end_run_title"),
            tr("home.end_run_text", set=entry.name, cycle=cycle.program_cycle),
            tr("home.end_run_confirm"),
        ):
            return False
        try:
            trainer.change_plan(plan.strategy)
        except (sqlite3.Error, StorageError, PlanError) as exc:
            self._dialogs.error(tr("home.plan_failed_title"), str(exc))
            self.refresh()
            return False
        self.refresh()
        self._focus(entry.set_id)
        return True

    def _start_cycle(self, entry: SetEntry, cycle: CycleState) -> None:
        """Ask, then start the run's cycle after the complete `cycle` and open the set (§8)."""
        if not self._dialogs.confirm(*next_cycle_question(entry.name, cycle)):
            return
        try:
            self._trainer_for(entry.puzzle_set).start_cycle()
        except (sqlite3.Error, StorageError, CycleInProgressError) as exc:
            self._dialogs.error(tr("home.start_failed_title"), str(exc))
            self.refresh()
            return
        self.open_requested.emit(entry)

    def _remove(self, target: SetEntry | SetProblem) -> None:
        """Move a user set (or a problem file) to the trash; its active run ends and stays in
        the History, with the rest of its history (§4.2, §8)."""
        if target.path is None:
            return  # the built-in set; its action is disabled
        trainer = None
        if isinstance(target, SetEntry):
            trainer = self._trainer_for(target.puzzle_set)
            if trainer.status().cycle is None:
                trainer = None
            key = tr_key("home.remove_training_text") if trainer else tr_key("home.remove_set_text")
            question = tr(key, set=target.name, file=target.path.name)
        else:
            question = tr("home.remove_file_text", file=target.path.name)
        if not self._dialogs.confirm(tr("home.remove_title"), question, tr("home.remove_confirm")):
            return
        try:
            self._library.remove(target, self._trash_or_delete)
        except _Cancelled:
            return
        except (SetLibraryError, OSError) as exc:
            self._dialogs.error(
                tr("home.remove_failed_title"),
                tr("home.remove_failed", file=target.path.name, error=exc),
            )
        else:
            if trainer is not None:
                try:
                    trainer.archive_run(ArchiveReason.SET_REMOVED)
                except (sqlite3.Error, StorageError) as exc:
                    self._dialogs.error(tr("home.delete_cycle_failed_title"), str(exc))
        self.refresh()

    def _trash_or_delete(self, path: Path) -> None:
        """Trash `path`; where the platform has no trash, delete it after asking (§4.2)."""
        if self._trash(path):
            return
        if not self._dialogs.confirm(
            tr("home.delete_title"),
            tr("home.delete_text", file=path.name),
            tr("home.delete_confirm"),
        ):
            raise _Cancelled
        path.unlink()

    def _focus(self, set_id: uuid.UUID) -> None:
        """The set's card under "Training cycles", else its row under "Puzzle sets"."""
        card, row = self.card(set_id), self.row(set_id)
        if card is not None:
            card.primary_button.setFocus()
            self.scroll_area.ensureWidgetVisible(card)
        elif row is not None:
            row.play_button.setFocus()
            self.scroll_area.ensureWidgetVisible(row)
