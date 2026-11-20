"""The analysis board's engine: known results, the quick pass, the live search (SPEC.md §15.4)."""

import io
import threading
import time
from collections.abc import Iterator, Mapping
from typing import Any

from chess_trainer import chesscore
from chess_trainer.analysis import (
    AnalysisTree,
)
from chess_trainer.analysis.engine import (
    QUICK_DEPTH,
    KnownResults,
    Line,
    LiveSearch,
    QuickPass,
    SearchResult,
    quick_pass_boards,
)
from chess_trainer.chesscore import engine as uci_engine
from chess_trainer.chesscore import pgn
from chess_trainer.player_eval.engine_pass import EngineError
from chess_trainer.player_eval.live_eval import EnginePool
from chess_trainer.player_eval.positions import PositionEval, position_key

WAIT_S = 5.0


def unexpected(*args: object) -> None:
    raise AssertionError(f"unexpected call: {args}")


def result(depth: int, lines: int = 1) -> SearchResult:
    return SearchResult(depth, tuple(Line(i, ()) for i in range(lines)))


def test_known_results_keep_the_deepest() -> None:
    known = KnownResults(size=2)
    assert known.offer("a", result(10))
    assert not known.offer("a", result(9, lines=3))
    assert known.offer("a", result(10, lines=2))  # as deep, more lines
    assert not known.offer("a", result(10, lines=2))
    assert known.offer("b", result(5))
    known.get("a")
    assert known.offer("c", result(5))  # "b" was used least recently
    assert known.get("b") is None and known.get("a") is not None and len(known) == 2


def test_a_quick_result_has_its_best_move() -> None:
    quick = SearchResult.of(PositionEval(35, "e2e4"), QUICK_DEPTH)
    assert quick.depth == QUICK_DEPTH and quick.best == Line(35, (chesscore.Move.from_uci("e2e4"),))
    assert SearchResult.of(PositionEval(0), 12).best.moves == ()


def test_the_pass_takes_the_main_line_first_each_position_once() -> None:
    game = pgn.read_game(
        io.StringIO("1. e4 (1. Nf3 Nf6 2. Ng1 Ng8) e5 2. Nf3 (2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7#) *")
    )
    assert game is not None
    tree = AnalysisTree(game)
    known = KnownResults()
    known.offer(position_key(chesscore.Board(tree.board((0,)).fen())), result(20))
    boards = quick_pass_boards(tree, known)
    sans = [b.peek().uci() if b.move_stack else "start" for b in boards]
    # the main line (e4 known), then the variations depth first: Qh5 … Nf6 (the mate is scored
    # without the engine), then Nf3, Nf6, Ng1 (Ng8 repeats the start)
    assert sans == [
        "start",
        "e7e5",
        "g1f3",
        "d1h5",
        "b8c6",
        "f1c4",
        "g8f6",
        "g1f3",
        "g8f6",
        "f3g1",
    ]


class PassEngine:
    def __init__(self) -> None:
        self.id = {"name": "Pass 1"}
        self.threads: list[int] = []

    def configure(self, options: Mapping[str, Any]) -> None:
        self.threads.append(int(options["Threads"]))

    def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
        assert limit.depth == QUICK_DEPTH
        best = min(board.legal_moves, key=lambda m: m.uci())
        score = uci_engine.PovScore(uci_engine.Cp(len(board.move_stack)), board.turn)
        return [{"score": score, "pv": [best]}]

    def quit(self) -> None:
        pass


def test_the_quick_pass_reports_every_position() -> None:
    engines: list[PassEngine] = []

    def factory(_path: str) -> PassEngine:
        engines.append(PassEngine())
        return engines[-1]

    boards = [chesscore.Board()]
    for uci in ("e2e4", "e7e5", "g1f3"):
        boards.append(boards[-1].copy())
        boards[-1].push_uci(uci)
    found: dict[str, PositionEval] = {}
    lock = threading.Lock()

    def on_eval(key: str, value: PositionEval) -> None:
        with lock:
            found[key] = value

    pool = EnginePool(factory)
    quick = QuickPass(boards, "stub", 3, 2, pool, on_eval, unexpected)
    quick.start()
    assert quick.wait(WAIT_S)
    assert found == {
        position_key(b): PositionEval(
            len(b.move_stack) * (1 if b.turn else -1), min(m.uci() for m in b.legal_moves)
        )
        for b in boards
    }
    assert sorted(t for e in engines for t in e.threads) == [1, 2]  # 3 threads, 2 engines
    pool.close()


def test_a_failing_pass_reports_once() -> None:
    def factory(_path: str) -> PassEngine:
        raise OSError("no such engine")

    errors: list[EngineError] = []
    quick = QuickPass(
        [chesscore.Board()] * 3, "stub", 2, 2, EnginePool(factory), unexpected, errors.append
    )
    quick.start()
    assert quick.wait(WAIT_S)
    assert len(errors) == 1


# -- the live search ---------------------------------------------------------------------------


