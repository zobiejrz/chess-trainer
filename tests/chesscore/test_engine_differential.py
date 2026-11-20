"""`chesscore.engine` makes of engine output what python-chess's `chess.engine` made of it
(native DESIGN §13.4, §13.7): every `info` as it streams (scores, bounds, WDL, principal
variations, MultiPV numbering, the rest), each MultiPV line merged, the best and ponder moves, the
handshake's id and options or its error, and the commands the client sends.

The output is replayed by the scripted fake engine: a sample of real Stockfish 17.1 output
(`tests/engines/data/stockfish_17_1.json`, recorded once by hand outside the tests) and edge
cases written for this test. Until card 11 each test ran both clients and compared them; card 11
recorded what `chess.engine` (python-chess 1.11.2) made of every input once, before removing
python-chess, in `tests/engines/data/python_chess_engine_1_11_2.json`, and each test now compares
our values with that recording the same way. The recording also holds the inputs it was made
from, so an input changed here without it fails. Cases on which python-chess's reader died (it
then hung) are left out and listed in DESIGN §13.4; `test_engine_misbehaving.py` covers them for
the client.
"""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from uci_fakes import ENGINES, FAKE, received, scripted

from chess_trainer import chesscore
from chess_trainer.chesscore import engine

RECORDED = json.loads((ENGINES / "data" / "stockfish_17_1.json").read_text(encoding="utf-8"))
EXPECTED = json.loads(
    (ENGINES / "data" / "python_chess_engine_1_11_2.json").read_text(encoding="utf-8")
)
"""What `chess.engine` made of the same inputs (native DESIGN §13.7)."""
MULTIPV = ["id name Replay", "option name MultiPV type spin default 1 min 1 max 500", "uciok"]
CASTLING = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
BLACK = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
MATED = "R5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 1 1"
FULL = (
    "info depth 5 score cp 37 lowerbound wdl 1 2 3 pv e2e4 refutation e2e4 e7e5 currline 1 e2e4 "
    "string x"
)


@dataclass(frozen=True)
class Search:
    lines: Sequence[str]
    """The engine's output after `go`, without `bestmove` unless it is given here."""
    fen: str = chesscore.STARTING_FEN
    moves: Sequence[str] = ()
    multipv: int | None = None
    info: str = "ALL"
    best: str = "bestmove a2a3"
    play: bool = False

    def output(self) -> list[str]:
        has_best = any(line.lstrip().startswith("bestmove") for line in self.lines)
        return [*self.lines] if has_best else [*self.lines, self.best]


def recorded_searches() -> list[Search]:
    return [
        Search(
            s["lines"],
            s["fen"] or chesscore.STARTING_FEN,
            s["moves"],
            s["multipv"] if s["multipv"] > 1 else None,
            best="",
        )
        for s in RECORDED["searches"]
    ]


