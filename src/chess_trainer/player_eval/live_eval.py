"""Evaluating one game's positions for the analysis board. See SPEC.md §13.12.

Every position of the game (the start and the one after each ply) is searched once to the
configured depth at multipv 1, by up to `EngineConfig.workers` Stockfish processes side by
side that share the settings' thread budget (`EngineConfig.thread_budget`, split into their
`Threads`). What keeps the board responsive and the wait short:

- **Warm engines** (`EnginePool`): the processes stay running between games and evaluations,
  so only the first evaluation pays for starting them (and for loading the network).
- **The shown position first** (`PlyScheduler`): a free engine always takes the position on
  the board if it is still pending; then each engine carries on with the position after its
  last one, which reuses its hash table; an idle engine starts in the middle of the largest
  stretch nobody is working through.
- **A position cache** (`EvalCache`, in memory, least recently used out): positions are keyed
  without move counters, so the openings shared by many games are searched once per session,
  and a game opened again is shown at once.
- **The analysis cache** (§13.6): a finished game is stored as a multipv-1 analysis; a game
  already analysed for a report (at the settings' multipv) or for the board is read from it
  instead of searched.
- **No search for a finished game's last position**: checkmate, stalemate and insufficient
  material are scored without the engine.

Results arrive through `on_update` from worker threads; the caller hands them to its own
thread. Nothing here imports Qt.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import chess

from chess_trainer.player_eval.cache.analysis_store import (
    MATE_SCORE_CP,
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
    PlyAnalysis,
)
from chess_trainer.player_eval.engine_pass import (
    Engine,
    EngineConfig,
    EngineError,
    EngineFactory,
    analysis_fits,
    close_engine,
    popen_engine,
    search_position,
    split_threads,
    start_engine,
)
from chess_trainer.player_eval.models import Game
from chess_trainer.player_eval.stats.move_quality import (
    centipawns_to_win_percent,
    classify_move,
)

_log = logging.getLogger(__name__)

POSITION_CACHE_SIZE = 50_000
"""Positions kept in memory (a few MB)."""
MATE_THRESHOLD = MATE_SCORE_CP - 1_000
"""Scores at least this far from 0 are mates: ±(`MATE_SCORE_CP` - moves to mate)."""
LIVE_MULTIPV = 1


class NoEngineError(EngineError):
    """Neither the configured engine nor `stockfish` on `PATH` exists."""


# --- one position ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PositionEval:
    white_cp: int
    """White-relative centipawns; a mate is ±(`MATE_SCORE_CP` - moves), the mated side to
    move `-MATE_SCORE_CP` from its own side (as `analysis_store`)."""
    best_uci: str | None = None
    """The engine's best move; `None` in a finished position (or one read from a cache that
    does not know it)."""


def mate_in(white_cp: int) -> int | None:
    """Moves to mate, signed for the side that mates (+: White), 0 for a mated position;
    `None` if `white_cp` is not a mate score."""
    if abs(white_cp) < MATE_THRESHOLD:
        return None
    moves = MATE_SCORE_CP - abs(white_cp)
    return moves if white_cp > 0 else -moves


def white_win_percent(white_cp: int) -> float:
    """White's winning chances, 0..100 (the report's curve, §13.10)."""
    return centipawns_to_win_percent(white_cp)


def position_key(board: chess.Board) -> str:
    """The position without the move counters (a legal en-passant square only)."""
    return board.epd()


def terminal_eval(board: chess.Board) -> PositionEval | None:
    """The score of a finished position without the engine; `None` if play goes on."""
    if board.is_checkmate():
        return PositionEval(-MATE_SCORE_CP if board.turn == chess.WHITE else MATE_SCORE_CP)
    if board.is_stalemate() or board.is_insufficient_material():
        return PositionEval(0)
    return None


def game_positions(game: Game) -> list[chess.Board]:
    """The start and the position after every ply, each with the moves that led to it (so the
    engine knows about repetitions)."""
    board = chess.Board()
    positions = [board.copy()]
    for move in game.moves:
        board.push(move)
        positions.append(board.copy())
    return positions


def analysis_from_evals(game: Game, evals: Sequence[PositionEval]) -> GameAnalysis:
    """The analysis `analyze_game` makes at multipv 1, from the positions' evals (one more
    than the plies)."""
    if len(evals) != len(game.moves) + 1:
        raise ValueError(f"{len(evals)} evals for {len(game.moves)} plies")
    plies = []
    for ply in range(1, len(evals)):
        sign = 1 if ply % 2 else -1  # the mover's point of view: White on odd plies
        before = centipawns_to_win_percent(sign * evals[ply - 1].white_cp)
        after = centipawns_to_win_percent(sign * evals[ply].white_cp)
        loss = max(before - after, 0.0)
        best = evals[ply - 1].best_uci
        plies.append(PlyAnalysis(classify_move(loss), loss / 100, (best,) if best else ()))
    return GameAnalysis(tuple(e.white_cp for e in evals), tuple(plies))


def evals_from_analysis(analysis: GameAnalysis) -> list[PositionEval]:
    """The positions' evals of a cached analysis (best moves where it has them)."""
    best = [p.top_uci[0] if p.top_uci else None for p in analysis.plies]
    return [
        PositionEval(cp, best[index] if index < len(best) else None)
        for index, cp in enumerate(analysis.evals)
    ]


