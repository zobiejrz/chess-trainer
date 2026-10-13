"""The "New folder" and "Edit folder" dialogs: a folder's name and openings. See SPEC.md §14.7.

Every loaded opening is a row with a check box. Checking one disables (grays out) the openings
that conflict with it (`openings.conflicts`: a different move in a position of both), so a folder
never holds two answers to one position. The name must be unlike the other folders' names
(case-insensitively); "Create" (or "Save") is enabled once the name is valid and the folder has
an opening. Editing starts from the folder as it is, keeps its openings that are not loaded, and
has "Delete folder", which asks first. The dialog only edits values; the page saves the folder.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum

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
from chess_trainer.ui.dialogs import QtDialogs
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
    """The folders there are (their names are taken, except the edited folder's)."""
    conflicts: Mapping[uuid.UUID, frozenset[uuid.UUID]]
    folder: OpeningFolder | None = None
    """The folder to edit; `None` makes a new one."""


class FolderAction(Enum):
    DELETE = "delete"
    """The user asked for the edited folder to be deleted, and confirmed it."""


FolderChooser = Callable[[FolderRequest], OpeningFolder | None]
"""Shows the "New folder" dialog; the new folder's name and openings, or `None` if cancelled."""
FolderEditor = Callable[[FolderRequest], OpeningFolder | FolderAction | None]
"""Shows the "Edit folder" dialog; the folder's new name and openings, `FolderAction.DELETE`,
or `None` if cancelled."""
Confirm = Callable[[str, str, str], bool]
"""`(title, text, action)` → whether the user accepted (`Dialogs.confirm`)."""


class FolderDialog(QDialog):
    def __init__(
        self,
        request: FolderRequest,
        parent: QWidget | None = None,
        *,
        confirm: Confirm | None = None,
    ) -> None:
        """`confirm` asks before "Delete folder" deletes (default: a Qt message box)."""
        super().__init__(parent)
        self.request = request
        self._confirm = confirm or QtDialogs(self).confirm
        self._openings = sorted(request.openings, key=lambda o: (not o.side, sort_key(o)))
        editing = request.folder
        self._others = tuple(
            f for f in request.folders if editing is None or f.name != editing.name
        )
        loaded = {o.set_id for o in self._openings}
        self._unloaded = (
            () if editing is None else tuple(i for i in editing.set_ids if i not in loaded)
        )
        """The edited folder's openings that are not loaded: kept, as they cannot be shown."""
        self.deleted = False
        """Whether the dialog was closed by a confirmed "Delete folder"."""
        self.setWindowTitle(
            tr("openings.folder_dialog.title")
            if editing is None
            else tr("openings.edit_dialog.title")
        )
        self.setModal(True)

        name_label = QLabel(tr("openings.folder_dialog.name"))
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(MAX_NAME_LENGTH)
        self.name_edit.setPlaceholderText(tr("openings.folder_dialog.name_placeholder"))
        if editing is not None:
            self.name_edit.setText(editing.name)
        self.name_edit.textChanged.connect(lambda _text: self._update())
        name_label.setBuddy(self.name_edit)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.addWidget(name_label)
        name_row.addWidget(self.name_edit, 1)
        intro = QLabel(tr("openings.folder_dialog.intro"))
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        self.unloaded_label = QLabel(tr("openings.edit_dialog.unloaded", count=len(self._unloaded)))
        self.unloaded_label.setObjectName("muted")
        self.unloaded_label.setWordWrap(True)
        self.unloaded_label.setVisible(bool(self._unloaded))

        chosen = set() if editing is None else set(editing.set_ids)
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
            check.setCheckState(
                Qt.CheckState.Checked if opening.set_id in chosen else Qt.CheckState.Unchecked
            )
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
        self.delete_button = QPushButton(tr("openings.edit_dialog.delete"))
        self.delete_button.setObjectName("dangerButton")
        self.delete_button.setAutoDefault(False)
        self.delete_button.setToolTip(tr("openings.edit_dialog.delete_tip"))
        self.delete_button.clicked.connect(self._delete)
        self.delete_button.setVisible(editing is not None)
        self.cancel_button = QPushButton(tr("common.cancel"))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.accept_button = QPushButton(
            tr("openings.folder_dialog.create")
            if editing is None
            else tr("openings.edit_dialog.save")
        )
        self.accept_button.setObjectName("primaryButton")
        self.accept_button.setDefault(True)
        self.accept_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status_label, 1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.accept_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(10)
        layout.addLayout(name_row)
        layout.addWidget(intro)
        layout.addWidget(self.unloaded_label)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)
        if editing is not None:
            layout.addSpacing(6)
            layout.addWidget(self.delete_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.resize(560, 560 if editing is not None else 520)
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
        """The folder as the dialog has it. An edited folder keeps the order of the openings it
        had (the ones not loaded too); newly checked ones follow, top to bottom."""
        selected = self.selected()
        if self.request.folder is None:
            return OpeningFolder(self.name(), selected)
        kept = set(selected) | set(self._unloaded)
        before = tuple(i for i in self.request.folder.set_ids if i in kept)
        added = tuple(i for i in selected if i not in before)
        return OpeningFolder(self.name(), before + added)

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

    def _delete(self) -> None:
        """Ask first (Cancel by default); then close as deleted."""
        editing = self.request.folder
        if editing is None:
            return
        if self._confirm(
            tr("openings.edit_dialog.delete_title"),
            tr("openings.edit_dialog.delete_text", name=editing.name),
            tr("openings.edit_dialog.delete"),
        ):
            self.deleted = True
            self.accept()

    def _update(self) -> None:
        """Gray out the openings that conflict with a checked one; enable "Create" or "Save"
        when the folder is valid."""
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
        problem = name_problem(self.name_edit.text(), self._others)
        has_openings = bool(chosen or self._unloaded)
        if problem is not None:
            status = tr(NAME_PROBLEMS[problem], name=self.name(), max=MAX_NAME_LENGTH)
        elif not has_openings:
            status = tr("openings.folder_dialog.none_chosen")
        else:
            status = tr("openings.folder_dialog.chosen", count=len(chosen))
        self.status_label.setText(status)
        self.accept_button.setEnabled(problem is None and has_openings)


def _run(dialog: FolderDialog) -> OpeningFolder | FolderAction | None:
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return FolderAction.DELETE if dialog.deleted else dialog.folder()
    finally:
        dialog.deleteLater()


def qt_folder_chooser(parent: QWidget) -> FolderChooser:
    def choose(request: FolderRequest) -> OpeningFolder | None:
        result = _run(FolderDialog(request, parent))
        return result if isinstance(result, OpeningFolder) else None

    return choose


def qt_folder_editor(parent: QWidget, confirm: Confirm | None = None) -> FolderEditor:
    def edit(request: FolderRequest) -> OpeningFolder | FolderAction | None:
        return _run(FolderDialog(request, parent, confirm=confirm))

    return edit