EDGES: list[Search] = [
    Search(["info depth 5 seldepth 7 multipv 1 score cp 37 nodes 10 nps 20 time 500 pv e2e4"]),
    Search(["info depth 5 score cp 37 lowerbound pv e2e4", "info depth 5 score cp 9 upperbound"]),
    Search(["info depth 5 score cp 5 lowerbound upperbound", "info score cp 5 upperbound low"]),
    Search(["info score cp 5 upperbound lowerbound"]),
    Search(["info score cp 5 depth 3 lowerbound", "info lowerbound score cp 2"]),
    Search(["info score cp 18 wdl 51 934 15 upperbound nodes 9"]),  # Stockfish's order with WDL
    Search(["info score cp x lowerbound depth 3", "info score mate x upperbound depth 3"]),
    Search(["info depth 5 score mate 0", "info depth 5 score mate -0", "info score mate +2"]),
    Search(["info depth 5 score mate 3 pv e2e4", "info depth 5 score mate -3"]),
    Search(["info depth 0 score mate 0"], fen=MATED, best="bestmove (none)"),
    Search(["info score cp", "info score", "info score foo 3", "info score foo depth 3"]),
    Search(["info score depth 3", "info score cp depth 3", "info score lowerbound cp 5"]),
    Search(["info depth 5 score cp 12x nodes 5", "info score cp 1_000", "info score cp +5"]),
    Search(["info score cp 007", "info score cp 99999999999999999999", "info score mate -1_0"]),
    Search(["info score cp 1 score mate 2", "info score cp 5 upperbound score cp 6"]),
    Search(["info depth 5 score cp 10 wdl 300 400 300", "info wdl 1 2 3 4", "info wdl -1 2 3"]),
    Search(["info depth 3 wdl 1 2", "info depth 3 wdl a b c", "info wdl 1 2 x depth 3"]),
    Search(["info depth 3 wdl 1 2 3 wdl 4 5 6", "info wdl 1 2"]),
    Search(["info depth x", "info depth x nodes 5", "info depth 3 depth 4", "info depth \uff15"]),
    Search(
        ["info depth -1", "info seldepth -3 depth 0", "info depth 1e3", "info depth 2 seldepth"]
    ),
    Search(["info nodes 18446744073709551616 time 1", "info time 1500", "info time -5"]),
    Search(["info nps 1.5", "info time 1.5 depth 3", "info nodes", "info hashfull x"]),
    Search(["info hashfull 5 tbhits x sbhits 3 cpuload 9 nps 3", "info cpuload 500 ebf 1.5"]),
    Search(["info ebf x", "info depth 3 foo 7 nodes 10"]),
    Search(["info depth 5 pv e2e4 e2e4 d2d4", "info depth 5 pv e2e5", "info depth 5 pv"]),
    Search(["info pv 0000 e7e5", "info pv e2e4 garbage", "info pv e2e4 garbage depth 7"]),
    Search(["info pv e2e4 e7e5 nodes 9 e2e4", "info pv e2e4 e7e5 pv d2d4"]),
    Search(["info pv e2e5 nodes 5"]),
    Search(["info pv e2e4q", "info pv e2e4x", "info pv a1a1", "info pv e9e4", "info pv P@e4"]),
    Search(["info pv (none)", "info pv e2e4 E7E5 g1f3", "info pv E2E4"]),
    Search(["info pv e2e4 e2e4x depth 7", "info pv e2e4 e7e5xyz depth 7"]),
    Search(["info pv e2e4 a1a1 depth 7", "info pv e2e4 0000x depth 7"]),
    Search(["info pv e2e4 00000 depth 7", "info pv e2e4 P@e4x depth 7"]),
    Search(["info pv e2e4 p@e4 depth 7", "info pv e2e4 e7 depth 7", "info pv e2e4 e7e depth 7"]),
    Search(["info pv e2e4 e7e5k depth 7", "info pv e2e4 e7e5p depth 7"]),
    Search(["info pv e2e4 i7e5 depth 7", "info pv e2e4 e7e5 e2e4 depth 7"]),
    Search(["info pv e2e4 e7e5Q depth 7", "info pv e1h1 depth 7"]),
    Search(["info pv e2e5 e7e5 depth 7 a2a3"]),
    Search(["info depth 2 pv 0000 0000 e2e4", "info depth 2 pv e2e4 0000 d2d4"]),
    Search(
        [
            "info depth 2 pv e1h1 e8h8",
            "info depth 2 pv e1g1 e8c8 a1d1",
            "info depth 2 currmove e1h1 refutation e1h1 e8a8",
        ],
        fen=CASTLING,
        best="bestmove e1g1",
    ),
    Search(["info depth 2 pv e7e5", "info pv e2e4"], fen=BLACK, best="bestmove e7e5"),
    Search(["info depth 2 pv e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4 g8f6 e1g1"]),
    Search(["info string hello world depth 3", "info depth 3 string hello world"]),
    Search(["info string  a   b  ", "info string", "info string a\tb", "info string x\r"]),
    Search(["info depth 3\r", "  info depth 3", "info  depth  3  score  cp  4"]),
    Search(["info depth 3\tscore cp 4", "info", "infox depth 3", "INFO depth 3"]),
    Search(["info currmove e2e4 currmovenumber 1", "info currmove e2e5", "info currmove 0000"]),
    Search(["info currmove P@e4", "info currmove e2e4q", "info currmove xyz depth 4"]),
    Search(["info currmove e2 depth 7", "info currmove e2e4x depth 7", "info currmove depth 7"]),
    Search(["info currmove a1a1 depth 7", "info currmove i2e4 depth 7"]),
    Search(["info refutation d1h5 g6h5", "info refutation e2e4 e7e5", "info refutation e2e4"]),
    Search(["info refutation e2e4 e7e5 depth 3", "info refutation e2e4 e7e6 e7e5 depth 3"]),
    Search(["info refutation e2e5 e7e5 depth 3", "info refutation garbage depth 3"]),
    Search(["info refutation e2e4 e7e5 refutation d2d4 d7d5"]),
    Search(["info currline 1 e2e4 e7e5", "info currline e2e4 e7e5", "info currline 2"]),
    Search(["info currline 1 e2e4 e7e5 depth 3", "info currline 1 e2e4 e2e4 depth 3"]),
    Search(["info currline x e2e4 depth 3", "info currline 1 depth 3"]),
    Search(["info currline 1 e2e4 currline 2 d2d4"]),
    Search(["info depth 3 multipv 0 score cp 1", "info depth 3 multipv x score cp 1"]),
    Search(["info depth 3 multipv 3 score cp 1", "info depth 2 multipv 2 score cp 1"]),
    Search(["info multipv 1 score cp 3 multipv 2", "info depth 3 multipv 2"]),
    Search(["info multipv 3 depth 1", "info multipv 0 depth 9", "info multipv -1 depth 4"]),
    Search(
        [
            "info multipv 1 depth 1 score cp 1",
            "info multipv 2 depth 1 score cp 2",
            "info multipv 3 depth 1 score cp 3",
        ],
        multipv=2,
    ),
    Search(["info multipv 2 depth 1 score cp 2"], multipv=3),
    Search([], multipv=3),
    Search([]),
    Search(
        ["info multipv 2 depth 1 score cp 1", "info depth 2 score cp 4", "info multipv 1 nodes 5"],
        multipv=2,
    ),
    Search(
        [
            "info depth 1 score cp 1 pv e2e4",
            "info depth 2 currmove d2d4 currmovenumber 3",
            "info nodes 5",
        ]
    ),
    Search(
        [
            "info depth 1 score cp 1 pv e2e4",
            "info depth 2 score cp 2 pv d2d4",
            "info depth 3 score cp 3 lowerbound",
        ]
    ),
    Search([FULL], info="NONE"),
    Search([FULL], info="BASIC"),
    Search([FULL], info="SCORE"),
    Search([FULL], info="PV"),
    Search([FULL], info="REFUTATION"),
    Search([FULL], info="CURRLINE"),
    Search(
        ["info depth 3 score cp 1", "info string only", "info score cp 1 lowerbound"], info="PV"
    ),
    Search(["info score cp 1 lowerbound"], info="BASIC"),
    Search([], best="bestmove (none)"),
    Search([], best="bestmove 0000"),
    Search([], best="bestmove e2e4 ponder e7e5"),
    Search([], best="bestmove e2e4 ponder e7e9"),
    Search([], best="bestmove e2e4 ponder e2e4"),
    Search([], best="bestmove"),
    Search([], best="bestmove e2e4 ponder"),
    Search([], best="  bestmove   e2e4  "),
    Search([], best="bestmove e2e4 foo bar"),
    Search([], best="bestmove e2e4 ponder (none)"),
    Search(["readyok", "uciok", "id name Y", "option name Z type spin default 1 min 0 max 2"]),
    Search([], fen=CASTLING, best="bestmove e1h1 ponder e8a8"),
    Search([], best="bestmove e2e5", play=True),
    Search([], best="bestmove garbage", play=True),
    Search([], best="bestmove e2e4 ponder e7e5", play=True),
]


