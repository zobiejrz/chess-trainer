"""The endgame statistics page, opened from endgame training. See SPEC.md §8 and §12.12.

A thin view over the Qt-free `stats` endgame rows, in the shared statistics-card page
(`stats_cards`): one heading per rating band and under it one card per endgame type and task. A
"Sort by" selector orders the cards within each band; the button beside it reverses the order.
The figures are reread each time the page is shown.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from enum import Enum

from PySide6.QtWidgets import QWidget

from chess_puzzle_trainer.clock import Instant
from chess_puzzle_trainer.endgames import BANDS, EndgameAggregate, Role, load_index
from chess_puzzle_trainer.i18n import format_day_month_year, tr, tr_key
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.stats import (
    BandGroup,
    EndgameColumn,
    EndgameRow,
    build_rows,
    group_by_band,
)
from chess_puzzle_trainer.storage import StorageError
from chess_puzzle_trainer.ui.formatting import format_score
from chess_puzzle_trainer.ui.stats_cards import (
    CardText,
    PageKeys,
    StatsCard,
    StatsCardsView,
)
from chess_puzzle_trainer.ui.stats_view import format_time

_log = logging.getLogger(__name__)

Statistics = Callable[[], Iterable[EndgameAggregate]]

PAGE_KEYS = PageKeys(
    back=tr_key("endgames.stats.back"),
    back_tip=tr_key("endgames.stats.back_tip"),
    title=tr_key("endgames.stats.title"),
    caption=tr_key("endgames.stats.caption"),
    empty=tr_key("endgames.stats.empty"),
    sort_by=tr_key("endgames.stats.sort_by"),
    order_tip=tr_key("endgames.stats.order_tip"),
)

ENDGAME_COLUMNS = (
    EndgameColumn.NAME,
    EndgameColumn.ROLE,
    EndgameColumn.ATTEMPTS,
    EndgameColumn.COMPLETED,
    EndgameColumn.FAILED,
    EndgameColumn.ACCURACY,
    EndgameColumn.LEARNED,
    EndgameColumn.AVERAGE_TIME,
    EndgameColumn.BEST_TIME,
    EndgameColumn.HINTS,
    EndgameColumn.FEATURED,
    EndgameColumn.LAST,
)
ENDGAME_HEADERS = (
    tr_key("endgames.stats.column.name"),
    tr_key("endgames.stats.column.role"),
    tr_key("endgames.stats.column.attempts"),
    tr_key("endgames.stats.column.completed"),
    tr_key("endgames.stats.column.failed"),
    tr_key("endgames.stats.column.accuracy"),
    tr_key("endgames.stats.column.learned"),
    tr_key("endgames.stats.column.average_time"),
    tr_key("endgames.stats.column.best_time"),
    tr_key("endgames.stats.column.hints"),
    tr_key("endgames.stats.column.featured"),
    tr_key("endgames.stats.column.last"),
)
ENDGAME_HEADER_TIPS = (
    tr_key("endgames.stats.column_tip.name"),
    tr_key("endgames.stats.column_tip.role"),
    tr_key("endgames.stats.column_tip.attempts"),
    tr_key("endgames.stats.column_tip.completed"),
    tr_key("endgames.stats.column_tip.failed"),
    tr_key("endgames.stats.column_tip.accuracy"),
    tr_key("endgames.stats.column_tip.learned"),
    tr_key("endgames.stats.column_tip.average_time"),
    tr_key("endgames.stats.column_tip.best_time"),
    tr_key("endgames.stats.column_tip.hints"),
    tr_key("endgames.stats.column_tip.featured"),
    tr_key("endgames.stats.column_tip.last"),
)
ENDGAME_BAND_KEYS = dict(
    zip(
        BANDS,
        (
            tr_key("endgames.stats.band.unrated"),
            tr_key("endgames.stats.band.E"),
            tr_key("endgames.stats.band.D"),
            tr_key("endgames.stats.band.C"),
            tr_key("endgames.stats.band.B"),
            tr_key("endgames.stats.band.A"),
            tr_key("endgames.stats.band.expert"),
        ),
        strict=True,
    )
)
DESCENDING_FIRST = frozenset(
    {
        EndgameColumn.ATTEMPTS,
        EndgameColumn.COMPLETED,
        EndgameColumn.FAILED,
        EndgameColumn.HINTS,
        EndgameColumn.FEATURED,
        EndgameColumn.LAST,
    }
)
"""Columns whose first click puts the biggest first; the others start with the weakest or
quickest (learned score, accuracy and times ascending, names alphabetically)."""


ENDGAME_ROLE_KEYS = {
    Role.ATTACK: tr_key("endgames.stats.role_attack"),
    Role.DEFEND: tr_key("endgames.stats.role_defend"),
}


def endgame_role_text(role: Role) -> str:
    return tr(ENDGAME_ROLE_KEYS[role])


class EndgameStatsCard(StatsCard):
    """One endgame type and task: its name, the task, and the figures."""

    def __init__(self, name: str, task: str, figures: Sequence[str]) -> None:
        super().__init__(name, task, figures, ENDGAME_HEADERS, ENDGAME_HEADER_TIPS)


class EndgameStatsView(StatsCardsView):
    """The endgame statistics (§12.12); the back button emits `back_requested`."""

    def __init__(
        self, statistics: Statistics, settings: SettingsStore, parent: QWidget | None = None
    ) -> None:
        """`statistics` reads the endgame aggregates (§12.12)."""
        super().__init__(
            PAGE_KEYS,
            ENDGAME_COLUMNS,
            ENDGAME_HEADERS,
            ENDGAME_HEADER_TIPS,
            DESCENDING_FIRST,
            EndgameColumn.LEARNED,
            parent,
        )
        self._statistics = statistics
        self._settings = settings
        self._groups: list[BandGroup] = []
        self._rows: list[EndgameRow] = []
        self._fill()

    @property
    def groups(self) -> list[BandGroup]:
        """The rows as shown: bands in order, each sorted by the chosen column."""
        return self._groups

    def _read_rows(self) -> None:
        try:
            aggregates = list(self._statistics())
        except (sqlite3.Error, StorageError):
            _log.exception("reading the endgame statistics failed")
            aggregates = []
        self._rows = build_rows(aggregates, load_index())

    def _has_rows(self) -> bool:
        return bool(self._rows)

    @staticmethod
    def _name(row: EndgameRow) -> str:
        return tr(row.name_key) if row.name_key is not None else row.type_id

    def _figures(self, aggregate: EndgameAggregate) -> list[str]:
        """The cells after the name and task, in `ENDGAME_COLUMNS[2:]` order."""
        rollover = self._settings.current.rollover_hour
        day = Instant(aggregate.last_practiced_ms, aggregate.last_utc_offset_s).local_day(rollover)
        return [
            f"{aggregate.attempts:,}",
            f"{aggregate.completed:,}",
            f"{aggregate.failed:,}",
            format_score(aggregate.accuracy),
            format_score(aggregate.learned),
            format_time(aggregate.average_ms),
            format_time(aggregate.best_ms),
            f"{aggregate.hints_used:,}",
            f"{len(aggregate.featured_done):,}",
            format_day_month_year(day),
        ]

    def _card(self, text: CardText) -> StatsCard:
        return EndgameStatsCard(text.name, text.task, text.figures)

    def _sections(self, column: Enum, descending: bool) -> list[tuple[str, list[CardText]]]:
        assert isinstance(column, EndgameColumn)
        self._groups = group_by_band(self._rows, column, descending=descending, name=self._name)
        return [
            (
                tr(ENDGAME_BAND_KEYS[group.band]) if group.band else tr("endgames.stats.other"),
                [
                    CardText(
                        self._name(row),
                        endgame_role_text(row.role),
                        self._figures(row.aggregate),
                    )
                    for row in group.rows
                ],
            )
            for group in self._groups
        ]