class FakeAnalysis:
    """Reports `depths` depths at `multipv` lines, then searches until stopped."""

    def __init__(self, board: chesscore.Board, multipv: int, depths: int) -> None:
        self.board, self.multipv, self.depths = board, multipv, depths
        self.stopped = threading.Event()

    def __enter__(self) -> FakeAnalysis:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def stop(self) -> None:
        self.stopped.set()

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        moves = sorted(self.board.legal_moves, key=lambda m: m.uci())
        for depth in range(1, self.depths + 1):
            if self.stopped.is_set():
                return
            yield {"depth": depth, "currmove": moves[0]}  # no line: skipped
            for index in range(1, self.multipv + 1):
                score = uci_engine.PovScore(uci_engine.Cp(10 * index), self.board.turn)
                yield {"depth": depth, "multipv": index, "score": score, "pv": [moves[index - 1]]}
        self.stopped.wait(WAIT_S)


class LiveEngine:
    def __init__(self, depths: int = 3) -> None:
        self.id = {"name": "Live 1"}
        self.options: list[dict[str, Any]] = []
        self.searches: list[FakeAnalysis] = []
        self.depths = depths
        self.quit_called = False

    def configure(self, options: Mapping[str, Any]) -> None:
        self.options.append(dict(options))

    def analysis(self, board: chesscore.Board, *, multipv: int) -> FakeAnalysis:
        self.searches.append(FakeAnalysis(board, multipv, self.depths))
        return self.searches[-1]

    def quit(self) -> None:
        self.quit_called = True


class Collector:
    def __init__(self) -> None:
        self.results: list[tuple[int, SearchResult]] = []
        self.errors: list[tuple[int, EngineError]] = []
        self.lock = threading.Lock()

    def result(self, token: int, value: SearchResult) -> None:
        with self.lock:
            self.results.append((token, value))

    def error(self, token: int, value: EngineError) -> None:
        with self.lock:
            self.errors.append((token, value))

    def wait_for(self, check: Any) -> None:
        deadline = time.monotonic() + WAIT_S
        while time.monotonic() < deadline:
            with self.lock:
                if check():
                    return
            time.sleep(0.01)
        raise AssertionError("timed out")


def test_the_live_search_reports_each_depth_white_relative() -> None:
    engine = LiveEngine()
    seen = Collector()
    live = LiveSearch(seen.result, seen.error, lambda _path: engine)
    board = chesscore.Board()
    board.push_uci("e2e4")  # Black to move: scores turn negative for White
    live.search(7, board, 2, "stub", 4)
    seen.wait_for(lambda: len(seen.results) == 3)
    tokens = {token for token, _ in seen.results}
    assert tokens == {7}
    last = seen.results[-1][1]
    assert last.depth == 3 and [line.white_cp for line in last.lines] == [-10, -20]
    assert len(engine.searches[0].board.move_stack) == 1  # sent with its moves
    assert engine.options == [{"Threads": 4, "Hash": 128}]
    live.close()
    assert engine.quit_called and engine.searches[0].stopped.is_set()


def test_a_new_search_replaces_the_old_one() -> None:
    engine = LiveEngine(depths=1)
    seen = Collector()
    live = LiveSearch(seen.result, seen.error, lambda _path: engine)
    live.search(1, chesscore.Board(), 1, "stub", 1)
    seen.wait_for(lambda: len(seen.results) == 1)
    board = chesscore.Board()
    board.push_uci("d2d4")
    live.search(2, board, 9, "stub", 2)  # more lines than legal moves: all of them
    seen.wait_for(lambda: len(seen.results) == 2)
    assert engine.searches[0].stopped.is_set()
    token, second = seen.results[1]
    assert token == 2 and len(second.lines) == 9
    assert engine.options[-1] == {"Threads": 2}
    live.stop()
    seen.wait_for(lambda: engine.searches[1].stopped.is_set())
    live.close()


def test_closing_while_the_engine_starts_stops_its_search() -> None:
    """Closed before the engine has started its search: that search stops as soon as it starts,
    and the engine quits, instead of searching until the app exits."""
    engine = LiveEngine()
    starting, started = threading.Event(), threading.Event()

    def factory(_path: str) -> LiveEngine:
        starting.set()
        started.wait(WAIT_S)
        return engine

    seen = Collector()
    live = LiveSearch(seen.result, seen.error, factory)
    live.search(1, chesscore.Board(), 1, "stub", 1)
    assert starting.wait(WAIT_S)
    live.close(timeout=0)
    started.set()
    live.close(timeout=1.0)
    assert engine.quit_called
    assert len(engine.searches) <= 1 and all(s.stopped.is_set() for s in engine.searches)
    assert seen.results == [] and seen.errors == []


def test_a_finished_position_is_not_searched() -> None:
    engine = LiveEngine()
    seen = Collector()
    live = LiveSearch(seen.result, seen.error, lambda _path: engine)
    mated = chesscore.Board("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")
    live.search(1, mated, 3, "stub", 1)
    time.sleep(0.05)
    assert engine.searches == [] and seen.results == []
    live.close()


def test_an_engine_that_cannot_start_is_reported() -> None:
    def factory(_path: str) -> LiveEngine:
        raise FileNotFoundError("gone")

    seen = Collector()
    live = LiveSearch(seen.result, seen.error, factory)
    live.search(3, chesscore.Board(), 1, "stub", 1)
    seen.wait_for(lambda: len(seen.errors) == 1)
    assert seen.errors[0][0] == 3 and "could not start" in str(seen.errors[0][1])
    live.close()
