"""The UCI client `chesscore.engine` against the logging fake engine and the scripted one
(native DESIGN §13): the handshake, options, the commands sent, searches, stopping, quitting and
the process's hooks. Never a real engine."""

from __future__ import annotations

import gc
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from uci_fakes import FAKE, received, scripted, uci_threads

from chess_trainer import chesscore
from chess_trainer.chesscore import engine
from chess_trainer.chesscore.engine import (
    INFO_ALL,
    INFO_BASIC,
    INFO_NONE,
    INFO_PV,
    INFO_SCORE,
    BestMove,
    Cp,
    EngineError,
    EngineTerminatedError,
    InfoDict,
    Limit,
    Mate,
    MateGiven,
    Option,
    PovScore,
    PovWdl,
    UciEngine,
    Wdl,
    go_command,
    parse_bestmove,
    parse_info,
    parse_option,
    position_command,
)


@pytest.fixture(autouse=True)
def nothing_left_running() -> Iterator[list[UciEngine]]:
    """Every engine a test starts (through `start`) has exited and its threads have ended by the
    end of the test; a leftover is killed and fails the test."""
    started: list[UciEngine] = []
    yield started
    left = [e for e in started if e.returncode is None]
    for e in left:
        e.close()
    assert not left, "engines left running"
    assert not uci_threads(), "reader threads left running"


