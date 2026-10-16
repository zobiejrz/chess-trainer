"""An opening's two-layer progress bar: learn in yellow, practice in green on top. See SPEC.md
§14.3.

Used on the opening cards, in the training panel, the opening statistics table and the library
rows.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPalette
from PySide6.QtWidgets import QSizePolicy, QWidget

from chess_trainer.i18n import tr
from chess_trainer.ui.appearance import GREEN
from chess_trainer.ui.formatting import format_score

LEARN_COLOUR = "#e2b714"
PRACTICE_COLOUR = GREEN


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
        track = self.palette().color(QPalette.ColorRole.Mid)
        paint_dual_progress(painter, QRectF(self.rect()), self._learn, self._practice, track)
        painter.end()


def paint_dual_progress(
    painter: QPainter, rect: QRectF, learn: float, practice: float, track: QColor
) -> None:
    """The bar into `rect`: the `track` colour, learn over it, practice over that (also drawn
    by the library rows' delegate, §14.9)."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    radius = rect.height() / 2
    painter.setBrush(track)
    painter.drawRoundedRect(rect, radius, radius)
    for fraction, colour in ((learn, LEARN_COLOUR), (practice, PRACTICE_COLOUR)):
        fraction = max(0.0, min(1.0, fraction))
        if fraction > 0:
            width = max(rect.height(), rect.width() * fraction)
            painter.setBrush(QColor(colour))
            painter.drawRoundedRect(
                QRectF(rect.x(), rect.y(), width, rect.height()), radius, radius
            )
    painter.restore()
