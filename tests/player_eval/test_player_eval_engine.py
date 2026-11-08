"""Engine pass, engine statistics and their sections.

Golden tests run the report notebook's own engine code (`chess-report-generator`, next to this
repository or at `$CHESS_REPORT_NB`, in its virtualenv) and this port on the same cached games
with the same deterministic stub engine (`HashEngine`: evals and top moves are a hash of the
position), and require equal results. A real Stockfish cannot be compared exactly (its result
depends on the hash table's history and the thread schedule), so against the notebook's cached
real-engine opening analysis only the engine-independent parts are compared. Other tests use
the stub, and one runs a real Stockfish briefly when one is installed.
"""

import inspect
import json
import math
import os
import pickle
import re
import shutil
import subprocess
import sys
import threading
import time
import zlib
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import chess
import chess.engine
import pytest

from chess_trainer.player_eval import engine_pass
from chess_trainer.player_eval.adapters.chesscom import parse_game
from chess_trainer.player_eval.cache.analysis_store import (
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
)
from chess_trainer.player_eval.engine_pass import (
    TOP_MOVES_DEPTH,
    EngineConfig,
    EngineError,
    EngineProgress,
    ThreadShares,
    analyze_game,
    analyze_games,
    available_cpus,
    default_threads,
    engine_config_from_settings,
    estimate_total_plies,
    settings_with_engine_config,
    split_threads,
    top_moves,
)
from chess_trainer.player_eval.http import FetchCancelled
from chess_trainer.player_eval.models import (
    Account,
    Game,
    LastGames,
    Opening,
    Outcome,
    Platform,
    ReportCriteria,
    Side,
    Termination,
    TimeClass,
)
from chess_trainer.player_eval.report_schema import validate_report
from chess_trainer.player_eval.stats import build_engine_sections
from chess_trainer.player_eval.stats.advantage import (
    analyze_advantage_and_resourcefulness,
)
from chess_trainer.player_eval.stats.forks import analyze_forks
from chess_trainer.player_eval.stats.mistakes import analyze_mistakes_by_phase
from chess_trainer.player_eval.stats.opening_quality import (
    analyze_opening_quality_by_family,
    rank_opening_families,
    split_by_color,
)
from chess_trainer.player_eval.stats.skewers import analyze_skewers
from chess_trainer.player_eval.stats.tactics import games_tactics_analysis
from chess_trainer.settings import Settings, settings_from_json, settings_to_json

# --- the stub engine (also sent to the notebook's interpreter as source) ----------------------


def hash_lines(board: chess.Board, n: int) -> list[dict[str, Any]]:
    """Deterministic "analysis" of a position: a score and up to `n` legal moves, all derived
    from a hash of the position alone (no search history, no move counters: as the position
    caches key it)."""
    epd = board.epd()
    h = zlib.crc32(epd.encode())
    score: chess.engine.Score
    if h % 61 == 0:
        score = chess.engine.Mate(1 + h % 5)
    elif h % 67 == 0:
        score = chess.engine.Mate(-(1 + h % 5))
    else:
        score = chess.engine.Cp(h % 1201 - 600)
    pov = chess.engine.PovScore(score, board.turn)
    legal = sorted(board.legal_moves, key=lambda m: zlib.crc32((epd + m.uci()).encode()))
    return [{"score": pov, "pv": [move]} for move in legal[:n]] or [{"score": pov}]


class HashEngine:
    def __init__(self) -> None:
        self.id = {"name": "HashEngine 1"}
        self.calls = 0
        self.closed = False

    def configure(self, options: Mapping[str, Any]) -> None:
        pass

    def analyse(
        self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
    ) -> Any:
        self.calls += 1
        lines = hash_lines(board, multipv or 1)
        return lines[0] if multipv is None else lines

    def quit(self) -> None:
        self.closed = True


STUB_SOURCE = "\n\n".join(inspect.getsource(o) for o in (hash_lines, HashEngine))


# --- notebook golden ---------------------------------------------------------------------------

NB = Path(
    os.environ.get(
        "CHESS_REPORT_NB", Path(__file__).resolve().parents[3] / "chess-report-generator"
    )
)
NB_PYTHON = next(
    (p for p in (NB / ".venv/bin/python", NB / ".venv/Scripts/python.exe") if p.is_file()), None
)
PICKLES: list[Path | None] = (
    [*sorted((NB / ".cache").glob("games_*_40_rated.pkl"))] if NB_PYTHON else []
)
_NAME = re.compile(r"games_(.+)_(bullet|blitz|rapid|daily)_\d+_rated")
needs_notebook = pytest.mark.skipif(
    not PICKLES, reason=f"report notebook, its .venv or cached games not found at {NB}"
)

