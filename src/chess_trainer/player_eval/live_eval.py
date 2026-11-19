"""Evaluating one game's positions for the analysis board. See SPEC.md §13.12.

Every position of the game (the start and the one after each ply) is searched once to the
configured depth at multipv 1, by up to `EngineConfig.workers` Stockfish processes side by
side that share the settings' thread budget (`EngineConfig.thread_budget`, split into their
`Threads`; by default one engine per thread, each on one). What keeps the board responsive
and the wait short:

- **Warm engines** (`EnginePool`): the processes stay running between games and evaluations,
  so only the first evaluation pays for starting them (and for loading the network).
- **A quick preview** (from `PREVIEW_FROM_DEPTH`): every pending position is first searched
  to `PREVIEW_DEPTH`, a second or so for a whole game, so the graph and the review stand at
  once; the full-depth results then replace the preview's one by one.
- **The shown position first** (`PlyScheduler`): a free engine always takes the position on
  the board if it is still pending; then each engine carries on with the position after its
  last one, which reuses its hash table; an idle engine starts in the middle of the largest
  stretch nobody is working through. Fewer positions than engines: fewer engines, sharing
  the whole thread budget.
- **Position caches** (`EvalCache` in memory, least recently used out, and the analysis
  cache's position table on disk, §13.6): positions are keyed without move counters, so the
  openings shared by many games are searched once, and a game opened again is shown at once.
  Positions the report pass searched are found there too.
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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from chess_trainer import chesscore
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
    search_eval,
    split_threads,
    start_engine,
)
from chess_trainer.player_eval.models import Game
from chess_trainer.player_eval.positions import (
    POSITION_CACHE_SIZE,
    EvalCache,
    PositionEval,
    load_positions,
    position_key,
    save_positions,
)
from chess_trainer.player_eval.stats.move_quality import (
    centipawns_to_win_percent,
    classify_move,
)

_log = logging.getLogger(__name__)

MATE_THRESHOLD = MATE_SCORE_CP - 1_000
"""Scores at least this far from 0 are mates: ±(`MATE_SCORE_CP` - moves to mate)."""
LIVE_MULTIPV = 1
PREVIEW_DEPTH = 12
"""The quick preview's depth: a whole game in about a second on a few threads."""
PREVIEW_FROM_DEPTH = 18
"""The shallowest configured depth that gets a preview first (below it the full depth is
quick already)."""


class NoEngineError(EngineError):
    """Neither the configured engine nor `stockfish` on `PATH` exists."""


# --- one position ------------------------------------------------------------------------------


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


def terminal_eval(board: chesscore.Board) -> PositionEval | None:
    """The score of a finished position without the engine; `None` if play goes on."""
    if board.is_checkmate():
        return PositionEval(-MATE_SCORE_CP if board.turn == chesscore.WHITE else MATE_SCORE_CP)
    if board.is_stalemate() or board.is_insufficient_material():
        return PositionEval(0)
    return None


