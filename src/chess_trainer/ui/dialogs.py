"""Modal dialogs behind a small protocol, so views can be tested without a user. See SPEC.md §8."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from chess_trainer.i18n import tr


class Dialogs(Protocol):
    def choose_set_file(self) -> Path | None:
        """Ask for a `.wpset` file to import; `None` if cancelled."""
        ...

    def confirm(self, title: str, text: str, action: str) -> bool:
        """Ask before a consequential step; `action` labels the accepting button."""
        ...

    def error(self, title: str, text: str) -> None: ...

    def info(self, title: str, text: str) -> None:
        """Tell the user something; OK closes it."""
        ...


class QtDialogs:
    """`Dialogs` shown as Qt message boxes and file dialogs over `parent`."""

    def __init__(self, parent: QWidget) -> None:
        self._parent = parent

    def choose_set_file(self) -> Path | None:
        name, _ = QFileDialog.getOpenFileName(
            self._parent, tr("home.import_dialog_title"), "", tr("home.set_file_filter")
        )
        return Path(name) if name else None

    def confirm(self, title: str, text: str, action: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self._parent)
        accept = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(tr("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is accept

    def error(self, title: str, text: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self._parent)
        box.setDefaultButton(box.addButton(tr("common.ok"), QMessageBox.ButtonRole.AcceptRole))
        box.exec()

    def info(self, title: str, text: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Information, title, text, parent=self._parent)
        ok = box.addButton(tr("common.ok"), QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(ok)
        box.setEscapeButton(ok)
        box.exec()
