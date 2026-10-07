"""The player list editor: reorder, remove, add. See SPEC.md §8 (settings), §13.3.

Edits act at once through the `PlayerRegistry` (no Apply). Players are reordered by dragging
or with the move buttons; the first is the default. Removing asks whether to also delete the
player's cached games and reports (keeping them is the default).
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum

from PySide6.QtCore import QModelIndex, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import tr, tr_key
from chess_puzzle_trainer.player_eval.models import Account
from chess_puzzle_trainer.player_eval.players import Validator
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.icons import platform_icon
from chess_puzzle_trainer.ui.player_eval.add_player import AddPlayerWidget, platform_name
from chess_puzzle_trainer.ui.player_eval.players import PlayerRegistry

ROW_HEIGHT = 30


class RemoveChoice(Enum):
    """The answer to "Remove this player?"."""

    KEEP_DATA = "keep_data"
    DELETE_DATA = "delete_data"
    CANCEL = "cancel"


AskRemove = Callable[[Account], RemoveChoice]


def qt_ask_remove(parent: QWidget, shown: Callable[[str], str] = str) -> AskRemove:
    """`shown` turns a username into the text shown (streamer mode, §13.3)."""

    def ask(account: Account) -> RemoveChoice:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            tr("player_eval.players.remove_title"),
            tr(
                "player_eval.players.remove_text",
                name=shown(account.username),
                platform=platform_name(account.platform),
            ),
            parent=parent,
        )
        keep = box.addButton(tr("player_eval.players.remove"), QMessageBox.ButtonRole.AcceptRole)
        delete = box.addButton(
            tr("player_eval.players.remove_delete"), QMessageBox.ButtonRole.DestructiveRole
        )
        cancel = box.addButton(tr("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep:
            return RemoveChoice.KEEP_DATA
        if clicked is delete:
            return RemoveChoice.DELETE_DATA
        return RemoveChoice.CANCEL

    return ask


class PlayerListWidget(QWidget):
    def __init__(
        self,
        registry: PlayerRegistry,
        validate: Validator,
        *,
        ask_remove: AskRemove | None = None,
        delete_data: Callable[[Account], object] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._registry = registry
        self._ask_remove = ask_remove or qt_ask_remove(self, registry.shown)
        self._delete_data = delete_data
        self._shown: tuple[Account, ...] = ()
        self._texts = Texts()

        self.list = QListWidget()
        self._texts.bind(self.list.setAccessibleName, "player_eval.players.list")
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.model().rowsMoved.connect(self._on_rows_moved)
        self.list.currentRowChanged.connect(lambda _row: self._update_buttons())
        self.empty = QLabel()
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)
        self._texts.bind(self.empty.setText, "player_eval.players.empty")

        self.up_button = QPushButton()
        self._texts.bind(self.up_button.setText, "player_eval.players.move_up")
        self.up_button.clicked.connect(lambda: self._move_selected(-1))
        self.down_button = QPushButton()
        self._texts.bind(self.down_button.setText, "player_eval.players.move_down")
        self.down_button.clicked.connect(lambda: self._move_selected(1))
        self.remove_button = QPushButton()
        self._texts.bind(self.remove_button.setText, "player_eval.players.remove_button")
        self.remove_button.clicked.connect(self.remove_selected)
        for button in (self.up_button, self.down_button, self.remove_button):
            button.setAutoDefault(False)
        self.add_widget = AddPlayerWidget(registry, validate)
        self.add_widget.player_added.connect(self._select)
        hint = QLabel()
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        self._texts.bind(hint.setText, "player_eval.players.hint")

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.addWidget(self.up_button)
        buttons.addWidget(self.down_button)
        buttons.addStretch(1)
        buttons.addWidget(self.remove_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.list)
        layout.addWidget(self.empty)
        layout.addLayout(buttons)
        layout.addWidget(hint)
        layout.addWidget(self.add_widget)

        registry.changed.connect(lambda _players: self.refresh())
        registry.display_changed.connect(self.refresh)
        self.refresh()
        on_language_changed(self, self.retranslate)

    def retranslate(self) -> None:
        self._texts.apply()
        self.refresh()

    @property
    def players(self) -> tuple[Account, ...]:
        """The players as listed."""
        return self._shown

    def selected(self) -> Account | None:
        row = self.list.currentRow()
        return self._shown[row] if 0 <= row < len(self._shown) else None

    def refresh(self) -> None:
        """Show the registry's players, keeping the selection."""
        selected = self.selected()
        players = self._registry.players
        self._shown = players
        self.list.blockSignals(True)
        self.list.clear()
        for index, player in enumerate(players):
            name = platform_name(player.platform)
            key = (
                tr_key("player_eval.players.row_default")
                if index == 0
                else tr_key("player_eval.players.row")
            )
            shown = self._registry.shown(player.username)
            item = QListWidgetItem(platform_icon(player.platform.value), tr(key, name=shown))
            item.setToolTip(tr("player_eval.players.row_tip", name=shown, platform=name))
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setSizeHint(QSize(0, ROW_HEIGHT))
            self.list.addItem(item)
        if selected is not None:
            row = next((i for i, p in enumerate(players) if p.key == selected.key), -1)
            self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        self.list.setVisible(bool(players))
        self.list.setFixedHeight(max(1, len(players)) * ROW_HEIGHT + 2 * self.list.frameWidth() + 4)
        self.empty.setVisible(not players)
        self._update_buttons()

    def _update_buttons(self) -> None:
        row = self.list.currentRow()
        selected = 0 <= row < len(self._shown)
        self.up_button.setEnabled(selected and row > 0)
        self.down_button.setEnabled(selected and row < len(self._shown) - 1)
        self.remove_button.setEnabled(selected)

    def _select(self, account: object) -> None:
        if isinstance(account, Account):
            row = next((i for i, p in enumerate(self._shown) if p.key == account.key), -1)
            self.list.setCurrentRow(row)

    def _move_selected(self, step: int) -> None:
        account = self.selected()
        if account is not None:
            self._registry.move(account, self.list.currentRow() + step)
            self._select(account)

    def _on_rows_moved(
        self, _parent: QModelIndex, _start: int, _end: int, _dest: QModelIndex, _row: int
    ) -> None:
        """A drag ended: save the order the list now shows (after the drop has finished, since
        saving rebuilds the list)."""
        order = tuple(
            self._shown[int(self.list.item(row).data(Qt.ItemDataRole.UserRole))]
            for row in range(self.list.count())
        )
        moved = self.selected()

        def save() -> None:
            if order != self._shown and set(order) == set(self._registry.players):
                self._registry.set_order(order)
            self.refresh()
            if moved is not None:
                self._select(moved)

        QTimer.singleShot(0, self, save)

    def remove_selected(self) -> None:
        """Ask, then remove the selected player (and its data, if the user chose so)."""
        account = self.selected()
        if account is None:
            return
        choice = self._ask_remove(account)
        if choice is RemoveChoice.CANCEL:
            return
        self._registry.remove(account)
        if choice is RemoveChoice.DELETE_DATA and self._delete_data is not None:
            self._delete_data(account)

    def shutdown(self) -> None:
        self.add_widget.shutdown()