def game_positions(game: Game) -> list[chesscore.Board]:
    """The start and the position after every ply, each with the moves that led to it (so the
    engine knows about repetitions)."""
    board = chesscore.Board()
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
    not known yet (or only the preview's while `provisional` counts it)."""

    evals: tuple[PositionEval | None, ...]
    searched: int
    """Positions searched to the full depth so far in this evaluation."""
    to_search: int
    """Positions the engine has to search to the full depth in all (not from a cache or the
    rules)."""
    seconds_left: float | None
    """An estimate of the time left; `None` until a full-depth search has finished."""
    finished: bool = False
    error: EngineError | None = None
    provisional: int = 0
    """Positions whose eval is still the quick preview's (§13.12)."""

    @property
    def done(self) -> int:
        return sum(e is not None for e in self.evals)

    @property
    def complete(self) -> bool:
        """Every position has an eval (some perhaps still the preview's)."""
        return all(e is not None for e in self.evals)


Lookup = Callable[[EngineSetting], GameAnalysis | None]
Save = Callable[[EngineSetting, GameAnalysis], None]
LoadPositions = Callable[[str, int, Sequence[str]], dict[str, PositionEval]]
"""`(engine_id, depth, keys)` → the stored positions among `keys`."""
SavePositions = Callable[[str, int, Mapping[str, PositionEval]], None]


@dataclass(frozen=True, slots=True)
class _Task:
    ply: int
    depth: int
    final: bool
    """A full-depth search (else the preview's)."""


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
        load_positions: LoadPositions | None = None,
        save_positions: SavePositions | None = None,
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
        self._load_positions = load_positions
        self._save_positions = save_positions
        self._monotonic = monotonic
        self._positions = game_positions(game)
        self._keys = [position_key(b) for b in self._positions]
        self._evals: list[PositionEval | None] = [None] * len(self._positions)
        self._final = [False] * len(self._positions)
        self._found: dict[str, PositionEval] = {}
        """Positions searched to the full depth by this evaluation (to store)."""
        self._lock = threading.Lock()
        self._report_lock = threading.Lock()
        """Held from a report's snapshot to its `on_update`, so updates arrive in the order
        they were taken (else a worker's older snapshot could overtake a newer one)."""
        self._cancel = threading.Event()
        self._preview: PlyScheduler | None = None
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
        preview = self._preview
        if preview is not None:
            preview.set_focus(ply)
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
            self._set_final(ply, found)
        stored = False
        if not all(self._final) and self._lookup is not None:
            stored = self._read_stored(engine_id)
        if not all(self._final):
            self._read_positions(engine_id)
        pending = [ply for ply, final in enumerate(self._final) if not final]
        self._to_search = len(pending)
        self._report()
        try:
            if pending and not self._cancel.is_set():
                self._search_all(path, engine_id, pending)
        finally:
            self._write_positions(engine_id)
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

    def _set_final(self, ply: int, value: PositionEval | None) -> None:
        if value is not None:
            self._evals[ply] = value
            self._final[ply] = True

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
                    if not self._final[ply]:
                        self._set_final(ply, value)
                    self._cache.put(engine_id, depth, self._keys[ply], value)
                return True
        return False

    def _read_positions(self, engine_id: str) -> None:
        """Fill the evals from the stored positions (any game's, the report pass's too)."""
        if self._load_positions is None:
            return
        depth = self.config.depth
        missing = [self._keys[ply] for ply, final in enumerate(self._final) if not final]
        try:
            known = self._load_positions(engine_id, depth, missing)
        except Exception:
            _log.warning("could not read the stored positions", exc_info=True)
            return
        for ply, key in enumerate(self._keys):
            value = known.get(key)
            if value is not None and not self._final[ply]:
                self._set_final(ply, value)
                self._cache.put(engine_id, depth, key, value)

    def _write_positions(self, engine_id: str) -> None:
        """Store what this evaluation searched to the full depth (also when cancelled)."""
        with self._lock:
            found = dict(self._found)
        if not found or self._save_positions is None:
            return
        try:
            self._save_positions(engine_id, self.config.depth, found)
        except Exception:  # a cache: nothing is lost but a later search
            _log.warning("could not store the searched positions", exc_info=True)

    def _search_all(self, path: str, engine_id: str, pending: list[int]) -> None:
        depth = self.config.depth
        if depth >= PREVIEW_FROM_DEPTH:
            unseen = []
            for ply in pending:
                known = self._cache.get(engine_id, PREVIEW_DEPTH, self._keys[ply])
                if known is None:
                    unseen.append(ply)
                else:
                    self._evals[ply] = known
            self._preview = PlyScheduler(unseen, self._focus)
        self._scheduler = PlyScheduler(pending, self._focus)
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

    def _take(self, worker: int) -> _Task | None:
        """The preview's positions first, then the full depth's."""
        preview = self._preview
        if preview is not None:
            ply = preview.take(worker)
            if ply is not None:
                return _Task(ply, PREVIEW_DEPTH, final=False)
        ply = self._scheduler.take(worker)
        if ply is None:
            return None
        with self._lock:
            if self._started_at is None:
                self._started_at = self._monotonic()
        return _Task(ply, self.config.depth, final=True)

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
        try:
            while not self._cancel.is_set():
                task = self._take(index)
                if task is None:
                    return
                board = self._positions[task.ply]
                value = search_eval(engine, board, task.depth)
                key = self._keys[task.ply]
                self._cache.put(engine_id, task.depth, key, value)
                with self._lock:
                    if task.final:
                        self._evals[task.ply] = value
                        self._final[task.ply] = True
                        self._found[key] = value
                        self._searched += 1
                    elif not self._final[task.ply]:
                        self._evals[task.ply] = value
                self._report()
        except Exception as exc:
            broken = True
            failures.append(EngineError(f"the engine failed: {exc}"))
            self._cancel_searches()
        finally:
            self._pool.release(path, engine, broken=broken)

    def _cancel_searches(self) -> None:
        """Another engine failed: the others stop taking positions (not a user cancel)."""
        self._preview = None
        self._scheduler = PlyScheduler(())

    def _report(self, *, finished: bool = False, error: EngineError | None = None) -> None:
        with self._report_lock:  # never taken while `_lock` is held
            with self._lock:
                evals = tuple(self._evals)
                searched, to_search = self._searched, self._to_search
                provisional = sum(
                    value is not None and not final
                    for value, final in zip(self._evals, self._final, strict=True)
                )
                started_at = self._started_at
            seconds_left: float | None = None
            if started_at is not None and searched:
                elapsed = self._monotonic() - started_at
                seconds_left = elapsed / searched * (to_search - searched)
            if self._cancel.is_set() and not finished:
                return
            self._on_update(
                EvalUpdate(evals, searched, to_search, seconds_left, finished, error, provisional),
            )


class LiveEvaluations:
    """What the analysis board's evaluations share: the warm engines, the position caches and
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
            load_positions=self._position_loader(),
            save_positions=self._position_saver(),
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

    def _position_loader(self) -> LoadPositions | None:
        open_analyses = self._open_analyses
        if open_analyses is None:
            return None

        def load(engine_id: str, depth: int, keys: Sequence[str]) -> dict[str, PositionEval]:
            store = open_analyses()
            try:
                return load_positions(store, engine_id, depth, keys)
            finally:
                store.close()

        return load

    def _position_saver(self) -> SavePositions | None:
        open_analyses = self._open_analyses
        if open_analyses is None:
            return None

        def save(engine_id: str, depth: int, positions: Mapping[str, PositionEval]) -> None:
            store = open_analyses()
            try:
                save_positions(store, engine_id, depth, positions)
            finally:
                store.close()

        return save

    def close(self) -> None:
        self.pool.close()
