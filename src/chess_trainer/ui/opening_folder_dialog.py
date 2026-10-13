"""The "New folder" dialog: a name and the openings to put in the folder. See SPEC.md §14.7.

Every loaded opening is a row with a check box. Checking one disables (grays out) the openings
that conflict with it (`openings.conflicts`: a different move in a position of both), so a folder
never holds two answers to one position. The name must be new (case-insensitively); "Create"
is enabled once the name is valid and at least one opening is checked. The dialog only edits
values; the opening page saves the folder.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import NameProblem, Opening, OpeningFolder, name_problem, sort_key
from chess_trainer.openings.folders import MAX_NAME_LENGTH, clean_name
from chess_trainer.ui.formatting import SIDE_NAMES

HEADERS = (
    "",
    tr_key("openings.stats.column.name"),
    tr_key("openings.stats.column.side"),
    tr_key("openings.stats.column.lines"),
)
CHECK_COLUMN = 0
NAME_PROBLEMS = {
    NameProblem.EMPTY: tr_key("openings.folder_dialog.name_empty"),
    NameProblem.TOO_LONG: tr_key("openings.folder_dialog.name_too_long"),
    NameProblem.TAKEN: tr_key("openings.folder_dialog.name_taken"),
}


@dataclass(frozen=True, slots=True)
class FolderRequest:
    openings: tuple[Opening, ...]
    """The openings to choose from."""
    folders: tuple[OpeningFolder, ...]
    """The folders there are (their names are taken)."""
    conflicts: Mapping[uuid.UUID, frozenset[uuid.UUID]]


FolderChooser = Callable[[FolderRequest], OpeningFolder | None]
"""Shows the dialog for a request; the new folder's name and openings, or `None` if cancelled."""


class NewFolderDialog(QDialog):
    def __init__(self, request: FolderRequest, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.request = request
        self._openings = sorted(request.openings, key=lambda o: (not o.side, sort_key(o)))
        self.setWindowTitle(tr("openings.folder_dialog.title"))
        self.setModal(True)

        name_label = QLabel(tr("openings.folder_dialog.name"))
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(MAX_NAME_LENGTH)
        self.name_edit.setPlaceholderText(tr("openings.folder_dialog.name_placeholder"))
        self.name_edit.textChanged.connect(lambda _text: self._update())
        name_label.setBuddy(self.name_edit)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.addWidget(name_label)
        name_row.addWidget(self.name_edit, 1)
        intro = QLabel(tr("openings.folder_dialog.intro"))
        intro.setObjectName("muted")
        intro.setWordWrap(True)

        self.table = QTableWidget(len(self._openings), len(HEADERS))
        self.table.setHorizontalHeaderLabels([tr(key) if key else "" for key in HEADERS])
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for row, opening in enumerate(self._openings):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(row, CHECK_COLUMN, check)
            for column, text in enumerate(
                (opening.name, tr(SIDE_NAMES[opening.side]), f"{opening.line_count:,}"), 1
            ):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(row, column, item)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellClicked.connect(self._on_cell_clicked)

        self.status_label = QLabel()
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        self.cancel_button = QPushButton(tr("common.cancel"))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.create_button = QPushButton(tr("openings.folder_dialog.create"))
        self.create_button.setObjectName("primaryButton")
        self.create_button.setDefault(True)
        self.create_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status_label, 1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.create_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(10)
        layout.addLayout(name_row)
        layout.addWidget(intro)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)
        self.resize(560, 520)
        self._update()

    # -- public -----------------------------------------------------------------------------

    @property
    def openings(self) -> list[Opening]:
        """The rows, top to bottom."""
        return list(self._openings)

    def name(self) -> str:
        return clean_name(self.name_edit.text())

    def selected(self) -> tuple[uuid.UUID, ...]:
        """The checked openings' set ids, top to bottom."""
        return tuple(
            opening.set_id
            for row, opening in enumerate(self._openings)
            if self._check(row).checkState() == Qt.CheckState.Checked
        )

    def folder(self) -> OpeningFolder:
        return OpeningFolder(self.name(), self.selected())

    def set_checked(self, row: int, checked: bool) -> None:
        """Check or uncheck a row, as a click on its check box would (only if it is enabled)."""
        item = self._check(row)
        if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def is_blocked(self, row: int) -> bool:
        """Whether the row is grayed out by a conflict with a checked opening."""
        return not self._check(row).flags() & Qt.ItemFlag.ItemIsEnabled

    # -- internals --------------------------------------------------------------------------

    def _check(self, row: int) -> QTableWidgetItem:
        item = self.table.item(row, CHECK_COLUMN)
        assert item is not None
        return item

    def _on_cell_clicked(self, row: int, column: int) -> None:
        """A click anywhere on a row toggles its check box."""
        if column != CHECK_COLUMN:
            item = self._check(row)
            self.set_checked(row, item.checkState() != Qt.CheckState.Checked)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == CHECK_COLUMN:
            self._update()

    def _update(self) -> None:
        """Gray out the openings that conflict with a checked one; enable "Create" when the
        folder is valid."""
        chosen = set(self.selected())
        names = {o.set_id: o.name for o in self._openings}
        self.table.blockSignals(True)
        try:
            for row, opening in enumerate(self._openings):
                others = self.request.conflicts.get(opening.set_id, frozenset())
                against = sorted((names[i] for i in others & chosen), key=str.casefold)
                blocked = bool(against) and opening.set_id not in chosen
                tip = tr("openings.folder_dialog.conflict_tip", names=", ".join(against))
                for column in range(self.table.columnCount()):
                    cell = self.table.item(row, column)
                    assert cell is not None
                    flags = Qt.ItemFlag.NoItemFlags if blocked else Qt.ItemFlag.ItemIsEnabled
                    if column == CHECK_COLUMN and not blocked:
                        flags |= Qt.ItemFlag.ItemIsUserCheckable
                    cell.setFlags(flags)
                    cell.setToolTip(tip if blocked else "")
        finally:
            self.table.blockSignals(False)
        problem = name_problem(self.name_edit.text(), self.request.folders)
        if problem is not None:
            status = tr(NAME_PROBLEMS[problem], name=self.name(), max=MAX_NAME_LENGTH)
        elif not chosen:
            status = tr("openings.folder_dialog.none_chosen")
        else:
            status = tr("openings.folder_dialog.chosen", count=len(chosen))
        self.status_label.setText(status)
        self.create_button.setEnabled(problem is None and bool(chosen))


def qt_folder_chooser(parent: QWidget) -> FolderChooser:
    def choose(request: FolderRequest) -> OpeningFolder | None:
        dialog = NewFolderDialog(request, parent)
        try:
            return dialog.folder() if dialog.exec() == QDialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    return choose