# --- normalising ----------------------------------------------------------------------------------


def plain(value: Any) -> Any:
    """A library-neutral form: moves as UCI, scores and WDL as tuples, containers recursively."""
    if isinstance(value, bool | int | float | str) or value is None:
        return value
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return [(plain(k), plain(v)) for k, v in value.items()]  # order matters too
    if hasattr(value, "relative") and hasattr(value.relative, "wins"):
        return ("wdl", value.turn, tuple(value.relative))
    if hasattr(value, "relative"):
        relative = value.relative
        return ("score", value.turn, relative.mate(), relative.score(mate_score=1_000_000))
    if hasattr(value, "uci"):
        return value.uci()
    raise TypeError(f"no plain form for {value!r}")


def tagged(value: Any) -> Any:
    """`plain(…)` as the recording writes it: a tuple as `{"tuple": [...]}`, so that the JSON
    form keeps the difference between a tuple and a list."""
    if isinstance(value, tuple):
        return {"tuple": [tagged(item) for item in value]}
    if isinstance(value, list):
        return [tagged(item) for item in value]
    return value


def position(search: Search) -> chesscore.Board:
    board = chesscore.Board(search.fen)
    for uci in search.moves:
        board.push(chesscore.Move.from_uci(uci))
    return board


def search_input(search: Search) -> list[Any]:
    """A search's inputs as the recording lists them."""
    return [
        list(search.lines),
        search.fen,
        list(search.moves),
        search.multipv,
        search.info,
        search.best,
        search.play,
    ]