NOTEBOOK = r"""
import json, pickle, sys, zlib
from typing import Any, Mapping
import chess, chess.engine
sys.path.insert(0, sys.argv[1])
exec(sys.argv[4])
chess.engine.SimpleEngine.popen_uci = lambda path: HashEngine()
from chess_report import advantage, forks, mistakes, opening_quality, skewers, tactics
from chess_report.engine import StockfishPool

with open(sys.argv[2], "rb") as f:
    games = pickle.load(f)
user = sys.argv[3]
out = {"plies": tactics.estimate_total_plies_to_analyze(games)}
with StockfishPool("stub", depth=14, workers=3) as pool:
    quality = opening_quality.analyze_opening_quality_by_family(games, user, pool)
    analysis = tactics.analyze_games_for_tactics(games, user, pool, multipv=3)

def moves(ms):
    return [[m["classification"], m["accuracy"]] for m in ms]

out["quality"] = {
    json.dumps(list(key)): {
        "moves": moves(v["moves"]),
        "opponent_moves": moves(v["opponent_moves"]),
        "outcomes": dict(v["outcomes"]),
        "game_count": v["game_count"],
    }
    for key, v in quality.items()
}
out["ranked"] = {
    color: [[family, avg, stats["avg_accuracy_ci"]] for family, avg, stats in
            opening_quality.rank_opening_families(families)]
    for color, families in opening_quality.split_by_color(quality).items()
}
out["tactics"] = [
    {
        "color": g["color"],
        "evaluations": g["evaluations"],
        "plies": [
            [p["ply"], p["color"], p["move"].uci(), p["classification"], p["win_percent_loss"],
             p["accuracy"], [m.uci() for m in p["top_moves"]]]
            for p in g["ply_analysis"]
        ],
    }
    for g in analysis
]
out["forks"] = [dict(c) for c in forks.analyze_forks(analysis)]
out["skewers"] = [dict(c) for c in skewers.analyze_skewers(analysis)]
out["advantage"] = advantage.analyze_advantage_and_resourcefulness(games, user, analysis)
out["mistakes"] = mistakes.analyze_mistakes_by_phase(games, quality, analysis)
json.dump(out, sys.stdout)
"""

UNKNOWN_OPENING = "Unknown Opening"


def assert_close(actual: Any, expected: Any, path: str = "") -> None:
    """Equal, with floats to 1e-9 (relative) and lists/tuples interchangeable."""
    if isinstance(expected, float) or isinstance(actual, float):
        assert isinstance(actual, int | float) and isinstance(expected, int | float), path
        assert math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9), (
            f"{path}: {actual} != {expected}"
        )
    elif isinstance(expected, list | tuple):
        assert isinstance(actual, list | tuple) and len(actual) == len(expected), (
            f"{path}: {actual} != {expected}"
        )
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            assert_close(a, e, f"{path}[{i}]")
    elif isinstance(expected, dict):
        assert isinstance(actual, dict) and set(actual) == set(expected), (
            f"{path}: keys {sorted(map(str, actual))} != {sorted(map(str, expected))}"
        )
        for key in expected:
            assert_close(actual[key], expected[key], f"{path}.{key}")
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def load_games(path: Path) -> tuple[Account, list[Game]]:
    match = _NAME.fullmatch(path.stem)
    assert match, path.name
    player = Account(Platform.CHESS_COM, match[1], "0")
    with path.open("rb") as f:
        raw = pickle.load(f)  # the notebook's own dev cache: plain dicts and lists
    games = [parse_game(g, player) for g in raw]
    assert all(isinstance(g, Game) for g in games)
    return player, games  # type: ignore[return-value]


def stub_config(
    engines: int = 3, threads: int = 12, depth: int = 14, multipv: int = 3
) -> EngineConfig:
    return EngineConfig(
        path=sys.executable, engines=engines, threads=threads, depth=depth, multipv=multipv
    )


def family(name: str) -> str:
    return name or UNKNOWN_OPENING


