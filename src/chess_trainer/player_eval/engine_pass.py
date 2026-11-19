"""The engine pass: Stockfish over each game once, results in the analysis cache. SPEC.md §13.10.

One pass searches every position once to the full depth at multipv 1, and stores per position the
White-relative eval and per ply the class, win% lost and the engine's top moves as UCI strings
(§13.6). Only a move worse than good after the opening phase needs the engine's other candidates
(the tactics' "missed"): its position is searched again at multipv N, but no deeper than
`TOP_MOVES_DEPTH` (multipv N costs several times multipv 1). Games already in the cache for the same
engine, depth and multipv are not analysed again, and positions already searched to that depth (in
any game, by the pass or the analysis board) are taken from the position cache (`positions`).

Stockfish is not bundled: the path comes from the settings, else `stockfish` on `PATH`.
By default one engine runs per CPU thread, one game each, each on one thread: Stockfish's
threads speed up a search to a fixed depth far less than separate searches do. When the games
run out, the engines still at work take over the threads of those that stopped (Stockfish's
`Threads`). Cancellation is checked between plies and games; engines are closed on every exit.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import chess
import chess.engine

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_from_native
from chess_trainer.engines import process
from chess_trainer.player_eval.cache.analysis_store import (
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
    PlyAnalysis,
)
from chess_trainer.player_eval.http import FetchCancelled
from chess_trainer.player_eval.models import Game, Platform
from chess_trainer.player_eval.positions import (
    POSITION_CACHE_SIZE,
    EvalCache,
    PositionEval,
    PositionMemo,
    load_positions,
    position_key,
    save_positions,
    white_eval,
)
from chess_trainer.player_eval.stats.move_quality import (
    GOOD_CLASSIFICATIONS,
    MATE_SCORE_CP,
    centipawns_to_win_percent,
    classify_move,
)
from chess_trainer.player_eval.stats.stats import opening_phase_end_ply
from chess_trainer.settings import Settings
from chess_trainer.settings.model import (
    MAX_ENGINE_COUNT,
    MAX_ENGINE_DEPTH,
    MAX_ENGINE_MULTIPV,
    MAX_ENGINE_THREADS,
)

_log = logging.getLogger(__name__)

DEFAULT_DEPTH = 14
DEFAULT_MULTIPV = 3
TOP_MOVES_DEPTH = 16
"""The deepest multipv-N search for a weak move's candidates: enough to name the strong ideas,
at a fraction of the cost of the full depth."""
MAX_DEPTH = MAX_ENGINE_DEPTH
MAX_MULTIPV = MAX_ENGINE_MULTIPV
MAX_ENGINES = MAX_ENGINE_COUNT
MAX_THREADS = MAX_ENGINE_THREADS
ENGINE_NAME = "stockfish"

GameKey = tuple[Platform, str]


class EngineError(Exception):
    """No engine, or it could not be started or stopped working."""


# --- configuration -------------------------------------------------------------------------


def available_cpus() -> int | None:
    """The CPU threads this process may run on (its affinity where the system has one, e.g. in
    a container), else every one of the computer; `None` if unknown."""
    if hasattr(os, "sched_getaffinity"):
        try:
            return len(os.sched_getaffinity(0)) or None
        except OSError:
            pass
    return os.cpu_count()


def default_threads() -> int:
    """Every CPU thread this process may use."""
    return max(1, available_cpus() or 1)


def split_threads(total: int, engines: int) -> list[int]:
    """`total` threads shared by `engines` engines as evenly as possible, at least one each."""
    share, extra = divmod(max(total, engines), engines)
    return [share + 1 if index < extra else share for index in range(engines)]


@dataclass(frozen=True, slots=True)
class EngineConfig:
    path: str | None = None
    """`None`: `stockfish` on `PATH`."""
    engines: int = 0
    """Engines run side by side; 0 = one per thread; never more than the threads."""
    threads: int = 0
    """CPU threads the engines share (split into their `Threads`); 0 = `default_threads()`."""
    depth: int = DEFAULT_DEPTH
    multipv: int = DEFAULT_MULTIPV

    def __post_init__(self) -> None:
        if not 0 <= self.engines <= MAX_ENGINES:
            raise ValueError(f"engines must be in 0..{MAX_ENGINES}: {self.engines}")
        if not 0 <= self.threads <= MAX_THREADS:
            raise ValueError(f"threads must be in 0..{MAX_THREADS}: {self.threads}")
        if not 1 <= self.depth <= MAX_DEPTH:
            raise ValueError(f"depth must be in 1..{MAX_DEPTH}: {self.depth}")
        if not 1 <= self.multipv <= MAX_MULTIPV:
            raise ValueError(f"multipv must be in 1..{MAX_MULTIPV}: {self.multipv}")

    @property
    def thread_budget(self) -> int:
        """The CPU threads every search shares out, whatever the number of engines."""
        return self.threads or default_threads()

    @property
    def workers(self) -> int:
        """The most engines that run side by side."""
        return min(self.engines or MAX_ENGINES, self.thread_budget)

    def engine_path(self) -> str | None:
        """The configured engine if it is a file, else `stockfish` on `PATH`, else `None`."""
        if self.path:
            return self.path if Path(self.path).is_file() else None
        return shutil.which(ENGINE_NAME)


def engine_config_from_settings(settings: Settings) -> EngineConfig:
    """The engine settings (`engines.stockfish_path`, `player_eval.engine_*`; validated by the
    settings model)."""
    return EngineConfig(
        settings.stockfish_path,
        settings.engine_count,
        settings.engine_threads,
        settings.engine_depth,
        settings.engine_multipv,
    )


def settings_with_engine_config(settings: Settings, config: EngineConfig) -> Settings:
    return settings.replace(
        stockfish_path=config.path,
        engine_count=config.engines,
        engine_threads=config.threads,
        engine_depth=config.depth,
        engine_multipv=config.multipv,
    )


# --- one game ------------------------------------------------------------------------------


class Engine(Protocol):
    """What the pass needs of `chess.engine.SimpleEngine` (tests use a stub). It takes
    python-chess boards until card 10 (`search_position` converts, native DESIGN §9.3 B13)."""

    @property
    def id(self) -> Mapping[str, str]: ...

    def configure(self, options: Mapping[str, Any]) -> None: ...

    def analyse(self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int) -> Any: ...

    def quit(self) -> None: ...


EngineFactory = Callable[[str], Engine]


def popen_engine(path: str) -> Engine:
    engine: Engine = process.popen_uci(path)
    return engine


def search_position(
    engine: Engine, board: chesscore.Board, depth: int, multipv: int
) -> tuple[int, list[str]]:
    """The eval for the side to move and the top `multipv` moves (UCI), best first. `board`
    with its move stack (the engine sees the moves that led to it)."""
    position = board_from_native(board)  # bridge: removed by card 10
    lines = engine.analyse(position, chess.engine.Limit(depth=depth), multipv=multipv)
    if isinstance(lines, Mapping):
        lines = [lines]
    score = lines[0]["score"].relative.score(mate_score=MATE_SCORE_CP)
    return int(score), [line["pv"][0].uci() for line in lines if line.get("pv")]


def search_eval(engine: Engine, board: chesscore.Board, depth: int) -> PositionEval:
    """One multipv-1 search of `board`, from White's side."""
    score, top = search_position(engine, board, depth, 1)
    return white_eval(board, score, top[0] if top else None)


