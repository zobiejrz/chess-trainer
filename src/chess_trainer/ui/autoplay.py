"""The panel's autoplay choice: Off, On success or On completion. See SPEC.md §7 rule 6, §8.

One row ("Autoplay" and a combo box) at the foot of the solving view's and the pure-endgame view's
panel. It shows the setting of the page's kind (`AutoplayKind`: puzzles, openings or endgames),
saves a choice at once and follows the setting when it changes elsewhere (a restore, §16.11).
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from chess_trainer.i18n import tr, tr_key
from chess_trainer.settings import Autoplay, AutoplayKind, Settings, SettingsStore, autoplay_field
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.widgets import ComboBox

NAMES = {
    Autoplay.OFF: tr_key("autoplay.off"),
    Autoplay.SUCCESS: tr_key("autoplay.success"),
    Autoplay.COMPLETION: tr_key("autoplay.completion"),
}
TIPS = {
    AutoplayKind.PUZZLES: tr_key("autoplay.tip_puzzles"),
    AutoplayKind.OPENINGS: tr_key("autoplay.tip_openings"),
    AutoplayKind.ENDGAMES: tr_key("autoplay.tip_endgames"),
}


class AutoplayBox(QWidget):
    """Choose when the next puzzle, line or position follows by itself."""

    chosen = Signal()
    """The user chose another autoplay; the setting is already saved."""

    def __init__(
        self, settings: SettingsStore, kind: AutoplayKind, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._kind = kind
        self._texts = Texts()
        caption = QLabel()
        caption.setObjectName("muted")
        self._texts.bind(caption.setText, "autoplay.caption")
        self.combo = ComboBox()
        for mode in Autoplay:
            self.combo.addItem("", mode)
        self.combo.activated.connect(self._on_activated)
        caption.setBuddy(self.combo)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(caption)
        layout.addWidget(self.combo, 1)
        self.retranslate()
        self._show(settings.current)
        unsubscribe = settings.subscribe(self._show)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    @property
    def kind(self) -> AutoplayKind:
        return self._kind

    def set_kind(self, kind: AutoplayKind) -> None:
        """Show (and edit) the setting of `kind`'s pages."""
        self._kind = kind
        self.combo.setToolTip(tr(TIPS[kind]))
        self._show(self._settings.current)

    def value(self) -> Autoplay:
        return self._settings.current.autoplay(self._kind)

    def choose(self, mode: Autoplay) -> None:
        """Save `mode` as the autoplay of this kind's pages (as the user's choice)."""
        if mode is self.value():
            return
        self._settings.update(**{autoplay_field(self._kind): mode})
        self.chosen.emit()

    def _on_activated(self, row: int) -> None:
        mode = self.combo.itemData(row)
        if isinstance(mode, str):
            self.choose(Autoplay(mode))

    def _show(self, settings: Settings) -> None:
        self.combo.setCurrentIndex(self.combo.findData(settings.autoplay(self._kind)))

    def retranslate(self) -> None:
        self._texts.apply()
        for row, mode in enumerate(Autoplay):
            self.combo.setItemText(row, tr(NAMES[mode]))
        self.combo.setToolTip(tr(TIPS[self._kind]))
