"""The offsets fitter's simulated attempts play the app's rules (SPEC §12.7 step 5; endgames DESIGN
§3): `endgame_pool.sim` drives `endgames.attempt`, `opponent` and `judge`. Fakes only."""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence

from fakes import FakeJudge

from chess_trainer import chesscore
from chess_trainer.endgames.judge import Check, PositionJudge
from chess_trainer.endgames.pool import Target
from chess_trainer.engines import Evaluation
from chess_trainer.storage.endgame_attempts import Reason
from endgame_pool.maia_client import WDL, Policy
from endgame_pool.sim import Attempt, Job, run_attempts

START = "7k/8/8/8/8/8/8/R3K3 w - - 0 1"
"""KR v K, White (the simulated user) to move."""


class Maia:
    """Uniform policies; the root WDL from `wdl` (side to move's view)."""

    def __init__(self, wdl: Callable[[chesscore.Board], WDL]) -> None:
        self.wdl = wdl
        self.calls: list[tuple[int, int]] = []

    def policy(
        self, fens: Sequence[str], self_elos: Sequence[int], oppo_elos: Sequence[int]
    ) -> list[tuple[WDL, Policy]]:
        found = []
        for fen, self_elo, oppo_elo in zip(fens, self_elos, oppo_elos, strict=True):
            self.calls.append((self_elo, oppo_elo))
            board = chesscore.Board(fen)
            moves = sorted(m.uci() for m in board.legal_moves)
            found.append((self.wdl(board), {m: 1 / len(moves) for m in moves}))
        return found


class Judge:
    """In-process checks with a `FakeJudge` (score from the side to move's view)."""

    def __init__(self, evaluate: Callable[[chesscore.Board], Evaluation]) -> None:
        self.judge = PositionJudge(FakeJudge(evaluate))

    def checks(self, jobs: Sequence[Job]) -> list[Check]:
        found = []
        for fen, user in jobs:
            check = self.judge.check(chesscore.Board(fen), user)
            assert isinstance(check, Check)
            found.append(check)
        return found


def white_up(cp: int) -> Callable[[chesscore.Board], Evaluation]:
    return lambda board: Evaluation(cp=cp if board.turn == chesscore.WHITE else -cp)


def attempt(target: Target = Target.WIN, seed: int = 1) -> Attempt:
    return Attempt(0, target, 1500, chesscore.Board(START), random.Random(seed))


def test_a_high_chance_completes_after_the_first_move_and_succeeds() -> None:
    maia = Maia(lambda board: (0.9, 0.05, 0.05))
    runs = [attempt(seed=s) for s in range(3)]
    run_attempts(runs, maia, Judge(white_up(500)))
    for run in runs:
        assert run.success is True and run.reason is Reason.CHANCE
        assert run.game.user_moves == 1  # no reading before the first move (DESIGN §7)
    assert (1500, 2400) in maia.calls and (2400, 1500) in maia.calls


def test_a_move_into_a_lost_position_fails_as_a_mistake() -> None:
    def evaluate(board: chesscore.Board) -> Evaluation:
        user = 500 if board.fen() == START else -500  # every move loses the win
        return Evaluation(cp=user if board.turn == chesscore.WHITE else -user)

    run = attempt()
    run_attempts([run], Maia(lambda board: (0.5, 0.3, 0.2)), Judge(evaluate))
    assert run.success is False and run.reason is Reason.MISTAKE


def test_a_defence_holds_ten_moves() -> None:
    run = attempt(Target.DRAW)
    run_attempts([run], Maia(lambda board: (0.0, 0.5, 0.5)), Judge(white_up(0)))
    assert run.success is True and run.reason in (Reason.HELD, Reason.GAME_END)


def test_an_attack_without_progress_stalls() -> None:
    run = attempt()
    run_attempts([run], Maia(lambda board: (0.3, 0.3, 0.4)), Judge(white_up(300)))
    assert run.success is False and run.reason in (Reason.STALL, Reason.DRAWN)


def test_an_attempt_left_undecided_times_out_as_a_stall() -> None:
    run = attempt()
    run_attempts([run], Maia(lambda board: (0.3, 0.3, 0.4)), Judge(white_up(300)), max_plies=3)
    assert run.timed_out and run.success is False and run.reason is Reason.STALL
