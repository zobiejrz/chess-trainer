"""Judging a rated endgame: checks, mistakes, the veto, game ends (SPEC §12.8-§12.10; endgames
DESIGN §6, §8)."""

from __future__ import annotations

import pytest
from fakes import FakeJudge

from chess_trainer import chesscore
from chess_trainer.endgames.judge import (
    DRAW_LINE,
    MATE_SCORE,
    WIN_LINE,
    Check,
    Ending,
    GameEnd,
    PositionJudge,
    Standing,
    best_tablebase_move,
    chance_reached,
    from_evaluation,
    game_end,
    is_mistake,
    mate_plies,
    reaches_target,
    standing,
    terminal_check,
    vetoed,
)
from chess_trainer.endgames.pool import Target
from chess_trainer.engines import EngineProblem, Evaluation, ProblemKind
from chess_trainer.tablebase.service import MoveEval, Result, TablebaseService

WIN, DRAW, LOSS = Result.WIN, Result.DRAW, Result.LOSS


def cp(score: int) -> Check:
    return Check(score)


def exact(result: Result) -> Check:
    return Check(int(result) * MATE_SCORE, tb=result)


# --- mistakes ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "mistake"),
    [
        (250, 150, False),
        (250, WIN_LINE, False),  # at the line is not below it
        (250, WIN_LINE - 1, True),
        (150, -400, True),
        (90, 0, False),  # below the line already: a fall of 90 is within the drift margin
        (90, -10, False),  # exactly the margin
        (90, -11, True),
        (-50, 200, False),
    ],
)
def test_a_win_targets_line_is_plus_100_with_the_drift_margin_below_it(
    before: int, after: int, mistake: bool
) -> None:
    assert is_mistake(Target.WIN, cp(before), cp(after)) is mistake


@pytest.mark.parametrize(
    ("before", "after", "mistake"),
    [
        (0, -150, False),  # a -150 rule would fail most defences (spike §3.2)
        (0, DRAW_LINE, False),
        (0, DRAW_LINE - 1, True),
        (-350, -420, False),
        (-350, -451, True),
        (-100, -(MATE_SCORE - 7), True),  # a mate against the user
    ],
)
def test_a_draw_target_fails_only_a_move_into_a_clear_loss(
    before: int, after: int, mistake: bool
) -> None:
    assert is_mistake(Target.DRAW, cp(before), cp(after)) is mistake


def test_tablebase_verdicts_on_both_sides_are_judged_exactly() -> None:
    assert is_mistake(Target.WIN, exact(WIN), exact(DRAW))
    assert not is_mistake(Target.WIN, exact(WIN), exact(WIN))
    assert not is_mistake(Target.WIN, exact(DRAW), exact(LOSS))  # no win left to lose
    assert is_mistake(Target.DRAW, exact(DRAW), exact(LOSS))
    assert not is_mistake(Target.DRAW, exact(WIN), exact(DRAW))
    assert not is_mistake(Target.DRAW, exact(LOSS), exact(LOSS))


def test_a_tablebase_check_after_a_stockfish_one_is_judged_by_its_score() -> None:
    assert is_mistake(Target.WIN, cp(300), exact(DRAW))
    assert not is_mistake(Target.WIN, cp(60), exact(DRAW))  # 0 is within the margin of 60
    assert not is_mistake(Target.WIN, cp(300), exact(WIN))


# --- the veto ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        (-200, Standing.WINNING),
        (-199, Standing.HOLDING),
        (199, Standing.HOLDING),
        (200, Standing.LOSING),
        (-(MATE_SCORE - 3), Standing.WINNING),
    ],
)
def test_the_opponents_standing_is_read_from_the_users_score(
    before: int, expected: Standing
) -> None:
    assert standing(cp(before)) is expected
    assert standing(exact(LOSS)) is Standing.WINNING
    assert standing(exact(WIN)) is Standing.LOSING
    assert standing(exact(DRAW)) is Standing.HOLDING