# --- caches and engines ------------------------------------------------------------------------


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


class EnginePool:
    """Idle engine processes kept warm between evaluations; thread-safe. An engine is lent
    with `acquire` and comes back with `release`; `close` stops the idle ones and every one
    released afterwards."""

    def __init__(self, factory: EngineFactory = popen_engine) -> None:
        self._factory = factory
        self._idle: dict[str, list[Engine]] = {}
        self._ids: dict[str, str] = {}
        self._lock = threading.Lock()
        self._closed = False

    def acquire(self, path: str, threads: int | None = None) -> Engine:
        """An idle engine for `path`, else a new one (`EngineError` if it cannot start), set to
        `threads` (`None`: an idle engine keeps its own, a new one has 1)."""
        with self._lock:
            if self._closed:
                raise EngineError("the engines are shut down")
            idle = self._idle.get(path)
            engine = idle.pop() if idle else None
        if engine is None:
            engine = start_engine(self._factory, path, threads or 1)
            with self._lock:
                self._ids.setdefault(path, str(engine.id.get("name") or path))
            return engine
        if threads is not None:
            try:
                engine.configure({"Threads": threads})  # sent only when it changes
            except Exception as exc:
                close_engine(engine)
                raise EngineError(f"the engine failed: {exc}") from exc
        return engine

    def release(self, path: str, engine: Engine, *, broken: bool = False) -> None:
        with self._lock:
            keep = not broken and not self._closed
            if keep:
                self._idle.setdefault(path, []).append(engine)
        if not keep:
            close_engine(engine)

    def engine_id(self, path: str) -> str:
        """The UCI `id name` of the engine at `path` (starts one the first time)."""
        with self._lock:
            known = self._ids.get(path)
        if known is not None:
            return known
        self.release(path, self.acquire(path))
        with self._lock:
            return self._ids[path]

    @property
    def idle(self) -> int:
        with self._lock:
            return sum(len(engines) for engines in self._idle.values())

    def close(self) -> None:
        with self._lock:
            self._closed = True
            engines = [e for idle in self._idle.values() for e in idle]
            self._idle.clear()
        for engine in engines:
            close_engine(engine)


# --- the order of the searches -----------------------------------------------------------------


class PlyScheduler:
    """Which pending position each engine searches next; thread-safe (see the module)."""

    def __init__(self, pending: Sequence[int], focus: int = 0) -> None:
        self._pending = set(pending)
        self._focus = focus
        self._last: dict[int, int] = {}
        self._lock = threading.Lock()

    def set_focus(self, ply: int) -> None:
        with self._lock:
            self._focus = ply

    @property
    def remaining(self) -> int:
        with self._lock:
            return len(self._pending)

    def take(self, worker: int) -> int | None:
        """The next position for `worker`; `None` when none is left."""
        with self._lock:
            if not self._pending:
                return None
            if self._focus in self._pending:
                ply = self._focus
            elif worker in self._last and self._last[worker] + 1 in self._pending:
                ply = self._last[worker] + 1
            else:
                ply = self._split()
            self._pending.discard(ply)
            self._last[worker] = ply
            return ply

    def _split(self) -> int:
        """The start of the largest pending stretch, or its middle when another engine is
        already working forwards into it."""
        runs: list[tuple[int, int]] = []  # (start, length)
        for ply in sorted(self._pending):
            if runs and runs[-1][0] + runs[-1][1] == ply:
                runs[-1] = (runs[-1][0], runs[-1][1] + 1)
            else:
                runs.append((ply, 1))
        start, length = max(runs, key=lambda run: (run[1], -run[0]))
        followed = any(last == start - 1 for last in self._last.values())
        return start + length // 2 if followed and length > 1 else start


