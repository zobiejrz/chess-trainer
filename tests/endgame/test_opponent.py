"""The opponent: Maia sampling with the veto and resample loop, and the user's chance (SPEC §12.8;
endgames DESIGN §6, §7)."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from fakes import FakeJudge, FakeMaia, scripted

from chess_trainer import chesscore
from chess_trainer.endgames.judge import Check, PositionJudge
from chess_trainer.endgames.opponent import (
    MAX_VETOES,
    OpponentReply,
    ReplySearch,
    Source,
    chance_of,
    choose_reply,
)
from chess_trainer.endgames.pool import Target
from chess_trainer.engines import Candidate, EngineProblem, Evaluation, MaiaReply, ProblemKind

BOARD = chesscore.Board("4k3/8/8/8/8/8/4P3/4K3 b - - 0 1")
"""Black (the opponent) to move; the user plays White."""
USER = chesscore.WHITE
KD8, KF8, KE7, KF7 = (chesscore.Move.from_uci(u) for u in ("e8d8", "e8f8", "e8e7", "e8f7"))
TWO_MOVES = scripted(("e8d8", (0, 1000, 0)), ("e8f8", (0, 1000, 0)))


def judge_of(scores: Mapping[chesscore.Move, int]) -> PositionJudge:
    """A judge scoring each opponent move (White to move after it: the user's view)."""
    return PositionJudge(FakeJudge(lambda board: Evaluation(cp=scores[board.peek()])))


def maia_of(*lines: tuple[str, tuple[int, int, int]], weights: list[float]) -> FakeMaia:
    return FakeMaia({BOARD.epd(): scripted(*lines, weights=weights)}, seed=7)


def reply(
    maia: FakeMaia, judge: PositionJudge, before: Check, target: Target = Target.WIN
) -> OpponentReply:
    found = choose_reply(BOARD, USER, target, before, maia, judge)
    assert isinstance(found, OpponentReply)
    return found


def test_the_users_chance_is_read_from_the_played_moves_line() -> None:
    line = MaiaReply(KD8, (Candidate(KD8, (100, 300, 600)), Candidate(KF8, (0, 0, 1000))))
    assert chance_of(line, KD8, Target.WIN) == 600
    assert chance_of(line, KD8, Target.DRAW) == 900
    assert chance_of(line, KE7, Target.WIN) is None


def test_a_move_that_keeps_the_standing_is_played_with_its_chance() -> None:
    maia = maia_of(("e8d8", (100, 300, 600)), weights=[1])
    found = reply(maia, judge_of({KD8: 40}), Check(0))
    assert found == OpponentReply(KD8, Check(40), 600, 0, Source.SAMPLED)
    assert len(maia.positions) == 1


def test_a_vetoed_move_is_resampled() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), ("e8f8", (200, 500, 300)), weights=[1, 1])
    judge = judge_of({KD8: 400, KF8: 0})
    found = reply(maia, judge, Check(0))
    assert found.move == KF8 and found.source is Source.SAMPLED and found.chance == 300
    assert found.vetoes == len(maia.positions) - 1 >= 0
    assert judge.calls <= 2  # each move is checked once, however often it is sampled


def test_a_repeated_veto_needs_no_new_check() -> None:
    seed = next(s for s in range(100) if _samples(s)[:2] == [KD8, KD8])
    judge = judge_of({KD8: 400, KF8: 0})
    found = reply(FakeMaia({BOARD.epd(): TWO_MOVES}, seed=seed), judge, Check(0))
    assert found.move == KF8 and found.vetoes >= 2 and judge.calls == 2


def _samples(seed: int) -> list[chesscore.Move]:
    """The first moves `FakeMaia` samples from `TWO_MOVES` with `seed`."""
    maia = FakeMaia({BOARD.epd(): TWO_MOVES}, seed=seed)
    found = [maia.go(BOARD) for _ in range(4)]
    return [r.move for r in found if isinstance(r, MaiaReply)]


def test_after_eight_vetoes_the_first_candidate_not_vetoed_is_played() -> None:
    maia = maia_of(
        ("e8d8", (0, 0, 1000)),
        ("e8f8", (0, 0, 1000)),
        ("e8e7", (300, 400, 300)),
        weights=[1, 1, 0],
    )
    judge = judge_of({KD8: 500, KF8: 500, KE7: -20})
    found = reply(maia, judge, Check(0))
    assert found == OpponentReply(KE7, Check(-20), 300, MAX_VETOES, Source.CANDIDATE)
    assert len(maia.positions) == MAX_VETOES


def test_when_every_candidate_is_vetoed_the_judges_best_move_is_played() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), ("e8f8", (0, 0, 1000)), weights=[1, 1])
    judge = judge_of({KD8: 500, KF8: 600, KF7: 900})
    found = reply(maia, judge, Check(0, best=KF7))
    assert found == OpponentReply(KF7, Check(900), None, MAX_VETOES, Source.BEST)


def test_a_best_move_already_checked_is_played_without_a_new_check() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), ("e8f8", (0, 400, 600)), weights=[1, 1])
    judge = judge_of({KD8: 500, KF8: 600})
    found = reply(maia, judge, Check(0, best=KF8))
    assert found == OpponentReply(KF8, Check(600), 600, MAX_VETOES, Source.BEST)
    assert judge.calls == 2


def test_without_a_best_move_the_least_bad_candidate_is_played() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), ("e8f8", (0, 0, 1000)), weights=[1, 1])
    found = reply(maia, judge_of({KD8: 500, KF8: 300}), Check(0))
    assert found.move == KF8 and found.source is Source.BEST


def test_a_winning_opponent_never_concedes_the_draw() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), ("e8f8", (1000, 0, 0)), weights=[1, 1])
    found = reply(maia, judge_of({KD8: -50, KF8: -400}), Check(-300), Target.DRAW)
    assert found.move == KF8 and found.chance == 0


def test_a_losing_opponent_is_never_vetoed() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), weights=[1])
    found = reply(maia, judge_of({KD8: 2000}), Check(900))
    assert found.move == KD8 and found.vetoes == 0


def test_a_first_go_already_made_is_used() -> None:
    maia = maia_of(("e8d8", (0, 0, 1000)), weights=[1])
    first = MaiaReply(KF8, (Candidate(KF8, (0, 500, 500)),))
    found = choose_reply(BOARD, USER, Target.WIN, Check(0), maia, judge_of({KF8: 0}), first)
    assert isinstance(found, OpponentReply) and found.move == KF8 and found.chance == 500
    assert maia.positions == []


def test_engine_problems_are_returned() -> None:
    problem = EngineProblem(ProblemKind.CRASHED, "gone")
    maia = FakeMaia(problem=problem)
    assert choose_reply(BOARD, USER, Target.WIN, Check(0), maia, judge_of({})) == problem
    good = maia_of(("e8d8", (0, 0, 1000)), weights=[1])
    broken = PositionJudge(FakeJudge(problem=problem))
    assert choose_reply(BOARD, USER, Target.WIN, Check(0), good, broken) == problem


def test_the_search_refuses_what_it_did_not_ask_for() -> None:
    search = ReplySearch(Check(0))
    with pytest.raises(RuntimeError):
        search.checked(KD8, Check(0))
    search.sample(KD8, [KD8])
    assert search.wanted == KD8 and not search.needs_sample
    with pytest.raises(RuntimeError):
        search.sample(KF8, [KF8])
    search.checked(KD8, Check(0))
    assert search.chosen == (KD8, Check(0), Source.SAMPLED)
