"""The settings dialog's Players tab: the user's accounts and the download policy. See SPEC.md §8
(*Players*), §13.3 and §13.11.

The tab was called *Evaluation*; its engine settings moved to the Engines tab
(`settings_engines`). Player edits act at once, outside Apply; the download policy is a pending
edit of the dialog (`edit`), shown with `show`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr_key
from chess_trainer.player_eval.models import Account
from chess_trainer.player_eval.players import Validator
from chess_trainer.settings import DownloadPolicy, Settings
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.player_eval.player_list import AskRemove, PlayerListWidget
from chess_trainer.ui.player_eval.players import PlayerRegistry

DOWNLOAD_KEYS = {
    DownloadPolicy.ASK: (
        tr_key("player_eval.settings.download_ask"),
        tr_key("player_eval.settings.download_ask_tip"),
    ),
    DownloadPolicy.ALWAYS: (
        tr_key("player_eval.settings.download_always"),
        tr_key("player_eval.settings.download_always_tip"),
    ),
    DownloadPolicy.NEVER: (
        tr_key("player_eval.settings.download_never"),
        tr_key("player_eval.settings.download_never_tip"),
    ),
}


def segments(
    texts: Texts,
    parent: QWidget,
    choices: dict[Any, tuple[str, str]],
    edit: Callable[[Any], object],
) -> tuple[QButtonGroup, dict[Any, QPushButton], QHBoxLayout]:
    """A segmented control: one checkable button per choice (label key, tooltip key)."""
    group = QButtonGroup(parent)
    group.setExclusive(True)
    buttons: dict[Any, QPushButton] = {}
    row = QHBoxLayout()
    row.setSpacing(0)
    for index, (choice, (label, tip)) in enumerate(choices.items()):
        button = QPushButton()
        texts.bind(button.setText, label)
        if tip:
            texts.bind(button.setToolTip, tip)
        button.setObjectName("segment")
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if index == 0:
            button.setProperty("position", "first")
        elif index == len(choices) - 1:
            button.setProperty("position", "last")
        group.addButton(button)
        buttons[choice] = button
        row.addWidget(button)
        button.clicked.connect(lambda _checked, c=choice: edit(c))
    row.addStretch(1)
    return group, buttons, row


class PlayersTab(QWidget):
    """The player list (when `players` and `validate_player` are given) and Downloads."""

    def __init__(
        self,
        *,
        edit: Callable[..., object],
        players: PlayerRegistry | None = None,
        validate_player: Validator | None = None,
        ask_remove_player: AskRemove | None = None,
        delete_player_data: Callable[[Account], object] | None = None,
    ) -> None:
        super().__init__()
        self._texts = Texts()
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.player_list: PlayerListWidget | None = None
        if players is not None and validate_player is not None:
            self.player_list = PlayerListWidget(
                players,
                validate_player,
                ask_remove=ask_remove_player,
                delete_data=delete_player_data,
            )
            self._row(form, tr_key("player_eval.settings.players"), self.player_list)
        self.download_group, self.download_buttons, download_row = segments(
            self._texts, self, DOWNLOAD_KEYS, lambda policy: edit(player_eval_download=policy)
        )
        self._row(form, tr_key("player_eval.settings.downloads"), download_row)
        note = QLabel()
        note.setObjectName("muted")
        note.setWordWrap(True)
        self._texts.bind(note.setText, "settings.players.note")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(note)
        layout.addLayout(form)
        on_language_changed(self, self._texts.apply)

    def _row(self, form: QFormLayout, key: str, field: QWidget | QHBoxLayout) -> None:
        label = QLabel()
        self._texts.bind(label.setText, key)
        form.addRow(label, field)

    def show_values(self, values: Settings) -> None:
        """Show the dialog's draft (without editing it)."""
        self.download_buttons[values.player_eval_download].setChecked(True)

    def focus_players(self) -> None:
        """Focus the player list (or, without players, the username field)."""
        players = self.player_list
        if players is not None:
            target = players.list if players.players else players.add_widget.username
            target.setFocus(Qt.FocusReason.OtherFocusReason)