def test_a_move_that_gives_the_standing_away_is_vetoed() -> None:
    assert not vetoed(Standing.HOLDING, cp(149))
    assert vetoed(Standing.HOLDING, cp(150))
    assert vetoed(Standing.HOLDING, exact(WIN))
    assert vetoed(Standing.HOLDING, Check(MATE_SCORE - 5, mate=5))
    assert not vetoed(Standing.HOLDING, exact(DRAW))
    assert not vetoed(Standing.WINNING, cp(-100))
    assert vetoed(Standing.WINNING, cp(-99))
    assert vetoed(Standing.WINNING, exact(DRAW))
    assert not vetoed(Standing.LOSING, exact(WIN))


def test_chance_reached_compares_permille_with_a_percent_threshold() -> None:
    assert chance_reached(850, 85)
    assert not chance_reached(849, 85)


# --- game ends ---------------------------------------------------------------------------------


def test_checkmate_is_a_win_for_the_mating_side() -> None:
    board = chesscore.Board("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")
    assert game_end(board, chesscore.WHITE) == GameEnd(Ending.CHECKMATE, WIN)
    assert game_end(board, chesscore.BLACK) == GameEnd(Ending.CHECKMATE, LOSS)


def test_stalemate_and_insufficient_material_are_draws() -> None:
    stalemate = chesscore.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")
    assert game_end(stalemate, chesscore.WHITE) == GameEnd(Ending.STALEMATE, DRAW)
    bare = chesscore.Board("7k/8/6K1/8/8/8/8/8 b - - 0 1")
    assert game_end(bare, chesscore.WHITE) == GameEnd(Ending.INSUFFICIENT_MATERIAL, DRAW)


def test_threefold_repetition_ends_the_game_without_a_claim() -> None:
    board = chesscore.Board("7k/8/6K1/8/8/8/8/R7 w - - 0 1")
    shuffle = [chesscore.Move.from_uci(u) for u in ("a1a2", "h8g8", "a2a1", "g8h8")]
    for move in shuffle:
        board.push(move)
        assert game_end(board, chesscore.WHITE) is None
    for move in shuffle:
        board.push(move)
    assert game_end(board, chesscore.WHITE) == GameEnd(Ending.REPETITION, DRAW)


def test_the_fifty_move_rule_ends_the_game_at_100_plies() -> None:
    board = chesscore.Board("7k/8/6K1/8/8/8/8/R7 w - - 99 80")
    assert game_end(board, chesscore.WHITE) is None
    board.push(chesscore.Move.from_uci("a1a2"))
    assert game_end(board, chesscore.WHITE) == GameEnd(Ending.FIFTY_MOVES, DRAW)


def test_a_mate_on_the_hundredth_ply_is_a_mate() -> None:
    board = chesscore.Board("7k/8/6K1/8/8/8/8/R7 w - - 99 80")
    board.push(chesscore.Move.from_uci("a1a8"))
    assert game_end(board, chesscore.WHITE) == GameEnd(Ending.CHECKMATE, WIN)


def test_a_draw_reaches_a_draw_target_but_not_a_win_target() -> None:
    assert reaches_target(Target.WIN, WIN)
    assert not reaches_target(Target.WIN, DRAW)
    assert reaches_target(Target.DRAW, DRAW)
    assert reaches_target(Target.DRAW, WIN)
    assert not reaches_target(Target.DRAW, LOSS)
    assert terminal_check(GameEnd(Ending.REPETITION, DRAW)) == Check(0, tb=DRAW)


# --- checks ------------------------------------------------------------------------------------


def test_mates_count_in_plies() -> None:
    assert mate_plies(1) == 1
    assert mate_plies(3) == 5
    assert mate_plies(-2) == -4
    assert mate_plies(0) == 0


