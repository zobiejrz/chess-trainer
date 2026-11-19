"""The engine fakes behave like the Protocols say (DESIGN §5.4), so endgame tests can trust them."""

from __future__ import annotations

from fakes import FakeJudge, FakeMaia, FakeMaiaLauncher, scripted

from chess_trainer import chesscore
from chess_trainer.engines import (
    EngineProblem,
    Evaluation,
    Judge,
    MaiaEngine,
    MaiaLauncher,
    MaiaReply,
    ProblemKind,
)

START = chesscore.Board()
SCRIPT = {
    START.epd(): scripted(
        ("e2e4", (400, 300, 300)),
        ("d2d4", (380, 320, 300)),
        ("g1f3", (300, 400, 300)),
        weights=[1, 1, 0],
    )
}


def test_the_fakes_satisfy_the_protocols() -> None:
    maia: MaiaEngine = FakeMaia()
    launcher: MaiaLauncher = FakeMaiaLauncher()
    judge: Judge = FakeJudge()
    assert maia and launcher and judge


def test_fake_maia_samples_the_scripted_candidates_by_seed() -> None:
    def moves(seed: int) -> list[str]:
        maia = FakeMaia(SCRIPT, seed=seed)
        replies = [maia.go(START) for _ in range(20)]
        return [r.move.uci() for r in replies if isinstance(r, MaiaReply)]

    assert moves(1) == moves(1)
    assert set(moves(1)) == {"e2e4", "d2d4"}  # never a zero weight
    reply = FakeMaia(SCRIPT).go(START)
    assert isinstance(reply, MaiaReply) and [c.move.uci() for c in reply.candidates] == [
        "e2e4",
        "d2d4",
        "g1f3",
    ]
    assert reply.candidate(chesscore.Move.from_uci("g1f3")) is not None


def test_an_unscripted_position_offers_every_legal_move_as_a_draw() -> None:
    board = chesscore.Board("8/8/8/4k3/8/8/4P3/4K3 w - - 0 1")
    reply = FakeMaia().go(board)
    assert isinstance(reply, MaiaReply) and len(reply.candidates) == board.legal_moves.count()
    assert {c.wdl for c in reply.candidates} == {(0, 1000, 0)}


def test_fake_maia_records_and_fails() -> None:
    problem = EngineProblem(ProblemKind.CRASHED, "boom")
    maia = FakeMaia(problem=problem, fail_after=1)
    assert maia.configure(2400, 1200) is None and maia.configured == [(2400, 1200)]
    assert isinstance(maia.go(START), MaiaReply)
    assert maia.go(START) == problem
    assert maia.positions == [START.fen(), START.fen()]
    maia.close()
    assert maia.closed


def test_the_launcher_records_seeds_and_can_fail() -> None:
    launcher = FakeMaiaLauncher(SCRIPT)
    first = launcher.start(5)
    assert isinstance(first, FakeMaia) and first.seed == 5 and launcher.seeds == [5]
    failing = FakeMaiaLauncher(problem=EngineProblem(ProblemKind.MODEL_NOT_CACHED))
    assert isinstance(failing.start(1), EngineProblem)


def test_fake_judge_from_a_table_or_a_function() -> None:
    after = START.copy()
    after.push_uci("e2e4")
    table = FakeJudge({after.fen(): Evaluation(cp=-30)}, default=Evaluation(cp=10))
    assert table.evaluate(after) == Evaluation(cp=-30)
    assert table.evaluate(START) == Evaluation(cp=10)
    assert table.positions == [after.fen(), START.fen()]
    by_material = FakeJudge(lambda b: Evaluation(cp=len(b.piece_map())))
    assert by_material.evaluate(START) == Evaluation(cp=32)
    failing = FakeJudge(problem=EngineProblem(ProblemKind.TIMEOUT), fail_after=1)
    assert isinstance(failing.evaluate(START), Evaluation)
    assert isinstance(failing.evaluate(START), EngineProblem)
