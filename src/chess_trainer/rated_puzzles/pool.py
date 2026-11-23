"""The bundled rated-puzzle pool. See SPEC.md §17.2.

`resources/puzzles/rated_pool.wpset` is a `.wpset` (§3) of Lichess puzzles sorted by rating,
built by `scripts/build_rated_puzzle_pool.py`. It is not a library set (§4.2): it is never
listed, trained in cycles or registered. A puzzle is `(pool set_id, index)`.
"""

from __future__ import annotations

import functools
import itertools
from dataclasses import dataclass
from importlib import resources

from chess_trainer.setfile import Puzzle, PuzzleSet, SetFileError, loads

POOL_FILE = "rated_pool.wpset"


class PoolError(RuntimeError):
    """The bundled pool does not read, or is not a rated pool sorted by rating."""


@dataclass(frozen=True, slots=True)
class Pool:
    """The pool's set and its puzzles' ratings (ascending, aligned with the puzzles)."""

    puzzle_set: PuzzleSet
    ratings: tuple[int, ...]

    @classmethod
    def of(cls, puzzle_set: PuzzleSet) -> Pool:
        """Check `puzzle_set` is a rated pool: every puzzle rated, sorted by rating."""
        ratings = tuple(p.rating for p in puzzle_set.puzzles if p.rating is not None)
        if not ratings or len(ratings) != len(puzzle_set.puzzles):
            raise PoolError("every puzzle of the pool needs a rating")
        if any(a > b for a, b in itertools.pairwise(ratings)):
            raise PoolError("the pool is not sorted by rating")
        return cls(puzzle_set, ratings)

    def puzzle(self, index: int) -> Puzzle:
        return self.puzzle_set.puzzles[index]

    def __len__(self) -> int:
        return len(self.ratings)


def read_pool_bytes() -> bytes:
    return resources.files("chess_trainer.resources").joinpath("puzzles", POOL_FILE).read_bytes()


@functools.cache
def load_pool() -> Pool:
    """The bundled pool, read once per run; raises `PoolError` if it does not read."""
    try:
        return Pool.of(loads(read_pool_bytes()))
    except (OSError, SetFileError) as exc:
        raise PoolError(f"{POOL_FILE} does not read: {exc}") from exc