@pytest.fixture(scope="module", params=PICKLES or [None], ids=lambda p: p.stem if p else "none")
def golden(request: pytest.FixtureRequest) -> dict[str, Any]:
    path: Path | None = request.param
    if path is None:
        pytest.skip(f"report notebook, its .venv or cached games not found at {NB}")
    player, games = load_games(path)
    assert NB_PYTHON is not None
    result = subprocess.run(
        [str(NB_PYTHON), "-c", NOTEBOOK, str(NB), str(path), player.username, STUB_SOURCE],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr

    progress: list[EngineProgress] = []
    run = analyze_games(
        games,
        AnalysisStore(None),
        stub_config(),
        progress=progress.append,
        engine_factory=lambda path: HashEngine(),
    )
    return {
        "expected": json.loads(result.stdout),
        "player": player,
        "games": games,
        "analyses": run.analyses,
        "progress": progress,
    }


@needs_notebook
def test_golden_tactics_pass(golden: dict[str, Any]) -> None:
    expected, games = golden["expected"], golden["games"]
    tactics = games_tactics_analysis(games, golden["analyses"], golden["player"])
    actual = [
        {
            "color": g.color,
            "evaluations": g.evaluations,
            "plies": [
                [
                    p.ply,
                    p.color,
                    p.move.uci(),
                    p.classification.capitalize(),
                    p.win_percent_loss,
                    p.accuracy,
                    [m.uci() for m in p.top_moves],
                ]
                for p in g.ply_analysis
            ],
        }
        for g in tactics
    ]
    # the notebook kept every scored ply's top moves; the port keeps only a weak move's
    # candidates (the only ones the statistics read) and the best move otherwise (§13.10)
    for game in expected["tactics"]:
        for ply in game["plies"]:
            if ply[3] in {"Best", "Excellent", "Good"}:
                ply[6] = ply[6][:1]
    assert_close(actual, expected["tactics"], "tactics")
    progress: list[EngineProgress] = golden["progress"]
    assert progress[-1].plies_done == progress[-1].plies_total == expected["plies"]
    assert estimate_total_plies(games) == expected["plies"]
    assert [p.plies_done for p in progress] == sorted(p.plies_done for p in progress)


@needs_notebook
def test_golden_opening_quality(golden: dict[str, Any]) -> None:
    expected, games, player = golden["expected"], golden["games"], golden["player"]
    quality = analyze_opening_quality_by_family(games, golden["analyses"], player)
    actual = {
        json.dumps([color, family(name)]): {
            "moves": [[m.classification.capitalize(), m.accuracy] for m in v.moves],
            "opponent_moves": [
                [m.classification.capitalize(), m.accuracy] for m in v.opponent_moves
            ],
            "outcomes": {o.value: n for o, n in v.outcomes.items()},
            "game_count": v.game_count,
        }
        for (color, name), v in quality.items()
    }
    assert_close(actual, expected["quality"], "quality")
    ranked = {
        color: [
            [family(r.family), r.avg_accuracy, r.avg_accuracy_ci]
            for r in rank_opening_families(fams)
        ]
        for color, fams in split_by_color(quality).items()
    }
    assert_close(ranked, expected["ranked"], "ranked")


@needs_notebook
def test_golden_tactics_advantage_mistakes(golden: dict[str, Any]) -> None:
    expected, games, player = golden["expected"], golden["games"], golden["player"]
    analyses = golden["analyses"]
    tactics = games_tactics_analysis(games, analyses, player)
    labels = {p: p.capitalize() for p in ("pawn", "knight", "bishop", "rook", "queen", "king")}

    def pieces(counter: Counter[str]) -> dict[str, int]:
        return {labels[k]: v for k, v in counter.items()}

    assert_close([pieces(c) for c in analyze_forks(tactics)], expected["forks"], "forks")
    assert_close([pieces(c) for c in analyze_skewers(tactics)], expected["skewers"], "skewers")
    assert sum(expected["forks"][0].values()) + sum(expected["forks"][1].values()) > 0

    capitalization, resourcefulness = analyze_advantage_and_resourcefulness(tactics, player)

    def thresholds(records: Any, fmt: str) -> dict[str, Any]:
        return {
            fmt.format(r.threshold).replace(".0", ""): {
                "games": r.games,
                "converted": r.converted,
                "rate_ci": r.rate_ci,
            }
            for r in records
        }

    assert_close(
        [thresholds(capitalization, "{}+"), thresholds(resourcefulness, "{}")],
        expected["advantage"],
        "advantage",
    )

    quality = analyze_opening_quality_by_family(games, analyses, player)
    mistakes = analyze_mistakes_by_phase(len(games), quality, tactics)
    actual = {
        phase: {
            "user": {k.capitalize(): v for k, v in m.user.items()},
            "opponent": {k.capitalize(): v for k, v in m.opponent.items()},
            "user_ci": {k.capitalize(): v for k, v in m.user_ci.items()},
            "opponent_ci": {k.capitalize(): v for k, v in m.opponent_ci.items()},
            "user_total_ci": m.user_total_ci,
            "opponent_total_ci": m.opponent_total_ci,
        }
        for phase, m in mistakes.items()
    }
    assert_close(actual, expected["mistakes"], "mistakes")


@needs_notebook
def test_golden_engine_sections_build_a_valid_report(golden: dict[str, Any]) -> None:
    games, player = golden["games"], golden["player"]
    criteria = ReportCriteria(player, TimeClass.RAPID, LastGames(40))
    sections = build_engine_sections(games, criteria, golden["analyses"])
    assert all(s["status"] == "ok" and s["n"] == len(games) for s in sections.values())
    _check_report(player, games, sections)


REAL_OPENING_CACHE = "opening_quality_10_on_mohs_scale_rapid_100_rated_14.pkl"


@pytest.mark.skipif(
    not (NB / ".cache" / REAL_OPENING_CACHE).is_file()
    or not (NB / ".cache" / "games_10_on_mohs_scale_rapid_100_rated.pkl").is_file(),
    reason="the notebook's cached Stockfish opening analysis is not present",
)
def test_real_engine_cache_engine_independent_parts() -> None:
    """The notebook's cached real-Stockfish opening analysis: families, game counts, outcomes,
    move counts and book moves do not depend on the engine and must match exactly."""
    with (NB / ".cache" / REAL_OPENING_CACHE).open("rb") as f:
        cached = pickle.load(f)
    player, games = load_games(NB / ".cache" / "games_10_on_mohs_scale_rapid_100_rated.pkl")
    run = analyze_games(
        games, AnalysisStore(None), stub_config(), engine_factory=lambda path: HashEngine()
    )
    quality = analyze_opening_quality_by_family(games, run.analyses, player)

    def shape(moves: list[Any], get: Any) -> tuple[int, int]:
        return len(moves), sum(1 for m in moves if get(m) == "Book")

    actual = {
        (color, family(name)): (
            v.game_count,
            {o.value: n for o, n in v.outcomes.items()},
            shape(v.moves, lambda m: m.classification.capitalize()),
            shape(v.opponent_moves, lambda m: m.classification.capitalize()),
        )
        for (color, name), v in quality.items()
    }
    expected = {
        key: (
            v["game_count"],
            dict(v["outcomes"]),
            shape(v["moves"], lambda m: m["classification"]),
            shape(v["opponent_moves"], lambda m: m["classification"]),
        )
        for key, v in cached.items()
    }
    assert actual == expected


# --- engine pass ---------------------------------------------------------------------------

ME = Account(Platform.LICHESS, "Me", "me")
SCHOLAR = ["e2e4", "e7e5", "f1c4", "b8c6", "d1h5", "g8f6", "h5f7"]
LONG = SCHOLAR[:6] + ["b1c3", "f8c5", "g1f3", "d7d6", "e1g1", "c8g4", "d2d3", "d8d7"] * 1


def walk(plies: int, salt: str = "") -> list[str]:
    """A game of `plies` moves that never reaches a position twice (deterministic; another
    `salt`, another game)."""
    board, seen, moves = chess.Board(), {chess.Board().epd()}, list[str]()
    while len(moves) < plies:
        for move in sorted(board.legal_moves, key=lambda m: zlib.crc32((salt + m.uci()).encode())):
            board.push(move)
            if board.epd() not in seen and not board.is_game_over():
                seen.add(board.epd())
                moves.append(move.uci())
                break
            board.pop()
        else:
            raise AssertionError("the walk ran into a corner")
    return moves


WALK = walk(60)


def game_boards(game: Game) -> list[chess.Board]:
    boards = [chess.Board()]
    for move in game.moves:
        boards.append(boards[-1].copy())
        boards[-1].push(move)
    return boards


def make_game(game_id: str, ucis: list[str], *, day: int = 0, white: bool = True) -> Game:
    board = chess.Board()
    moves = []
    for uci in ucis:
        move = chess.Move.from_uci(uci)
        assert board.is_legal(move), uci
        board.push(move)
        moves.append(move)
    me, other = Side("Me", 1500, ""), Side("Rival", 1500, "")
    return Game(
        id=game_id,
        platform=Platform.LICHESS,
        white=me if white else other,
        black=other if white else me,
        outcome=Outcome.WIN,
        termination=Termination.CHECKMATE,
        time_class=TimeClass.BLITZ,
        time_control="180+2",
        rated=True,
        end_time=(1_714_521_600 + day * 86_400) * 1000,
        opening=Opening("Italian Game: Giuoco Piano", "C50", 4),
        moves=tuple(moves),
        clocks=(),
    )


class Factory:
    """Engine factory that records the engines it made."""

    def __init__(self, engine: type[HashEngine] = HashEngine) -> None:
        self.engine = engine
        self.made: list[HashEngine] = []

    def __call__(self, path: str) -> HashEngine:
        engine = self.engine()
        self.made.append(engine)
        return engine

    @property
    def calls(self) -> int:
        return sum(e.calls for e in self.made)


def test_analysis_layout_and_uci_storage() -> None:
    game = make_game("g1", SCHOLAR)
    analysis = analyze_game(HashEngine(), game, depth=14, multipv=3)
    assert len(analysis.evals) == len(SCHOLAR) + 1 and len(analysis.plies) == len(SCHOLAR)
    for ply in analysis.plies:
        assert all(isinstance(uci, str) for uci in ply.top_uci)
        assert ply.move_class in {"best", "excellent", "good", "inaccuracy", "mistake", "blunder"}
        assert 0 <= ply.win_loss <= 1
    # the opening phase (10 plies here) is searched at multipv 1; nothing after it in Scholar's
    assert all(len(p.top_uci) <= 1 for p in analysis.plies)
    # evals are White-relative: position after 1.e4 has Black to move
    board = chess.Board()
    board.push_uci("e2e4")
    raw = hash_lines(board, 1)[0]["score"].relative.score(mate_score=100_000)
    assert analysis.evals[1] == -raw


def test_cached_games_are_not_analysed_again() -> None:
    store = AnalysisStore(None)
    games = [make_game("a", SCHOLAR), make_game("b", LONG, day=1)]
    first = Factory()
    run = analyze_games(games, store, stub_config(engines=1), engine_factory=first)
    # each position once (the games share an opening), and a weak move's candidates
    unique = {b.epd() for g in games for b in game_boards(g)}
    weak = sum(
        ply >= engine_pass.scored_from_ply(g) and p.move_class not in GOOD
        for g in games
        for ply, p in enumerate(run.analyses[g.key].plies, start=1)
    )
    assert run.cached == 0 and first.calls == len(unique) + weak
    assert run.setting == EngineSetting("HashEngine 1", 14, 3)
    assert store.count() == 2

    again = Factory()
    progress: list[EngineProgress] = []
    rerun = analyze_games(
        games, store, stub_config(), engine_factory=again, progress=progress.append
    )
    assert rerun.cached == 2 and again.calls == 0 and rerun.analyses == run.analyses
    assert len(again.made) == 1  # one engine started, only to read its id
    assert progress == [EngineProgress(len(SCHOLAR) + len(LONG), len(SCHOLAR) + len(LONG), 2, 2, 2)]

    other_depth = Factory()
    analyze_games(games, store, stub_config(depth=10), engine_factory=other_depth)
    assert other_depth.calls > 0 and store.count() == 4

    # a cached row that does not fit the game is analysed again (from the stored positions)
    store.put(Platform.LICHESS, "a", run.setting, GameAnalysis((0,), ()))
    refit = Factory()
    result = analyze_games(games, store, stub_config(), engine_factory=refit)
    assert result.cached == 1 and refit.calls == 0
    assert result.analyses[games[0].key] == run.analyses[games[0].key]
    assert all(e.closed for f in (first, again, other_depth, refit) for e in f.made)


def test_progress_is_per_ply() -> None:
    games = [make_game(str(i), SCHOLAR, day=i) for i in range(4)]
    progress: list[EngineProgress] = []
    analyze_games(
        games,
        AnalysisStore(None),
        stub_config(engines=2),
        progress=progress.append,
        engine_factory=Factory(),
    )
    total = 4 * len(SCHOLAR)
    assert progress[0] == EngineProgress(0, total, 0, 4, 0)
    plies = [p.plies_done for p in progress]
    assert plies == sorted(plies) and set(range(total + 1)) <= set(plies)
    assert progress[-1] == EngineProgress(total, total, 4, 4, 0)


def test_cancel_between_games_keeps_finished_ones() -> None:
    games = [make_game(str(i), walk(12, str(i)), day=i) for i in range(5)]  # no shared positions
    store = AnalysisStore(None)
    cancel = threading.Event()

    class Slow(HashEngine):  # slow enough that the cancel lands before the last game
        def analyse(
            self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
        ) -> Any:
            time.sleep(0.005)
            return super().analyse(board, limit, multipv=multipv)

    factory = Factory(Slow)

    def on_progress(p: EngineProgress) -> None:
        if p.games_done >= 1:
            cancel.set()

    with pytest.raises(FetchCancelled):
        analyze_games(
            games,
            store,
            stub_config(engines=1),
            cancel=cancel,
            progress=on_progress,
            engine_factory=factory,
        )
    assert 1 <= store.count() < 5
    assert all(e.closed for e in factory.made)


def test_engine_failures() -> None:
    class Broken(HashEngine):
        def analyse(
            self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
        ) -> Any:
            if len(board.move_stack) == 3:
                raise chess.engine.EngineTerminatedError("engine process died")
            return super().analyse(board, limit, multipv=multipv)

    factory = Factory(Broken)
    with pytest.raises(EngineError, match="died"):
        analyze_games(
            [make_game("a", SCHOLAR)], AnalysisStore(None), stub_config(), engine_factory=factory
        )
    assert all(e.closed for e in factory.made)

    def missing(path: str) -> HashEngine:
        raise FileNotFoundError(path)

    with pytest.raises(EngineError, match="cannot start"):
        analyze_games(
            [make_game("a", SCHOLAR)], AnalysisStore(None), stub_config(), engine_factory=missing
        )
    with pytest.raises(EngineError, match="no engine"):
        analyze_games([], AnalysisStore(None), EngineConfig(path="/nonexistent/stockfish"))


def test_engine_that_cannot_be_configured_is_stopped() -> None:
    """An engine that starts but refuses its options is quit, not left running."""

    class Unconfigurable(HashEngine):
        def configure(self, options: Mapping[str, Any]) -> None:
            raise chess.engine.EngineError("unsupported option")

    factory = Factory(Unconfigurable)
    with pytest.raises(EngineError, match="cannot start"):
        analyze_games(
            [make_game("a", SCHOLAR)], AnalysisStore(None), stub_config(), engine_factory=factory
        )
    assert factory.made and all(e.closed for e in factory.made)


def test_engine_settings() -> None:
    config = engine_config_from_settings(Settings())
    assert (config.path, config.depth, config.multipv) == (None, 14, 3)
    assert config.thread_budget == default_threads()
    assert config.workers == min(default_threads(), 64)  # one engine per thread
    settings = settings_with_engine_config(
        Settings(extra={"player_eval": {"players": []}}),
        EngineConfig(path="/opt/sf", engines=2, threads=8, depth=18, multipv=2),
    )
    assert engine_config_from_settings(settings) == EngineConfig("/opt/sf", 2, 8, 18, 2)
    data = settings_to_json(settings)
    assert data["engines"]["stockfish_path"] == "/opt/sf"  # type: ignore[index]
    assert data["player_eval"] == {
        "players": [],
        "download": "ask",
        "engine_count": 2,
        "engine_threads": 8,
        "engine_depth": 18,
        "engine_multipv": 2,
    }
    bad = settings_from_json(
        {
            "player_eval": {
                "engine_depth": 0,
                "engine_multipv": "3",
                "engine_threads": 4,
                "engine_path": 5,
            }
        }
    )
    assert engine_config_from_settings(bad) == EngineConfig(None, 0, 4, 14, 3)


def test_split_threads() -> None:
    assert split_threads(12, 5) == [3, 3, 2, 2, 2]
    assert split_threads(4, 4) == [1, 1, 1, 1]
    assert split_threads(7, 1) == [7]
    assert split_threads(2, 3) == [1, 1, 1]  # one each at least
    for total in range(1, 40):
        for engines in range(1, total + 1):
            shares = split_threads(total, engines)
            assert sum(shares) == total and max(shares) - min(shares) <= 1


def test_engines_and_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_pass, "available_cpus", lambda: 16)
    assert EngineConfig().thread_budget == 16 and EngineConfig().workers == 16
    assert EngineConfig(threads=3).workers == 3  # never more engines than threads
    assert EngineConfig(engines=8).workers == 8
    assert EngineConfig(engines=8, threads=6).workers == 6
    monkeypatch.setattr(engine_pass, "available_cpus", lambda: 200)
    assert EngineConfig().workers == 64  # at most `MAX_ENGINES`
    monkeypatch.setattr(engine_pass, "available_cpus", lambda: None)
    assert EngineConfig().thread_budget == 1 and EngineConfig().workers == 1
    with pytest.raises(ValueError, match="engines"):
        EngineConfig(engines=65)
    with pytest.raises(ValueError, match="threads"):
        EngineConfig(threads=257)


