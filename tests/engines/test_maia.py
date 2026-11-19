"""Maia-3's launch, validation and `go` against a fake UCI script (SPEC.md §12.5)."""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import sys
import time
import warnings
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.engines import EngineProblem, ProblemKind, process
from chess_trainer.engines.maia import (
    MAIA_REVISION,
    MAIA_SHA256,
    MaiaProcess,
    MaiaProcessLauncher,
    checkpoint_problem,
    install_commands,
    install_target,
    maia_command,
    maia_threads,
)

FAKE = Path(__file__).with_name("fake_uci.py")


@pytest.fixture
def checkpoint(tmp_path: Path) -> Path:
    path = tmp_path / "maia3-5m.pt"
    path.write_bytes(b"weights")
    return path


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch, checkpoint: Path) -> Path:
    """The fake checkpoint is the pinned one."""
    monkeypatch.setattr(
        "chess_trainer.engines.maia.MAIA_SHA256", hashlib.sha256(b"weights").hexdigest()
    )
    return checkpoint


def launcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str, checkpoint: Path | None = None
) -> MaiaProcessLauncher:
    monkeypatch.setenv("FAKE_UCI", f"maia,{mode}")
    monkeypatch.setenv("FAKE_UCI_LOG", str(tmp_path / "log.jsonl"))
    if checkpoint is not None:
        monkeypatch.setenv("FAKE_UCI_CHECKPOINT", str(checkpoint))
    return MaiaProcessLauncher(
        str(FAKE), judge_threads=2, prefix=(sys.executable,), cpus=8, timeout=10
    )


def events(tmp_path: Path) -> list[dict[str, object]]:
    lines = (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def start(launcher: MaiaProcessLauncher, seed: int = 7) -> MaiaProcess:
    started = launcher.start(seed)
    assert isinstance(started, MaiaProcess), started
    return started


def test_the_command_pins_the_model_and_passes_the_seed() -> None:
    assert maia_command("/x/maia3-uci", 42) == [
        "/x/maia3-uci",
        "--model",
        "5m",
        "--revision",
        MAIA_REVISION,
        "--local-files-only",
        "--device",
        "cpu",
        "--seed",
        "42",
    ]


@pytest.mark.parametrize(("judge", "cpus", "expected"), [(2, 8, 6), (2, 2, 1), (4, 1, 1)])
def test_maia_gets_the_cpus_the_judge_leaves(judge: int, cpus: int, expected: int) -> None:
    assert maia_threads(judge, cpus) == expected


def test_a_valid_process_starts_with_the_pinned_flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    engine = start(launcher(monkeypatch, tmp_path, "", pinned))
    try:
        assert engine.check.verified and engine.check.checkpoint == pinned
    finally:
        engine.close()
    first = events(tmp_path)[0]
    assert first["argv"] == maia_command(str(FAKE), 7)[1:]
    assert first["omp"] == "6"


def test_go_returns_the_sampled_move_and_the_candidates_in_policy_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    engine = start(launcher(monkeypatch, tmp_path, "", pinned))
    try:
        assert engine.configure(2400, 1300) is None
        board = chesscore.Board("8/8/8/4k3/8/8/4P3/4K3 w - - 0 1")
        reply = engine.go(board)
    finally:
        engine.close()
    assert not isinstance(reply, EngineProblem)
    legal = sorted(board.legal_moves, key=lambda m: m.uci())
    assert [c.move for c in reply.candidates] == legal  # fewer than 10: all of them
    assert reply.candidates[0].wdl == (100, 50, 850)
    assert reply.move in legal and reply.candidate(reply.move) is not None
    options = {e["setoption"]: e["value"] for e in events(tmp_path) if "setoption" in e}
    assert options == {"Temperature": "1.0", "SelfElo": "2400", "OppoElo": "1300", "MultiPV": "10"}


def test_the_same_seed_samples_the_same_moves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    def moves(seed: int) -> list[chesscore.Move]:
        engine = start(launcher(monkeypatch, tmp_path, "", pinned), seed)
        try:
            replies = [engine.go(chesscore.Board()) for _ in range(5)]
        finally:
            engine.close()
        return [r.move for r in replies if not isinstance(r, EngineProblem)]

    assert moves(3) == moves(3)
    assert len(moves(3)) == 5


@pytest.mark.parametrize(
    ("mode", "kind"),
    [
        ("no_selfelo", ProblemKind.MISSING_OPTION),
        ("small_multipv", ProblemKind.MISSING_OPTION),
        ("no_temperature", ProblemKind.MISSING_OPTION),
        ("not_cached", ProblemKind.MODEL_NOT_CACHED),
        ("crash_on_ready", ProblemKind.CRASHED),
        ("exit_at_start", ProblemKind.NOT_UCI),
    ],
)
def test_an_invalid_process_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path, mode: str, kind: ProblemKind
) -> None:
    started = launcher(monkeypatch, tmp_path, mode, pinned).start(1)
    assert isinstance(started, EngineProblem) and started.kind is kind