def scored_from_ply(game: Game) -> int:
    """The first ply whose move is scored for tactics: the one after the opening phase."""
    return opening_phase_end_ply(game) + 1


def top_moves(best: str | None, candidates: Sequence[str], multipv: int) -> tuple[str, ...]:
    """The full-depth best move first, then the shallower search's other candidates, up to
    `multipv` in all."""
    ordered = dict.fromkeys([best] if best else [])
    ordered.update(dict.fromkeys(candidates))
    return tuple(ordered)[:multipv]


def analyze_game(
    engine: Engine,
    game: Game,
    *,
    depth: int,
    multipv: int,
    cancel: threading.Event | None = None,
    on_ply: Callable[[], None] | None = None,
    memo: PositionMemo | None = None,
) -> GameAnalysis:
    """Evaluate every position of `game` once.

    `evals` are White-relative centipawns of the start and of every position after a ply;
    ply `i` gets the class of the move played, its win% lost (as a fraction), and the
    engine's top moves in the position before it: the best one, and for a move worse than
    good after the opening phase up to `multipv` (§13.10). Positions in `memo` are not
    searched; the ones searched are added to it.
    """
    start_ply = scored_from_ply(game)
    top_depth = min(depth, TOP_MOVES_DEPTH)

    def evaluate(board: chesscore.Board) -> PositionEval:
        key = position_key(board)
        known = memo.get(key) if memo is not None else None
        if known is not None:
            return known
        value = search_eval(engine, board, depth)
        if memo is not None:
            memo.put(key, value)
        return value

    board = chesscore.Board()
    before = evaluate(board)
    evals = [before.white_cp]
    plies = []
    for ply, move in enumerate(game.moves, start=1):
        if cancel is not None and cancel.is_set():
            raise FetchCancelled
        mover = 1 if board.turn == chesscore.WHITE else -1
        board.push(move)
        after = evaluate(board)
        evals.append(after.white_cp)

        win_pct_before = centipawns_to_win_percent(mover * before.white_cp)
        win_pct_after = centipawns_to_win_percent(mover * after.white_cp)
        win_percent_loss = max(win_pct_before - win_pct_after, 0.0)
        move_class = classify_move(win_percent_loss)
        top = top_moves(before.best_uci, (), 1)
        if ply >= start_ply and multipv > 1 and move_class not in GOOD_CLASSIFICATIONS:
            board.pop()
            _score, candidates = search_position(engine, board, top_depth, multipv)
            board.push(move)
            top = top_moves(before.best_uci, candidates, multipv)
        plies.append(PlyAnalysis(move_class, win_percent_loss / 100, top))
        # the position after this move is the next mover's own: its eval is the next "before"
        before = after
        if on_ply is not None:
            on_ply()
    return GameAnalysis(tuple(evals), tuple(plies))


