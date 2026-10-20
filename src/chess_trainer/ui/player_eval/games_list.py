"""The summary's list of the player's downloaded games. See SPEC.md §13.12.

A card below *Downloaded games*: one row per cached game, newest first — time control, "White
vs. Black", the player's result and the date — a page of `PAGE_SIZE` at a time with Newer /
Older, filtered by time control (All / Rapid / Blitz / Bullet). No sorting. Rows come from the
records' heads (§13.4), so a page is read without replaying a move. Clicking a row emits
`game_chosen` with the row's `GameHead`.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.clock import Clock
from chess_trainer.i18n import tr, tr_key
from chess_trainer.player_eval.cache.game_store import GameHead, GameStore
from chess_trainer.player_eval.models import Account, Outcome, TimeClass
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.player_eval.labels import TIME_CLASS_KEYS, format_moment, segments

PAGE_SIZE = 20
FILTERS: tuple[TimeClass | None, ...] = (None, TimeClass.RAPID, TimeClass.BLITZ, TimeClass.BULLET)
"""The time-control filter's choices, left to right; `None` is All."""
COLUMN_KEYS = (
    tr_key("player_eval.games.time_class"),
    tr_key("player_eval.games.players"),
    tr_key("player_eval.games.result"),
    tr_key("player_eval.games.date"),
)
RESULT_KEYS = {
    Outcome.WIN: tr_key("player_eval.games.won"),
    Outcome.LOSS: tr_key("player_eval.games.lost"),
    Outcome.DRAW: tr_key("player_eval.games.draw"),
}
RESULT_COLOURS = {Outcome.WIN: GREEN, Outcome.LOSS: BAD}


def outcome_for(head: GameHead, player: Account) -> Outcome:
    """`player`'s result in the game (White's when the names do not match, which the cache
    never holds)."""
    if head.black.name.casefold() == player.username.casefold():
        return head.outcome.flipped()
    return head.outcome


