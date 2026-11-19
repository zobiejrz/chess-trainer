"""The analysis board's engine: a quick pass over the tree, then the shown position searched
without limit. SPEC.md §15.4.

- `QuickPass` searches every position of an opened analysis to `QUICK_DEPTH` on the warm
  engines of an `EnginePool` (§13.12), sharing half the thread budget, so the bar has a score
  wherever the user steps. The page cancels it while it is hidden and starts it again when it
  shows, and it only searches what is not known yet.
- `LiveSearch` keeps one engine of its own (all the threads, `LIVE_HASH_MB` of hash) searching
  the shown position at N lines until told to search another or to stop; it reports each
  completed depth.
- `KnownResults` keeps the deepest result per position for the run of the app.

Results arrive through callbacks from worker threads; the caller hands them to its own thread.
Nothing here imports Qt. The tree's boards stay python-chess until the tree moves over (card 09);
the quick pass converts each position once for the native `player_eval` functions (bridge B15,
native DESIGN §9.3). The live search hands its board to the engine as it is (card 10).
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

import chess
import chess.engine

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_to_native, moves_to_native
from chess_trainer.analysis.tree import AnalysisTree
from chess_trainer.engines import process
from chess_trainer.player_eval.engine_pass import EngineError, search_eval, split_threads
from chess_trainer.player_eval.live_eval import EnginePool, terminal_eval
from chess_trainer.player_eval.positions import POSITION_CACHE_SIZE, PositionEval, position_key
from chess_trainer.player_eval.stats.move_quality import MATE_SCORE_CP

_log = logging.getLogger(__name__)

QUICK_DEPTH = 12
LIVE_HASH_MB = 128
MAX_LINES = 5
_MAX_COUNTER = 2**64 - 1
"""The core's largest move counter (native DESIGN §11.6)."""


@dataclass(frozen=True, slots=True)
class Line:
    white_cp: int
    """White-relative centipawns, mates as ±(`MATE_SCORE_CP` - moves)."""
    moves: tuple[chess.Move, ...]
    """The principal variation from the searched position (may be empty)."""


@dataclass(frozen=True, slots=True)
class SearchResult:
    depth: int
    lines: tuple[Line, ...]
    """Best first; at least one."""

    @property
    def best(self) -> Line:
        return self.lines[0]

    @classmethod
    def of(cls, value: PositionEval, depth: int) -> SearchResult:
        moves = (chess.Move.from_uci(value.best_uci),) if value.best_uci else ()
        return cls(depth, (Line(value.white_cp, moves),))


class KnownResults:
    """The deepest result per position (`position_key`), least recently used out; for one
    thread."""

    def __init__(self, size: int = POSITION_CACHE_SIZE) -> None:
        self._size = size
        self._items: OrderedDict[str, SearchResult] = OrderedDict()

    def get(self, key: str) -> SearchResult | None:
        found = self._items.get(key)
        if found is not None:
            self._items.move_to_end(key)
        return found

    def offer(self, key: str, result: SearchResult) -> bool:
        """Keep `result` if it is deeper than the known one (or as deep with more lines);
        whether it was kept."""
        known = self._items.get(key)
        if known is not None and (known.depth, len(known.lines)) >= (
            result.depth,
            len(result.lines),
        ):
            return False
        self._items[key] = result
        self._items.move_to_end(key)
        while len(self._items) > self._size:
            self._items.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._items)


def _native_board(board: chess.Board) -> chesscore.Board:
    """A tree board as the core's, with its move stack, so the engine still sees the moves that
    led to it (bridge B15, until card 09). Move counters the core refuses (above 2^64 - 1, native
    DESIGN §2) are reset to 0/1 first, as for the board (B8)."""
    root = board.root()
    if max(root.halfmove_clock, root.fullmove_number) > _MAX_COUNTER:
        root.halfmove_clock, root.fullmove_number = 0, 1
    native = board_to_native(root)  # bridge: removed by card 09
    for move in moves_to_native(board.move_stack):  # bridge: removed by card 09
        native.push(move)
    return native


