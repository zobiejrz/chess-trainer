"""Statistics derived from the event log for the statistics view. See SPEC.md §5.5, §8."""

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
    "CycleDetail",
    "CycleRow",
    "CycleStatus",
    "HistoryRow",
    "HistoryStatus",
    "PuzzleFilter",
    "PuzzleRow",
    "RatingBand",
    "StatsReport",
    "build_history",
    "build_report",
    "cycle_detail",
    "rating_band",
    "set_bands",
    "weakest",
]
