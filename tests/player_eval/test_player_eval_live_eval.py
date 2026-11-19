"""The analysis board's evaluations: scores, caches, the search order, the evaluator."""

import threading
import time
from typing import Any, ClassVar

import chess
import chess.engine
import pytest
from test_player_eval_engine import (
    LONG,
    SCHOLAR,
    WALK,
    Factory,
    HashEngine,
    SearchLog,
    ThreadsEngine,
    game_boards,
    make_game,
    stub_config,
)

from chess_trainer import chesscore
from chess_trainer.player_eval.cache.analysis_store import (
    MATE_SCORE_CP,
    AnalysisStore,
    EngineSetting,
)
from chess_trainer.player_eval.engine_pass import EngineConfig, analyze_game
from chess_trainer.player_eval.live_eval import (
    PREVIEW_DEPTH,
    EnginePool,
    EvalUpdate,
    GameEvaluator,
    LiveEvaluations,
    NoEngineError,
    PlyScheduler,
    analysis_from_evals,
    evals_from_analysis,
    mate_in,
    terminal_eval,
    white_win_percent,
)
from chess_trainer.player_eval.models import Game
from chess_trainer.player_eval.positions import EvalCache, PositionEval, position_key

# --- scores -------------------------------------------------------------------------------------


def test_mate_scores() -> None:
    assert mate_in(MATE_SCORE_CP - 3) == 3 and mate_in(-(MATE_SCORE_CP - 2)) == -2
    assert mate_in(-MATE_SCORE_CP) == 0 and mate_in(850) is None
    assert white_win_percent(0) == pytest.approx(50)
    assert white_win_percent(MATE_SCORE_CP) > 99.9 and white_win_percent(-400) < 20


