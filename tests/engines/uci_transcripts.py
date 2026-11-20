"""The engine transcripts (native DESIGN §5.5 H22, §13.6): every call path by which the app talks
to an engine, run through the app's own wrappers against the logging fake engine
(`fake_uci.py`), which writes each process's conversation, line for line. Never a real engine.

`tests/engines/test_engine_transcripts.py` runs each scenario and compares it with its fixture in
`tests/engines/transcripts/`; `scripts/generate_engine_transcripts.py` writes the fixtures
(temporary: card 11 deletes it; the fixtures and the tests stay). The fixtures were recorded with
python-chess's `chess.engine` under the wrappers (card 10a); the app on its own UCI client
(since card 10b) produces them unchanged.

Normalised: only paths (the scenario's scratch folder as `<tmp>`, this Python as `<python>`, the
fake as `<fake>`). The fake writes no timing fields, so nothing else varies.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shlex
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.analysis.engine import LiveSearch, QuickPass, SearchResult
from chess_trainer.engines import EngineProblem, maia, status
from chess_trainer.engines.maia import MaiaProcess, MaiaProcessLauncher
from chess_trainer.engines.stockfish import JudgeConfig, StockfishJudge, start_judge
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.engine_pass import EngineConfig, EngineError, analyze_games
from chess_trainer.player_eval.live_eval import EnginePool, EvalUpdate, LiveEvaluations
from chess_trainer.player_eval.missed_tactics.candidates import AnalysedGame
from chess_trainer.player_eval.missed_tactics.generate import generate_puzzles
from chess_trainer.player_eval.models import (
    Game,
    Opening,
    Outcome,
    Platform,
    Side,
    Termination,
    TimeClass,
)
from chess_trainer.player_eval.positions import PositionEval

FAKE = Path(__file__).resolve().with_name("fake_uci.py")
FIXTURES = Path(__file__).resolve().with_name("transcripts")
WAIT_S = 30.0
"""The longest a scenario waits for a background search (far above what the fake needs)."""

GAME = [
    *["g1f3", "g8f6", "f3g1", "f6g8", "g1f3", "g8f6", "f3g1", "f6g8"],
    *["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6", "d2d3", "f8c5", "c2c3", "d7d6"],
    *["b2b4", "c5b6", "a2a4", "a7a6", "e1g1", "e8g8", "c1g5", "h7h6", "g5h4", "g7g5"],
    *["h4g3", "c8g4", "b1d2", "d8e7"],
]
"""32 plies; the first eight bring back the start position twice, so the engine sees the
repetition in `position … moves …`."""
EP_FEN = "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3"
"""A root with a legal en passant capture (`exf6`)."""


def launcher(folder: Path, name: str = "engine") -> Path:
    """An executable that runs the fake engine with this Python, for the call paths that start
    an engine by its path alone (the engine pass, live evaluation, missed tactics, the analysis
    board, the pool scripts). POSIX: a shell script. Windows: a `.cmd` file (unverified: no
    Windows machine has run it yet)."""
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path = folder / f"{name}.cmd"
        path.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
        return path
    path = folder / name
    command = f'exec {shlex.quote(sys.executable)} {shlex.quote(str(FAKE))} "$@"'
    path.write_text(f"#!/bin/sh\n{command}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@contextlib.contextmanager
def environment(**values: str) -> Iterator[None]:
    """`os.environ` with `values` (engine processes inherit it) for the duration."""
    before = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextlib.contextmanager
def fake(tmp: Path, mode: str, **extra: str) -> Iterator[Path]:
    """The fake engine in `mode`, writing its transcripts to `tmp/transcripts`."""
    folder = tmp / "transcripts"
    folder.mkdir(parents=True, exist_ok=True)
    with environment(FAKE_UCI=mode, FAKE_UCI_TRANSCRIPT=str(folder), **extra):
        yield folder


def transcript(folder: Path, tmp: Path) -> str:
    """The processes' transcripts in the order they started, normalised (see the module)."""
    parts = []
    for path in sorted(folder.glob("*.txt")):
        parts.append(f"## process {int(path.stem)}\n{path.read_text(encoding='utf-8')}")
    text = "".join(parts)
    for value, name in ((str(FAKE), "<fake>"), (str(tmp), "<tmp>"), (sys.executable, "<python>")):
        text = text.replace(value, name)
    return text


def board_after(ucis: list[str], fen: str = chesscore.STARTING_FEN) -> chesscore.Board:
    board = chesscore.Board(fen)
    for uci in ucis:
        board.push(chesscore.Move.from_uci(uci))
    return board