def test_an_evaluation_is_turned_to_the_users_view() -> None:
    best = chesscore.Move.from_uci("e2e4")
    assert from_evaluation(Evaluation(cp=120, best=best), True) == Check(120, best=best)
    assert from_evaluation(Evaluation(cp=120), False) == Check(-120)
    assert from_evaluation(Evaluation(mate=2), True) == Check(MATE_SCORE - 3, mate=3)
    assert from_evaluation(Evaluation(mate=2), False) == Check(-(MATE_SCORE - 3), mate=-3)
    assert from_evaluation(Evaluation(mate=-1), True) == Check(-(MATE_SCORE - 2), mate=-2)
    problem = from_evaluation(Evaluation(), True)
    assert isinstance(problem, EngineProblem) and problem.kind is ProblemKind.CRASHED


def test_the_judge_checks_with_stockfish_from_the_users_view() -> None:
    board = chesscore.Board("4k3/8/8/8/8/8/4P3/4K2R b - - 0 1")
    engine = FakeJudge({board.epd(): Evaluation(cp=-500)})
    judge = PositionJudge(engine)
    assert judge.check(board, chesscore.WHITE) == Check(500)
    assert judge.check(board, chesscore.BLACK) == Check(-500)
    assert judge.calls == 2


def test_a_game_over_position_is_not_sent_to_the_engine() -> None:
    engine = FakeJudge()
    judge = PositionJudge(engine)
    board = chesscore.Board("7k/5Q2/6K1/8/8/8/8/8 w - - 0 1")
    check = judge.check_move(board, chesscore.Move.from_uci("f7g7"), chesscore.WHITE)
    assert check == Check(MATE_SCORE, tb=WIN)
    assert engine.positions == [] and judge.calls == 0
    assert len(board.move_stack) == 0


def test_an_engine_problem_is_returned() -> None:
    problem = EngineProblem(ProblemKind.TIMEOUT, "slow")
    judge = PositionJudge(FakeJudge(problem=problem))
    assert judge.check(chesscore.Board(), chesscore.WHITE) == problem


def test_the_best_tablebase_move_keeps_the_result_fastest() -> None:
    a, b, c = (chesscore.Move.from_uci(u) for u in ("a1a2", "b1b2", "c1c2"))
    moves = [MoveEval(a, DRAW, 0), MoveEval(b, WIN, 9), MoveEval(c, WIN, 3)]
    assert best_tablebase_move(moves) == c
    losing = [MoveEval(a, LOSS, -4), MoveEval(b, LOSS, -12)]
    assert best_tablebase_move(losing) == b  # the longest resistance
    assert best_tablebase_move([]) is None


def test_five_pieces_are_judged_exactly_with_the_tables(tb: TablebaseService) -> None:
    engine = FakeJudge(default=Evaluation(cp=-999))
    judge = PositionJudge(engine, tb)
    board = chesscore.Board("8/8/8/8/8/2k5/8/KQ6 w - - 0 1")  # KQvK: a win for White
    check = judge.check(board, chesscore.WHITE)
    assert isinstance(check, Check)
    assert check.tb is WIN and check.score == MATE_SCORE and check.best is not None
    assert board.is_legal(check.best)
    assert judge.check(board, chesscore.BLACK) == Check(-MATE_SCORE, tb=LOSS, best=check.best)
    assert engine.positions == []
    many = chesscore.Board("4k3/pppp4/8/8/8/8/PPPP4/4K3 w - - 0 1")
    assert judge.check(many, chesscore.WHITE) == Check(-999)  # Stockfish, the user to move


def test_the_halfmove_clock_counts_in_exact_judging(tb: TablebaseService) -> None:
    judge = PositionJudge(FakeJudge(), tb)
    board = chesscore.Board("8/8/8/8/8/2k5/8/KR6 w - - 0 1")  # KRvK: a win, but not in 0 plies
    early = judge.check(board, chesscore.WHITE)
    assert isinstance(early, Check) and early.tb is WIN
    board.halfmove_clock = 99
    late = judge.check(board, chesscore.WHITE)
    assert isinstance(late, Check) and late.tb is DRAW
