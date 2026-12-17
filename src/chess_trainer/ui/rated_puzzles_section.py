"""The puzzle page's "Rated puzzles" section. See SPEC.md §17.6.

One card with three rows (`ui/rated_card.py`): the user's puzzle rating (provisional marked, the
RD as a tooltip) and rated-puzzle streak (§5.5, once there is one) with a compact Normal / Hard /
Harder segmented choice (Normal first; kept for the run of the app) and a play button;
"Practice at a fixed rating", a spin box (it follows the rating, rounded to its steps, until the
user changes it in that run) with a play button; and "Correct mistakes", how many of the pool's
puzzles are to correct (§7.5) with a play button. The rating, the streak and that count come from
the caller's sources (derived from the attempt and mistake rows, §5.4, §5.5, §17.5); the buttons
only ask for a run (`play_requested`, `correct_requested`).

With a `pool_check` (the app's: reading the bundled pool, §17.2), the section runs it in a worker
thread when first shown, as the endgame page checks its pool (§12.14): meanwhile the play buttons
are disabled with "Loading the puzzles…"; a pool that does not read keeps them disabled and says
so, with a request to reinstall the app. The count of mistakes is read only once the pool has
(it needs the pool's size). Results reach the widget only through its slots.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QVBoxLayout, QWidget

from chess_trainer.endgames import rating as glicko
from chess_trainer.i18n import tr, tr_key
from chess_trainer.rated_puzzles import PoolError
from chess_trainer.stats import Streak
from chess_trainer.storage import Mode
from chess_trainer.ui.formatting import streak_text
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.rated_card import MODE_NAMES as MODE_NAMES
from chess_trainer.ui.rated_card import MODES as MODES
from chess_trainer.ui.rated_card import CardKeys, RatedCard, label
from chess_trainer.ui.rated_card import rating_text as rating_text
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

KEYS = CardKeys(
    name=tr_key("rated_puzzles.card_title"),
    caption=tr_key("rated_puzzles.rating_caption"),
    rating_tip=tr_key("rated_puzzles.rating_tip"),
    rating_tip_provisional=tr_key("rated_puzzles.rating_tip_provisional"),
    mode_tips={
        Mode.NORMAL: tr_key("rated_puzzles.normal_tip"),
        Mode.HARD: tr_key("rated_puzzles.hard_tip"),
        Mode.HARDER: tr_key("rated_puzzles.harder_tip"),
    },
    play=tr_key("rated_puzzles.play"),
    practice_title=tr_key("rated_puzzles.practice_title"),
    practice_hint=tr_key("rated_puzzles.practice_hint"),
    practice_rating_tip=tr_key("rated_puzzles.practice_rating_tip"),
    practice=tr_key("rated_puzzles.practice"),
    correct_title=tr_key("rated_puzzles.correct_title"),
    correct_hint=tr_key("rated_puzzles.correct_hint"),
    correct=tr_key("rated_puzzles.correct"),
)

type RatingSource = Callable[[], glicko.Rating]
type StreakSource = Callable[[], Streak]
type PoolCheck = Callable[[], object]
"""Reads the pool; raises `PoolError` when it does not read."""
type CorrectSource = Callable[[], int]
"""How many of the pool's puzzles are to correct; called once the pool has read."""

CHECK_WAIT_MS = 2000
"""How long closing waits for a running pool check (it only reads a bundled file)."""


