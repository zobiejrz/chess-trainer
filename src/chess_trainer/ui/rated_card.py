"""The rated card shared by the home screen's Rated puzzles (SPEC.md §17.6) and the endgame
page's Rated endgames (§12.14).

One card styled as the puzzle-set table (`#setTable`, rows `#setRow`): the rated row (name,
caption, the rating, provisional marked with the RD as a tooltip, a compact Normal / Hard /
Harder segmented choice, Normal first and kept for the run, and a play button; a streak line
under the caption once the owner shows one) and the practice
row ("Practice at a fixed rating", a spin box that follows the rating, rounded to its steps,
until the user changes it in that run, and a play button). With the keys of one, a third row
corrects the mistakes ("Correct mistakes", a muted hint with how many there are, and a play
button; Rated puzzles only, §7.5). The owner supplies the message keys and connects the buttons.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from PySide6.QtCore import Qt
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
from chess_trainer.endgames.picker import (
    PRACTICE_MAX,
    PRACTICE_MIN,
    PRACTICE_STEP,
    practice_rating,
)
from chess_trainer.i18n import tr, tr_key
from chess_trainer.storage import Mode
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import PlayButton

MODES = (Mode.NORMAL, Mode.HARD, Mode.HARDER)
MODE_NAMES = {
    Mode.NORMAL: tr_key("endgames.mode.normal"),
    Mode.HARD: tr_key("endgames.mode.hard"),
    Mode.HARDER: tr_key("endgames.mode.harder"),
}

STYLE = """
#title { font-size: 22px; font-weight: 600; }
#setTable, #notice { border: 1px solid palette(mid); border-radius: 8px;
                     background: palette(base); }
#setName { font-size: 16px; font-weight: 600; }
#ratingValue { font-size: 22px; font-weight: 600; }
#segment { padding: 3px 10px; font-size: 12px; border: 1px solid palette(mid);
           border-left: none; border-radius: 0; background: palette(base);
           color: palette(placeholder-text); }
#segment:hover { color: palette(text); }
#segment:checked { background: palette(midlight); color: palette(text); font-weight: 600; }
#segment:disabled { color: palette(mid); }
#segment[position="first"] { border-left: 1px solid palette(mid);
                             border-top-left-radius: 6px; border-bottom-left-radius: 6px; }
#segment[position="last"] { border-top-right-radius: 6px; border-bottom-right-radius: 6px; }
#setRow { background: transparent; }
#setRow[first="false"] { border-top: 1px solid palette(mid); }
"""
"""The card's rules, for a page that does not already carry them (the home screen does)."""


@dataclass(frozen=True)
class CardKeys:
    """The message keys of one rated card."""

    name: str
    caption: str
    rating_tip: str
    rating_tip_provisional: str
    mode_tips: Mapping[Mode, str]
    play: str
    practice_title: str
    practice_hint: str
    practice_rating_tip: str
    practice: str
    mode_tip_params: Mapping[Mode, Mapping[str, object]] = field(default_factory=dict)
    """Parameters of each mode's tooltip (e.g. its rating offset)."""
    correct_title: str | None = None
    """The third row's title; `None`: no third row (§17.6)."""
    correct_hint: str = ""
    """The third row's hint, with the `count` of puzzles to correct."""
    correct: str = ""
    """The third row's play button (tooltip and accessible name)."""


def rating_text(rating: glicko.Rating) -> str:
    """`1032`, or `1000?` while provisional (§12.11, §17.5)."""
    key = tr_key("endgames.rating_provisional") if rating.provisional else tr_key("endgames.rating")
    return tr(key, rating=rating.shown)


def label(name: str | None = None) -> QLabel:
    """A word-wrapping label with an optional object name (for the style)."""
    found = QLabel()
    found.setWordWrap(True)
    if name is not None:
        found.setObjectName(name)
    return found