@pytest.fixture
def started() -> Iterator[list[engine.UciEngine]]:
    """The engines a test starts, quit and closed after it."""
    engines: list[engine.UciEngine] = []
    yield engines
    for e in engines:
        with contextlib.suppress(Exception):  # quit raises once the engine has gone
            e.quit()
        e.close()


def start(started: list[engine.UciEngine], command: list[str]) -> engine.UciEngine:
    e = engine.popen_uci(command)
    started.append(e)
    return e


def outcome(e: engine.UciEngine, search: Search) -> Any:
    """What the client makes of one search: each `info` as it came, the merged lines and the
    best move; or the best move and ponder move of `play`, or its error."""
    board = position(search)
    limit = engine.Limit(depth=1)
    if search.play:
        try:
            played = e.play(board, limit)
        except engine.EngineError as exc:
            return ("error", str(exc))
        return ("play", plain(played.move), plain(played.ponder))
    info = getattr(engine, f"INFO_{search.info}")
    with e.analysis(board, limit, multipv=search.multipv, info=info) as analysis:
        infos = [plain(item) for item in analysis]
        best = analysis.wait()
    return (infos, plain(analysis.multipv), plain(best.move), plain(best.ponder))


def compare(
    tmp: Path,
    started: list[engine.UciEngine],
    name: str,
    searches: Sequence[Search],
    uci: Sequence[str],
) -> None:
    """Replays `searches` after the handshake `uci` and compares every outcome and the commands
    the engine received with the recording `name`."""
    expected = EXPECTED[name]
    assert [search_input(s) for s in searches] == expected["searches"]  # what was recorded
    command = scripted(tmp, {"uci": list(uci), "go": [s.output() for s in searches]})
    e = start(started, command)
    ours = [outcome(e, search) for search in searches]
    e.quit()
    for search, theirs, our in zip(searches, expected["outcomes"], ours, strict=True):
        assert tagged(our) == theirs, search
    assert received(tmp) == expected["commands"]


def test_recorded_stockfish_output(tmp_path: Path, started: list[engine.UciEngine]) -> None:
    compare(tmp_path, started, "recorded_stockfish", recorded_searches(), RECORDED["handshake"])


def test_edge_cases(tmp_path: Path, started: list[engine.UciEngine]) -> None:
    compare(tmp_path, started, "edge_cases", EDGES, MULTIPV)


# --- the handshake ------------------------------------------------------------------------------


HANDSHAKES: list[list[str]] = [
    RECORDED["handshake"],
    [
        "Fakefish 1.0 by nobody",
        "id name  Stock fish  17 ",
        "id author A B",
        "id foo bar",
        "id name Second",
        "id author",
        "option name Skill Level type spin default 20 min 0 max 20",
        "option name UCI_Chess960 type check default false",
        "option name Ponder type check default true",
        "option name C type check default False",
        "option name D type check",
        "option name E type check default 1",
        "option name Clear Hash type button",
        "option name B type button default x",
        "option name Style type combo default Normal var Solid var Normal var Risky Play",
        "option name Cb type combo default A var A var  B  C var",
        "option name SyzygyPath type string default <empty>",
        "option name Debug Log File type string default",
        "option name NoDefault type string",
        "option name S type string default  a  b ",
        "option name T type string default <empty> x",
        "option type spin name Reordered default 1 min 0 max 9",
        "option name Dup type spin default 1 min 0 max 9",
        "option name dup type spin default 5 min 0 max 9",
        "option name SpinNoMin type spin default 4",
        "option name Bad type spin default 1 min x max 3",
        "option name Sp type spin default 5 min 1 max 9 var 3",
        "option name N name M type spin default 1",
        "option name   type spin default 1",
        "uciok extra",
        "",
        "@bytes ff fe 0a",
        "uciok",
    ],
    ["option name Unk type slider default 1", "uciok"],
    ["option name Typeless default 3", "uciok"],
    ["option", "uciok"],
    ["option name Y type spin default", "uciok"],
    ["option name Cb type combo var A var B", "uciok"],
    ["option name Weird type spin default x min y max z", "uciok"],
    ["option name Far type spin default 50 min 0 max 20", "uciok"],
    ["option name Low type spin default -1 min 0 max 20", "uciok"],
    ["id name X", "@exit 3"],
]


