"""The puzzle page's "Rated puzzles" section. See SPEC.md §17.6.

One card with two rows: the user's puzzle rating (provisional marked, the RD as a tooltip) with
a compact Normal / Hard / Harder segmented choice (Normal first; kept for the run of the app) and
a play button; and "Practice at a fixed rating", a spin box (it follows the rating, rounded to
its steps, until the user changes it in that run) with a play button. The rating comes from the
caller's source (derived from the attempt rows, §17.5); the buttons only ask for a run
(`play_requested`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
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

from chess_trainer.endgames import rating as glicko
from chess_trainer.i18n import tr, tr_key
from chess_trainer.rated_puzzles.picker import (
    PRACTICE_MAX,
    PRACTICE_MIN,
    PRACTICE_STEP,
    practice_rating,
)
from chess_trainer.storage import Mode
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import PlayButton

_log = logging.getLogger(__name__)

MODES = (Mode.NORMAL, Mode.HARD, Mode.HARDER)
MODE_NAMES = {
    Mode.NORMAL: tr_key("endgames.mode.normal"),
    Mode.HARD: tr_key("endgames.mode.hard"),
    Mode.HARDER: tr_key("endgames.mode.harder"),
}
MODE_TIPS = {
    Mode.NORMAL: tr_key("rated_puzzles.normal_tip"),
    Mode.HARD: tr_key("rated_puzzles.hard_tip"),
    Mode.HARDER: tr_key("rated_puzzles.harder_tip"),
}

type RatingSource = Callable[[], glicko.Rating]


def rating_text(rating: glicko.Rating) -> str:
    """`1032`, or `1000?` while provisional (§17.5)."""
    key = tr_key("endgames.rating_provisional") if rating.provisional else tr_key("endgames.rating")
    return tr(key, rating=rating.shown)


def _label(name: str | None = None) -> QLabel:
    label = QLabel()
    label.setWordWrap(True)
    if name is not None:
        label.setObjectName(name)
    return label


class RatedPuzzlesSection(QWidget):
    """The section's title and its card of two rows."""

    play_requested = Signal(object, object)
    """`(Mode, practice rating or None)`."""

    def __init__(self, rating_source: RatingSource, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rating_source = rating_source
        self.rating = glicko.Rating()
        self._practice_touched = False
        self._texts = Texts()

        self.title = _label("title")
        self._texts.bind(self.title.setText, "rated_puzzles.title")

        # One card (styled as the set table), two rows.
        self.card = QFrame()
        self.card.setObjectName("setTable")

        # The rated row: rating, modes, play.
        self.rated_row = QFrame()
        self.rated_row.setObjectName("setRow")
        self.rated_row.setProperty("first", True)
        self.rated_name = _label("setName")
        self._texts.bind(self.rated_name.setText, "rated_puzzles.card_title")
        self.rating_caption = _label("muted")
        self._texts.bind(self.rating_caption.setText, "rated_puzzles.rating_caption")
        self.rating_label = _label("ratingValue")
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_buttons: dict[Mode, QPushButton] = {}
        modes = QHBoxLayout()
        modes.setSpacing(0)
        for index, mode in enumerate(MODES):
            button = QPushButton()
            button.setObjectName("segment")
            if index == 0:
                button.setProperty("position", "first")
            elif index == len(MODES) - 1:
                button.setProperty("position", "last")
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._texts.bind(button.setText, MODE_NAMES[mode])
            self._texts.bind(button.setToolTip, MODE_TIPS[mode])
            self.mode_group.addButton(button)
            self.mode_buttons[mode] = button
            modes.addWidget(button)
        self.mode_buttons[Mode.NORMAL].setChecked(True)
        self.play_button = PlayButton()
        self._texts.bind(self.play_button.setToolTip, "rated_puzzles.play")
        self._texts.bind(self.play_button.setAccessibleName, "rated_puzzles.play")
        self.play_button.clicked.connect(self.play)
        details = QVBoxLayout()
        details.setSpacing(2)
        details.addWidget(self.rated_name)
        details.addWidget(self.rating_caption)
        row = QHBoxLayout(self.rated_row)
        row.setContentsMargins(18, 14, 12, 14)
        row.setSpacing(12)
        row.addLayout(details, 1)
        row.addWidget(self.rating_label)
        row.addSpacing(8)
        row.addLayout(modes)
        row.addWidget(self.play_button)

        # The practice row: a fixed rating, unrated.
        self.practice_row = QFrame()
        self.practice_row.setObjectName("setRow")
        self.practice_row.setProperty("first", False)
        self.practice_name = _label("setName")
        self._texts.bind(self.practice_name.setText, "rated_puzzles.practice_title")
        self.practice_hint = _label("muted")
        self._texts.bind(self.practice_hint.setText, "rated_puzzles.practice_hint")
        self.practice_spin = QSpinBox()
        self.practice_spin.setRange(PRACTICE_MIN, PRACTICE_MAX)
        self.practice_spin.setSingleStep(PRACTICE_STEP)
        self.practice_spin.setValue(glicko.Rating().serving)
        self._texts.bind(self.practice_spin.setToolTip, "rated_puzzles.practice_rating_tip")
        self.practice_spin.valueChanged.connect(self._on_practice_edited)
        self.practice_button = PlayButton()
        self._texts.bind(self.practice_button.setToolTip, "rated_puzzles.practice")
        self._texts.bind(self.practice_button.setAccessibleName, "rated_puzzles.practice")
        self.practice_button.clicked.connect(self.practice)
        practice_details = QVBoxLayout()
        practice_details.setSpacing(2)
        practice_details.addWidget(self.practice_name)
        practice_details.addWidget(self.practice_hint)
        practice_row = QHBoxLayout(self.practice_row)
        practice_row.setContentsMargins(18, 14, 12, 14)
        practice_row.setSpacing(12)
        practice_row.addLayout(practice_details, 1)
        practice_row.addWidget(self.practice_spin)
        practice_row.addWidget(self.practice_button)

        rows = QVBoxLayout(self.card)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.addWidget(self.rated_row)
        rows.addWidget(self.practice_row)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.title)
        layout.addSpacing(4)
        layout.addWidget(self.card)
        on_language_changed(self, self.retranslate)
        self.refresh()

    @property
    def mode(self) -> Mode:
        """The chosen rated mode (kept for the run)."""
        return next(m for m, b in self.mode_buttons.items() if b.isChecked())

    def refresh(self) -> None:
        """Read the rating again (after an attempt, Erase data, a restore or merge)."""
        try:
            self.rating = self._rating_source()
        except Exception:  # a damaged log must not break the page; the log says why
            _log.exception("reading the puzzle rating failed")
            self.rating = glicko.Rating()
        if not self._practice_touched:
            self.practice_spin.blockSignals(True)
            self.practice_spin.setValue(practice_rating(self.rating.serving))
            self.practice_spin.blockSignals(False)
        self._show_rating()

    def retranslate(self) -> None:
        self._texts.apply()
        self._show_rating()

    def play(self) -> None:
        """Ask for a run of rated puzzles in the chosen mode."""
        self.play_requested.emit(self.mode, None)

    def practice(self) -> None:
        """Ask for a run of practice at the spin box's rating (nothing is rated)."""
        self.play_requested.emit(Mode.PRACTICE, practice_rating(self.practice_spin.value()))

    def _on_practice_edited(self, _value: int) -> None:
        self._practice_touched = True

    def _show_rating(self) -> None:
        rating = self.rating
        self.rating_label.setText(rating_text(rating))
        tip = (
            tr_key("rated_puzzles.rating_tip_provisional")
            if rating.provisional
            else tr_key("rated_puzzles.rating_tip")
        )
        self.rating_label.setToolTip(tr(tip, rd=round(rating.rd)))
