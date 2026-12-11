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
from chess_trainer.stats.streak import (
    RatedAttempt,
    Streak,
    rated_streak,
    streak_of,
    training_streak,
)

__all__ = [
    "CycleDetail",
    "CycleRow",
    "CycleStatus",
    "HistoryRow",
    "HistoryStatus",
    "PuzzleFilter",
    "PuzzleRow",
    "RatedAttempt",
    "RatingBand",
    "StatsReport",
    "Streak",
    "build_history",
    "build_report",
    "cycle_detail",
    "rated_streak",
    "rating_band",
    "set_bands",
    "streak_of",
    "training_streak",
    "weakest",
]
