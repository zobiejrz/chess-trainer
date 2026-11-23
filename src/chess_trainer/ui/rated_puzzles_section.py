"""The puzzle page's "Rated puzzles" section. See SPEC.md §17.6.

One card with two rows (`ui/rated_card.py`): the user's puzzle rating (provisional marked, the
RD as a tooltip) with a compact Normal / Hard / Harder segmented choice (Normal first; kept for
the run of the app) and a play button; and "Practice at a fixed rating", a spin box (it follows
the rating, rounded to its steps, until the user changes it in that run) with a play button. The
rating comes from the caller's source (derived from the attempt rows, §17.5); the buttons only
ask for a run (`play_requested`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from chess_trainer.endgames import rating as glicko
from chess_trainer.i18n import tr_key
from chess_trainer.storage import Mode
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.rated_card import MODE_NAMES as MODE_NAMES
from chess_trainer.ui.rated_card import MODES as MODES
from chess_trainer.ui.rated_card import CardKeys, RatedCard, label
from chess_trainer.ui.rated_card import rating_text as rating_text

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
)

type RatingSource = Callable[[], glicko.Rating]


class RatedPuzzlesSection(QWidget):
    """The section's title and its card of two rows."""

    play_requested = Signal(object, object)
    """`(Mode, practice rating or None)`."""

    def __init__(self, rating_source: RatingSource, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rating_source = rating_source
        self.rating = glicko.Rating()
        self._texts = Texts()

        self.title = label("title")
        self._texts.bind(self.title.setText, "rated_puzzles.title")
        self.card = RatedCard(KEYS)
        self.rating_label = self.card.rating_label
        self.mode_buttons = self.card.mode_buttons
        self.play_button = self.card.play_button
        self.practice_spin = self.card.practice_spin
        self.practice_button = self.card.practice_button
        self.play_button.clicked.connect(self.play)
        self.practice_button.clicked.connect(self.practice)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.title)
        layout.addSpacing(4)
        layout.addWidget(self.card)
        on_language_changed(self, self._texts.apply)
        self.refresh()

    @property
    def mode(self) -> Mode:
        """The chosen rated mode (kept for the run)."""
        return self.card.mode

    def refresh(self) -> None:
        """Read the rating again (after an attempt, Erase data, a restore or merge)."""
        try:
            self.rating = self._rating_source()
        except Exception:  # a damaged log must not break the page; the log says why
            _log.exception("reading the puzzle rating failed")
            self.rating = glicko.Rating()
        self.card.show_rating(self.rating)

    def play(self) -> None:
        """Ask for a run of rated puzzles in the chosen mode."""
        self.play_requested.emit(self.mode, None)

    def practice(self) -> None:
        """Ask for a run of practice at the spin box's rating (nothing is rated)."""
        self.play_requested.emit(Mode.PRACTICE, self.card.practice_value)
