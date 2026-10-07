"""The Reports view of the player evaluation page: the list and one open report. SPEC.md §13.14.

The list (DESIGN §14) shows the selected player's reports, sortable by every column: time
control, criteria, games ("N of M" when short), the games' period, when it was made, and how
many cached games of its kind are newer than its last game (no network). Files this app
cannot read — damaged, or from a newer version — are listed with a warning for every player;
they open nothing and can be deleted. **Open**, **Delete…** and **Open folder**.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import tr, tr_key
from chess_puzzle_trainer.player_eval.models import Account, Platform, TimeClass
from chess_puzzle_trainer.player_eval.players import shown_report
from chess_puzzle_trainer.player_eval.report_schema import MetaJson, ReportJson
from chess_puzzle_trainer.player_eval.services import PlayerEvalServices
from chess_puzzle_trainer.player_eval.storage import (
    ReportProblem,
    ReportProblemKind,
    delete_report,
    list_reports,
)
from chess_puzzle_trainer.ui.dialogs import QtDialogs
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.player_eval.labels import (
    TIME_CLASS_KEYS,
    criteria_text,
    format_instant_day,
    format_moment,
    games_text,
    missing,
)
from chess_puzzle_trainer.ui.player_eval.report_view import ReportView
from chess_puzzle_trainer.ui.settings_dialog import open_in_file_manager

Confirm = Callable[[str, str, str], bool]
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
ID_ROLE = Qt.ItemDataRole.UserRole
COLUMNS = (
    tr_key("player_eval.reports.col_time_class"),
    tr_key("player_eval.reports.col_criteria"),
    tr_key("player_eval.reports.col_games"),
    tr_key("player_eval.reports.col_period"),
    tr_key("player_eval.reports.col_made"),
    tr_key("player_eval.reports.col_new"),
)
MADE_COLUMN = 4
PROBLEM_KEYS = {
    ReportProblemKind.INVALID: tr_key("player_eval.reports.damaged"),
    ReportProblemKind.UNSUPPORTED: tr_key("player_eval.reports.unsupported"),
}


class _Item(QTreeWidgetItem):
    """Sorts by each column's `SORT_ROLE` value."""

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        mine, theirs = self.data(column, SORT_ROLE), other.data(column, SORT_ROLE)
        if mine is None or theirs is None:
            return bool(mine is None and theirs is not None)
        return bool(mine < theirs)


@dataclass(frozen=True, slots=True)
class Row:
    report_id: uuid.UUID
    problem: ReportProblem | None