class Fake:
    """The logging fake engine (`tests/engines/fake_uci.py`) in a mode, with its transcript."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
        self.folder = tmp / "transcripts"
        self.folder.mkdir(exist_ok=True)
        monkeypatch.setenv("FAKE_UCI", mode)
        monkeypatch.setenv("FAKE_UCI_TRANSCRIPT", str(self.folder))
        self.command = [sys.executable, str(FAKE)]

    def sent(self, number: int = 1) -> list[str]:
        """What the engine received (after the handshake)."""
        text = (self.folder / f"{number:02d}.txt").read_text(encoding="utf-8")
        lines = text.split("< uciok\n", 1)[1].splitlines()
        return [line[2:] for line in lines if line.startswith("> ")]


@pytest.fixture
def start(nothing_left_running: list[UciEngine]) -> Any:
    def started(command: Sequence[str], **kwargs: Any) -> UciEngine:
        e = UciEngine.popen(command, **kwargs)
        nothing_left_running.append(e)
        return e

    return started


def board_after(*ucis: str, fen: str = chesscore.STARTING_FEN) -> chesscore.Board:
    board = chesscore.Board(fen)
    for uci in ucis:
        board.push(chesscore.Move.from_uci(uci))
    return board


def ucis(moves: Sequence[chesscore.Move]) -> list[str]:
    return [m.uci() for m in moves]


# --- the handshake and options ------------------------------------------------------------------


def test_the_handshake_reads_the_id_and_the_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = start(fake.command)
    assert e.id == {"name": "Fakefish 17", "author": "Tests"}
    assert list(e.options) == ["Threads", "Hash", "SyzygyPath", "MultiPV"]
    assert e.options["threads"] == Option("Threads", "spin", 1, 1, 1024, [])
    assert "HASH" in e.options and "Nope" not in e.options
    assert e.options["SyzygyPath"].default == "<empty>"
    assert e.config == {"Threads": 1, "Hash": 16, "SyzygyPath": "<empty>", "MultiPV": 1}
    e.quit()
    assert fake.sent() == ["quit"]


def test_configure_sends_only_what_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = start(fake.command)
    e.configure({"Threads": 2})
    e.configure({"Threads": 2})
    e.configure({"Threads": 1, "Hash": 16})  # Hash is at its default
    e.configure({"Hash": "32", "SyzygyPath": "/tables with spaces"})
    e.configure({"SyzygyPath": ""})
    e.configure({"THREADS": 1})
    e.quit()
    assert fake.sent() == [
        "setoption name Threads value 2",
        "setoption name Threads value 1",
        "setoption name Hash value 32",
        "setoption name SyzygyPath value /tables with spaces",
        "setoption name SyzygyPath value ",
        "quit",
    ]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            {"Nope": 1},
            "engine does not support option Nope "
            "(available options: Threads, Hash, SyzygyPath, MultiPV)",
        ),
        ({"MultiPV": 3}, "cannot set MultiPV which is automatically managed"),
        ({"ponder": True}, "cannot set ponder which is automatically managed"),
        (
            {"Hash": 10**12},
            f"expected value for option 'Hash' to be at most 33554432, got: {10**12}",
        ),
        ({"Threads": 0}, "expected value for option 'Threads' to be at least 1, got: 0"),
        ({"Hash": "x"}, "expected integer for spin option 'Hash', got: 'x'"),
        ({"Threads": 2, "Hash": "x"}, "expected integer for spin option 'Hash', got: 'x'"),
        ({"SyzygyPath": "a\nquit"}, "a line break in the value of option SyzygyPath"),
    ],
)
def test_configure_refuses_without_sending_anything(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    start: Any,
    options: dict[str, object],
    message: str,
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = start(fake.command)
    with pytest.raises(EngineError) as raised:
        e.configure(options)
    assert str(raised.value) == message
    e.quit()
    assert fake.sent() == ["quit"]


def test_option_values_by_type() -> None:
    combo = Option("Style", "combo", "Normal", None, None, ["Solid", "Normal", "Risky Play"])
    assert combo.parse("Risky Play") == "Risky Play"
    with pytest.raises(EngineError, match="available: Solid, Normal, Risky Play"):
        combo.parse("risky play")
    check = Option("Ponder", "check", False, None, None, [])
    assert (check.parse(True), check.parse("false"), check.text(True)) == (True, False, "true")
    spin = Option("Skill", "spin", 20, 0, 20, [])
    assert (spin.parse(3.7), spin.parse(True), spin.parse("4")) == (3, 1, 4)
    assert Option("Path", "string", "", None, None, []).parse(5) == "5"
    assert Option("Clear Hash", "button", None, None, None, []).parse("x") is None


def test_a_button_is_pressed_every_time(tmp_path: Path, start: Any) -> None:
    uci = ["option name Clear Hash type button", "uciok"]
    e = start(scripted(tmp_path, {"uci": uci}))
    e.configure({"Clear Hash": None})
    e.configure({"Clear Hash": None})
    e.quit()
    assert received(tmp_path)[1:] == ["setoption name Clear Hash"] * 2 + ["quit"]


def test_option_declarations() -> None:
    assert parse_option("name Skill Level type spin default 20 min 0 max 20") == Option(
        "Skill Level", "spin", 20, 0, 20, []
    )
    assert parse_option("name Debug Log File type string default") == Option(
        "Debug Log File", "string", "", None, None, []
    )
    assert parse_option("name S type string default  a  b ").default == "a  b"
    assert parse_option("type spin name Reordered default 1 min 0 max 9").name == "Reordered"
    assert parse_option("name Cb type combo default A var A var  B  C var").var == ["A", "B  C", ""]
    assert parse_option("name C type check default false").default is False
    assert parse_option("name C type check default 1").default is True
    assert parse_option("name D type check").default == ""
    assert parse_option("name B type button default x").default is None
    assert parse_option("name Bad type spin default 1 min x max 3") == Option(
        "Bad", "spin", 1, None, 3, []
    )
    for text, message in [
        ("name Unk type slider default 1", "unknown option type: 'slider'"),
        ("name Typeless default 3", "unknown option type: ''"),
        ("name Y type spin", "expected integer for spin option 'Y', got: ''"),
        (
            "name Cb type combo var A var B",
            "invalid value for combo option 'Cb', got:  (available: A, B)",
        ),
    ]:
        with pytest.raises(EngineError) as raised:
            parse_option(text)
        assert str(raised.value) == message


# --- what is sent -------------------------------------------------------------------------------


def test_the_position_command_carries_the_whole_stack() -> None:
    assert position_command(chesscore.Board()) == "position startpos"
    assert position_command(board_after("e2e4", "e7e5")) == "position startpos moves e2e4 e7e5"
    moved = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 5"
    assert position_command(chesscore.Board(moved)) == f"position fen {moved}"
    ep = "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3"
    assert position_command(board_after("e5f6", fen=ep)) == f"position fen {ep} moves e5f6"
    no_capture = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"
    assert position_command(chesscore.Board(no_capture)) == f"position fen {no_capture}"
    nulled = board_after("e2e4")
    nulled.push(chesscore.Move.null())  # UCI has no null move: the position alone, as a FEN
    assert position_command(nulled) == (
        "position fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 1 2"
    )


def test_the_go_command() -> None:
    assert go_command(None) == "go infinite"
    assert go_command(Limit()) == "go"
    assert go_command(Limit(nodes=50_000)) == "go nodes 50000"
    assert go_command(Limit(depth=16, nodes=20_000_000)) == "go depth 16 nodes 20000000"
    assert go_command(Limit(time=0.5, depth=2, nodes=3, mate=2)) == (
        "go depth 2 nodes 3 mate 2 movetime 500"
    )
    assert go_command(Limit(depth=1), ponder=True) == "go ponder depth 1"


def test_searches_and_new_games(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines")
    e = start(fake.command)
    board = board_after("e2e4")
    one = e.analyse(board, Limit(depth=3))
    assert isinstance(one, dict)
    assert one["score"] == PovScore(Cp(37), chesscore.BLACK)
    assert ucis(one["pv"]) == ["a7a5", "a2a3"]
    assert (one["depth"], one["seldepth"], one["multipv"], one["nodes"]) == (1, 3, 1, 1000)
    two = e.analyse(board, Limit(depth=3, nodes=100), multipv=2)
    assert isinstance(two, list) and [i["score"].relative for i in two] == [Cp(37), Cp(27)]
    e.analyse(board, Limit(nodes=50_000), game="another")
    e.analyse(board, Limit(nodes=50_000), game="another")
    e.quit()
    assert fake.sent() == [
        "ucinewgame",
        "isready",
        "position startpos moves e2e4",
        "go depth 3",
        "setoption name MultiPV value 2",
        "position startpos moves e2e4",
        "go depth 3 nodes 100",
        "setoption name MultiPV value 1",
        "ucinewgame",
        "isready",
        "position startpos moves e2e4",
        "go nodes 50000",
        "position startpos moves e2e4",
        "go nodes 50000",
        "quit",
    ]


def test_play_returns_the_best_move_and_the_ponder_move(tmp_path: Path, start: Any) -> None:
    uci = ["option name MultiPV type spin default 3 min 1 max 9", "uciok"]
    go = [["info depth 1 score cp 5 pv e2e4 e7e5", "bestmove e2e4 ponder e7e5"]]
    e = start(scripted(tmp_path, {"uci": uci, "go": go}))
    played = e.play(chesscore.Board(), Limit(depth=1), info=INFO_ALL)
    assert (played.move, played.ponder) == (
        chesscore.Move.from_uci("e2e4"),
        chesscore.Move.from_uci("e7e5"),
    )
    assert played.info["score"].relative == Cp(5)
    assert e.analyse(chesscore.Board(), Limit(depth=1))["depth"] == 1
    e.play(chesscore.Board(), Limit(depth=1))
    e.quit()
    assert received(tmp_path)[1:] == [
        "ucinewgame",
        "isready",
        "position startpos",
        "go depth 1",
        "setoption name MultiPV value 1",  # analysis: one line unless asked for more
        "position startpos",
        "go depth 1",
        "setoption name MultiPV value 3",  # play: back to the engine's own default
        "position startpos",
        "go depth 1",
        "quit",
    ]


# --- streaming analysis and stop -----------------------------------------------------------------


def test_an_analysis_streams_until_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines,hold")
    e = start(fake.command)
    with e.analysis(board_after("e2e4"), multipv=2) as analysis:
        seen = []
        for info in analysis:
            seen.append((info["depth"], info["multipv"]))
            if len(seen) == 4:
                analysis.stop()
                analysis.stop()  # once is enough
        assert analysis.wait() == BestMove(chesscore.Move.from_uci("a7a5"), None)
    assert seen == [(1, 1), (1, 2), (2, 1), (2, 2)]
    assert [slot["depth"] for slot in analysis.multipv] == [2, 2]
    assert analysis.info["score"].relative == Cp(37)
    e.quit()
    assert fake.sent() == [
        "setoption name MultiPV value 2",
        "ucinewgame",
        "isready",
        "position startpos moves e2e4",
        "go infinite",
        "stop",
        "quit",
    ]


def test_stop_comes_from_any_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines,hold")
    e = start(fake.command)
    analysis = e.analysis(chesscore.Board())
    first = analysis.next(timeout=5)
    assert first is not None and first["depth"] == 1
    stopper = threading.Thread(target=analysis.stop)
    stopper.start()
    stopper.join(5)
    assert analysis.wait(timeout=5).move == chesscore.Move.from_uci("a2a3")
    assert list(analysis) == [analysis.last]  # the second depth came before bestmove
    e.quit()
    assert fake.sent() == [
        "ucinewgame",
        "isready",
        "position startpos",
        "go infinite",
        "stop",
        "quit",
    ]


def test_a_new_command_stops_the_search_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    """As chess.engine does: a command while a search runs sends `stop` and waits for its
    `bestmove`, even after `stop()` (leaving a `with` block stops it too)."""
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines,hold")
    e = start(fake.command)
    with e.analysis(chesscore.Board()):
        pass
    e.configure({"Threads": 2})
    running = e.analysis(chesscore.Board())
    assert e.analyse(chesscore.Board(), Limit(depth=1))["depth"] == 1
    assert running.finished
    e.quit()
    assert fake.sent() == [
        "ucinewgame",
        "isready",
        "position startpos",
        "go infinite",
        "stop",  # leaving the block
        "stop",  # the next command
        "setoption name Threads value 2",
        "position startpos",
        "go infinite",
        "stop",
        "position startpos",
        "go depth 1",
        "quit",
    ]


def test_stop_after_the_end_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = start(fake.command)
    analysis = e.analysis(chesscore.Board(), Limit(depth=1))
    analysis.wait(timeout=5)
    analysis.stop()
    e.quit()
    assert "stop" not in fake.sent()


# --- quit, close and the process -----------------------------------------------------------------


def test_quit_ends_the_process_and_the_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = start(fake.command)
    e.quit()
    assert e.returncode == 0 and e.terminated
    assert not uci_threads()
    e.quit()  # twice is fine
    e.close()
    with pytest.raises(EngineTerminatedError):
        e.ping()
    with pytest.raises(EngineTerminatedError):
        e.analyse(chesscore.Board(), Limit(depth=1))


def test_configure_after_quit_raises_even_with_nothing_to_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    """As chess.engine does (observed): an ended engine refuses every command."""
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = start(fake.command)
    e.quit()
    with pytest.raises(EngineTerminatedError, match="engine has quit"):
        e.configure({"Hash": 16})  # its default: nothing would be sent


def test_quit_during_a_search_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines,hold")
    e = start(fake.command)
    analysis = e.analysis(chesscore.Board())
    assert analysis.next(timeout=5) is not None
    e.quit()
    with pytest.raises(EngineTerminatedError):
        analysis.wait(timeout=5)
    assert fake.sent()[-2:] == ["go infinite", "quit"]  # no stop first, as chess.engine


def test_close_kills_a_searching_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines,hold")
    e = start(fake.command)
    analysis = e.analysis(chesscore.Board())
    begun = time.monotonic()
    e.close()
    assert time.monotonic() - begun < 2
    assert e.returncode is not None and e.returncode != 0
    with pytest.raises(EngineTerminatedError):
        analysis.wait(timeout=5)


def test_closing_from_another_thread_wakes_a_waiting_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish,lines,hold")
    e = start(fake.command)
    outcome: list[BaseException] = []

    def search() -> None:
        try:
            e.analyse(chesscore.Board(), Limit())  # `go`: the fake holds nothing but infinite
            e.analysis(chesscore.Board()).wait()  # no timeout: only the close ends it
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=search)
    worker.start()
    time.sleep(0.5)
    e.close()
    worker.join(5)
    assert not worker.is_alive()
    assert len(outcome) == 1 and isinstance(outcome[0], EngineTerminatedError)


def test_an_engine_nobody_closes_is_killed_when_collected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Fake(tmp_path, monkeypatch, "stockfish")
    e = UciEngine.popen(fake.command)
    process = e._connection.process
    del e
    gc.collect()
    assert process.poll() is not None
    deadline = time.monotonic() + 5
    while uci_threads() and time.monotonic() < deadline:
        time.sleep(0.01)


def test_the_process_hooks(tmp_path: Path, start: Any) -> None:
    folder = tmp_path / "work"
    folder.mkdir()
    script = {"go": [["@cwd", "@env CHESS_TRAINER_TEST", "bestmove e2e4"]]}
    events: list[str] = []
    stderr: list[str] = []
    command = scripted(tmp_path, {**script, "start": ["@err hello on stderr"]})
    e = start(
        command,
        env={**os.environ, "CHESS_TRAINER_TEST": "set"},
        cwd=str(folder),
        on_spawned=lambda: events.append("spawned"),
        on_stderr=stderr.append,
    )
    events.append("handshake done")
    infos = list(e.analysis(chesscore.Board(), Limit(depth=1)))
    assert [i["string"] for i in infos] == [str(folder), "set"]
    e.quit()
    assert events == ["spawned", "handshake done"]
    assert stderr == ["hello on stderr"]


def test_stderr_without_a_hook_is_logged(
    tmp_path: Path, start: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=engine.__name__)
    e = start(scripted(tmp_path, {"uci": ["@err chatter", "uciok"]}))
    e.quit()
    assert "engine stderr: chatter" in caplog.text


def test_a_ping_without_answer_times_out(tmp_path: Path, start: Any) -> None:
    e = start(scripted(tmp_path, {"isready": []}))
    begun = time.monotonic()
    with pytest.raises(TimeoutError):
        e.ping(timeout=0.3)
    assert time.monotonic() - begun < 2
    e.quit(timeout=1)


def test_no_console_window_on_windows() -> None:
    if sys.platform == "win32":
        assert engine._default_creationflags() == subprocess.CREATE_NO_WINDOW
    else:
        assert engine._default_creationflags() == 0


# --- parsing -------------------------------------------------------------------------------------


def test_info_fields() -> None:
    board = chesscore.Board()
    found = parse_info(
        "depth 5 seldepth 7 multipv 2 score cp -37 lowerbound wdl 1 2 997 nodes 10 nps 20 "
        "time 1500 hashfull 4 tbhits 5 cpuload 6 ebf 1.5 currmove e2e4 currmovenumber 1 "
        "pv e2e4 e7e5 string free text  here",
        board,
    )
    assert found == {
        "depth": 5,
        "seldepth": 7,
        "multipv": 2,
        "lowerbound": True,
        "score": PovScore(Cp(-37), chesscore.WHITE),
        "wdl": PovWdl(Wdl(1, 2, 997), chesscore.WHITE),
        "nodes": 10,
        "nps": 20,
        "time": 1.5,
        "hashfull": 4,
        "tbhits": 5,
        "cpuload": 6,
        "ebf": 1.5,
        "currmove": chesscore.Move.from_uci("e2e4"),
        "currmovenumber": 1,
        "pv": [chesscore.Move.from_uci("e2e4"), chesscore.Move.from_uci("e7e5")],
        "string": "free text  here",
    }
    assert list(found)[:5] == ["depth", "seldepth", "multipv", "lowerbound", "score"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("depth x nodes 5", {"nodes": 5}),
        ("score cp 12x nodes 5", {"nodes": 5}),
        ("score foo depth 3", {}),
        ("score cp x lowerbound depth 3", {"lowerbound": True, "depth": 3}),
        ("score cp 5 lowerbound upperbound", {"lowerbound": True, "score": "cp 5"}),
        ("score cp 5 wdl 1 2 3 upperbound", {"score": "cp 5", "wdl": (1, 2, 3)}),
        ("score mate +2", {"score": "mate 2"}),
        ("score cp 1_000", {"score": "cp 1000"}),
        ("depth 3 foo 7 nodes 10", {"depth": 3, "nodes": 10}),
        ("pv e2e4 garbage depth 7", {"pv": ["e2e4"], "depth": 7}),
        ("pv e2e5 nodes 5", {"nodes": 5}),
        ("pv e2e4 e2e4x depth 7", {"depth": 7}),
        ("pv e2e4 0000x depth 7", {"pv": ["e2e4"], "depth": 7}),
        ("pv E2E4", {"pv": []}),
        ("pv 0000 e7e5", {"pv": ["0000", "e7e5"]}),
        ("currmove e2e5 currmovenumber 1", {"currmove": "e2e5", "currmovenumber": 1}),
        ("currmove a1a1 depth 7", {"depth": 7}),
        ("wdl 1 2 x depth 3", {"depth": 3}),
        ("refutation e2e4 e7e5", {"refutation": {"e2e4": ["e7e5"]}}),
        ("refutation garbage depth 3", {"refutation": {}, "depth": 3}),
        ("currline 1 e2e4 e7e5", {"currline": {1: ["e2e4", "e7e5"]}}),
        ("currline x e2e4 depth 3", {"currline": {}, "depth": 3}),
        ("string", {"string": ""}),
        ("nps 1.5", {}),
        ("", {}),
    ],
)
def test_info_lines_the_engine_garbled(text: str, expected: dict[str, Any]) -> None:
    assert plain(parse_info(text, chesscore.Board())) == expected


def plain(info: InfoDict) -> dict[str, Any]:
    """Moves as UCI, scores as `cp n` / `mate n`, WDL as a tuple."""
    out: dict[str, Any] = {}
    for key, value in cast(dict[str, Any], info).items():
        if key == "score":
            relative = value.relative
            out[key] = f"mate {relative.mate()}" if relative.is_mate() else f"cp {relative.cp}"
        elif key == "wdl":
            out[key] = tuple(value.relative)
        elif key == "pv":
            out[key] = ucis(value)
        elif key == "currmove":
            out[key] = value.uci()
        elif key in ("refutation", "currline"):
            out[key] = {
                (k.uci() if isinstance(k, chesscore.Move) else k): ucis(v) for k, v in value.items()
            }
        else:
            out[key] = value
    return out


def test_castling_as_king_takes_rook() -> None:
    board = chesscore.Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
    assert "pv" not in parse_info("pv e1h1 e8h8", board)  # a pv must be written as the core does
    assert plain(parse_info("refutation e1h1 e8a8", board)) == {"refutation": {"e1g1": ["e8c8"]}}
    assert parse_bestmove("e1h1", board).move == chesscore.Move.from_uci("e1g1")


def test_info_selectors() -> None:
    board = chesscore.Board()
    text = "depth 5 score cp 3 lowerbound wdl 1 2 3 pv e2e4 refutation e2e4 e7e5 string x"
    assert parse_info(text, board, INFO_NONE) == {}
    assert set(parse_info(text, board, INFO_BASIC)) == {"depth", "wdl", "string"}
    assert set(parse_info(text, board, INFO_SCORE)) == {
        "depth",
        "wdl",
        "string",
        "lowerbound",
        "score",
    }
    assert set(parse_info(text, board, INFO_PV)) == {"depth", "wdl", "string", "pv"}
    assert set(parse_info(text, board, INFO_SCORE | INFO_PV)) == {
        "depth",
        "wdl",
        "string",
        "lowerbound",
        "score",
        "pv",
    }


def test_bestmove_lines() -> None:
    board = chesscore.Board()
    assert parse_bestmove("(none)", board) == BestMove(None, None)
    assert parse_bestmove("", board) == BestMove(None, None)
    assert parse_bestmove("0000", board).move == chesscore.Move.null()
    assert parse_bestmove("e2e4 ponder e7e9", board).ponder is None
    assert parse_bestmove("e2e4 ponder (none)", board).ponder is None
    assert parse_bestmove("e2e4 foo bar", board) == BestMove(chesscore.Move.from_uci("e2e4"), None)
    for text, message in [
        ("e2e5", f"illegal uci: 'e2e5' in {chesscore.STARTING_FEN}"),
        ("garbage", "expected uci string to be of length 4 or 5: 'garbage'"),
    ]:
        with pytest.raises(EngineError) as raised:
            parse_bestmove(text, board)
        assert str(raised.value) == message


def test_scores() -> None:
    assert (Cp(37).score(), Cp(37).score(mate_score=1000), Cp(37).mate()) == (37, 37, None)
    assert (Mate(3).score(), Mate(3).score(mate_score=1000), Mate(3).mate()) == (None, 997, 3)
    assert Mate(-3).score(mate_score=1000) == -997
    assert (Mate(0).score(mate_score=1000), Mate(0).mate(), -Mate(0)) == (-1000, 0, MateGiven)
    assert (MateGiven.score(mate_score=1000), -MateGiven) == (1000, Mate(0))
    assert Mate(0) == Mate(-0) and Mate(0) != MateGiven
    assert sorted([Cp(5), Mate(2), Mate(-2), Mate(0), Cp(-5), Mate(5), MateGiven]) == [
        Mate(0),
        Mate(-2),
        Cp(-5),
        Cp(5),
        Mate(5),
        Mate(2),
        MateGiven,
    ]
    assert [repr(s) for s in (Cp(37), Cp(0), Mate(3), Mate(0), MateGiven)] == [
        "Cp(+37)",
        "Cp(0)",
        "Mate(+3)",
        "Mate(-0)",
        "MateGiven",
    ]
    pov = PovScore(Cp(37), chesscore.BLACK)
    assert (pov.white(), pov.black(), pov.pov(chesscore.WHITE)) == (Cp(-37), Cp(37), Cp(-37))
    assert pov == PovScore(Cp(-37), chesscore.WHITE)
    assert repr(pov) == "PovScore(Cp(+37), BLACK)"
    mated = PovScore(Mate(0), chesscore.WHITE)
    assert mated.black() == MateGiven and mated.black().mate() == 0
    wdl = PovWdl(Wdl(300, 400, 200), chesscore.BLACK)
    assert (wdl.white(), wdl.relative.total()) == (Wdl(200, 400, 300), 900)