def quick_pass_boards(tree: AnalysisTree, known: KnownResults) -> list[chesscore.Board]:
    """The positions of `tree` the quick pass searches: the main line from the root, then the
    variations depth first; each position once, none that is known or finished."""
    seen: set[str] = set()
    boards: list[chesscore.Board] = []
    main = [tree.game, *tree.game.mainline()]
    others = (node for node in tree.nodes() if not node.is_mainline())
    for node in (*main, *others):
        board = _native_board(node.board())  # bridge: removed by card 09
        key = position_key(board)
        if key in seen or known.get(key) is not None or terminal_eval(board) is not None:
            continue
        seen.add(key)
        boards.append(board)
    return boards


class QuickPass:
    """Searches `boards` to `QUICK_DEPTH` in background threads (`start`), reporting each as
    `on_eval(position_key, value)`; `cancel` stops after the searches under way."""

    def __init__(
        self,
        boards: Sequence[chesscore.Board],
        path: str,
        threads: int,
        engines: int,
        pool: EnginePool,
        on_eval: Callable[[str, PositionEval], None],
        on_error: Callable[[EngineError], None],
    ) -> None:
        self._boards = list(boards)
        self._path = path
        self._pool = pool
        self._on_eval = on_eval
        self._on_error = on_error
        count = max(1, min(engines, len(self._boards), threads))
        self._shares = split_threads(max(threads, 1), count)
        self._next = 0
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if not self._boards:
            return
        self._threads = [
            threading.Thread(target=self._work, args=(threads,), name="quick-pass", daemon=True)
            for threads in self._shares
        ]
        for thread in self._threads:
            thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def done(self) -> bool:
        """Every position was searched (or the pass failed): nothing is left to resume."""
        with self._lock:
            taken = self._next >= len(self._boards) or self._cancel.is_set()
        return taken and not any(thread.is_alive() for thread in self._threads)

    def wait(self, timeout: float | None = None) -> bool:
        for thread in self._threads:
            thread.join(timeout)
        return not any(thread.is_alive() for thread in self._threads)

    def _take(self) -> chesscore.Board | None:
        with self._lock:
            if self._cancel.is_set() or self._next >= len(self._boards):
                return None
            self._next += 1
            return self._boards[self._next - 1]

    def _work(self, threads: int) -> None:
        try:
            engine = self._pool.acquire(self._path, threads)
        except EngineError as exc:
            self._fail(exc)
            return
        broken = False
        try:
            while (board := self._take()) is not None:
                value = search_eval(engine, board, QUICK_DEPTH)
                self._on_eval(position_key(board), value)
        except Exception as exc:
            broken = True
            self._fail(EngineError(f"the engine failed: {exc}"))
        finally:
            self._pool.release(self._path, engine, broken=broken)

    def _fail(self, error: EngineError) -> None:
        if not self._cancel.is_set():
            self._cancel.set()
            self._on_error(error)


# -- the live search ---------------------------------------------------------------------------


class Analysis(AbstractContextManager[Any], Protocol):
    """What the live search needs of `chess.engine.SimpleAnalysisResult`."""

    def __iter__(self) -> Iterator[Mapping[str, Any]]: ...

    def stop(self) -> None: ...


class AnalysisEngine(Protocol):
    """What the live search needs of `chess.engine.SimpleEngine` (tests use a stub)."""

    @property
    def id(self) -> Mapping[str, str]: ...

    def configure(self, options: Mapping[str, Any]) -> None: ...

    def analysis(self, board: chess.Board, *, multipv: int) -> Analysis: ...

    def quit(self) -> None: ...


AnalysisEngineFactory = Callable[[str], AnalysisEngine]


def popen_analysis_engine(path: str) -> AnalysisEngine:
    engine: AnalysisEngine = process.popen_uci(path)
    return engine


@dataclass(frozen=True, slots=True)
class _Request:
    generation: int
    board: chess.Board
    lines: int
    path: str
    threads: int


