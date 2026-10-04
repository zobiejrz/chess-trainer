"""Puzzle solving state machine (Qt-free). See SPEC.md §7."""

from chess_puzzle_trainer.solving.navigation import MoveHistory
from chess_puzzle_trainer.solving.premove import premove_targets
from chess_puzzle_trainer.solving.review import NullRecorder, ReviewSession
from chess_puzzle_trainer.solving.solver import (
    IllegalMoveError,
    PuzzleSolver,
    SolvePhase,
    SolveRecorder,
    SolverStateError,
    Verdict,
)
from chess_puzzle_trainer.solving.trainer import (
    DailyGoal,
    PuzzleLocation,
    Trainer,
    TrainingStatus,
)

__all__ = [
    "DailyGoal",
    "IllegalMoveError",
    "MoveHistory",
    "NullRecorder",
    "PuzzleLocation",
    "PuzzleSolver",
    "ReviewSession",
    "SolvePhase",
    "SolveRecorder",
    "SolverStateError",
    "Trainer",
    "TrainingStatus",
    "Verdict",
    "premove_targets",
]
