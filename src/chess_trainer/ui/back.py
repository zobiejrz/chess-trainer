"""A page's back button, whose text names the page it goes back to. See SPEC.md §8, §14.9.

The text and tooltip are message keys with parameters (a folder's name), so the window can point
a page's back button at whatever page it was opened from, and a language switch shows them again.
The button has the platform Back shortcut.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QPushButton, QWidget

from chess_trainer.i18n import tr
from chess_trainer.ui.i18n import on_language_changed


@dataclass(frozen=True, slots=True)
class BackLabel:
    """A back button's text and tooltip: message keys (`tr_key`) and their parameters."""

    text_key: str
    tip_key: str | None = None
    """`None`: no tooltip."""
    params: Mapping[str, object] = field(default_factory=dict)

    def text(self) -> str:
        return tr(self.text_key, **self.params)

    def tip(self) -> str:
        return "" if self.tip_key is None else tr(self.tip_key, **self.params)


class BackButton(QPushButton):
    """ "← Page" in the page's top left corner, with the platform Back shortcut."""

    def __init__(
        self, label: BackLabel, parent: QWidget | None = None, *, name: str = "backButton"
    ) -> None:
        """`name` is the object name the style sheet knows it by (`""`: a plain button)."""
        super().__init__(parent)
        self.setObjectName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._label = label
        self.retranslate()
        on_language_changed(self, self.retranslate)

    @property
    def label(self) -> BackLabel:
        return self._label

    def set_label(self, label: BackLabel) -> None:
        self._label = label
        self.retranslate()

    def retranslate(self) -> None:
        # `setText` replaces the shortcut with the text's mnemonic (none, as "&" is escaped)
        self.setText(self._label.text().replace("&", "&&"))
        self.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self.setToolTip(self._label.tip())