def test_finished_positions_need_no_engine() -> None:
    board = chesscore.Board()
    for uci in SCHOLAR:
        board.push_uci(uci)
    assert terminal_eval(board) == PositionEval(MATE_SCORE_CP)  # Black is mated: White won
    assert terminal_eval(chesscore.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")) == PositionEval(0)
    assert terminal_eval(chesscore.Board("8/8/4k3/8/8/4K3/8/8 w - - 0 1")) == PositionEval(0)
    assert terminal_eval(chesscore.Board()) is None


def test_position_key_ignores_the_move_counters() -> None:
    a = chesscore.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
    b = chesscore.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 9 30")
    assert position_key(a) == position_key(b)
    assert position_key(a) != position_key(chesscore.Board())


def test_analysis_from_evals_matches_the_engine_pass_at_multipv_1() -> None:
    game = make_game("long", LONG)
    expected = analyze_game(HashEngine(), game, depth=14, multipv=1)
    evals = evals_from_analysis(expected)
    assert analysis_from_evals(game, evals) == expected
    with pytest.raises(ValueError):
        analysis_from_evals(game, evals[:-1])


# --- caches and engines -------------------------------------------------------------------------


def test_eval_cache_keeps_the_most_recently_used() -> None:
    cache = EvalCache(size=2)
    cache.put("sf", 14, "a", PositionEval(1))
    cache.put("sf", 14, "b", PositionEval(2))
    assert cache.get("sf", 14, "a") == PositionEval(1)  # "a" is now the newest
    cache.put("sf", 14, "c", PositionEval(3))
    assert cache.get("sf", 14, "b") is None and len(cache) == 2
    assert cache.get("sf", 15, "a") is None  # another depth is another entry


def test_engine_pool_keeps_engines_warm_until_closed() -> None:
    factory = Factory()
    pool = EnginePool(factory)
    assert pool.engine_id("sf") == "HashEngine 1" and len(factory.made) == 1
    first = pool.acquire("sf")
    second = pool.acquire("sf")
    assert len(factory.made) == 2 and first is factory.made[0]  # the idle one first
    pool.release("sf", first)
    pool.release("sf", second, broken=True)
    assert pool.idle == 1 and second.closed  # type: ignore[attr-defined]
    assert pool.acquire("sf") is first
    pool.release("sf", first)
    pool.close()
    assert first.closed
    with pytest.raises(Exception, match="shut down"):
        pool.acquire("sf")


# --- the order of the searches ------------------------------------------------------------------


def test_scheduler_searches_the_shown_position_first_then_runs_on() -> None:
    scheduler = PlyScheduler(range(20), focus=7)
    assert scheduler.take(0) == 7  # the shown position
    assert scheduler.take(0) == 8  # then on from there
    assert scheduler.take(1) == 14  # 9..19 is left, engine 0 works into it: its middle
    scheduler.set_focus(2)
    assert scheduler.take(0) == 2
    assert scheduler.take(0) == 3


def test_scheduler_spreads_idle_engines_and_ends() -> None:
    scheduler = PlyScheduler(range(10))
    taken = [scheduler.take(w) for w in range(3)]
    assert taken == [0, 5, 1] or len(set(taken)) == 3
    seen = set(taken)
    while (ply := scheduler.take(len(seen) % 3)) is not None:
        assert ply not in seen
        seen.add(ply)
    assert seen == set(range(10)) and scheduler.remaining == 0


# --- one game ---------------------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.updates: list[EvalUpdate] = []
        self.done = threading.Event()

    def __call__(self, update: EvalUpdate) -> None:
        self.updates.append(update)
        if update.finished:
            self.done.set()

    @property
    def last(self) -> EvalUpdate:
        assert self.done.wait(10)
        return self.updates[-1]


class OrderEngine(HashEngine):
    """Records the plies it searched, in order."""

    searched: ClassVar[list[int]] = []

    def analyse(
        self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
    ) -> Any:
        OrderEngine.searched.append(len(board.move_stack))
        return super().analyse(board, limit, multipv=multipv)


def evaluate(
    game: Game,
    *,
    factory: Factory | None = None,
    store: AnalysisStore | None = None,
    config: EngineConfig | None = None,
    live: LiveEvaluations | None = None,
    focus: int = 0,
) -> tuple[EvalUpdate, LiveEvaluations]:
    if live is None:
        kept = store
        live = LiveEvaluations((lambda: kept) if kept is not None else None, factory or Factory())
    recorder = Recorder()
    live.evaluate(game, config or stub_config(engines=1), recorder, focus=focus)
    return recorder.last, live


class KeptStore(AnalysisStore):
    """An in-memory store the evaluator may "close" (the test reads it afterwards)."""

    def close(self) -> None:
        pass


class SlowRecorder(Recorder):
    """Takes its time over each update, as a queued signal may: a worker's update that is
    taken earlier must still arrive earlier."""

    def __call__(self, update: EvalUpdate) -> None:
        time.sleep(0.001 * (len(self.updates) % 3))
        super().__call__(update)


def test_updates_from_several_engines_arrive_in_order() -> None:
    game = make_game("long", LONG)
    live = LiveEvaluations(None, Factory())
    recorder = SlowRecorder()
    live.evaluate(game, stub_config(engines=4, threads=4), recorder)
    assert recorder.last.finished and recorder.last.complete
    searched = [u.searched for u in recorder.updates]
    done = [u.done for u in recorder.updates]
    assert searched == sorted(searched) and done == sorted(done)


def test_every_position_is_evaluated_and_stored() -> None:
    game = make_game("long", LONG)
    store = KeptStore(None)
    factory = Factory()
    update, live = evaluate(game, factory=factory, store=store)
    assert update.finished and update.complete and update.error is None
    assert update.searched == update.to_search == len(game.moves) + 1
    assert update.seconds_left == 0
    expected = analyze_game(HashEngine(), game, depth=14, multipv=1)
    assert tuple(e.white_cp for e in update.evals if e is not None) == expected.evals
    assert store.get(game.platform, game.id, EngineSetting("HashEngine 1", 14, 1)) == expected
    live.close()
    assert all(e.closed for e in factory.made)


def test_a_finished_game_last_position_is_not_searched() -> None:
    game = make_game("scholar", SCHOLAR)
    update, _live = evaluate(game)
    assert update.to_search == len(game.moves)  # not the mate on the board
    assert update.evals[-1] == PositionEval(MATE_SCORE_CP)  # White has mated


def test_the_position_cache_spares_a_second_search() -> None:
    game = make_game("long", LONG)
    factory = Factory()
    first, live = evaluate(game, factory=factory)
    calls = factory.calls
    other = make_game("other", LONG[:8])  # the same opening: every position known
    second, _live = evaluate(other, live=live)
    assert factory.calls == calls and second.to_search == 0 and second.complete
    assert second.evals == first.evals[:9]


def test_a_report_analysis_is_read_instead_of_searched() -> None:
    game = make_game("long", LONG)
    store = KeptStore(None)
    report = analyze_game(HashEngine(), game, depth=14, multipv=3)
    store.put(game.platform, game.id, EngineSetting("HashEngine 1", 14, 3), report)
    factory = Factory()
    update, _live = evaluate(game, factory=factory, store=store)
    assert factory.calls == 0 and update.to_search == 0 and update.complete
    assert tuple(e.white_cp for e in update.evals if e is not None) == report.evals
    assert store.count() == 1  # nothing new to store


def test_the_shown_position_is_searched_first() -> None:
    OrderEngine.searched = []
    game = make_game("long", LONG)
    update, _live = evaluate(game, factory=Factory(OrderEngine), focus=9)
    assert update.complete and OrderEngine.searched[:2] == [9, 10]


class SlowEngine(HashEngine):
    """Slow enough for every engine to join in."""

    def analyse(
        self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
    ) -> Any:
        time.sleep(0.01)
        return super().analyse(board, limit, multipv=multipv)


def test_several_engines_share_the_work() -> None:
    game = make_game("long", LONG)
    factory = Factory(SlowEngine)
    update, _live = evaluate(game, factory=factory, config=stub_config(engines=3))
    assert update.complete and len(factory.made) == 3
    assert factory.calls == len(game.moves) + 1  # each position once


def test_the_engines_share_every_thread() -> None:
    factory = Factory(ThreadsEngine)
    _update, live = evaluate(
        make_game("long", LONG), factory=factory, config=stub_config(engines=3, threads=7)
    )
    engines = [e for e in factory.made if isinstance(e, ThreadsEngine)]
    assert sorted(e.threads[-1] for e in engines) == [2, 2, 3]
    # a warm engine lent again is set to its new share
    other = make_game("other", ["d2d4", "d7d5", "c2c4"])  # positions not searched yet
    evaluate(other, live=live, config=stub_config(engines=1, threads=7))
    assert len(factory.made) == 3 and 7 in {e.threads[-1] for e in engines}


def test_no_engine_is_reported() -> None:
    config = EngineConfig(path="/nonexistent/stockfish", engines=1)
    update, _live = evaluate(make_game("long", LONG), config=config)
    assert update.finished and isinstance(update.error, NoEngineError)


def test_an_engine_failure_is_reported() -> None:
    class Broken(HashEngine):
        def analyse(
            self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
        ) -> Any:
            if len(board.move_stack) == 3:
                raise chess.engine.EngineTerminatedError("engine process died")
            return super().analyse(board, limit, multipv=multipv)

    factory = Factory(Broken)
    update, live = evaluate(make_game("long", LONG), factory=factory)
    assert update.finished and update.error is not None and "died" in str(update.error)
    assert not update.complete
    live.close()
    assert all(e.closed for e in factory.made)  # the broken one at once, the rest on close


def test_cancel_stops_the_searches() -> None:
    gate = threading.Event()

    class Slow(HashEngine):
        def analyse(
            self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
        ) -> Any:
            gate.wait(5)
            return super().analyse(board, limit, multipv=multipv)

    factory = Factory(Slow)
    recorder = Recorder()
    live = LiveEvaluations(None, factory)
    evaluator = live.evaluate(make_game("long", LONG), stub_config(engines=1), recorder)
    assert isinstance(evaluator, GameEvaluator)
    evaluator.cancel()
    gate.set()
    assert evaluator.wait(5)
    assert not any(u.finished for u in recorder.updates)
    assert factory.calls <= 1
    assert live.pool.idle == 1  # the engine went back to the pool


def test_a_deep_evaluation_shows_a_quick_preview_first() -> None:
    game = make_game("walk", WALK[:30])
    factory = Factory(SearchLog)
    recorder = Recorder()
    live = LiveEvaluations(None, factory)
    live.evaluate(game, stub_config(engines=2, depth=24, multipv=1), recorder)
    last = recorder.last
    assert last.complete and last.provisional == 0 and last.searched == last.to_search == 31
    searches = [s for e in factory.made if isinstance(e, SearchLog) for s in e.searches]
    assert sorted(s[0] for s in searches if s[1] == PREVIEW_DEPTH) == list(range(31))
    assert sorted(s[0] for s in searches if s[1] == 24) == list(range(31))
    # every position had the preview's eval before the full depth's came in
    previewed = next(u for u in recorder.updates if u.complete)
    assert previewed.provisional > 0 and previewed.searched < 31
    assert [u.provisional for u in recorder.updates if u.complete] == sorted(
        (u.provisional for u in recorder.updates if u.complete), reverse=True
    )
    assert last.evals == tuple(
        PositionEval(*_white(board)) for board in game_boards(game)
    )  # the full depth's (the stub ignores the depth: equal to the preview's here)


def _white(board: chesscore.Board) -> tuple[int, str]:
    position = chess.Board(board.fen())  # the stub engine's python-chess board (card 10)
    line = HashEngine().analyse(position, chess.engine.Limit(depth=1), multipv=1)[0]
    score = line["score"].white().score(mate_score=MATE_SCORE_CP)
    return score, line["pv"][0].uci()


def test_a_shallow_evaluation_has_no_preview() -> None:
    factory = Factory(SearchLog)
    update, _live = evaluate(make_game("long", LONG), factory=factory)
    searches = [s for e in factory.made if isinstance(e, SearchLog) for s in e.searches]
    assert {s[1] for s in searches} == {14}
    assert update.provisional == 0


def test_searched_positions_are_stored_and_read_by_other_games() -> None:
    store = KeptStore(None)
    game = make_game("long", LONG)
    first, _live = evaluate(game, store=store)
    keys = [position_key(b) for b in game_boards(game)]
    assert len(store.get_positions("HashEngine 1", 14, keys)) == len(keys)
    # a new session (empty memory) and another game sharing the opening
    factory = Factory()
    other = make_game("other", [*LONG[:9], "h7h6"])
    second, _live = evaluate(other, factory=factory, store=store)
    assert second.complete and factory.calls == 1  # only the position after ...h6
    assert second.evals[:10] == first.evals[:10]


def test_a_cancelled_evaluation_keeps_what_it_searched() -> None:
    gate = threading.Event()
    searched = threading.Event()

    class Gated(HashEngine):
        def analyse(
            self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
        ) -> Any:
            if self.calls >= 3:
                searched.set()
                gate.wait(5)
            return super().analyse(board, limit, multipv=multipv)

    store = KeptStore(None)
    game = make_game("long", LONG)
    live = LiveEvaluations(lambda: store, Factory(Gated))
    evaluator = live.evaluate(game, stub_config(engines=1), Recorder())
    assert searched.wait(5)
    evaluator.cancel()
    gate.set()
    assert evaluator.wait(5)
    keys = [position_key(b) for b in game_boards(game)]
    assert 3 <= len(store.get_positions("HashEngine 1", 14, keys)) < len(keys)
    assert store.count() == 0  # not a whole game
