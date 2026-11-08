"""The endgame training page: one Rated endgames card. See SPEC.md §12.14, §8; DESIGN §16 of
docs/endgames/DESIGN.md.

The card shows the user's endgame rating (provisional marked, the RD as a tooltip), a Normal /
Hard / Harder choice (kept for the run) and Play, *Practice at a fixed rating* (a spin box and
Practice) and Statistics. Rated endgames need the bundled position pool and both engines: when
the page is shown it reads the pool and checks Stockfish and Maia-3 in a worker thread, once per
run and again after the engine settings change. Meanwhile Play and Practice wait ("Checking the
engines…"); a missing or invalid engine is named with *Set up engines…*, a pool that does not
read with a request to reinstall. Statistics is always available.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.clock import Clock
from chess_trainer.endgames import rating as glicko
from chess_trainer.endgames.picker import (
    MODE_OFFSETS,
    PRACTICE_MAX,
    PRACTICE_MIN,
    PRACTICE_STEP,
    practice_rating,
)
from chess_trainer.endgames.pool import Pool, PoolProblem, load_pool
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.status import MaiaStatus, StockfishStatus
from chess_trainer.i18n import tr, tr_key
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.storage import EventStore, Mode
from chess_trainer.ui.board_card import card_page
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.settings_engines import MaiaCheck, StockfishCheck, problem_text
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#ratedCard { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#cardTitle { font-size: 18px; font-weight: 600; }
#rating { font-size: 34px; font-weight: 600; }
#modeButton { padding: 5px 12px; }
#modeButton:checked { font-weight: 600; }
#problem { color: palette(text); }
"""

CARD_WIDTH = 440
CHECK_WAIT_MS = 100
"""How long closing the window waits for a running check (it ends on its own, ≤ 30 s)."""

MODES = (Mode.NORMAL, Mode.HARD, Mode.HARDER)
MODE_NAMES = {
    Mode.NORMAL: tr_key("endgames.mode.normal"),
    Mode.HARD: tr_key("endgames.mode.hard"),
    Mode.HARDER: tr_key("endgames.mode.harder"),
}
MODE_TIPS = {
    Mode.NORMAL: tr_key("endgames.page.normal_tip"),
    Mode.HARD: tr_key("endgames.page.hard_tip"),
    Mode.HARDER: tr_key("endgames.page.harder_tip"),
}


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


def current_rating(store: EventStore, clock: Clock) -> glicko.Rating:
    """The user's endgame rating now, from the attempt rows (§12.11)."""
    points = glicko.history(store.endgame_attempts())
    return glicko.current(points, clock.now().ts_ms)


