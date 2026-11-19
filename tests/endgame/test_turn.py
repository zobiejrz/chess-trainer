"""One turn's engine work and the session's engines with the warm spare (SPEC §12.15; endgames
DESIGN §5.1, §10). Fakes only: tests never run real engines."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fakes import FakeJudge, FakeMaia, FakeMaiaLauncher, scripted

from chess_trainer import chesscore
from chess_trainer.endgames.attempt import Attempt, Phase, Serving
from chess_trainer.endgames.judge import Check, PositionJudge
from chess_trainer.endgames.opponent import OPPONENT_ELO, OpponentReply, Source
from chess_trainer.endgames.pool import Target, read_pool
from chess_trainer.endgames.turn import SessionEngines, TurnRequest, TurnResult, run_turn
from chess_trainer.engines import EngineProblem, Evaluation, ProblemKind
from chess_trainer.storage.endgame_attempts import Mode

SMALL_POOL = Path(__file__).resolve().parents[1] / "data" / "endgame_pool" / "small.wpend"
START = chesscore.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1")
E3 = chesscore.Move.from_uci("e2e3")
KD8 = chesscore.Move.from_uci("e8d8")
PROBLEM = EngineProblem(ProblemKind.CRASHED, "gone")


def after(move: chesscore.Move) -> chesscore.Board:
    board = START.copy()
    board.push(move)
    return board


AFTER_E3 = after(E3)
SCRIPT = {AFTER_E3.epd(): scripted(("e8d8", (100, 300, 600)), weights=[1])}


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


def test_the_start_with_the_user_to_move_is_one_check() -> None:
    judge = PositionJudge(FakeJudge(default=Evaluation(cp=320)))
    maia = FakeMaia()
    request = TurnRequest(START.copy(), chesscore.WHITE, Target.WIN, start=True)
    assert run_turn(request, judge, maia) == TurnResult(0, None, None, Check(320), 1)
    assert maia.positions == []


def test_a_turn_judges_the_move_and_chooses_the_reply(executor: ThreadPoolExecutor) -> None:
    engine = FakeJudge(lambda b: Evaluation(cp=250 if b.turn == chesscore.BLACK else -260))
    maia = FakeMaia(SCRIPT)
    request = TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.WIN)
    found = run_turn(request, PositionJudge(engine), maia, executor)
    assert found == TurnResult(
        1, Check(-250), OpponentReply(KD8, Check(-260), 600, 0, Source.SAMPLED), Check(-260), 2
    )
    assert maia.positions == [AFTER_E3.fen()]
    assert request.board.fen() == AFTER_E3.fen()  # the request's board is not changed


def test_a_turn_runs_without_an_executor_too() -> None:
    judge = PositionJudge(FakeJudge())
    request = TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.DRAW)
    found = run_turn(request, judge, FakeMaia(SCRIPT))
    assert isinstance(found, TurnResult)
    assert found.reply is not None and found.reply.chance == 900


def test_a_start_with_the_opponent_to_move_brings_its_reply(
    executor: ThreadPoolExecutor,
) -> None:
    request = TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.WIN, start=True)
    found = run_turn(request, PositionJudge(FakeJudge()), FakeMaia(SCRIPT), executor)
    assert isinstance(found, TurnResult)
    assert found.after_move is None and found.reply is not None and found.reply.move == KD8


def test_engine_problems_end_the_turn(executor: ThreadPoolExecutor) -> None:
    request = TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.WIN)
    broken = PositionJudge(FakeJudge(problem=PROBLEM))
    assert run_turn(request, broken, FakeMaia(SCRIPT), executor) == PROBLEM
    judge = PositionJudge(FakeJudge())
    assert run_turn(request, judge, FakeMaia(problem=PROBLEM), executor) == PROBLEM


# --- the session's engines ---------------------------------------------------------------------


def test_begin_starts_a_process_with_the_seed_and_configures_it() -> None:
    launcher = FakeMaiaLauncher(SCRIPT)
    engines = SessionEngines(FakeJudge(), launcher)
    assert engines.begin(17, 1450) is None
    assert launcher.seeds == [17]
    assert launcher.started[0].configured == [(OPPONENT_ELO, 1450)]
    request = TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.WIN)
    found = engines.turn(request)
    assert isinstance(found, TurnResult) and found.reply is not None
    engines.close()


def test_the_warm_spare_is_taken_when_its_seed_matches() -> None:
    launcher = FakeMaiaLauncher(SCRIPT)
    engines = SessionEngines(FakeJudge(), launcher)
    engines.begin(1, 1000)
    first = launcher.started[0]
    engines.prepare(2)
    engines.prepare(2)  # already preparing that seed
    assert engines.begin(2, 1100) is None
    assert launcher.seeds == [1, 2] and first.closed
    assert launcher.started[1].configured == [(OPPONENT_ELO, 1100)]
    engines.close()
    assert launcher.started[1].closed


def test_a_spare_with_another_seed_is_closed_and_a_process_started() -> None:
    launcher = FakeMaiaLauncher(SCRIPT)
    engines = SessionEngines(FakeJudge(), launcher)
    engines.prepare(5)
    assert engines.begin(9, 1000) is None  # a retry with its stored seed
    engines.close()
    # The spare starts and closes in the background.
    assert eventually(lambda: any(m.seed == 5 and m.closed for m in launcher.started))
    assert sorted(launcher.seeds) == [5, 9]


def eventually(condition: Callable[[], bool], timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.005)
    return True


def test_problems_starting_or_using_maia_are_returned() -> None:
    engines = SessionEngines(FakeJudge(), FakeMaiaLauncher(problem=PROBLEM))
    assert engines.begin(1, 1000) == PROBLEM
    request = TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.WIN)
    no_attempt = engines.turn(request)
    assert isinstance(no_attempt, EngineProblem)
    engines.close()


def test_a_failed_turn_closes_the_process() -> None:
    launcher = FakeMaiaLauncher(SCRIPT)
    judge = FakeJudge(problem=PROBLEM)
    engines = SessionEngines(judge, launcher)
    engines.begin(1, 1000)
    assert engines.turn(TurnRequest(AFTER_E3.copy(), chesscore.WHITE, Target.WIN)) == PROBLEM
    assert launcher.started[0].closed
    engines.close()
    assert judge.closed
    assert isinstance(engines.begin(2, 1000), EngineProblem)
    engines.close()  # twice is fine


def test_a_whole_attempt_on_a_pool_position_with_fake_engines() -> None:
    pool = read_pool(SMALL_POOL)
    serving = Serving.from_pool(
        pool, 100, orientation=1, seed=42, mode=Mode.NORMAL, user_rating=1000
    )
    launcher = FakeMaiaLauncher()
    engines = SessionEngines(FakeJudge(), launcher)
    assert engines.begin(serving.seed, serving.user_rating) is None
    ticks = iter(range(0, 10**9, 250))
    attempt = Attempt(serving, lambda: next(ticks))
    request: TurnRequest | None = attempt.start()
    while attempt.decision is None:
        assert request is not None
        found = engines.turn(request)
        assert isinstance(found, TurnResult)
        attempt.apply(found)
        if attempt.decision is not None or attempt.phase is not Phase.USER_TO_MOVE:
            break
        request = attempt.play(sorted(attempt.board.legal_moves, key=lambda m: m.uci())[0])
    engines.close()
    assert attempt.decision is not None
    record = attempt.record()
    assert record is not None and record.seed == 42 and record.position_id == serving.position_id
    assert launcher.seeds == [42]
