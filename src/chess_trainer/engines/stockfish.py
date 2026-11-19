"""Stockfish as the rated-endgames judge. See SPEC.md §12.5, docs/endgames/DESIGN.md §5.2.

One process per session: `Threads`, `Hash` and (with tables) `SyzygyPath` from the settings,
every check limited to the node budget. Evaluations are from the side to move's view; `tb` is
never set here (only the tablebase service gives exact results).

Boards in and moves out are the native core's; the UCI client is still python-chess's, so each
check converts the board with its move stack (Stockfish sees the game's repetitions) and the best
move back (bridge B12, native DESIGN §9.3, until card 10).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import chess.engine

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_from_native, move_to_native
from chess_trainer.engines import process
from chess_trainer.engines.types import EngineProblem, Evaluation

STOCKFISH_EXECUTABLE = "stockfish"
"""Looked up on `PATH` while `engines.stockfish_path` is `null`."""
START_TIMEOUT_S = 10.0
"""The handshake and `isready` (§12.5)."""
CHECK_TIMEOUT_S = 60.0
"""One check; far above a node budget's time on any machine, so only a hung engine hits it."""
DEFAULT_JUDGE_THREADS = 2
DEFAULT_JUDGE_HASH_MB = 64
DEFAULT_JUDGE_NODES = 150_000
"""DESIGN §18 #10 (open, recommended): 150k nodes, 2 threads, 64 MB hash."""


@dataclass(frozen=True, slots=True)
class JudgeConfig:
    """The judge's settings (`engines.judge_*`) and the Syzygy folder, if it holds tables."""

    threads: int = DEFAULT_JUDGE_THREADS
    hash_mb: int = DEFAULT_JUDGE_HASH_MB
    nodes: int = DEFAULT_JUDGE_NODES
    syzygy: Path | None = None


class StockfishJudge:
    """A running Stockfish (`Judge`); only one thread may call it."""

    def __init__(self, engine: process.EngineProcess, nodes: int) -> None:
        self._engine = engine
        self._limit = chess.engine.Limit(nodes=nodes)

    @property
    def name(self) -> str:
        """The engine's `id name`."""
        return self._engine.name

    def evaluate(self, board: chesscore.Board) -> Evaluation | EngineProblem:
        limit = self._limit
        position = board_from_native(board)  # bridge: removed by card 10

        async def check(protocol: chess.engine.UciProtocol) -> chess.engine.InfoDict:
            info = chess.engine.INFO_SCORE | chess.engine.INFO_PV
            return await protocol.analyse(position, limit, info=info)

        try:
            found = self._engine.call(check, CHECK_TIMEOUT_S)
        except Exception as exc:
            return self._engine.problem(exc, "checking a position")
        return evaluation(found)

    def close(self) -> None:
        self._engine.close()


def evaluation(info: chess.engine.InfoDict) -> Evaluation:
    """An analysis result as an `Evaluation` (side to move's view)."""
    pv = info.get("pv")
    best = move_to_native(pv[0]) if pv else None  # bridge: removed by card 10
    score = info.get("score")
    if score is None:
        return Evaluation(best=best)
    relative = score.relative
    mate = relative.mate()
    if mate is not None:
        return Evaluation(mate=mate, best=best)
    return Evaluation(cp=relative.score(), best=best)


def start_judge(
    executable: str, config: JudgeConfig, *, prefix: Sequence[str] = ()
) -> StockfishJudge | EngineProblem:
    """Start Stockfish with the judge's options; `prefix` goes before the executable."""
    started = process.start([*prefix, executable], START_TIMEOUT_S)
    if isinstance(started, EngineProblem):
        return started
    options: dict[str, str | int] = {}
    known = started.options
    if "Threads" in known:
        options["Threads"] = config.threads
    if "Hash" in known:
        options["Hash"] = config.hash_mb
    if config.syzygy is not None and "SyzygyPath" in known:
        options["SyzygyPath"] = str(config.syzygy)
    try:
        started.call(lambda p: p.configure(options), START_TIMEOUT_S)
        started.call(lambda p: p.ping(), START_TIMEOUT_S)
    except Exception as exc:
        problem = started.problem(exc, "starting")
        started.close()
        return problem
    return StockfishJudge(started, config.nodes)
