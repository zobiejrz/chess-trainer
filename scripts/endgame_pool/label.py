"""Stockfish labels of entry points (SPEC §12.7 step 4, DESIGN §2).

50,000 nodes, 1 thread, 16 MB hash, Syzygy when available; every position in a new game
(`ucinewgame` clears the hash), so a label depends only on the position and the engine build.
The score is the mover's view, a mate in n as ±(100,000 - n).
"""

from __future__ import annotations

import multiprocessing
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import chess
import chess.engine

from chess_trainer.endgames.pool import Target
from endgame_pool.common import DRAW_CP, LABEL_NODES, MATE_SCORE, WIN_CP

HASH_MB = 16


def label_of(score: int) -> Target | None:
    """Win at ≥ +200 cp (a mate for the mover included), draw at |cp| ≤ 50, else None."""
    if score >= WIN_CP:
        return Target.WIN
    if abs(score) <= DRAW_CP:
        return Target.DRAW
    return None


def score_of(score: chess.engine.PovScore, turn: chess.Color) -> int:
    pov = score.pov(turn)
    mate = pov.mate()
    if mate is not None:
        return MATE_SCORE - mate if mate > 0 else -MATE_SCORE - mate
    cp = pov.score()
    assert cp is not None
    return cp


class Labeller(Protocol):
    def scores(self, fens: Sequence[str]) -> list[int]: ...


_engine: chess.engine.SimpleEngine | None = None
_nodes = LABEL_NODES


def _init(path: str, syzygy: str | None, nodes: int) -> None:
    global _engine, _nodes
    _nodes = nodes
    _engine = chess.engine.SimpleEngine.popen_uci(path)
    options: dict[str, chess.engine.ConfigValue] = {"Threads": 1, "Hash": HASH_MB}
    if syzygy:
        options["SyzygyPath"] = syzygy
    _engine.configure(options)


def _score(fen: str) -> int:
    assert _engine is not None
    board = chess.Board(fen)
    info = _engine.analyse(board, chess.engine.Limit(nodes=_nodes), game=object())
    return score_of(info["score"], board.turn)


def engine_name(path: str) -> str:
    """The engine's `id name` (recorded in the intermediate and the pool's metadata)."""
    engine = chess.engine.SimpleEngine.popen_uci(path)
    try:
        return str(engine.id.get("name", "unknown"))
    finally:
        engine.quit()


class StockfishPool:
    """`jobs` single-threaded Stockfish processes labelling in parallel."""

    def __init__(self, path: str, syzygy: Path | None, jobs: int, nodes: int = LABEL_NODES) -> None:
        self.name = engine_name(path)
        self.nodes = nodes
        tables = str(syzygy) if syzygy is not None and any(syzygy.glob("*.rtbw")) else None
        self.syzygy = tables
        self._pool = multiprocessing.Pool(jobs, initializer=_init, initargs=(path, tables, nodes))

    def scores(self, fens: Sequence[str]) -> list[int]:
        return self._pool.map(_score, fens, chunksize=8)

    def close(self) -> None:
        self._pool.terminate()
        self._pool.join()
