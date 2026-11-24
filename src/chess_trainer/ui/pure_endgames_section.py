"""The endgame page's "Pure Endgames" section. See SPEC.md §12.14, §12.19.

A title, a line saying what the section is, and one card per bundled card (§12.17), two to a
row, easiest first (`LEVELS`): a thumbnail of the card's textbook position (the first diagram of
its "How to play", `ui/pure_endgame_help.py`, in the user's board colours and pieces), its name,
what to do, its difficulty (1 to 5 pips), and a play button that asks for that card
(`play_requested`). From the user's endgame rating (`set_rating`) a card is badged, under its
pips, "Should know" (its learn-by rating at most the user's) or "Next to learn" (up to
`NEXT_WINDOW` above it). The positions are read when the section is built; a
file that does not read shows the reason in place of the cards (logged).
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPalette
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pure_endgames import Card, PureEndgames, PureEndgamesError
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import PlayButton
from chess_trainer.ui.mini_board import MiniBoards
from chess_trainer.ui.theme import BoardTheme

_log = logging.getLogger(__name__)

COLUMNS = 2
THUMBNAIL = 64
"""A card's thumbnail side in logical pixels."""
MAX_DIFFICULTY = 5
NEXT_WINDOW = 300
"""A card is "Next to learn" while its learn-by rating is at most this far above the user's."""
AMBER = "#d59020"
PIP_COLOURS = {1: GREEN, 2: GREEN, 3: AMBER, 4: BAD, 5: BAD}
"""The filled pips' colour by difficulty."""


@dataclass(frozen=True, slots=True)
class Level:
    """How hard a card is (1 to 5) and the rating by which a player should have learned it."""

    difficulty: int
    learn_by: int


LEVELS = {
    "krrk": Level(1, 800),
    "kqrk": Level(1, 800),
    "kqk": Level(1, 900),
    "krk": Level(2, 1000),
    "kpk_win": Level(2, 1100),
    "kpk_draw": Level(2, 1100),
    "kqkp": Level(3, 1300),
    "krkp": Level(3, 1400),
    "lucena": Level(3, 1500),
    "philidor": Level(3, 1500),
    "kbbk": Level(4, 1700),
    "kbnk": Level(5, 2000),
    "vancura": Level(5, 2000),
    "kqkr": Level(5, 2200),
}
"""Each card's level, after the usual coaching progression (a card missing here sorts last,
without pips)."""


class Mark(enum.Enum):
    """A card's badge for the user's endgame rating."""

    SHOULD_KNOW = "should_know"
    NEXT = "next"


MARK_TEXTS = {
    Mark.SHOULD_KNOW: tr_key("pure_endgames.should_know"),
    Mark.NEXT: tr_key("pure_endgames.next_to_learn"),
}
_STYLE = f"""
#levelBadge {{ border-radius: 8px; padding: 1px 8px; font-size: 11px; font-weight: 600; }}
#levelBadge[mark="next"] {{ color: #ffffff; background: {GREEN}; }}
#levelBadge[mark="should_know"] {{ color: palette(text); border: 1px solid palette(mid); }}
"""


def mark_for(level: Level | None, rating: int | None) -> Mark | None:
    """The badge of a card of `level` for a user rated `rating` (none without either)."""
    if level is None or rating is None:
        return None
    if level.learn_by <= rating:
        return Mark.SHOULD_KNOW
    if level.learn_by <= rating + NEXT_WINDOW:
        return Mark.NEXT
    return None


def ordered(cards: tuple[Card, ...]) -> list[Card]:
    """Easiest first: by difficulty, then learn-by rating, then the file's order."""
    last = Level(MAX_DIFFICULTY + 1, 10**6)
    return sorted(
        cards, key=lambda c: (LEVELS.get(c.id, last).difficulty, LEVELS.get(c.id, last).learn_by)
    )