def test_thread_shares_go_to_the_engines_still_at_work() -> None:
    shares = ThreadShares(10, 3)
    assert [shares.share(i) for i in range(3)] == [4, 3, 3]
    shares.leave(0)
    assert [shares.share(i) for i in (1, 2)] == [5, 5]
    shares.leave(2)
    assert shares.share(1) == 10


class ThreadsEngine(HashEngine):
    """Records the `Threads` it is set to; slow enough for every engine to join in."""

    def __init__(self) -> None:
        super().__init__()
        self.threads: list[int] = []

    def configure(self, options: Mapping[str, Any]) -> None:
        self.threads.append(int(options["Threads"]))

    def analyse(
        self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
    ) -> Any:
        time.sleep(0.005)
        return super().analyse(board, limit, multipv=multipv)


def test_the_pass_uses_every_thread() -> None:
    """The engines share the budget; the one still at work takes the threads of the one that
    ran out of games."""
    games = [make_game("long", WALK), make_game("short", SCHOLAR, day=1)]
    factory = Factory(ThreadsEngine)
    analyze_games(
        games, AnalysisStore(None), stub_config(engines=2, threads=5), engine_factory=factory
    )
    engines = [e for e in factory.made if isinstance(e, ThreadsEngine)]
    assert len(engines) == 2 and all(e.threads[0] == 1 for e in engines)  # as started
    assert sorted(e.threads[1] for e in engines) == [2, 3]  # the budget split
    long_one = max(engines, key=lambda e: e.calls)
    assert long_one.threads[-1] == 5  # alone at the end: the whole budget


