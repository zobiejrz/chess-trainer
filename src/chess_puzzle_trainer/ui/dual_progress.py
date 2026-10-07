"""An opening's two-layer progress bar: learn in yellow, practice in green on top. See SPEC.md
§14.3.

Used on the opening cards, in the training panel and in the opening statistics table.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPalette
from PySide6.QtWidgets import QSizePolicy, QWidget

from chess_puzzle_trainer.i18n import tr
from chess_puzzle_trainer.ui.appearance import ACCENT
from chess_puzzle_trainer.ui.formatting import format_score

LEARN_COLOUR = "#e2b714"
PRACTICE_COLOUR = ACCENT


class DualProgressBar(QWidget):
    """Two fractions in one bar, both drawn from the left: learn, then practice over it."""

    def __init__(self, height: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._learn = 0.0
        self._practice = 0.0
        self.setFixedHeight(height)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._update_texts()

    @property
    def learn(self) -> float:
        return self._learn

    @property
    def practice(self) -> float:
        return self._practice

    def set_values(self, learn: float, practice: float) -> None:
        self._learn = max(0.0, min(1.0, learn))
        self._practice = max(0.0, min(1.0, practice))
        self._update_texts()
        self.update()

    def retranslate(self) -> None:
        self._update_texts()

    def _update_texts(self) -> None:
        text = tr(
            "openings.bar_tip",
            learn=format_score(self._learn),
            practice=format_score(self._practice),
        )
        self.setToolTip(text)
        self.setAccessibleName(text)

    def sizeHint(self) -> QSize:
        return QSize(120, self.height())

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        rect = QRectF(self.rect())
        radius = rect.height() / 2
        painter.setBrush(self.palette().color(QPalette.ColorRole.Mid))
        painter.drawRoundedRect(rect, radius, radius)
        for fraction, colour in ((self._learn, LEARN_COLOUR), (self._practice, PRACTICE_COLOUR)):
            if fraction > 0:
                width = max(rect.height(), rect.width() * fraction)
                painter.setBrush(QColor(colour))
                painter.drawRoundedRect(QRectF(0, 0, width, rect.height()), radius, radius)
        painter.end()