def analysis_fits(game: Game, analysis: GameAnalysis) -> bool:
    """Whether a cached analysis has one entry per ply (else it is analysed again)."""
    return len(analysis.plies) == len(game.moves) and len(analysis.evals) == len(game.moves) + 1


# --- many games ----------------------------------------------------------------------------


def estimate_total_plies(games: Sequence[Game]) -> int:
    """Plies the pass would evaluate for `games` (for sizing the progress bar)."""
    return sum(len(game.moves) for game in games)


class ThreadShares:
    """The thread budget split between the engines still at work; thread-safe. An engine
    that runs out of games `leave`s, and the others take its threads at their next search."""

    def __init__(self, total: int, engines: int) -> None:
        self._total = total
        self._active = list(range(engines))
        self._lock = threading.Lock()

    def share(self, engine: int) -> int:
        """The threads of `engine` (an index below `engines`, not left yet)."""
        with self._lock:
            return split_threads(self._total, len(self._active))[self._active.index(engine)]

    def leave(self, engine: int) -> None:
        with self._lock:
            self._active.remove(engine)


@dataclass(frozen=True, slots=True)
class EngineProgress:
    plies_done: int
    plies_total: int
    games_done: int
    games_total: int
    games_cached: int


@dataclass(frozen=True, slots=True)
class EnginePassResult:
    engine_id: str
    setting: EngineSetting
    analyses: dict[GameKey, GameAnalysis]
    cached: int
    """How many came from the cache."""