def rating_text(rating: glicko.Rating) -> str:
    """`1032`, or `1000?` while provisional (§12.11)."""
    key = tr_key("endgames.rating_provisional") if rating.provisional else tr_key("endgames.rating")
    return tr(key, rating=rating.shown)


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
    """The Rated endgames card (§12.14)."""

    play_requested = Signal(object, object)
    """(`Mode`, the practice rating or `None`): open the session (§12.15)."""
    stats_requested = Signal()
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
    ) -> None:
        """`check_stockfish` and `check_maia` replace the real engine checks (tests)."""
        super().__init__(parent)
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
        self._practice_touched = False
        self.pool_result: Pool | PoolProblem | None = None
        self.stockfish_result: StockfishStatus | EngineProblem | None = None
        self.maia_result: MaiaStatus | EngineProblem | None = None
        self.rating = glicko.Rating()
        self._build()
        self.setStyleSheet(_STYLE)
        unsubscribe = settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)
        self.refresh()

    # --- construction -------------------------------------------------------------------------

    def _label(self, name: str | None = None, key: str | None = None) -> QLabel:
        label = QLabel()
        if name is not None:
            label.setObjectName(name)
        label.setWordWrap(True)
        if key is not None:
            self._texts.bind(label.setText, key)
        return label

    def _button(self, key: str, *, primary: bool = False) -> QPushButton:
        button = QPushButton()
        self._texts.bind(button.setText, key)
        if primary:
            button.setObjectName("primaryButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _build(self) -> None:
        self.title_label = self._label("title", tr_key("endgames.title"))
        self.card = QFrame()
        self.card.setObjectName("ratedCard")
        self.card.setMaximumWidth(CARD_WIDTH)
        card = QVBoxLayout(self.card)
        card.setContentsMargins(20, 16, 20, 20)
        card.setSpacing(10)
        self.card_title = self._label("cardTitle", tr_key("endgames.page.card_title"))
        self.intro_label = self._label("muted", tr_key("endgames.page.intro"))
        self.rating_caption = self._label("muted", tr_key("endgames.page.rating_caption"))
        self.rating_label = self._label("rating")
        for widget in (self.card_title, self.intro_label, self.rating_caption, self.rating_label):
            card.addWidget(widget)

        self.status_label = self._label("problem")
        self.engines_button = self._button(tr_key("endgames.page.set_up_engines"))
        self.engines_button.clicked.connect(self.engines_requested.emit)
        card.addWidget(self.status_label)
        card.addWidget(self.engines_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_buttons: dict[Mode, QPushButton] = {}
        modes = QHBoxLayout()
        modes.setSpacing(4)
        for mode in MODES:
            button = QPushButton()
            button.setObjectName("modeButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._texts.bind(button.setText, MODE_NAMES[mode])
            self._texts.bind(button.setToolTip, MODE_TIPS[mode], offset=MODE_OFFSETS[mode])
            self.mode_group.addButton(button)
            self.mode_buttons[mode] = button
            modes.addWidget(button)
        modes.addStretch(1)
        self.mode_buttons[Mode.NORMAL].setChecked(True)
        self.play_button = self._button(tr_key("endgames.page.play"), primary=True)
        self.play_button.clicked.connect(self.play)
        card.addSpacing(4)
        card.addLayout(modes)
        card.addWidget(self.play_button)

        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setStyleSheet("color: palette(mid);")
        card.addSpacing(6)
        card.addWidget(rule)
        self.practice_title = self._label(key=tr_key("endgames.page.practice_title"))
        self.practice_hint = self._label("muted", tr_key("endgames.page.practice_hint"))
        self.practice_spin = QSpinBox()
        self.practice_spin.setRange(PRACTICE_MIN, PRACTICE_MAX)
        self.practice_spin.setSingleStep(PRACTICE_STEP)
        self.practice_spin.setValue(glicko.Rating().serving)
        self.practice_spin.valueChanged.connect(self._on_practice_edited)
        self.practice_button = self._button(tr_key("endgames.page.practice"))
        self.practice_button.clicked.connect(self.practice)
        practice = QHBoxLayout()
        practice.addWidget(self.practice_spin)
        practice.addWidget(self.practice_button)
        practice.addStretch(1)
        card.addWidget(self.practice_title)
        card.addWidget(self.practice_hint)
        card.addLayout(practice)

        card.addSpacing(6)
        self.stats_button = self._button(tr_key("endgames.page.statistics"))
        self.stats_button.clicked.connect(self.stats_requested.emit)
        card.addWidget(self.stats_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.scroll_area, column = card_page()
        column.addWidget(self.title_label)
        column.addSpacing(8)
        column.addWidget(self.card)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)

    # --- state ----------------------------------------------------------------------------------

    @property
    def mode(self) -> Mode:
        """The chosen rated mode (kept for the run)."""
        return next(m for m, b in self.mode_buttons.items() if b.isChecked())

    @property
    def checking(self) -> bool:
        return self._check_thread is not None

    @property
    def ready(self) -> bool:
        """The pool reads and both engines are valid: Play and Practice are offered."""
        return (
            isinstance(self.pool_result, Pool)
            and isinstance(self.stockfish_result, StockfishStatus)
            and isinstance(self.maia_result, MaiaStatus)
        )

    def _wanted(self) -> tuple[str | None, str | None, int]:
        current = self._settings.current
        return current.stockfish_path, current.maia_path, current.judge_threads

    def refresh(self) -> None:
        """Read the rating again (after an attempt, Erase data, a restore or merge)."""
        try:
            self.rating = current_rating(self._store, self._clock)
        except Exception:  # a damaged log must not break the page; the log says why
            _log.exception("reading the endgame rating failed")
            self.rating = glicko.Rating()
        if not self._practice_touched:
            self.practice_spin.blockSignals(True)
            self.practice_spin.setValue(practice_rating(self.rating.serving))
            self.practice_spin.blockSignals(False)
        self._show_rating()

    def _on_practice_edited(self, _value: int) -> None:
        self._practice_touched = True

    def _on_settings(self, _settings: Settings) -> None:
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

    def _show_rating(self) -> None:
        rating = self.rating
        self.rating_label.setText(rating_text(rating))
        tip = tr_key("endgames.page.rating_tip_provisional") if rating.provisional else None
        self.rating_label.setToolTip(
            tr(tip or tr_key("endgames.page.rating_tip"), rd=round(rating.rd))
        )

    def _show_status(self) -> None:
        lines: list[str] = []
        pool, stockfish, maia = self.pool_result, self.stockfish_result, self.maia_result
        engines_missing = False
        if isinstance(pool, PoolProblem):
            lines.append(pool_problem_text(pool))
        if stockfish is None or maia is None:
            if not isinstance(pool, PoolProblem):
                lines.append(tr("endgames.page.checking"))
        else:
            for result, engine in (
                (stockfish, tr_key("engines.stockfish")),
                (maia, tr_key("engines.maia")),
            ):
                if isinstance(result, EngineProblem):
                    engines_missing = True
                    lines.append(problem_text(result, engine))
        if engines_missing:
            lines.insert(0, tr("endgames.page.engines_needed"))
        self.status_label.setText("\n\n".join(lines))
        self.status_label.setVisible(bool(lines))
        self.engines_button.setVisible(engines_missing)
        ready = self.ready
        self.play_button.setEnabled(ready)
        self.practice_button.setEnabled(ready)
        for button in self.mode_buttons.values():
            button.setEnabled(not isinstance(pool, PoolProblem))

    def retranslate(self) -> None:
        self._texts.apply()
        self._show_rating()
        self._show_status()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._closing = False
        self.refresh()
        if self._checked_for is None or (self.maia_result is None and not self.checking):
            self.check()  # first shown, the settings changed, or closed while checking

    # --- actions --------------------------------------------------------------------------------

    def play(self) -> None:
        """Open the session in the chosen rated mode."""
        if self.ready:
            self.play_requested.emit(self.mode, None)

    def practice(self) -> None:
        """Open a practice session at the spin box's rating (nothing is rated)."""
        if self.ready:
            self.play_requested.emit(Mode.PRACTICE, practice_rating(self.practice_spin.value()))

    def set_piece_sets(self, _piece_sets: object) -> None:
        """The page has no boards (the window tells every page about new piece sets)."""

    def shutdown(self) -> None:
        """Let a running check end on its own (it holds no resource the window needs)."""
        self._closing = True
        if self._check_thread is not None:
            stop_thread(self._check_thread, CHECK_WAIT_MS)