class ReportsView(QWidget):
    report_opened = Signal(object)
    """A report's `uuid.UUID` was opened."""

    LIST, REPORT = 0, 1

    def __init__(
        self,
        services: PlayerEvalServices,
        *,
        confirm: Confirm | None = None,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._confirm = confirm or QtDialogs(self).confirm
        self._open_folder = open_folder
        self._account: Account | None = None
        self._reports: dict[uuid.UUID, ReportJson] = {}
        self._rows: dict[uuid.UUID, Row] = {}
        self._sorted = False
        self._texts = Texts()

        self.tree = QTreeWidget()
        self._texts.bind(self.tree.setAccessibleName, "player_eval.page.reports")
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setSortingEnabled(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self.tree.itemActivated.connect(lambda _item, _column: self.open_selected())
        self.empty = QLabel()
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)
        self._texts.bind(self.empty.setText, "player_eval.reports.empty")
        self.open_button = QPushButton()
        self._texts.bind(self.open_button.setText, "player_eval.reports.open")
        self.open_button.clicked.connect(self.open_selected)
        self.delete_button = QPushButton()
        self._texts.bind(self.delete_button.setText, "player_eval.reports.delete")
        self.delete_button.clicked.connect(self.delete_selected)
        self.folder_button = QPushButton()
        self._texts.bind(self.folder_button.setText, "settings.open_folder")
        self.folder_button.clicked.connect(
            lambda: self._open_folder(services.paths.player_eval_reports_dir)
        )
        for button in (self.open_button, self.delete_button, self.folder_button):
            button.setAutoDefault(False)
        buttons = QHBoxLayout()
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)
        buttons.addWidget(self.folder_button)

        list_page = QWidget()
        list_layout = QVBoxLayout(list_page)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(8)
        list_layout.addLayout(buttons)
        list_layout.addWidget(self.empty)
        list_layout.addWidget(self.tree, 1)

        self.report_view = ReportView()
        self.report_view.back_requested.connect(self.show_list)
        self.stack = QStackedWidget()
        self.stack.addWidget(list_page)
        self.stack.addWidget(self.report_view)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)
        self.refresh()
        on_language_changed(self, self.retranslate)

    # --- state -----------------------------------------------------------------------------

    def retranslate(self) -> None:
        self._texts.apply()
        self.refresh()
        if self.showing_report and self.report_view.report_id is not None:
            self.open_report(self.report_view.report_id)

    def show_names_again(self) -> None:
        """Streamer mode was switched: show the open report's names again."""
        if self.showing_report and self.report_view.report_id is not None:
            self.open_report(self.report_view.report_id)

    @property
    def showing_report(self) -> bool:
        return self.stack.currentIndex() == self.REPORT

    def set_player(self, account: Account | None) -> None:
        if account != self._account:
            self.show_list()
        self._account = account
        self.refresh()

    @property
    def report_ids(self) -> list[uuid.UUID]:
        """The listed reports (not problem files), in the list's order."""
        ids = [item.data(0, ID_ROLE) for item in self._items()]
        return [report_id for report_id in ids if report_id in self._reports]

    def _items(self) -> list[QTreeWidgetItem]:
        items = (self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()))
        return [item for item in items if item is not None]

    def selected(self) -> uuid.UUID | None:
        items = self.tree.selectedItems()
        return items[0].data(0, ID_ROLE) if items else None

    def select(self, report_id: uuid.UUID) -> bool:
        for item in self._items():
            if item.data(0, ID_ROLE) == report_id:
                self.tree.setCurrentItem(item)
                return True
        return False

    def _ours(self, meta: MetaJson) -> bool:
        account = self._account
        player = meta["player"]
        return (
            account is not None
            and player["platform"] == account.platform.value
            and player["id"] == account.platform_id
        )

    def new_games_since(self, meta: MetaJson) -> int:
        """Cached games of the report's kind newer than its last game (no network)."""
        player = meta["player"]
        account = Account(Platform(player["platform"]), player["name"], player["id"])
        dates = meta["date_range"]
        since = dates["last_ms"] + 1 if dates is not None else meta["generated_at_ms"]
        return len(
            self._services.games.games(
                account,
                time_class=TimeClass(meta["time_class"]),
                rated_only=meta["rated_only"],
                start_ms=since,
            )
        )

    def refresh(self) -> None:
        """Read the reports folder again and list the player's reports."""
        selected = self.selected()
        listing = list_reports(self._services.paths)
        self._reports = {}
        self._rows = {}
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        self.tree.setHeaderLabels([tr(key) for key in COLUMNS])
        for entry in listing.reports:
            meta = entry.report["meta"]
            if not self._ours(meta):
                continue
            self._reports[entry.report_id] = entry.report
            self._rows[entry.report_id] = Row(entry.report_id, None)
            self.tree.addTopLevelItem(self._report_item(entry.report_id, meta))
        for problem in listing.problems:
            self._rows[problem.report_id] = Row(problem.report_id, problem)
            self.tree.addTopLevelItem(self._problem_item(problem))
        self.tree.setSortingEnabled(True)
        if not self._sorted:  # newest first until the user picks another order
            self.tree.sortItems(MADE_COLUMN, Qt.SortOrder.DescendingOrder)
            self._sorted = True
        for column in range(len(COLUMNS)):
            self.tree.resizeColumnToContents(column)
        if selected is not None:
            self.select(selected)
        has_rows = self.tree.topLevelItemCount() > 0
        self.tree.setVisible(has_rows)
        self.empty.setVisible(not has_rows)
        self._update_buttons()

    def _report_item(self, report_id: uuid.UUID, meta: MetaJson) -> QTreeWidgetItem:
        offset = meta["utc_offset_s"]
        dates = meta["date_range"]
        period = (
            tr(
                "player_eval.reports.period_range",
                first=format_instant_day(dates["first_ms"], offset),
                last=format_instant_day(dates["last_ms"], offset),
            )
            if dates is not None
            else missing()
        )
        new = self.new_games_since(meta)
        values = [
            (tr(TIME_CLASS_KEYS[TimeClass(meta["time_class"])]), meta["time_class"]),
            (criteria_text(meta), criteria_text(meta)),
            (games_text(meta), meta["actual_games"]),
            (period, dates["first_ms"] if dates is not None else -1),
            (format_moment(meta["generated_at_ms"], offset), meta["generated_at_ms"]),
            (tr("player_eval.reports.new_games", count=new) if new else missing(), new),
        ]
        item = _Item([text for text, _ in values])
        for column, (_, key) in enumerate(values):
            item.setData(column, SORT_ROLE, key)
        item.setData(0, ID_ROLE, report_id)
        item.setToolTip(5, tr("player_eval.reports.new_games_tip"))
        return item

    def _problem_item(self, problem: ReportProblem) -> QTreeWidgetItem:
        item = _Item([tr(PROBLEM_KEYS[problem.kind]), problem.path.name, "", "", "", ""])
        for column in range(len(COLUMNS)):
            item.setData(column, SORT_ROLE, None)
        item.setData(0, ID_ROLE, problem.report_id)
        item.setToolTip(0, tr("player_eval.reports.problem_tip"))
        item.setForeground(0, self.palette().placeholderText())
        return item

    def _update_buttons(self) -> None:
        selected = self.selected()
        self.open_button.setEnabled(selected is not None and selected in self._reports)
        self.delete_button.setEnabled(selected is not None)

    # --- actions ---------------------------------------------------------------------------

    def open_selected(self) -> None:
        selected = self.selected()
        if selected is not None and selected in self._reports:
            self.open_report(selected)

    def open_report(self, report_id: uuid.UUID) -> bool:
        """Show the report `report_id` (refreshing the list first); whether it exists."""
        if report_id not in self._reports:
            self.refresh()
        report = self._reports.get(report_id)
        if report is None:
            return False
        self.select(report_id)
        shown = shown_report(self._services.settings.current, report)
        self.report_view.show_report(report_id, report, shown=shown)
        self.stack.setCurrentIndex(self.REPORT)
        self.report_opened.emit(report_id)
        return True

    def show_report(self, report_id: uuid.UUID) -> bool:
        """A new report was made: list and open it."""
        self.refresh()
        return self.open_report(report_id)

    def show_list(self) -> None:
        self.report_view.shutdown()
        self.stack.setCurrentIndex(self.LIST)

    def delete_selected(self) -> None:
        """Ask, then delete the selected report or problem file."""
        selected = self.selected()
        if selected is None:
            return
        row = self._rows.get(selected)
        if row is None:
            return
        name = (
            row.problem.path.name
            if row.problem is not None
            else self.tree.selectedItems()[0].text(1)
        )
        if not self._confirm(
            tr("player_eval.reports.delete_title"),
            tr("player_eval.reports.delete_text", name=name),
            tr("player_eval.reports.delete_action"),
        ):
            return
        delete_report(self._services.paths, selected)
        if self.report_view.report_id == selected:
            self.show_list()
        self.refresh()

    def shutdown(self) -> None:
        self.report_view.shutdown()