# --- one game --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EvalUpdate:
    """Where an evaluation stands. `evals` has one entry per position, `None` while it is
    not known yet."""

    evals: tuple[PositionEval | None, ...]
    searched: int
    """Positions searched by the engine so far in this evaluation."""
    to_search: int
    """Positions the engine has to search in all (not from a cache or the rules)."""
    seconds_left: float | None
    """An estimate of the time left; `None` until a search has finished."""
    finished: bool = False
    error: EngineError | None = None

    @property
    def done(self) -> int:
        return sum(e is not None for e in self.evals)

    @property
    def complete(self) -> bool:
        return all(e is not None for e in self.evals)


Lookup = Callable[[EngineSetting], GameAnalysis | None]
Save = Callable[[EngineSetting, GameAnalysis], None]


class GameEvaluator:
    """Evaluates one game's positions in background threads (`start`); `focus` moves the
    shown position to the front, `cancel` stops after the searches under way."""

    def __init__(
        self,
        game: Game,
        config: EngineConfig,
        pool: EnginePool,
        cache: EvalCache,
        on_update: Callable[[EvalUpdate], None],
        *,
        lookup: Lookup | None = None,
        save: Save | None = None,
        focus: int = 0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.game = game
        self.config = config
        self._pool = pool
        self._cache = cache
        self._on_update = on_update
        self._lookup = lookup
        self._save = save
        self._monotonic = monotonic
        self._positions = game_positions(game)
        self._keys = [position_key(b) for b in self._positions]
        self._evals: list[PositionEval | None] = [None] * len(self._positions)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._scheduler = PlyScheduler((), focus)
        self._focus = focus
        self._searched = 0
        self._to_search = 0
        self._started_at: float | None = None
        self._thread: threading.Thread | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="game-eval", daemon=True)
        self._thread.start()

    def focus(self, ply: int) -> None:
        self._focus = ply
        self._scheduler.set_focus(ply)

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the threads; whether they ended."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    # the coordinating thread

    def _run(self) -> None:
        try:
            self._evaluate()
        except EngineError as exc:
            self._report(finished=True, error=exc)
        except Exception as exc:  # a bug must end the evaluation, not leave the board waiting
            _log.exception("evaluating a game failed")
            self._report(finished=True, error=EngineError(str(exc)))

    def _evaluate(self) -> None:
        path = self.config.engine_path()
        if path is None:
            raise NoEngineError(f"no engine found ({self.config.path or 'stockfish'})")
        engine_id = self._pool.engine_id(path)
        depth = self.config.depth
        for ply, board in enumerate(self._positions):
            found = terminal_eval(board) or self._cache.get(engine_id, depth, self._keys[ply])
            self._evals[ply] = found
        stored = False
        if not all(e is not None for e in self._evals) and self._lookup is not None:
            stored = self._read_stored(engine_id)
        pending = [ply for ply, e in enumerate(self._evals) if e is None]
        self._to_search = len(pending)
        self._report()
        if pending and not self._cancel.is_set():
            self._search_all(path, engine_id, pending)
        if self._cancel.is_set():
            return
        evals = [e for e in self._evals if e is not None]
        if self._save is not None and len(evals) == len(self._evals) and not stored:
            try:
                analysis = analysis_from_evals(self.game, evals)
                self._save(EngineSetting(engine_id, depth, LIVE_MULTIPV), analysis)
            except Exception:  # a cache: the board has its evals all the same
                _log.warning("could not store the board's analysis", exc_info=True)
        self._report(finished=True)

    def _read_stored(self, engine_id: str) -> bool:
        """Fill the evals from the analysis cache (a report's first); whether it had them."""
        assert self._lookup is not None
        depth = self.config.depth
        for multipv in dict.fromkeys((self.config.multipv, LIVE_MULTIPV)):
            try:
                analysis = self._lookup(EngineSetting(engine_id, depth, multipv))
            except Exception:
                _log.warning("could not read the analysis cache", exc_info=True)
                return False
            if analysis is not None and analysis_fits(self.game, analysis):
                for ply, value in enumerate(evals_from_analysis(analysis)):
                    if self._evals[ply] is None:
                        self._evals[ply] = value
                    self._cache.put(engine_id, depth, self._keys[ply], value)
                return True
        return False

    def _search_all(self, path: str, engine_id: str, pending: list[int]) -> None:
        self._scheduler = PlyScheduler(pending, self._focus)
        self._started_at = self._monotonic()
        failures: list[EngineError] = []
        # the whole budget, however few engines the positions need
        shares = split_threads(self.config.thread_budget, min(self.config.workers, len(pending)))
        workers = [
            threading.Thread(
                target=self._work,
                args=(index, threads, path, engine_id, failures),
                name=f"game-eval-{index}",
                daemon=True,
            )
            for index, threads in enumerate(shares)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        if failures and not self._cancel.is_set():
            raise failures[0]

    def _work(
        self, index: int, threads: int, path: str, engine_id: str, failures: list[EngineError]
    ) -> None:
        try:
            engine = self._pool.acquire(path, threads)
        except EngineError as exc:
            failures.append(exc)
            self._cancel_searches()
            return
        broken = False
        depth = self.config.depth
        try:
            while not self._cancel.is_set():
                ply = self._scheduler.take(index)
                if ply is None:
                    return
                board = self._positions[ply]
                score, top = search_position(engine, board, depth, LIVE_MULTIPV)
                white = score if board.turn == chess.WHITE else -score
                value = PositionEval(white, top[0] if top else None)
                self._cache.put(engine_id, depth, self._keys[ply], value)
                with self._lock:
                    self._evals[ply] = value
                    self._searched += 1
                self._report()
        except Exception as exc:
            broken = True
            failures.append(EngineError(f"the engine failed: {exc}"))
            self._cancel_searches()
        finally:
            self._pool.release(path, engine, broken=broken)

    def _cancel_searches(self) -> None:
        """Another engine failed: the others stop taking positions (not a user cancel)."""
        self._scheduler = PlyScheduler(())

    def _report(self, *, finished: bool = False, error: EngineError | None = None) -> None:
        with self._lock:
            evals = tuple(self._evals)
            searched, to_search = self._searched, self._to_search
        seconds_left: float | None = None
        if self._started_at is not None and searched:
            elapsed = self._monotonic() - self._started_at
            seconds_left = elapsed / searched * (to_search - searched)
        if self._cancel.is_set() and not finished:
            return
        self._on_update(
            EvalUpdate(evals, searched, to_search, seconds_left, finished, error),
        )


class LiveEvaluations:
    """What the analysis board's evaluations share: the warm engines, the position cache and
    the analysis cache. One per page; `close` when the page goes."""

    def __init__(
        self,
        open_analyses: Callable[[], AnalysisStore] | None,
        engine_factory: EngineFactory = popen_engine,
        cache_size: int = POSITION_CACHE_SIZE,
    ) -> None:
        """`open_analyses` opens the analysis cache (an `AnalysisStore`); `None`: none."""
        self.pool = EnginePool(engine_factory)
        self.cache = EvalCache(cache_size)
        self._open_analyses = open_analyses

    def evaluate(
        self,
        game: Game,
        config: EngineConfig,
        on_update: Callable[[EvalUpdate], None],
        *,
        focus: int = 0,
        start: bool = True,
    ) -> GameEvaluator:
        """An evaluator of `game` reporting through `on_update`, started unless `start` is
        false (the caller then starts it once it can tell its updates apart)."""
        evaluator = GameEvaluator(
            game,
            config,
            self.pool,
            self.cache,
            on_update,
            lookup=self._lookup(game),
            save=self._saver(game),
            focus=focus,
        )
        if start:
            evaluator.start()
        return evaluator

    def _lookup(self, game: Game) -> Lookup | None:
        open_analyses = self._open_analyses
        if open_analyses is None:
            return None

        def lookup(setting: EngineSetting) -> GameAnalysis | None:
            store = open_analyses()
            try:
                return store.get(game.platform, game.id, setting)
            finally:
                store.close()

        return lookup

    def _saver(self, game: Game) -> Save | None:
        open_analyses = self._open_analyses
        if open_analyses is None:
            return None

        def save(setting: EngineSetting, analysis: GameAnalysis) -> None:
            store = open_analyses()
            try:
                store.put(game.platform, game.id, setting, analysis)
            finally:
                store.close()

        return save

    def close(self) -> None:
        self.pool.close()