class GamesListView(QFrame):
    """The card: title and count, the time-control filter, the table, the pager."""

    game_chosen = Signal(object)
    """The clicked row's `GameHead`."""

    def __init__(
        self,
        games: GameStore,
        clock: Clock,
        shown: Callable[[str], str] = str,
        shown_opponent: Callable[[str], str] = str,
        parent: QWidget | None = None,
    ) -> None:
        """`shown` and `shown_opponent` turn the player's and the opponent's usernames into the
        text shown (streamer mode, §13.3)."""
        super().__init__(parent)
        self.setObjectName("card")
        self._games = games
        self._clock = clock
        self._shown = shown
        self._shown_opponent = shown_opponent
        self._texts = Texts()
        self._account: Account | None = None
        self._time_class: TimeClass | None = None
        self._page = 0
        self._total = 0
        self._any_games = False
        self._heads: tuple[GameHead, ...] = ()

        title = QLabel()
        title.setObjectName("cardTitle")
        self._texts.bind(title.setText, "player_eval.games.title")
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.count_label)

        self.filter_group, self.filter_buttons, filter_row = segments(
            self._texts,
            [
                (tc, tr_key("player_eval.games.all") if tc is None else TIME_CLASS_KEYS[tc])
                for tc in FILTERS
            ],
            self,
        )
        self.filter_buttons[None].setChecked(True)
        for choice, button in self.filter_buttons.items():
            button.clicked.connect(lambda _checked=False, tc=choice: self.set_time_class(tc))
        self.filters = QWidget()
        self.filters.setLayout(filter_row)
        filter_row.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, len(COLUMN_KEYS))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setSortingEnabled(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        columns = self.table.horizontalHeader()
        columns.setSectionsClickable(False)
        columns.setHighlightSections(False)
        columns.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for column in range(len(COLUMN_KEYS)):
            columns.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        columns.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.cellClicked.connect(self._on_clicked)

        self.missing_label = QLabel()
        self.missing_label.setObjectName("problems")
        self.missing_label.setWordWrap(True)
        self._texts.bind(self.missing_label.setText, "player_eval.games.missing")
        self.empty_label = QLabel()
        self.empty_label.setObjectName("muted")
        self.empty_label.setWordWrap(True)

        self.newer_button = QPushButton()
        self._texts.bind(self.newer_button.setText, "player_eval.games.previous")
        self.newer_button.setAutoDefault(False)
        self.newer_button.clicked.connect(lambda: self.show_page(self._page - 1))
        self.older_button = QPushButton()
        self._texts.bind(self.older_button.setText, "player_eval.games.next")
        self.older_button.setAutoDefault(False)
        self.older_button.clicked.connect(lambda: self.show_page(self._page + 1))
        self.page_label = QLabel()
        self.page_label.setObjectName("muted")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pager = QWidget()
        pager = QHBoxLayout(self.pager)
        pager.setContentsMargins(0, 0, 0, 0)
        pager.addWidget(self.newer_button)
        pager.addWidget(self.page_label, 1)
        pager.addWidget(self.older_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        layout.addLayout(header)
        layout.addWidget(self.filters)
        layout.addWidget(self.missing_label)
        layout.addWidget(self.table)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.pager)
        self.refresh()
        on_language_changed(self, self.retranslate)

    # --- state -----------------------------------------------------------------------------

    @property
    def page(self) -> int:
        """0 is the newest games."""
        return self._page

    @property
    def pages(self) -> int:
        return max(1, -(-self._total // PAGE_SIZE))

    @property
    def heads(self) -> tuple[GameHead, ...]:
        """The rows shown, top to bottom."""
        return self._heads

    @property
    def time_class(self) -> TimeClass | None:
        """The games shown: those of this time class; `None` is all of them."""
        return self._time_class

    def set_time_class(self, time_class: TimeClass | None) -> None:
        """Filter by time control, back on the first page."""
        self._time_class = time_class
        self.filter_buttons[time_class].setChecked(True)
        self._page = 0
        self.refresh()

    def set_player(self, account: Account | None) -> None:
        self._account = account
        self._page = 0
        self.refresh()

    def retranslate(self) -> None:
        self._texts.apply()
        self.refresh()

    def refresh(self) -> None:
        """Read the cache again and show the current page (the last one if it shrank)."""
        self.show_page(self._page)

    def show_missing(self) -> None:
        """A chosen game is no longer cached: say so and read the cache again."""
        self.refresh()
        self.missing_label.setVisible(True)

    def show_page(self, page: int) -> None:
        self.missing_label.setVisible(False)
        account = self._account
        time_class = self._time_class
        self._total = (
            0 if account is None else self._games.count_games(account, time_class=time_class)
        )
        self._any_games = self._total > 0 or (
            account is not None and time_class is not None and self._games.count_games(account) > 0
        )
        self._page = max(0, min(page, self.pages - 1))
        self._heads = (
            ()
            if account is None
            else self._games.newest_heads(
                account, self._page * PAGE_SIZE, PAGE_SIZE, time_class=time_class
            )
        )
        self._fill()

    def cell(self, row: int, column: int) -> str:
        """A cell's text (tests)."""
        item = self.table.item(row, column)
        return "" if item is None else item.text()

    # --- display ---------------------------------------------------------------------------

    def _fill(self) -> None:
        self.table.setHorizontalHeaderLabels([tr(key) for key in COLUMN_KEYS])
        account = self._account
        heads = self._heads if account is not None else ()
        self.table.setRowCount(len(heads))
        offset = self._clock.now().utc_offset_s
        tip = tr("player_eval.games.row_tip")
        for row, head in enumerate(heads):
            assert account is not None
            outcome = outcome_for(head, account)
            texts = (
                tr(TIME_CLASS_KEYS[head.time_class]),
                tr(
                    "player_eval.games.versus",
                    white=self._name(head.white.name, account),
                    black=self._name(head.black.name, account),
                ),
                tr(RESULT_KEYS[outcome]),
                format_moment(head.end_time, offset),
            )
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                self.table.setItem(row, column, item)
            colour = RESULT_COLOURS.get(outcome)
            result = self.table.item(row, 2)
            if colour is not None and result is not None:
                result.setForeground(QColor(colour))
        self._fit_height()
        has_games = self._total > 0
        self.table.setVisible(has_games)
        self.filters.setVisible(self._any_games)
        self.empty_label.setText(
            tr("player_eval.games.empty_filtered")
            if self._any_games
            else tr("player_eval.games.empty")
        )
        self.empty_label.setVisible(account is not None and not has_games)
        self.pager.setVisible(self.pages > 1)
        self.newer_button.setEnabled(self._page > 0)
        self.older_button.setEnabled(self._page < self.pages - 1)
        self.page_label.setText(tr("player_eval.games.page", page=self._page + 1, pages=self.pages))
        self.count_label.setText(
            tr("player_eval.games.count", count=self._total) if has_games else ""
        )

    def _name(self, name: str, account: Account) -> str:
        if name.casefold() == account.username.casefold():
            return self._shown(name)
        return self._shown_opponent(name)

    def _fit_height(self) -> None:
        """As tall as its rows: the page scrolls, not the table."""
        self.table.resizeRowsToContents()
        height = (
            self.table.horizontalHeader().sizeHint().height()
            + self.table.verticalHeader().length()
            + 2 * self.table.frameWidth()
        )
        self.table.setFixedHeight(height)

    def _on_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._heads):
            self.game_chosen.emit(self._heads[row])