def analyze_games(
    games: Sequence[Game],
    store: AnalysisStore,
    config: EngineConfig,
    *,
    cancel: threading.Event | None = None,
    progress: Callable[[EngineProgress], None] | None = None,
    engine_factory: EngineFactory = popen_engine,
) -> EnginePassResult:
    """Analyse `games` (or take them from `store`), writing new analyses and searched positions
    to `store` as each game finishes, so a cancelled pass keeps what it did. Positions `store`
    knows at this depth, or another engine of the pass searched already, are not searched.
    Progress is reported per ply from the calling thread. Raises `EngineError` or
    `FetchCancelled`."""
    cancel = cancel or threading.Event()
    path = config.engine_path()
    if path is None:
        raise EngineError(f"no engine found ({config.path or ENGINE_NAME})")

    engines: list[Engine] = []
    try:
        engines.append(start_engine(engine_factory, path))
        engine_id = str(engines[0].id.get("name") or path)
        setting = EngineSetting(engine_id, config.depth, config.multipv)

        analyses: dict[GameKey, GameAnalysis] = {}
        for platform in {g.platform for g in games}:
            ids = [g.id for g in games if g.platform is platform]
            for game_id, analysis in store.get_many(platform, ids, setting).items():
                analyses[(platform, game_id)] = analysis
        analyses = {
            g.key: analyses[g.key]
            for g in games
            if g.key in analyses and analysis_fits(g, analyses[g.key])
        }
        cached = len(analyses)
        todo = [g for g in games if g.key not in analyses]

        total_plies = estimate_total_plies(games)
        done_plies = sum(len(g.moves) for g in games if g.key in analyses)
        done_games = cached

        def report() -> None:
            if progress is not None:
                progress(EngineProgress(done_plies, total_plies, done_games, len(games), cached))

        report()
        if not todo:
            return EnginePassResult(engine_id, setting, analyses, cached)
        keys = {position_key(board) for game in todo for board in _positions(game)}
        positions = EvalCache(max(POSITION_CACHE_SIZE, len(keys)))
        for key, value in load_positions(store, engine_id, config.depth, keys).items():
            positions.put(engine_id, config.depth, key, value)
        while len(engines) < min(config.workers, len(todo)):
            engines.append(start_engine(engine_factory, path))

        work: queue.Queue[Game] = queue.Queue()
        for game in todo:
            work.put(game)
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        stop = threading.Event()
        shares = ThreadShares(config.thread_budget, len(engines))

        def worker(index: int, engine: Engine) -> None:
            threads = 1  # as `start_engine` left it

            def fit_threads() -> None:
                nonlocal threads
                wanted = shares.share(index)
                if wanted != threads:
                    engine.configure({"Threads": wanted})
                    threads = wanted

            def on_ply() -> None:
                events.put(("ply", None))
                fit_threads()

            try:
                while not stop.is_set() and not cancel.is_set():
                    try:
                        game = work.get_nowait()
                    except queue.Empty:
                        return
                    fit_threads()
                    memo = PositionMemo(positions, engine_id, config.depth)
                    analysis = analyze_game(
                        engine,
                        game,
                        depth=config.depth,
                        multipv=config.multipv,
                        cancel=stop,
                        on_ply=on_ply,
                        memo=memo,
                    )
                    events.put(("game", (game, analysis, memo.searched)))
            except FetchCancelled:
                pass
            except Exception as exc:
                events.put(("error", exc))
            finally:
                shares.leave(index)
                events.put(("exit", None))

        threads = [
            threading.Thread(target=worker, args=(index, engine), daemon=True)
            for index, engine in enumerate(engines)
        ]
        for thread in threads:
            thread.start()
        running = len(threads)
        failure: Exception | None = None
        try:
            while running:
                if cancel.is_set():
                    stop.set()
                try:
                    kind, value = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                if kind == "ply":
                    done_plies += 1
                    report()
                elif kind == "game":
                    game, analysis, searched = value
                    store.put(game.platform, game.id, setting, analysis)
                    save_positions(store, engine_id, config.depth, searched)
                    analyses[game.key] = analysis
                    done_games += 1
                    report()
                elif kind == "error":
                    failure = failure or value
                    stop.set()
                else:
                    running -= 1
        finally:
            stop.set()
            for thread in threads:
                thread.join()
        if failure is not None:
            raise EngineError(f"the engine failed: {failure}") from failure
        if cancel.is_set():
            raise FetchCancelled
        return EnginePassResult(engine_id, setting, {g.key: analyses[g.key] for g in games}, cached)
    finally:
        for engine in engines:
            close_engine(engine)


def _positions(game: Game) -> list[chesscore.Board]:
    board = chesscore.Board()
    boards = [board.copy(stack=False)]
    for move in game.moves:
        board.push(move)
        boards.append(board.copy(stack=False))
    return boards


def start_engine(factory: EngineFactory, path: str, threads: int = 1) -> Engine:
    failures = (OSError, chess.engine.EngineError, chess.engine.EngineTerminatedError)
    try:
        engine = factory(path)
    except failures as exc:
        raise EngineError(f"cannot start {path}: {exc}") from exc
    try:
        engine.configure({"Threads": threads})
    except failures as exc:
        close_engine(engine)  # started: stop its process, or it outlives the pass
        raise EngineError(f"cannot start {path}: {exc}") from exc
    return engine


def close_engine(engine: Engine) -> None:
    try:
        engine.quit()
    except Exception:  # already dead: nothing left to stop
        _log.debug("engine quit failed", exc_info=True)
