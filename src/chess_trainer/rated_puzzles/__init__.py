"""Rated puzzles: the bundled pool served at the user's puzzle rating. See SPEC.md §17."""

from chess_trainer.rated_puzzles.picker import (
    PRACTICE_MAX,
    PRACTICE_MIN,
    PRACTICE_STEP,
    pick,
    practice_rating,
    target_rating,
)
from chess_trainer.rated_puzzles.pool import Pool, PoolError, load_pool
from chess_trainer.rated_puzzles.session import Decision, RatedPlay, puzzle_rating

__all__ = [
    "PRACTICE_MAX",
    "PRACTICE_MIN",
    "PRACTICE_STEP",
    "Decision",
    "Pool",
    "PoolError",
    "RatedPlay",
    "load_pool",
    "pick",
    "practice_rating",
    "puzzle_rating",
    "target_rating",
]