def game(game_id: str = "g1") -> Game:
    board = chesscore.Board()
    moves = []
    for uci in GAME:
        move = chesscore.Move.from_uci(uci)
        assert board.is_legal(move), uci
        board.push(move)
        moves.append(move)
    me, other = Side("Me", 1500, ""), Side("Rival", 1500, "")
    return Game(
        id=game_id,
        platform=Platform.LICHESS,
        white=me,
        black=other,
        outcome=Outcome.WIN,
        termination=Termination.RESIGNATION,
        time_class=TimeClass.BLITZ,
        time_control="180+2",
        rated=True,
        end_time=1_714_521_600_000,
        opening=Opening("", "", 0),
        moves=tuple(moves),
        clocks=(),
    )


# --- rated endgames (SPEC §12.5) ----------------------------------------------------------------


@contextlib.contextmanager
def pinned_checkpoint(tmp: Path) -> Iterator[Path]:
    """A checkpoint file the pin accepts (the real pin is the real model's)."""
    checkpoint = tmp / "maia3-5m.pt"
    checkpoint.write_bytes(b"weights")
    pin = maia.MAIA_SHA256
    maia.MAIA_SHA256 = hashlib.sha256(b"weights").hexdigest()
    try:
        yield checkpoint
    finally:
        maia.MAIA_SHA256 = pin


@contextlib.contextmanager
def maia_fake(tmp: Path, mode: str = "") -> Iterator[Path]:
    """The fake in Maia-3's dialect, naming a checkpoint the pin accepts."""
    with (
        pinned_checkpoint(tmp) as checkpoint,
        fake(tmp, f"maia,{mode}", FAKE_UCI_CHECKPOINT=str(checkpoint)) as out,
    ):
        yield out


def maia_launcher() -> MaiaProcessLauncher:
    return MaiaProcessLauncher(
        str(FAKE), judge_threads=2, prefix=(sys.executable,), cpus=8, timeout=10
    )


def maia_turn(tmp: Path) -> Path:
    """An endgame session's opponent: the process started with the attempt's seed and
    validated, configured for the attempt, then one `go` per opponent move (positions with
    their move stacks: a repetition, an en passant root)."""
    with maia_fake(tmp) as out:
        started = maia_launcher().start(7)
        assert isinstance(started, MaiaProcess), started
        try:
            assert started.configure(2400, 1312) is None
            for board in (
                board_after(GAME[:8]),
                board_after(["e5f6", "g8f6"], EP_FEN),
                board_after([]),
            ):
                reply = started.go(board)
                assert not isinstance(reply, EngineProblem), reply
        finally:
            started.close()
    return out


def maia_check(tmp: Path) -> Path:
    """The settings dialog's and the endgame page's Maia-3 check: validation (the handshake,
    the options check, `isready` and the checkpoint line), then stop."""
    with maia_fake(tmp) as out:
        found = status.check_maia(str(FAKE), judge_threads=2, prefix=(sys.executable,), cpus=8)
        assert isinstance(found, status.MaiaStatus), found
    return out


def maia_missing_option(tmp: Path) -> Path:
    """The options check refusing a Maia-3 without `SelfElo`: stopped after the handshake."""
    with maia_fake(tmp, "no_selfelo") as out:
        found = maia_launcher().start(1)
        assert isinstance(found, EngineProblem), found
    return out


def judge(tmp: Path) -> Path:
    """The rated-endgames judge: configured from the settings (with a Syzygy folder), then one
    `go nodes` per check."""
    config = JudgeConfig(threads=3, hash_mb=128, syzygy=tmp / "syzygy")
    with fake(tmp, "stockfish") as out:
        started = start_judge(str(FAKE), config, prefix=(sys.executable,))
        assert isinstance(started, StockfishJudge), started
        try:
            for board in (board_after(GAME[:8]), board_after(["e5f6"], EP_FEN)):
                found = started.evaluate(board)
                assert not isinstance(found, EngineProblem), found
        finally:
            started.close()
    return out


def stockfish_check(tmp: Path) -> Path:
    """The Stockfish check (Engines tab, endgame page): `uci`, `isready`, `compiler`, `quit`
    written at once."""
    with fake(tmp, "stockfish") as out:
        found = status.check_stockfish(str(FAKE), prefix=(sys.executable,))
        assert isinstance(found, status.StockfishStatus), found
    return out


# --- player evaluation (SPEC §13.10, §13.12, §13.16) ---------------------------------------------


def engine_config(tmp: Path, **values: int) -> EngineConfig:
    return EngineConfig(str(launcher(tmp / "bin")), **values)


def engine_pass(tmp: Path) -> Path:
    """The report's engine pass on one engine: every position at multipv 1 to the depth, the
    weak moves' positions again at multipv 3; the threads fitted to the budget."""
    config = engine_config(tmp, engines=1, threads=2, depth=14, multipv=3)
    with fake(tmp, "stockfish,lines,varied") as out:
        analyze_games([game()], AnalysisStore(None), config)
    return out


