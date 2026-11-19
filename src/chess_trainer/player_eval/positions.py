"""Searched positions: their scores and the caches that spare a second search. See SPEC.md
§13.6, §13.10 and §13.12.

A position is keyed without its move counters (`position_key`), so a position reached in many
games (an opening's) is searched once per engine and depth. `EvalCache` keeps them in memory
for the session; `AnalysisStore`'s position table keeps them on disk, for the report pass and
the analysis board alike. Nothing here imports Qt.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from chess_trainer import chesscore
from chess_trainer.player_eval.cache.analysis_store import (
    MATE_SCORE_CP,
    AnalysisStore,
    StoredPosition,
)

POSITION_CACHE_SIZE = 50_000
"""Positions kept in memory (a few MB)."""


@dataclass(frozen=True, slots=True)
class PositionEval:
    white_cp: int
    """White-relative centipawns; a mate is ±(`MATE_SCORE_CP` - moves), the mated side to
    move `-MATE_SCORE_CP` from its own side (as `analysis_store`)."""
    best_uci: str | None = None
    """The engine's best move; `None` in a finished position (or one read from a cache that
    does not know it)."""


def position_key(board: chesscore.Board) -> str:
    """The position without the move counters (a legal en-passant square only)."""
    return board.epd()


def white_eval(board: chesscore.Board, relative_cp: int, best_uci: str | None) -> PositionEval:
    """A search result for the side to move in `board`, from White's side."""
    return PositionEval(relative_cp if board.turn == chesscore.WHITE else -relative_cp, best_uci)


class EvalCache:
    """Searched positions in memory, keyed by engine, depth and position; thread-safe."""

    def __init__(self, size: int = POSITION_CACHE_SIZE) -> None:
        self._size = size
        self._items: OrderedDict[tuple[str, int, str], PositionEval] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, engine_id: str, depth: int, key: str) -> PositionEval | None:
        with self._lock:
            found = self._items.get((engine_id, depth, key))
            if found is not None:
                self._items.move_to_end((engine_id, depth, key))
            return found

    def put(self, engine_id: str, depth: int, key: str, value: PositionEval) -> None:
        with self._lock:
            self._items[(engine_id, depth, key)] = value
            self._items.move_to_end((engine_id, depth, key))
            while len(self._items) > self._size:
                self._items.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


@dataclass(slots=True)
class PositionMemo:
    """One engine's positions at one depth in an `EvalCache`, plus the ones searched through
    this memo (`searched`, for the caller to store); thread-safe as the cache, but `searched`
    belongs to one thread."""

    cache: EvalCache
    engine_id: str
    depth: int
    searched: dict[str, PositionEval] = field(default_factory=dict)

    def get(self, key: str) -> PositionEval | None:
        return self.cache.get(self.engine_id, self.depth, key)

    def put(self, key: str, value: PositionEval) -> None:
        self.cache.put(self.engine_id, self.depth, key, value)
        self.searched[key] = value


def load_positions(
    store: AnalysisStore, engine_id: str, depth: int, keys: Iterable[str]
) -> dict[str, PositionEval]:
    """The positions of `keys` that `store` knows for this engine and depth."""
    return {
        key: PositionEval(cp, best)
        for key, (cp, best) in store.get_positions(engine_id, depth, keys).items()
    }


def save_positions(
    store: AnalysisStore, engine_id: str, depth: int, positions: Mapping[str, PositionEval]
) -> None:
    """Store searched positions; a score out of range (never one an engine gives) is left
    out."""
    rows: dict[str, StoredPosition] = {
        key: (value.white_cp, value.best_uci)
        for key, value in positions.items()
        if abs(value.white_cp) <= MATE_SCORE_CP
    }
    store.put_positions(engine_id, depth, rows)
