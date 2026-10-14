"""The analysis page's dialogs behind a small protocol, so the page can be tested without a
user. See SPEC.md §15.1, §15.2.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import Protocol

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QWidget,
)

from chess_trainer.analysis import INFO_HEADERS
from chess_trainer.i18n import tr, tr_key

INFO_LABELS = dict(
    zip(
        INFO_HEADERS,
        (
            tr_key("analysis.info.white"),
            tr_key("analysis.info.black"),
            tr_key("analysis.info.white_elo"),
            tr_key("analysis.info.black_elo"),
            tr_key("analysis.info.event"),
            tr_key("analysis.info.site"),
            tr_key("analysis.info.date"),
            tr_key("analysis.info.round"),
            tr_key("analysis.info.result"),
            tr_key("analysis.info.time_control"),
        ),
        strict=True,
    )
)
"""The label of each header the game-info dialog edits."""


class Unsaved(Enum):
    SAVE = "save"
    DISCARD = "discard"
    CANCEL = "cancel"


class AnalysisDialogs(Protocol):
    def ask_unsaved(self, name: str) -> Unsaved: ...

    def choose_pgn(self, folder: Path) -> Path | None: ...

    def pick_game(self, games: Sequence[str]) -> int | None:
        """The index of the game chosen among `games`; `None` if cancelled."""
        ...

    def ask_name(self, suggested: str) -> str | None: ...

    def confirm_replace(self, name: str) -> bool: ...

    def edit_info(self, headers: Mapping[str, str]) -> dict[str, str] | None: ...

    def error(self, title: str, text: str) -> None: ...


class QtAnalysisDialogs:
    """`AnalysisDialogs` as Qt dialogs over `parent`."""

    def __init__(self, parent: QWidget) -> None:
        self._parent = parent

    def ask_unsaved(self, name: str) -> Unsaved:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            tr("analysis.unsaved.title"),
            tr("analysis.unsaved.text", name=name),
            parent=self._parent,
        )
        save = box.addButton(tr("analysis.unsaved.save"), QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton(
            tr("analysis.unsaved.discard"), QMessageBox.ButtonRole.DestructiveRole
        )
        cancel = box.addButton(tr("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save:
            return Unsaved.SAVE
        return Unsaved.DISCARD if clicked is discard else Unsaved.CANCEL

    def choose_pgn(self, folder: Path) -> Path | None:
        name, _ = QFileDialog.getOpenFileName(
            self._parent, tr("analysis.open_title"), str(folder), tr("analysis.pgn_filter")
        )
        return Path(name) if name else None

    def pick_game(self, games: Sequence[str]) -> int | None:
        choice, ok = QInputDialog.getItem(
            self._parent, tr("analysis.pick_title"), tr("analysis.pick_text"), list(games), 0, False
        )
        return games.index(choice) if ok and choice in games else None

    def ask_name(self, suggested: str) -> str | None:
        name, ok = QInputDialog.getText(
            self._parent,
            tr("analysis.save_title"),
            tr("analysis.save_text"),
            QLineEdit.EchoMode.Normal,
            suggested,
        )
        return name if ok else None

    def confirm_replace(self, name: str) -> bool:
        answer = QMessageBox.question(
            self._parent, tr("analysis.replace_title"), tr("analysis.replace_text", name=name)
        )
        return answer == QMessageBox.StandardButton.Yes

    def edit_info(self, headers: Mapping[str, str]) -> dict[str, str] | None:
        dialog = QDialog(self._parent)
        dialog.setWindowTitle(tr("analysis.info.title"))
        form = QFormLayout(dialog)
        fields: dict[str, QLineEdit] = {}
        for key, label in INFO_LABELS.items():
            field = QLineEdit(headers.get(key, ""))
            form.addRow(tr(label), field)
            fields[key] = field
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return {key: field.text() for key, field in fields.items()}

    def error(self, title: str, text: str) -> None:
        QMessageBox.warning(self._parent, title, text)