class LiveSearch:
    """One engine searching the shown position without limit, in a thread of its own.

    `search` replaces whatever is searched; `stop` stops it. Each depth completed for every line
    is reported as `on_result(token, result)`; a failure as `on_error(token, error)` (the engine
    is then started again by the next search). `close` ends the thread and the engine."""

    def __init__(
        self,
        on_result: Callable[[int, SearchResult], None],
        on_error: Callable[[int, EngineError], None],
        factory: AnalysisEngineFactory = popen_analysis_engine,
    ) -> None:
        self._on_result = on_result
        self._on_error = on_error
        self._factory = factory
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._generation = 0
        self._request: tuple[int, _Request] | None = None
        self._analysis: Analysis | None = None
        self._closed = False
        self._engine: AnalysisEngine | None = None
        self._engine_key: tuple[str, int] | None = None
        self.engine_name = ""
        """The engine's UCI `id name` once it has started."""
        self._thread = threading.Thread(target=self._run, name="live-search", daemon=True)
        self._thread.start()

    def search(self, token: int, board: chess.Board, lines: int, path: str, threads: int) -> None:
        """Search `board` (with its move stack) at `lines` lines with the engine at `path` on
        `threads` threads, reporting under `token`."""
        count = min(lines, board.legal_moves.count())
        with self._lock:
            self._generation += 1
            if count:
                request = _Request(self._generation, board.copy(), count, path, threads)
                self._request = (token, request)
            else:
                self._request = None
            self._stop_current()
        self._wake.set()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._request = None
            self._stop_current()

    def close(self, timeout: float | None = 5.0) -> None:
        with self._lock:
            self._closed = True
            self._generation += 1  # a search whose engine is still starting stops once it starts
            self._request = None
            self._stop_current()
        self._wake.set()
        self._thread.join(timeout)

    def _stop_current(self) -> None:
        if self._analysis is not None:
            try:
                self._analysis.stop()
            except Exception:  # the engine died; the search ends by itself
                _log.debug("stopping the search failed", exc_info=True)

    def _run(self) -> None:
        try:
            while True:
                self._wake.wait()
                with self._lock:
                    self._wake.clear()
                    if self._closed:
                        return
                    taken, self._request = self._request, None
                if taken is None:
                    continue
                token, request = taken
                try:
                    self._search(token, request)
                except Exception as exc:
                    self._quit_engine()
                    with self._lock:
                        current = request.generation == self._generation
                    if current:
                        error = exc if isinstance(exc, EngineError) else EngineError(str(exc))
                        self._on_error(token, error)
        finally:
            self._quit_engine()

    def _search(self, token: int, request: _Request) -> None:
        engine = self._engine_for(request.path, request.threads)
        board = request.board
        with engine.analysis(board, multipv=request.lines) as analysis:
            with self._lock:
                self._analysis = analysis
                if request.generation != self._generation:
                    self._stop_current()
            try:
                self._follow(token, request, analysis)
            finally:
                with self._lock:
                    self._analysis = None

    def _follow(self, token: int, request: _Request, analysis: Analysis) -> None:
        lines: dict[int, Line] = {}
        turn = request.board.turn
        for info in analysis:
            if (
                "pv" not in info
                or "score" not in info
                or "depth" not in info
                or info.get("lowerbound")
                or info.get("upperbound")
            ):
                continue
            index = int(info.get("multipv", 1))
            score = info["score"].pov(turn).score(mate_score=MATE_SCORE_CP)
            white_cp = int(score) if turn == chess.WHITE else -int(score)
            lines[index] = Line(white_cp, tuple(info["pv"]))
            if index == request.lines and all(i in lines for i in range(1, request.lines + 1)):
                result = SearchResult(
                    int(info["depth"]), tuple(lines[i] for i in range(1, request.lines + 1))
                )
                with self._lock:
                    current = request.generation == self._generation
                if current:
                    self._on_result(token, result)

    def _engine_for(self, path: str, threads: int) -> AnalysisEngine:
        engine = self._engine
        if engine is not None and self._engine_key is not None and self._engine_key[0] != path:
            self._quit_engine()
            engine = None
        try:
            if engine is None:
                engine = self._factory(path)
                self._engine = engine
                self.engine_name = str(engine.id.get("name") or path)
                engine.configure({"Threads": threads, "Hash": LIVE_HASH_MB})
            elif self._engine_key != (path, threads):
                engine.configure({"Threads": threads})
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(f"the engine could not start: {exc}") from exc
        self._engine_key = (path, threads)
        return engine

    def _quit_engine(self) -> None:
        engine, self._engine, self._engine_key = self._engine, None, None
        if engine is not None:
            try:
                engine.quit()
            except Exception:
                _log.debug("quitting the engine failed", exc_info=True)
