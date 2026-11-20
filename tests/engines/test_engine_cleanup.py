"""No engine process and no reader thread outlives what started it (native DESIGN §13.3, card
10b): the analysis board's live search closed mid-search, a report's engine pass cancelled, the
app quitting with an engine searching. Against the logging fake engine, never a real one; the
autouse `no_engine_left_running` fixture checks the processes and the reader threads after each
test."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from uci_fakes import pid, scripted, uci_threads
from uci_transcripts import GAME, board_after, fake, game, launcher

from chess_trainer.analysis.engine import LiveSearch, SearchResult
from chess_trainer.chesscore.engine import UciEngine
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.engine_pass import EngineConfig, EngineError, analyze_games
from chess_trainer.player_eval.http import FetchCancelled

WAIT_S = 30.0


def gone(pid: int) -> bool:
    """Whether the process has exited and was reaped (no zombie left)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError, PermissionError:
        return True
    return False


def test_closing_the_live_search_mid_search_ends_the_engine(tmp_path: Path) -> None:
    path = str(launcher(tmp_path / "bin"))
    got = threading.Event()
    errors: list[EngineError] = []

    def on_result(token: int, result: SearchResult) -> None:
        got.set()

    with fake(tmp_path, "stockfish,lines,hold"):
        live = LiveSearch(on_result, lambda token, error: errors.append(error))
        live.search(1, board_after(GAME[:8]), 2, path, 1)
        assert got.wait(WAIT_S)
        engine = live._engine
        assert isinstance(engine, UciEngine)
        live.close()  # `go infinite` still running: no `stop` first
    assert engine.terminated and engine.returncode is not None
    assert not uci_threads() and not errors


def test_cancelling_the_engine_pass_ends_every_engine(tmp_path: Path) -> None:
    config = EngineConfig(str(launcher(tmp_path / "bin")), engines=2, threads=2, depth=6)
    games = [game(f"g{n}") for n in range(6)]
    cancel = threading.Event()
    with fake(tmp_path, "stockfish,lines,varied"), pytest.raises(FetchCancelled):
        analyze_games(
            games, AnalysisStore(None), config, cancel=cancel, progress=lambda p: cancel.set()
        )
    assert not uci_threads()


DEAF_ENGINE = {
    "uci": [
        "id name Deaf",
        "option name Threads type spin default 1 min 1 max 64",
        "option name Hash type spin default 16 min 1 max 1024",
        "option name MultiPV type spin default 1 min 1 max 10",
        "uciok",
    ],
    "go": [
        [
            "info depth 1 multipv 1 score cp 10 pv e2e4",
            "info depth 1 multipv 2 score cp 5 pv d2d4",
            "@sleep 600",
        ]
    ],
}
"""Searches without reading its input any more: neither `quit` nor the end of its input stops it."""


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher is a POSIX shell script")
def test_quitting_mid_search_leaves_no_engine(tmp_path: Path) -> None:
    """The app's process ends while the live search's engine searches and nobody closes it: the
    engine is killed as Python exits."""
    command = scripted(tmp_path, DEAF_ENGINE)
    path = tmp_path / "deaf"
    path.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(part) for part in command) + "\n")
    path.chmod(0o755)
    script = textwrap.dedent(
        f"""
        import sys, threading
        sys.path.insert(0, {str(Path(__file__).parent)!r})
        from uci_transcripts import GAME, board_after
        from chess_trainer.analysis.engine import LiveSearch
        got = threading.Event()
        live = LiveSearch(lambda token, result: got.set(), lambda token, error: print(error))
        live.search(1, board_after(GAME[:8]), 2, {str(path)!r}, 1)
        assert got.wait({WAIT_S})
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=WAIT_S
    )
    assert done.returncode == 0, done.stdout + done.stderr
    engine = pid(tmp_path)
    deadline = time.monotonic() + 5
    while not gone(engine) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert gone(engine)