@pytest.mark.parametrize("mode", ["not_cached", "crash_on_ready", "crash_on_go"])
def test_closing_an_exited_process_is_quiet_and_quick(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pinned: Path,
    caplog: pytest.LogCaptureFixture,
    mode: str,
) -> None:
    """A process that has exited is not asked to quit: python-chess's loop is closing, and a
    call scheduled on it left a coroutine never awaited or, cancelled after the close timeout,
    logged "Event loop is closed" from the future's callback."""
    caplog.set_level(logging.ERROR, logger="concurrent.futures")
    begun = time.monotonic()
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        started = launcher(monkeypatch, tmp_path, mode, pinned).start(1)
        if isinstance(started, MaiaProcess):
            assert isinstance(started.go(chesscore.Board()), EngineProblem)
            started.close()
        gc.collect()
    assert time.monotonic() - begun < process.CLOSE_TIMEOUT_S
    assert not [r for r in caplog.records if r.name == "concurrent.futures"]


def test_the_problem_names_what_the_engine_said(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    started = launcher(monkeypatch, tmp_path, "exit_at_start", pinned).start(1)
    assert isinstance(started, EngineProblem) and "torch" in started.detail


def test_another_checkpoint_is_the_wrong_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, checkpoint: Path
) -> None:
    started = launcher(monkeypatch, tmp_path, "", checkpoint).start(1)
    assert isinstance(started, EngineProblem) and started.kind is ProblemKind.WRONG_MODEL


def test_an_unnamed_checkpoint_is_accepted_unverified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = start(launcher(monkeypatch, tmp_path, "no_checkpoint_line"))
    engine.close()
    assert not engine.check.verified
    assert "cannot be verified" in caplog.text


def test_a_missing_checkpoint_file_is_the_wrong_model(tmp_path: Path) -> None:
    problem, _ = checkpoint_problem([f"loading Maia3 checkpoint {tmp_path / 'gone.pt'}"])
    assert problem is not None and problem.kind is ProblemKind.WRONG_MODEL


def test_the_checkpoint_is_hashed_once_per_modification(
    monkeypatch: pytest.MonkeyPatch, pinned: Path
) -> None:
    line = [f"loading Maia3 checkpoint {pinned}"]
    assert checkpoint_problem(line) == (None, pinned)
    opened: list[Path] = []
    real_open = Path.open

    def counting_open(self: Path, *args: object, **kwargs: object) -> object:
        opened.append(self)
        return real_open(self, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", counting_open)
    assert checkpoint_problem(line) == (None, pinned)
    assert opened == []


def test_the_real_pin_is_a_sha256() -> None:
    assert len(MAIA_SHA256) == 64 and int(MAIA_SHA256, 16) >= 0


def test_a_crash_while_searching_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    engine = start(launcher(monkeypatch, tmp_path, "crash_on_go", pinned))
    reply = engine.go(chesscore.Board())
    engine.close()
    assert isinstance(reply, EngineProblem) and reply.kind is ProblemKind.CRASHED
    assert "out of memory" in reply.detail


def test_a_hung_search_times_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    monkeypatch.setattr("chess_trainer.engines.maia.GO_TIMEOUT_S", 0.5)
    engine = start(launcher(monkeypatch, tmp_path, "hang_on_go", pinned))
    reply = engine.go(chesscore.Board())
    engine.close()  # killed: quit gets no answer
    assert isinstance(reply, EngineProblem) and reply.kind is ProblemKind.TIMEOUT


def test_a_closed_process_is_a_problem_not_an_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: Path
) -> None:
    engine = start(launcher(monkeypatch, tmp_path, "", pinned))
    engine.close()
    engine.close()  # twice is fine
    assert isinstance(engine.go(chesscore.Board()), EngineProblem)
    assert isinstance(engine.configure(2400, 1000), EngineProblem)


def test_a_missing_executable_is_not_found(tmp_path: Path) -> None:
    started = MaiaProcessLauncher(str(tmp_path / "maia3-uci"), judge_threads=2).start(1)
    assert isinstance(started, EngineProblem) and started.kind is ProblemKind.NOT_FOUND


def test_install_steps_per_system() -> None:
    linux = install_commands("linux")
    assert any("download.pytorch.org/whl/cpu" in c for c in linux)
    assert linux[-1].endswith(f"--revision {MAIA_REVISION}")
    assert not any("pytorch" in c for c in install_commands("darwin"))
    windows = install_commands("win32")
    assert any("Scripts\\pip install .\\maia3" in c for c in windows)
    assert install_target("win32").endswith("Scripts\\maia3-uci.exe")
    assert install_target("linux") == "maia3-env/bin/maia3-uci"