def live_evaluation(tmp: Path) -> Path:
    """The game view's live evaluation (deep enough for the preview): a warm engine searches
    every position to `PREVIEW_DEPTH`, then to the depth."""
    config = engine_config(tmp, engines=1, threads=1, depth=18, multipv=1)
    updates: list[EvalUpdate] = []
    live = LiveEvaluations(None)
    try:
        with fake(tmp, "stockfish,lines,varied") as out:
            evaluator = live.evaluate(game(), config, updates.append)
            assert evaluator.wait(WAIT_S)
    finally:
        live.close()
    assert updates and updates[-1].error is None, updates[-1:]
    return out


def missed_tactics(tmp: Path) -> Path:
    """Missed tactics from the engine pass's analysis: the shallow and the full uniqueness
    searches and the opponent's replies, each candidate in a new game (`ucinewgame`)."""
    config = engine_config(tmp, engines=1, threads=1, depth=10, multipv=3)
    played = game()
    with fake(tmp / "pass", "stockfish,lines,varied"):
        run = analyze_games([played], AnalysisStore(None), config)
    analysed = [AnalysedGame(played, chesscore.WHITE, run.analyses[played.key])]
    with fake(tmp, "stockfish,lines,varied") as out:
        found = generate_puzzles(analysed, config, depth=10)
    assert found.candidates, "the game must give the search something to do"
    return out


# --- the analysis board (SPEC §15.4) -------------------------------------------------------------


def analysis_quick_pass(tmp: Path) -> Path:
    """The analysis board's quick pass over a game's positions on a warm engine."""
    path = str(launcher(tmp / "bin"))
    boards = [board_after(GAME[:ply]) for ply in (0, 4, 8, 9, 12)]
    found: list[tuple[str, PositionEval]] = []
    errors: list[EngineError] = []
    pool = EnginePool()
    try:
        with fake(tmp, "stockfish,lines,varied") as out:
            quick = QuickPass(
                boards, path, 2, 1, pool, lambda k, v: found.append((k, v)), errors.append
            )
            quick.start()
            assert quick.wait(WAIT_S)
    finally:
        pool.close()
    assert not errors and len(found) == len(boards), (errors, found)
    return out


def analysis_live_search(tmp: Path) -> Path:
    """The analysis board's live search: the shown position without limit at 3 lines; another
    position (more threads) replaces it; then stop and close."""
    path = str(launcher(tmp / "bin"))
    results: dict[int, list[SearchResult]] = {}
    errors: list[EngineError] = []
    got = threading.Condition()

    def on_result(token: int, result: SearchResult) -> None:
        with got:
            results.setdefault(token, []).append(result)
            got.notify_all()

    def on_error(token: int, error: EngineError) -> None:
        with got:
            errors.append(error)
            got.notify_all()

    def wait_for(token: int, count: int) -> None:
        with got:
            assert got.wait_for(lambda: len(results.get(token, ())) >= count or errors, WAIT_S)
        assert not errors, errors

    with fake(tmp, "stockfish,lines,hold") as out:
        live = LiveSearch(on_result, on_error)
        try:
            live.search(1, board_after(GAME[:8]), 3, path, 2)
            wait_for(1, 2)  # depths 1 and 2, every line
            live.search(2, board_after(["e5f6"], EP_FEN), 3, path, 4)
            wait_for(2, 2)
            live.stop()
        finally:
            live.close()
    return out


# --- the endgame pool scripts (SPEC §12.7) -------------------------------------------------------


def pool_labels(tmp: Path) -> Path:
    """`scripts/endgame_pool/label.py`: the engine's name, then a labelling process configured
    for one thread with tables, each position in a new game (in-process here; the pipeline runs
    the same functions in a process pool)."""
    from endgame_pool import label

    path = str(launcher(tmp / "bin"))
    syzygy = tmp / "syzygy"
    with fake(tmp, "stockfish") as out:
        assert label.engine_name(path) == "Fakefish 17"
        label._init(path, str(syzygy), 50_000)
        try:
            scores = [label._score(fen) for fen in (EP_FEN, "8/8/8/8/8/2k5/2p5/2K5 b - - 0 1")]
        finally:
            assert label._engine is not None
            label._engine.quit()
            label._engine = None
    assert scores == [37, 37], scores
    return out


SCENARIOS: dict[str, Callable[[Path], Path]] = {
    "maia_turn": maia_turn,
    "maia_check": maia_check,
    "maia_missing_option": maia_missing_option,
    "judge": judge,
    "stockfish_check": stockfish_check,
    "engine_pass": engine_pass,
    "live_evaluation": live_evaluation,
    "missed_tactics": missed_tactics,
    "analysis_quick_pass": analysis_quick_pass,
    "analysis_live_search": analysis_live_search,
    "pool_labels": pool_labels,
}
"""Each scenario writes into its scratch folder and returns where the transcripts went."""


def record(name: str, tmp: Path) -> str:
    """Run scenario `name` in the empty folder `tmp`; its normalised transcript."""
    return transcript(SCENARIOS[name](tmp), tmp)


def fixture(name: str) -> Path:
    return FIXTURES / f"{name}.txt"