class _PoolChecker(QObject):
    """Runs the pool check off the UI thread: `done` carries `None` or the problem's text."""

    done = Signal(object)
    finished = Signal()

    def __init__(self, check: PoolCheck) -> None:
        super().__init__()
        self._check = check

    @Slot()
    def run(self) -> None:
        try:
            self._check()
            self.done.emit(None)
        except PoolError as exc:
            self.done.emit(str(exc))
        except Exception as exc:  # a bug must not leave the buttons disabled silently
            _log.exception("checking the rated-puzzle pool failed")
            self.done.emit(f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class RatedPuzzlesSection(QWidget):
    """The section's title and its card of two rows."""

    play_requested = Signal(object, object)
    """`(Mode, practice rating or None)`."""
    correct_requested = Signal()
    """Correct the pool's mistakes (§7.5)."""

    def __init__(
        self,
        rating_source: RatingSource,
        pool_check: PoolCheck | None = None,
        parent: QWidget | None = None,
        *,
        streak_source: StreakSource | None = None,
        correct_source: CorrectSource | None = None,
    ) -> None:
        """`streak_source` reads the rated-puzzle streak (default: none, no streak shown),
        `correct_source` the count of puzzles to correct (default: none, no count shown)."""
        super().__init__(parent)
        self._rating_source = rating_source
        self._streak_source = streak_source
        self._correct_source = correct_source
        self._pool_check = pool_check
        self.rating = glicko.Rating()
        self.streak = Streak()
        self.to_correct: int | None = None
        """The pool's puzzles to correct; `None` until read."""
        self.pool_ready: bool | None = True if pool_check is None else None
        """Whether the pool reads: `None` until checked."""
        self.pool_problem: str | None = None
        self._check_thread: QThread | None = None
        self._checker: _PoolChecker | None = None
        self._texts = Texts()

        self.title = label("title")
        self._texts.bind(self.title.setText, "rated_puzzles.title")
        self.card = RatedCard(KEYS)
        self.streak_label = self.card.streak_label
        self._texts.bind(self.streak_label.setToolTip, "streak.rated_tip")
        self.rating_label = self.card.rating_label
        self.mode_buttons = self.card.mode_buttons
        self.play_button = self.card.play_button
        self.practice_spin = self.card.practice_spin
        self.practice_button = self.card.practice_button
        assert self.card.correct_button is not None and self.card.correct_hint is not None
        self.correct_button = self.card.correct_button
        self.correct_hint = self.card.correct_hint
        self.play_button.clicked.connect(self.play)
        self.practice_button.clicked.connect(self.practice)
        self.correct_button.clicked.connect(self.correct)
        self.status_label = label("muted")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.title)
        layout.addSpacing(4)
        layout.addWidget(self.card)
        layout.addWidget(self.status_label)
        on_language_changed(self, self.retranslate)
        self.refresh()
        self._show_status()

    @property
    def mode(self) -> Mode:
        """The chosen rated mode (kept for the run)."""
        return self.card.mode

    def refresh(self) -> None:
        """Read the rating and the streak again (after an attempt, Erase data, a restore or
        merge)."""
        try:
            self.rating = self._rating_source()
        except Exception:  # a damaged log must not break the page; the log says why
            _log.exception("reading the puzzle rating failed")
            self.rating = glicko.Rating()
        self.card.show_rating(self.rating)
        try:
            self.streak = Streak() if self._streak_source is None else self._streak_source()
        except Exception:  # as for the rating
            _log.exception("reading the puzzle streak failed")
            self.streak = Streak()
        self._show_streak()
        self._read_to_correct()

    def _read_to_correct(self) -> None:
        """The pool's puzzles to correct, once the pool has read (§17.6)."""
        if self._correct_source is None or not self.pool_ready:
            return
        try:
            self.to_correct = self._correct_source()
        except Exception:  # as for the rating
            _log.exception("reading the rated puzzles' mistakes failed")
            self.to_correct = None
        self.card.show_to_correct(self.to_correct)

    def retranslate(self) -> None:
        self._texts.apply()
        self._show_status()
        self._show_streak()

    def _show_streak(self) -> None:
        """The streak line, hidden until there is a streak (§17.6)."""
        self.card.show_streak(streak_text(self.streak) if self.streak.best > 0 else None)

    def play(self) -> None:
        """Ask for a run of rated puzzles in the chosen mode (once the pool reads)."""
        if self.pool_ready:
            self.play_requested.emit(self.mode, None)

    def practice(self) -> None:
        """Ask for a run of practice at the spin box's rating (nothing is rated)."""
        if self.pool_ready:
            self.play_requested.emit(Mode.PRACTICE, self.card.practice_value)

    def correct(self) -> None:
        """Ask to correct the pool's mistakes (§7.5)."""
        if self.pool_ready:
            self.correct_requested.emit()

    # --- the pool check -------------------------------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.pool_ready is None and self._check_thread is None:
            self._start_check()

    def _start_check(self) -> None:
        assert self._pool_check is not None
        thread = QThread(self)
        checker = _PoolChecker(self._pool_check)
        checker.moveToThread(thread)
        thread.started.connect(checker.run)
        checker.done.connect(self._on_checked)
        checker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._on_check_thread_finished)
        self._check_thread, self._checker = thread, checker
        thread.start()

    @Slot(object)
    def _on_checked(self, problem: str | None) -> None:
        self.pool_ready = problem is None
        self.pool_problem = problem
        if problem is not None:
            _log.error("the rated-puzzle pool does not read: %s", problem)
        self._show_status()
        self._read_to_correct()

    @Slot()
    def _on_check_thread_finished(self) -> None:
        thread, checker = self._check_thread, self._checker
        self._check_thread = self._checker = None
        if checker is not None:
            checker.deleteLater()
        if thread is not None:
            thread.deleteLater()

    def shutdown(self) -> None:
        """Wait (briefly) for a running pool check before the window goes."""
        if self._check_thread is not None:
            stop_thread(self._check_thread, CHECK_WAIT_MS)

    def _show_status(self) -> None:
        ready = bool(self.pool_ready)
        self.play_button.setEnabled(ready)
        self.practice_button.setEnabled(ready)
        self.correct_button.setEnabled(ready)
        if self.pool_ready is None:
            self.status_label.setText(tr("rated_puzzles.loading"))
        elif self.pool_problem is not None:
            self.status_label.setText(tr("rated_puzzles.unavailable", detail=self.pool_problem))
        else:
            self.status_label.clear()
        self.status_label.setVisible(not ready)