class SearchLog(HashEngine):
    """Records each search as (plies played, depth, multipv)."""

    def __init__(self) -> None:
        super().__init__()
        self.searches: list[tuple[int, int, int]] = []

    def analyse(
        self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int | None = None
    ) -> Any:
        self.searches.append((len(board.move_stack), limit.depth or 0, multipv or 1))
        return super().analyse(board, limit, multipv=multipv)


GOOD = {"best", "excellent", "good"}


def test_top_moves_put_the_full_depth_best_first() -> None:
    assert top_moves("e2e4", ["d2d4", "e2e4", "g1f3"], 3) == ("e2e4", "d2d4", "g1f3")
    assert top_moves("e2e4", ["d2d4", "g1f3"], 2) == ("e2e4", "d2d4")
    assert top_moves(None, ["d2d4", "g1f3"], 1) == ("d2d4",)
    assert top_moves("e2e4", [], 3) == ("e2e4",)


def test_only_weak_moves_get_candidates_from_a_shallower_multipv_search() -> None:
    game = make_game("walk", WALK)
    engine = SearchLog()
    analysis = analyze_game(engine, game, depth=24, multipv=3)
    full = [s for s in engine.searches if s[2] == 1]
    wide = [s for s in engine.searches if s[2] == 3]
    assert [s[0] for s in full] == list(range(len(WALK) + 1))  # every position once
    assert {s[1] for s in full} == {24} and {s[1] for s in wide} == {TOP_MOVES_DEPTH}
    start = engine_pass.scored_from_ply(game)
    weak = [
        ply
        for ply, p in enumerate(analysis.plies, start=1)
        if ply >= start and p.move_class not in GOOD
    ]
    assert weak and [s[0] for s in wide] == [ply - 1 for ply in weak]  # the position before
    board = chess.Board()
    for ply, (move, p) in enumerate(zip(game.moves, analysis.plies, strict=True), start=1):
        best = hash_lines(board, 1)[0]["pv"][0].uci()
        if ply in weak:
            assert p.top_uci == tuple(m["pv"][0].uci() for m in hash_lines(board, 3))
        else:
            assert p.top_uci == (best,)
        board.push(move)
    # no deeper than the full depth
    shallow = SearchLog()
    analyze_game(shallow, game, depth=10, multipv=3)
    assert {s[1] for s in shallow.searches} == {10}


