"""Puzzle solving state machine (Qt-free). See SPEC.md §7."""

from chess_trainer.solving.decision import Decide, DecisionRecorder
from chess_trainer.solving.free_play import FreePlay
from chess_trainer.solving.navigation import MoveHistory
from chess_trainer.solving.premove import premove_targets
from chess_trainer.solving.review import NullRecorder, ReviewSession
from chess_trainer.solving.solver import (
    Hint,
    IllegalMoveError,
    PuzzleSolver,
    SolvePhase,
    SolveRecorder,
    SolverStateError,
    Verdict,
)
from chess_trainer.solving.trainer import (
    DailyGoal,
    MissRecorder,
    PuzzleLocation,
    Trainer,
    TrainingStatus,
)

__all__ = [
    "DailyGoal",
    "Decide",
    "DecisionRecorder",
    "FreePlay",
    "Hint",
    "IllegalMoveError",
    "MissRecorder",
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
