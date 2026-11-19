"""The Stockfish judge against a fake UCI script (SPEC.md §12.5)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.engines import EngineProblem, Evaluation, ProblemKind
from chess_trainer.engines.stockfish import JudgeConfig, StockfishJudge, start_judge

FAKE = Path(__file__).with_name("fake_uci.py")


def judge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str = "",
    config: JudgeConfig | None = None,
) -> StockfishJudge | EngineProblem:
    monkeypatch.setenv("FAKE_UCI", f"stockfish,{mode}")
    monkeypatch.setenv("FAKE_UCI_LOG", str(tmp_path / "log.jsonl"))
    return start_judge(str(FAKE), config or JudgeConfig(), prefix=(sys.executable,))


def events(tmp_path: Path) -> list[dict[str, object]]:
    lines = (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_the_judge_is_configured_and_checks_within_the_node_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = JudgeConfig(threads=3, hash_mb=128, nodes=50_000, syzygy=tmp_path / "tb")
    started = judge(monkeypatch, tmp_path, config=config)
    assert isinstance(started, StockfishJudge)
    try:
        assert started.name == "Fakefish 17"
        found = started.evaluate(chesscore.Board())
    finally:
        started.close()
    assert found == Evaluation(cp=37, best=chesscore.Move.from_uci("a2a3"))
    log = events(tmp_path)
    options = {e["setoption"]: e["value"] for e in log if "setoption" in e}
    assert options == {"Threads": "3", "Hash": "128", "SyzygyPath": str(tmp_path / "tb")}
    assert [e["go"] for e in log if "go" in e] == ["go nodes 50000"]


def test_without_tables_no_syzygy_path_is_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = judge(monkeypatch, tmp_path)
    assert isinstance(started, StockfishJudge)
    started.close()
    assert not any(e.get("setoption") == "SyzygyPath" for e in events(tmp_path))


def test_a_mate_score_is_a_mate_from_the_side_to_move(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = judge(monkeypatch, tmp_path, "mate")
    assert isinstance(started, StockfishJudge)
    board = chesscore.Board()
    board.push_uci("e2e4")  # black to move: the relative score is black's
    try:
        found = started.evaluate(board)
    finally:
        started.close()
    assert isinstance(found, Evaluation) and (found.mate, found.cp, found.tb) == (-3, None, None)


def test_a_crash_while_checking_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = judge(monkeypatch, tmp_path, "crash_on_go")
    assert isinstance(started, StockfishJudge)
    found = started.evaluate(chesscore.Board())
    started.close()
    assert isinstance(found, EngineProblem) and found.kind is ProblemKind.CRASHED


def test_a_hung_check_times_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("chess_trainer.engines.stockfish.CHECK_TIMEOUT_S", 0.5)
    started = judge(monkeypatch, tmp_path, "hang_on_go")
    assert isinstance(started, StockfishJudge)
    found = started.evaluate(chesscore.Board())
    started.close()
    assert isinstance(found, EngineProblem) and found.kind is ProblemKind.TIMEOUT


def test_an_engine_that_never_answers_times_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("chess_trainer.engines.stockfish.START_TIMEOUT_S", 0.5)
    started = judge(monkeypatch, tmp_path, "silent")
    assert isinstance(started, EngineProblem) and started.kind is ProblemKind.TIMEOUT


def test_a_missing_engine_is_not_found(tmp_path: Path) -> None:
    started = start_judge(str(tmp_path / "stockfish"), JudgeConfig())
    assert isinstance(started, EngineProblem) and started.kind is ProblemKind.NOT_FOUND