def test_available_cpus_follow_the_affinity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {0, 2, 5}, raising=False)
    assert available_cpus() == 3 and default_threads() == 3
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert available_cpus() == 8


def test_positions_are_shared_between_games_and_stored() -> None:
    store = AnalysisStore(None)
    factory = Factory(SearchLog)
    games = [make_game("a", LONG), make_game("b", LONG[:8], day=1)]
    run = analyze_games(games, store, stub_config(engines=1, multipv=1), engine_factory=factory)
    searched = [s for e in factory.made if isinstance(e, SearchLog) for s in e.searches]
    assert len(searched) == len(LONG) + 1  # "b" is all "a"'s positions
    b = run.analyses[(Platform.LICHESS, "b")]
    assert b == analyze_game(HashEngine(), games[1], depth=14, multipv=1)
    boards = game_boards(games[0])
    stored = store.get_positions("HashEngine 1", 14, [b.epd() for b in boards])
    assert len(stored) == len(LONG) + 1
    # another game later: its positions come from the store, nothing is searched
    later = Factory(SearchLog)
    third = make_game("c", LONG[:10], day=2)
    run = analyze_games([third], store, stub_config(engines=1, multipv=1), engine_factory=later)
    assert all(not e.searches for e in later.made if isinstance(e, SearchLog))
    assert run.analyses[third.key] == analyze_game(HashEngine(), third, depth=14, multipv=1)


