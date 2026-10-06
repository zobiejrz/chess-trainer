"""Statistics derived from the event log for the statistics view. See SPEC.md §5.5, §8."""

from chess_puzzle_trainer.stats.endgame_report import (
    BandGroup,
    EndgameColumn,
    EndgameRow,
    build_rows,
    group_by_band,
)
from chess_puzzle_trainer.stats.report import (
    CycleDetail,
    CycleRow,
    CycleStatus,
    PuzzleFilter,
    PuzzleRow,
    StatsReport,
    build_report,
    cycle_detail,
    weakest,
)

__all__ = [
    "BandGroup",
    "CycleDetail",
    "CycleRow",
    "CycleStatus",
    "EndgameColumn",
    "EndgameRow",
    "PuzzleFilter",
    "PuzzleRow",
    "StatsReport",
    "build_report",
    "build_rows",
    "cycle_detail",
    "group_by_band",
    "weakest",
]