class RatedCard(QFrame):
    """The card of two rows, or three; the owner connects `play_button`, `practice_button` and
    `correct_button`."""

    def __init__(self, keys: CardKeys, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("setTable")
        self._keys = keys
        self._practice_touched = False
        self._rating = glicko.Rating()
        self._texts = Texts()

        # The rated row: rating, modes, play.
        self.rated_row = QFrame()
        self.rated_row.setObjectName("setRow")
        self.rated_row.setProperty("first", True)
        self.rated_name = label("setName")
        self._texts.bind(self.rated_name.setText, keys.name)
        self.rating_caption = label("muted")
        self._texts.bind(self.rating_caption.setText, keys.caption)
        self.streak_label = label("muted")
        self.streak_label.hide()
        self.rating_label = label("ratingValue")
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
            params = keys.mode_tip_params.get(mode, {})
            self._texts.bind(button.setToolTip, keys.mode_tips[mode], **params)
            self.mode_group.addButton(button)
            self.mode_buttons[mode] = button
            modes.addWidget(button)
        self.mode_buttons[Mode.NORMAL].setChecked(True)
        self.play_button = PlayButton()
        self._texts.bind(self.play_button.setToolTip, keys.play)
        self._texts.bind(self.play_button.setAccessibleName, keys.play)
        details = QVBoxLayout()
        details.setSpacing(2)
        details.addStretch(1)  # name and caption stay together in a taller row
        details.addWidget(self.rated_name)
        details.addWidget(self.rating_caption)
        details.addWidget(self.streak_label)
        details.addStretch(1)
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
        self.practice_name = label("setName")
        self._texts.bind(self.practice_name.setText, keys.practice_title)
        self.practice_hint = label("muted")
        self._texts.bind(self.practice_hint.setText, keys.practice_hint)
        self.practice_spin = QSpinBox()
        self.practice_spin.setRange(PRACTICE_MIN, PRACTICE_MAX)
        self.practice_spin.setSingleStep(PRACTICE_STEP)
        self.practice_spin.setValue(glicko.Rating().serving)
        self._texts.bind(self.practice_spin.setToolTip, keys.practice_rating_tip)
        self.practice_spin.valueChanged.connect(self._on_practice_edited)
        self.practice_button = PlayButton()
        self._texts.bind(self.practice_button.setToolTip, keys.practice)
        self._texts.bind(self.practice_button.setAccessibleName, keys.practice)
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

        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.addWidget(self.rated_row)
        rows.addWidget(self.practice_row)

        # The correction row: the mistakes to correct, if the owner has one.
        self.correct_row: QFrame | None = None
        self.correct_hint: QLabel | None = None
        self.correct_button: PlayButton | None = None
        self._to_correct: int | None = None
        if keys.correct_title is not None:
            self.correct_row = QFrame()
            self.correct_row.setObjectName("setRow")
            self.correct_row.setProperty("first", False)
            correct_name = label("setName")
            self._texts.bind(correct_name.setText, keys.correct_title)
            self.correct_hint = label("muted")
            self.correct_button = PlayButton()
            self._texts.bind(self.correct_button.setToolTip, keys.correct)
            self._texts.bind(self.correct_button.setAccessibleName, keys.correct)
            correct_details = QVBoxLayout()
            correct_details.setSpacing(2)
            correct_details.addWidget(correct_name)
            correct_details.addWidget(self.correct_hint)
            correct_row = QHBoxLayout(self.correct_row)
            correct_row.setContentsMargins(18, 14, 12, 14)
            correct_row.setSpacing(12)
            correct_row.addLayout(correct_details, 1)
            correct_row.addWidget(self.correct_button)
            rows.addWidget(self.correct_row)
        on_language_changed(self, self.retranslate)
        self._show_rating()

    @property
    def mode(self) -> Mode:
        """The chosen rated mode (kept for the run)."""
        return next(m for m, b in self.mode_buttons.items() if b.isChecked())

    @property
    def practice_value(self) -> int:
        """The spin box's rating, on the practice grid."""
        return practice_rating(self.practice_spin.value())

    def show_rating(self, rating: glicko.Rating) -> None:
        """Show `rating`; the spin box follows it until the user has changed it."""
        self._rating = rating
        if not self._practice_touched:
            self.practice_spin.blockSignals(True)
            self.practice_spin.setValue(practice_rating(rating.serving))
            self.practice_spin.blockSignals(False)
        self._show_rating()

    def show_streak(self, text: str | None) -> None:
        """Show a streak line under the caption (§17.6, §12.14); `None` hides it."""
        self.streak_label.setText(text or "")
        self.streak_label.setVisible(text is not None)

    def show_to_correct(self, count: int | None) -> None:
        """The third row's hint: how many puzzles are to correct; `None`: not known yet."""
        self._to_correct = count
        if self.correct_hint is not None:
            hint = "" if count is None else tr(self._keys.correct_hint, count=count)
            self.correct_hint.setText(hint)

    def retranslate(self) -> None:
        self._texts.apply()
        self._show_rating()
        self.show_to_correct(self._to_correct)

    def _on_practice_edited(self, _value: int) -> None:
        self._practice_touched = True

    def _show_rating(self) -> None:
        rating = self._rating
        self.rating_label.setText(rating_text(rating))
        tip = self._keys.rating_tip_provisional if rating.provisional else self._keys.rating_tip
        self.rating_label.setToolTip(tr(tip, rd=round(rating.rd)))