@pytest.mark.skipif(shutil.which("stockfish") is None, reason="no stockfish on PATH")
def test_real_stockfish_smoke() -> None:
    run = analyze_games(
        [make_game("a", SCHOLAR)],
        AnalysisStore(None),
        EngineConfig(engines=1, threads=2, depth=6, multipv=2),
    )
    analysis = run.analyses[(Platform.LICHESS, "a")]
    assert run.engine_id.lower().startswith("stockfish")
    assert len(analysis.evals) == len(SCHOLAR) + 1
    assert analysis.evals[-1] == 100_000  # Black is mated: White's view is mate
    assert analysis.plies[-1].move_class in {"best", "excellent"}


# --- sections ------------------------------------------------------------------------------


def test_engine_sections() -> None:
    games = [make_game("a", SCHOLAR), make_game("b", LONG, day=1, white=False)]
    criteria = ReportCriteria(ME, TimeClass.BLITZ, LastGames(10))
    run = analyze_games(games, AnalysisStore(None), stub_config(), engine_factory=Factory())
    sections = build_engine_sections(games, criteria, run.analyses)
    assert set(sections) == {
        "opening_quality",
        "forks",
        "skewers",
        "advantage",
        "mistakes_by_phase",
    }
    assert all(s["status"] == "ok" and s["n"] == 2 for s in sections.values())
    white = sections["opening_quality"]["colors"]["white"]
    assert white[0]["family"] == "Italian Game" and white[0]["games"] == 1
    assert white[0]["classes"]["book"] == 2  # book depth 4: the player's plies 1 and 3
    assert [r["piece"] for r in sections["forks"]["rows"]] == [
        "pawn",
        "knight",
        "bishop",
        "rook",
        "queen",
        "king",
    ]
    assert [r["threshold"] for r in sections["advantage"]["capitalization"]] == [1.5, 2, 3, 4]
    assert set(sections["mistakes_by_phase"]["phases"]) == {
        "opening",
        "middlegame",
        "endgame",
        "overall",
    }
    _check_report(ME, games, sections)

    # only the analysed games count
    partial = build_engine_sections(games, criteria, {games[0].key: run.analyses[games[0].key]})
    assert {s["n"] for s in partial.values()} == {1}
    empty = build_engine_sections(games, criteria, {})
    assert all(s == {"status": "insufficient", "n": 0, "min": 1} for s in empty.values())


def _check_report(player: Account, games: list[Game], sections: dict[str, Any]) -> None:
    json.dumps(sections, allow_nan=False)
    validate_report(
        {
            "schema_version": 1,
            "algorithm_version": 1,
            "meta": {
                "player": {
                    "platform": player.platform.value,
                    "id": player.platform_id,
                    "name": player.username,
                },
                "time_class": "rapid",
                "rated_only": True,
                "criteria": {"kind": "last_games", "n": 40},
                "requested_games": 40,
                "actual_games": len(games),
                "date_range": None,
                "generated_at_ms": 0,
                "utc_offset_s": 0,
                "engine": {"id": "HashEngine 1", "depth": 14, "multipv": 3, "sampled_ids": []},
                "cache_age_ms": None,
                "excluded": {},
            },
            "games": [
                {
                    "id": g.id,
                    "end_time": g.end_time,
                    "color": "white" if g.color_of(player) == chess.WHITE else "black",
                    "outcome": g.outcome_for(player).value,
                    "opp_rating": None,
                    "opening_family": None,
                }
                for g in games
            ],
            "sections": sections,
            "warnings": [],
        }
    )