def handshake(started: list[engine.UciEngine], tmp: Path, uci: Sequence[str]) -> Any:
    command = scripted(tmp, {"uci": list(uci)}, name="chesscore.engine")
    try:
        e = start(started, command)
    except (engine.EngineError, TimeoutError) as exc:
        return (type(exc).__name__, str(exc))
    options = [
        (name, plain([o.name, o.type, o.default, o.min, o.max, list(o.var)]))
        for name, o in e.options.items()
    ]
    return (sorted(e.id.items()), options)


def test_every_handshake_was_recorded() -> None:
    assert [h["uci"] for h in EXPECTED["handshakes"]] == HANDSHAKES


@pytest.mark.parametrize("index", range(len(HANDSHAKES)))
def test_handshakes(tmp_path: Path, started: list[engine.UciEngine], index: int) -> None:
    ours = handshake(started, tmp_path, HANDSHAKES[index])
    assert tagged(ours) == EXPECTED["handshakes"][index]["result"]


# --- the commands ---------------------------------------------------------------------------------


def session(e: engine.UciEngine) -> list[Any]:
    """Configure, search, change MultiPV and games, stream, stop, interrupt, ping, play."""
    B, M, L = chesscore.Board, chesscore.Move.from_uci, engine.Limit
    found: list[Any] = []
    e.configure({"Threads": 2})
    e.configure({"Threads": 2, "Hash": 16})
    e.configure({"Hash": "32", "SyzygyPath": "/a b/c"})
    e.configure({"SyzygyPath": ""})
    stacked = position(Search([], moves=["g1f3", "g8f6", "f3g1", "f6g8", "e2e4"]))
    found.append(plain(e.analyse(stacked, L(depth=3))))
    found.append(plain(e.analyse(stacked, L(depth=3, nodes=100), multipv=2)))
    found.append(plain(e.analyse(stacked, L(nodes=50_000), game="g1")))
    found.append(plain(e.analyse(stacked, L(nodes=50_000), game="g1")))
    rook = B("8/8/8/8/8/8/k7/K6R w - - 0 1")
    found.append(plain(e.analyse(rook, L(time=0.5, depth=2, nodes=3, mate=2))))
    late = B("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 5")
    found.append(plain(e.analyse(late, L())))
    ep = B("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3")
    ep.push(M("e5f6"))
    found.append(plain(e.analyse(ep, L(depth=1), multipv=3)))
    no_capture = B("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1")
    found.append(plain(e.analyse(no_capture, L(depth=1))))
    stray = B("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq e6 0 1")  # no pawn moved
    found.append(plain(e.analyse(stray, L(depth=1))))
    stray.push(M("e2e4"))
    found.append(plain(e.analyse(stray, L(depth=1))))
    nulled = B()
    nulled.push(M("e2e4"))
    nulled.push(M("0000"))
    found.append(plain(e.analyse(nulled, L(depth=1))))
    with e.analysis(stacked, multipv=2) as analysis:
        for count, info in enumerate(analysis, start=1):
            found.append(plain(info))
            if count == 3:
                analysis.stop()
        found.append(plain(analysis.wait().move))
    with e.analysis(B()):
        pass
    e.configure({"SyzygyPath": "after leaving the block"})
    running = e.analysis(B())
    found.append(plain(e.analyse(B(), L(depth=1))))
    found.append(plain(running.multipv))
    e.ping()
    found.append(plain(e.play(B(), L(nodes=10)).move))
    return found


def test_the_same_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: list[engine.UciEngine]
) -> None:
    monkeypatch.setenv("FAKE_UCI", "stockfish,lines,hold")
    monkeypatch.setenv("FAKE_UCI_TRANSCRIPT", str(tmp_path))
    e = start(started, [sys.executable, str(FAKE)])
    found = session(e)
    e.quit()
    expected = EXPECTED["commands_session"]
    transcript = (tmp_path / "01.txt").read_text(encoding="utf-8")
    assert transcript == "".join(f"{line}\n" for line in expected["transcript"])
    assert tagged(found) == expected["values"]