class DifficultyPips(QWidget):
    """`MAX_DIFFICULTY` small circles, the first `difficulty` filled in its colour."""

    PIP = 7
    GAP = 3

    def __init__(self, difficulty: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.difficulty = difficulty
        self.setFixedSize(self.sizeHint())
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(MAX_DIFFICULTY * self.PIP + (MAX_DIFFICULTY - 1) * self.GAP, self.PIP + 2)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        filled = QColor(PIP_COLOURS.get(self.difficulty, GREEN))
        empty = QColor(self.palette().color(QPalette.ColorRole.WindowText))
        empty.setAlphaF(0.2)
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(MAX_DIFFICULTY):
            painter.setBrush(filled if index < self.difficulty else empty)
            x = index * (self.PIP + self.GAP)
            painter.drawEllipse(QRectF(x + 0.5, 1.5, self.PIP - 1, self.PIP - 1))
        painter.end()


def thumbnail_fen(card_id: str) -> str | None:
    """The card's textbook position: the first diagram of its help (none without one)."""
    from chess_trainer.ui.pure_endgame_help import HELP  # it imports this module

    return next((step.fen for step in HELP.get(card_id, ()) if step.fen is not None), None)


type PositionsSource = Callable[[], PureEndgames]
"""Reads the bundled positions (raises `PureEndgamesError`)."""

CARD_NAMES = {
    "kqk": tr_key("pure_endgames.cards.kqk.name"),
    "krk": tr_key("pure_endgames.cards.krk.name"),
    "kpk_win": tr_key("pure_endgames.cards.kpk_win.name"),
    "kpk_draw": tr_key("pure_endgames.cards.kpk_draw.name"),
    "kqkp": tr_key("pure_endgames.cards.kqkp.name"),
    "krkp": tr_key("pure_endgames.cards.krkp.name"),
    "kbbk": tr_key("pure_endgames.cards.kbbk.name"),
    "kbnk": tr_key("pure_endgames.cards.kbnk.name"),
    "krrk": tr_key("pure_endgames.cards.krrk.name"),
    "kqrk": tr_key("pure_endgames.cards.kqrk.name"),
    "kqkr": tr_key("pure_endgames.cards.kqkr.name"),
    "lucena": tr_key("pure_endgames.cards.lucena.name"),
    "philidor": tr_key("pure_endgames.cards.philidor.name"),
    "vancura": tr_key("pure_endgames.cards.vancura.name"),
}
CARD_GOALS = {
    "kqk": tr_key("pure_endgames.cards.kqk.goal"),
    "krk": tr_key("pure_endgames.cards.krk.goal"),
    "kpk_win": tr_key("pure_endgames.cards.kpk_win.goal"),
    "kpk_draw": tr_key("pure_endgames.cards.kpk_draw.goal"),
    "kqkp": tr_key("pure_endgames.cards.kqkp.goal"),
    "krkp": tr_key("pure_endgames.cards.krkp.goal"),
    "kbbk": tr_key("pure_endgames.cards.kbbk.goal"),
    "kbnk": tr_key("pure_endgames.cards.kbnk.goal"),
    "krrk": tr_key("pure_endgames.cards.krrk.goal"),
    "kqrk": tr_key("pure_endgames.cards.kqrk.goal"),
    "kqkr": tr_key("pure_endgames.cards.kqkr.goal"),
    "lucena": tr_key("pure_endgames.cards.lucena.goal"),
    "philidor": tr_key("pure_endgames.cards.philidor.goal"),
    "vancura": tr_key("pure_endgames.cards.vancura.goal"),
}


def card_name(card: Card) -> str:
    """The card's name in the current language (its material for a card this build does not
    name)."""
    key = CARD_NAMES.get(card.id)
    return tr(key) if key is not None else card.material


def card_goal(card: Card) -> str:
    key = CARD_GOALS.get(card.id)
    return tr(key) if key is not None else ""


def _label(name: str) -> QLabel:
    label = QLabel()
    label.setObjectName(name)
    label.setWordWrap(True)
    return label


class PureCard(QFrame):
    """One card: thumbnail, name, goal, difficulty (and badge) and a play button."""

    def __init__(self, card: Card, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.card = card
        self.level = LEVELS.get(card.id)
        self.playable = True
        self.mark: Mark | None = None
        self.setObjectName("setTable")
        self.name_label = _label("setName")
        self.goal_label = _label("muted")
        self.badge = QLabel()
        self.badge.setObjectName("levelBadge")
        self.badge.hide()
        self.pips = DifficultyPips(self.level.difficulty if self.level else 0)
        if self.level is None:
            self.pips.hide()
        self.play_button = PlayButton()
        self.thumbnail = QLabel()
        self.thumbnail.setFixedSize(THUMBNAIL, THUMBNAIL)
        fen = thumbnail_fen(card.id)
        self.thumbnail_board = chesscore.Board(fen) if fen is not None else None
        if self.thumbnail_board is None:
            self.thumbnail.hide()
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.name_label)
        text.addWidget(self.goal_label)
        text.addSpacing(4)
        text.addWidget(self.pips, 0, Qt.AlignmentFlag.AlignLeft)
        text.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeft)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)
        layout.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(text, 1)
        layout.addWidget(self.play_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.retranslate()

    def show_thumbnail(self, boards: MiniBoards) -> None:
        if self.thumbnail_board is not None:
            pixmap = boards.pixmap(self.thumbnail_board, THUMBNAIL, self.devicePixelRatioF())
            self.thumbnail.setPixmap(pixmap)

    def set_mark(self, mark: Mark | None) -> None:
        self.mark = mark
        if mark is None:
            self.badge.hide()
        else:
            if self.badge.property("mark") != mark.value:
                self.badge.setProperty("mark", mark.value)
                style = self.badge.style()
                style.unpolish(self.badge)
                style.polish(self.badge)
            self.badge.setText(tr(MARK_TEXTS[mark]))
            self.badge.setVisible(True)

    def retranslate(self) -> None:
        name = card_name(self.card)
        self.name_label.setText(name)
        self.goal_label.setText(card_goal(self.card))
        if self.level is not None:
            difficulty = tr(
                "pure_endgames.difficulty", level=self.level.difficulty, total=MAX_DIFFICULTY
            )
            self.pips.setToolTip(difficulty)
            self.pips.setAccessibleName(difficulty)
        if self.mark is not None:
            self.badge.setText(tr(MARK_TEXTS[self.mark]))
        if self.playable:
            self.play_button.setToolTip(tr("pure_endgames.play_tip", name=name))
        else:
            self.play_button.setToolTip(tr("pure_endgames.needs_downloads"))
        self.play_button.setAccessibleName(tr("pure_endgames.play_name", name=name))


class PureEndgamesSection(QWidget):
    """The section's title, intro and cards (§12.14)."""

    play_requested = Signal(str)
    """The id of the card to play."""

    def __init__(
        self, source: PositionsSource, theme: BoardTheme, parent: QWidget | None = None
    ) -> None:
        """`theme` paints the thumbnails (`set_theme` changes it)."""
        super().__init__(parent)
        self.setStyleSheet(_STYLE)
        self._boards = MiniBoards(theme)
        self._texts = Texts()
        self.cards: list[PureCard] = []
        self.problem: str | None = None
        self.rating: int | None = None

        self.title = _label("title")
        self.title.setWordWrap(False)
        self._texts.bind(self.title.setText, "pure_endgames.title")
        self.intro = _label("muted")
        self._texts.bind(self.intro.setText, "pure_endgames.intro")
        self.problem_label = _label("problem")
        self.problem_label.setVisible(False)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        for column in range(COLUMNS):
            grid.setColumnStretch(column, 1)

        try:
            positions = source()
        except PureEndgamesError as exc:
            _log.error("the pure endgames do not read: %s", exc)
            self.problem = str(exc)
            positions = None
        if positions is not None:
            for index, card in enumerate(ordered(positions.cards)):
                widget = PureCard(card)
                widget.play_button.clicked.connect(
                    lambda _checked=False, card_id=card.id: self.play_requested.emit(card_id)
                )
                grid.addWidget(widget, index // COLUMNS, index % COLUMNS)
                widget.show_thumbnail(self._boards)
                self.cards.append(widget)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.title)
        layout.addWidget(self.intro)
        layout.addSpacing(4)
        layout.addWidget(self.problem_label)
        layout.addLayout(grid)
        on_language_changed(self, self.retranslate)
        self.retranslate()

    def set_theme(self, theme: BoardTheme) -> None:
        """Paint the thumbnails in `theme` (the board colours or piece set changed)."""
        if self._boards.set_theme(theme):
            for card in self.cards:
                card.show_thumbnail(self._boards)

    def set_rating(self, rating: int | None) -> None:
        """Badge the cards for a user with this endgame rating (none: no badges)."""
        self.rating = rating
        for card in self.cards:
            card.set_mark(mark_for(card.level, rating))

    def set_playable(self, playable: bool) -> None:
        """Offer the play buttons only while the page's downloads are in place (§12.14)."""
        for card in self.cards:
            card.playable = playable
            card.play_button.setEnabled(playable)
            card.retranslate()

    def retranslate(self) -> None:
        self._texts.apply()
        for card in self.cards:
            card.retranslate()
        if self.problem is not None:
            self.problem_label.setText(tr("pure_endgames.unavailable", reason=self.problem))
            self.problem_label.setVisible(True)
