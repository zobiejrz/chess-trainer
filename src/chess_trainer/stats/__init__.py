"""Statistics derived from the event log for the statistics view. See SPEC.md §5.5, §8."""

from chess_trainer.stats.endgame_report import (
    BandGroup,
    EndgameColumn,
    EndgameRow,
    build_rows,
    group_by_band,
)
from chess_trainer.stats.history import HistoryRow, HistoryStatus, build_history
from chess_trainer.stats.report import (
    CycleDetail,
    CycleRow,
    CycleStatus,
    PuzzleFilter,
    PuzzleRow,
    RatingBand,
    StatsReport,
    build_report,
    cycle_detail,
    rating_band,
    set_bands,
    weakest,
)

__all__ = [
    "BandGroup",
    "CycleDetail",
    "CycleRow",
    "CycleStatus",
    "EndgameColumn",
    "EndgameRow",
    "HistoryRow",
    "HistoryStatus",
    "PuzzleFilter",
    "PuzzleRow",
    "RatingBand",
    "StatsReport",
    "build_history",
    "build_report",
    "build_rows",
    "cycle_detail",
    "group_by_band",
    "rating_band",
    "set_bands",
    "weakest",
]
