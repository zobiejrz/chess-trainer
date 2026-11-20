"""The UCI client against engines that misbehave (native DESIGN §13.5): crashes, garbage, no
`uciok`, a slow or deaf `quit`, stderr floods, huge lines, illegal moves. Every case ends in a
value or an exception, in bounded time, with the process and the reader threads gone. Engine
output is untrusted input. Never a real engine."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from uci_fakes import pid, received, scripted, uci_threads

from chess_trainer import chesscore
from chess_trainer.chesscore import engine
from chess_trainer.chesscore.engine import (
    Cp,
    EngineError,
    EngineTerminatedError,
    Limit,
    UciEngine,
)

MULTIPV = ["option name MultiPV type spin default 1 min 1 max 500", "uciok"]


@pytest.fixture(autouse=True)
def nothing_left_running() -> Iterator[list[UciEngine]]:
    started: list[UciEngine] = []
    yield started
    left = [e for e in started if e.returncode is None]
    for e in left:
        e.close()
    assert not left, "engines left running"
    assert not uci_threads(), "reader threads left running"


@pytest.fixture
def start(nothing_left_running: list[UciEngine]) -> Any:
    def started(command: Sequence[str], **kwargs: Any) -> UciEngine:
        e = UciEngine.popen(command, **kwargs)
        nothing_left_running.append(e)
        return e

    return started


def gone(process_id: int) -> bool:
    """Whether the process has exited and was reaped (no zombie left)."""
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return True
    except PermissionError:  # another user's process took the pid
        return True
    return False


def test_a_crash_mid_search_ends_every_waiter(tmp_path: Path, start: Any) -> None:
    go = [["info depth 1 score cp 10 pv e2e4", "info depth 2 score cp 12 pv e2e4", "@exit 1"]]
    e = start(scripted(tmp_path, {"go": go}))
    analysis = e.analysis(chesscore.Board(), Limit(depth=5))
    seen = []
    with pytest.raises(EngineTerminatedError, match=r"exit code: 1"):
        for info in analysis:
            seen.append(info["depth"])
    assert seen == [1, 2]  # what came before the crash is kept
    with pytest.raises(EngineTerminatedError):
        analysis.wait(timeout=5)
    assert analysis.info["score"].relative == Cp(12)
    with pytest.raises(EngineTerminatedError):
        e.ping()
    assert e.returncode == 1
    e.quit()  # quiet on a dead engine
    assert gone(pid(tmp_path))


def test_what_the_engine_said_before_it_exited_comes_first(tmp_path: Path, start: Any) -> None:
    """Every stderr line written before the exit has reached `on_stderr` when a waiter learns
    of the exit (Maia-3's checkpoint lines decide which problem a failed start is)."""
    said = [f"@err line {n}" for n in range(10)]
    lines: list[str] = []

    def slow(line: str) -> None:  # slower than the exit is to notice
        time.sleep(0.05)
        lines.append(line)

    e = start(scripted(tmp_path, {"isready": [*said, "@exit 1"]}), on_stderr=slow)
    with pytest.raises(EngineTerminatedError, match=r"exit code: 1"):
        e.ping(timeout=10)
    assert len(lines) == 10 and lines[-1] == "line 9"


def test_a_failed_write_reports_the_exit_code(tmp_path: Path, start: Any) -> None:
    """The process is gone but its reader has not seen the end yet: the write that fails waits
    for it (briefly), so the error names the exit code."""
    e = start(scripted(tmp_path, {}))
    connection = e._connection

    class Broken:
        def write(self, data: bytes) -> int:
            raise BrokenPipeError

        def flush(self) -> None:
            pass

    stdin, connection.process.stdin = connection.process.stdin, Broken()
    timer = threading.Timer(0.2, connection._terminated, args=(3,))
    timer.start()
    try:
        with pytest.raises(EngineTerminatedError, match=r"exit code: 3"):
            e.ping(timeout=5)
    finally:
        timer.join()
        connection.process.stdin = stdin
    e.close()


def test_a_timeout_bounds_the_whole_call(tmp_path: Path, start: Any) -> None:
    """`analyse(timeout=)` is one deadline for the new game's `isready` and the search."""
    script = {"isready": ["@sleep 1", "readyok"], "go": [["info depth 1", "@wait stop"]]}
    e = start(scripted(tmp_path, script))
    begun = time.monotonic()
    with pytest.raises(TimeoutError):
        e.analyse(chesscore.Board(), Limit(depth=1), timeout=1.5)
    assert time.monotonic() - begun < 2.2  # not the `isready`'s second plus 1.5 s
    e.close()


def test_an_analysis_timeout_bounds_what_comes_before_the_search(
    tmp_path: Path, start: Any
) -> None:
    e = start(scripted(tmp_path, {"isready": ["@sleep 5", "readyok"]}))
    begun = time.monotonic()
    with pytest.raises(TimeoutError):
        e.analysis(chesscore.Board(), Limit(depth=1), timeout=0.3)
    assert time.monotonic() - begun < 2
    e.close()


def test_a_crash_inside_analyse_raises(tmp_path: Path, start: Any) -> None:
    e = start(scripted(tmp_path, {"go": [["@err RuntimeError: out of memory", "@exit 1"]]}))
    with pytest.raises(EngineTerminatedError, match=r"exit code: 1"):
        e.analyse(chesscore.Board(), Limit(depth=5))
    e.close()


def test_garbage_lines_are_ignored(tmp_path: Path, start: Any) -> None:
    uci = [
        "Fakefish 1.0 by nobody",
        "",
        "   ",
        "@bytes ff fe 0a",
        "uciok extra words",  # not uciok
        "info depth 3",
        "bestmove e2e4",
        "readyok",
        "id name café",
        "@bytes 75 63 69 6f 6b 0d 0a",  # uciok with a carriage return
    ]
    go = [
        [
            "info",
            "info depth x seldepth",
            "infox depth 3",
            "INFO depth 3",
            "@bytes 69 6e 66 6f 20 73 74 72 69 6e 67 20 ff 0a",  # info string <bad utf-8>
            "uciok",
            "id name late",
            "option name Late type spin default 1",
            "info depth 4 score mate x multipv -1 pv e2e4 e7e5 nonsense",
            "info depth 5 score cp 20 pv e2e4",
            "bestmove e2e4 ponder e7e9",
        ]
    ]
    e = start(scripted(tmp_path, {"uci": uci, "go": go}))
    assert e.id == {"name": "café"}
    analysis = e.analysis(chesscore.Board(), Limit(depth=5))
    infos = list(analysis)
    assert [i.get("depth") for i in infos] == [None, 4, 5]
    assert infos[0] == {"string": "�"}
    assert infos[1]["multipv"] == -1  # chess.engine's reader died on this one
    assert analysis.wait() == engine.BestMove(chesscore.Move.from_uci("e2e4"), None)
    assert "Late" not in e.options
    e.ping()
    e.quit()


def test_no_uciok_times_out_and_the_process_is_gone(tmp_path: Path) -> None:
    command = scripted(tmp_path, {"uci": ["id name Silent"]})
    begun = time.monotonic()
    with pytest.raises(TimeoutError):
        UciEngine.popen(command, timeout=0.5)
    assert time.monotonic() - begun < 3
    assert gone(pid(tmp_path))
    assert not uci_threads()


def test_an_engine_that_exits_at_once(tmp_path: Path) -> None:
    command = scripted(tmp_path, {"uci": ["id name X", "@err boom", "@exit 3"]})
    with pytest.raises(EngineTerminatedError, match=r"exit code: 3"):
        UciEngine.popen(command)
    assert gone(pid(tmp_path))


def test_an_option_declaration_it_cannot_use(tmp_path: Path) -> None:
    command = scripted(tmp_path, {"uci": ["option name Unk type slider default 1", "uciok"]})
    with pytest.raises(EngineError, match="unknown option type: 'slider'"):
        UciEngine.popen(command)
    assert gone(pid(tmp_path))


def test_a_missing_executable(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        UciEngine.popen([str(tmp_path / "no-such-engine")])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_file_that_cannot_run(tmp_path: Path) -> None:
    path = tmp_path / "engine"
    path.write_text("not a program", encoding="utf-8")
    with pytest.raises(PermissionError):
        UciEngine.popen([str(path)])


def test_a_slow_quit_is_terminated(tmp_path: Path, start: Any) -> None:
    e = start(scripted(tmp_path, {"quit": ["@sleep 30"]}))
    begun = time.monotonic()
    e.quit(timeout=0.3)
    assert time.monotonic() - begun < 2
    assert e.returncode is not None
    assert gone(pid(tmp_path))


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM can be ignored on POSIX only")
def test_an_engine_deaf_to_terminate_is_killed(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "TERMINATE_TIMEOUT_S", 0.3)
    e = start(scripted(tmp_path, {"uci": ["@ignore_term", "uciok"], "quit": ["@sleep 30"]}))
    begun = time.monotonic()
    e.quit(timeout=0.3)
    assert time.monotonic() - begun < 3
    assert e.returncode == -9
    assert gone(pid(tmp_path))


def test_a_flood_on_stderr_never_blocks(tmp_path: Path, start: Any) -> None:
    chatter = [f"@err {'chatter ' * 12}{n}" for n in range(5_000)]
    lines: list[str] = []
    e = start(
        scripted(tmp_path, {"start": chatter, "go": [[*chatter, "bestmove e2e4"]]}),
        on_stderr=lines.append,
    )
    assert e.analyse(chesscore.Board(), Limit(depth=1)) == {}
    e.quit()
    assert len(lines) == 10_000 and lines[-1].endswith("4999")


def test_huge_lines(tmp_path: Path, start: Any) -> None:
    junk = " ".join(["junk"] * 100_000)  # 500 kB of unknown tokens: parsed, ignored
    uci = ["@huge 3000000", "id name Big", "uciok"]  # 3 MB: over the limit, dropped
    go = [[f"info depth 7 {junk} nodes 9", "@huge 2000000", "bestmove e2e4"]]
    e = start(scripted(tmp_path, {"uci": uci, "go": go}))
    assert e.id == {"name": "Big"}
    assert e.analyse(chesscore.Board(), Limit(depth=1)) == {"depth": 7, "nodes": 9}
    e.quit()


def test_a_search_that_never_ends_times_out(tmp_path: Path, start: Any) -> None:
    e = start(scripted(tmp_path, {"go": [["info depth 1", "@wait stop"]]}))
    analysis = e.analysis(chesscore.Board())
    analysis.stop()
    with pytest.raises(TimeoutError):
        analysis.wait(timeout=0.3)  # the engine read `stop` and printed no `bestmove`
    with pytest.raises(TimeoutError):
        e.analyse(chesscore.Board(), Limit(depth=1), timeout=0.3)
    e.close()


def test_an_illegal_best_move_is_an_error_and_the_engine_goes_on(
    tmp_path: Path, start: Any
) -> None:
    e = start(
        scripted(tmp_path, {"go": [["bestmove e2e5"], ["bestmove garbage"], ["bestmove d2d4"]]})
    )
    with pytest.raises(EngineError) as raised:
        e.play(chesscore.Board(), Limit(depth=1))
    assert str(raised.value) == f"illegal uci: 'e2e5' in {chesscore.STARTING_FEN}"
    analysis = e.analysis(chesscore.Board(), Limit(depth=1))
    assert list(analysis) == []
    with pytest.raises(EngineError, match="expected uci string to be of length 4 or 5"):
        analysis.wait(timeout=5)
    assert e.play(chesscore.Board(), Limit(depth=1)).move == chesscore.Move.from_uci("d2d4")
    e.quit()


def test_multipv_lines_numbered_strangely(tmp_path: Path, start: Any) -> None:
    go = [
        [
            "info multipv -1 depth 1",
            "info multipv 3 depth 2",
            "info multipv 0 depth 3",
            "bestmove e2e4",
        ]
    ]
    e = start(scripted(tmp_path, {"uci": MULTIPV, "go": go}))
    found = e.analyse(chesscore.Board(), Limit(depth=1), multipv=3)
    assert found == [{}, {}, {"multipv": 0, "depth": 3}]  # 0 is the last line, as Python indexes
    e.quit()


def test_writing_to_an_engine_that_closed_its_input(tmp_path: Path, start: Any) -> None:
    e = start(scripted(tmp_path, {"isready": ["@exit 0"]}))
    with pytest.raises(EngineTerminatedError):
        e.ping(timeout=5)
    with pytest.raises(EngineTerminatedError):
        e.analyse(chesscore.Board(), Limit(depth=1))
    assert received(tmp_path)[-1] == "isready"


def test_stop_from_another_thread_while_the_engine_dies(tmp_path: Path, start: Any) -> None:
    e = start(scripted(tmp_path, {"go": [["info depth 1", "@wait stop", "@exit 2"]]}))
    analysis = e.analysis(chesscore.Board())
    assert analysis.next(timeout=5) == {"depth": 1}
    stoppers = [threading.Thread(target=analysis.stop) for _ in range(4)]
    for stopper in stoppers:
        stopper.start()
    for stopper in stoppers:
        stopper.join(5)
    with pytest.raises(EngineTerminatedError, match=r"exit code: 2"):
        analysis.wait(timeout=5)
    assert received(tmp_path).count("stop") == 1


def test_an_absurd_multipv_number(tmp_path: Path, start: Any) -> None:
    go = [["info multipv 999999999999 depth 1", "info depth 2", "bestmove e2e4"]]
    e = start(scripted(tmp_path, {"uci": MULTIPV, "go": go}))
    analysis = e.analysis(chesscore.Board(), Limit(depth=1), multipv=2)
    assert [i["depth"] for i in analysis] == [1, 2]  # streamed, not merged into a line
    assert analysis.multipv == [{"depth": 2}]
    e.quit()


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell wrapper")
def test_a_wrapper_that_keeps_the_engine_as_its_child(tmp_path: Path, start: Any) -> None:
    """Killing a wrapper script (no `exec`) leaves its engine holding the pipes: closing the
    engine's input ends it, and `close` does not wait for it longer than it must."""
    command = scripted(tmp_path, {})
    wrapper = tmp_path / "wrapper"
    wrapper.write_text("#!/bin/sh\n" + " ".join(f"'{part}'" for part in command) + "\n")
    wrapper.chmod(0o755)
    e = start([str(wrapper)])
    begun = time.monotonic()
    e.close()
    assert time.monotonic() - begun < 2 * engine.TERMINATE_TIMEOUT_S + 1
    deadline = time.monotonic() + 5
    while not gone(pid(tmp_path)) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert gone(pid(tmp_path))
