"""Report statistics from normalized games (SPEC.md §13.9, §13.10), ported from the report
notebook's `chess_report` modules without numpy or scipy."""

from chess_puzzle_trainer.player_eval.stats.engine_sections import build_engine_sections
from chess_puzzle_trainer.player_eval.stats.sections import (
    build_basic_sections,
    low_sample_warnings,
)

__all__ = ["build_basic_sections", "build_engine_sections", "low_sample_warnings"]
