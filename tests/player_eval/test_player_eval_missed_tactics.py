"""Puzzles from a report's missed tactics (SPEC.md §13.16).

The engine is a stub whose answer is a function of the position alone (`TableEngine`: scripted
lines per EPD, else a fixed rule), so every test is deterministic. Games and analyses are
written to temporary caches; nothing touches the network or the real data folders.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from chess_trainer import chesscore
from chess_trainer.chesscore import engine as uci_engine
from chess_trainer.i18n import tr
from chess_trainer.player_eval.cache.analysis_store import (
    MATE_SCORE_CP,
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
    PlyAnalysis,
)
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.engine_pass import EngineConfig, EngineError
from chess_trainer.player_eval.http import FetchCancelled
from chess_trainer.player_eval.missed_tactics import (
    SET_NAME_PROBLEM_KEYS,
    UNAVAILABLE_KEYS,
    AnalysedGame,
    Candidate,
    ExtractedPuzzle,
    GeneratedPuzzles,
    PuzzleKind,
    PuzzleProgress,
    PuzzlesUnavailable,
    Unavailable,
    build,
    build_puzzle_set,
    default_set_name,
    find_candidates,
    generate,
    generate_from_report,
    generate_puzzles,
    lines,
    load_analysed_games,
    save_puzzle_set,
    unavailable_reason,
)
from chess_trainer.player_eval.missed_tactics.candidates import is_missed_tactic
from chess_trainer.player_eval.missed_tactics.lines import (
    ADVANTAGE_WIN,
    MATE_SLOWER_BY,
    MAX_NODES,
    MAX_USER_MOVES,
    SHALLOW_DEPTH,
    SHALLOW_UNIQUE_GAP,
    UNIQUE_WIN_GAP,
    Searcher,
    extract_puzzle,
    is_unique,
    net_gain,
)
from chess_trainer.player_eval.models import (
    Account,
    Game,
    Opening,
    Outcome,
    Platform,
    Side,
    Termination,
    TimeClass,
)
from chess_trainer.player_eval.report_schema import ReportJson
from chess_trainer.setfile import Puzzle, dumps, encode_payload, loads, normalize_board
from chess_trainer.storage import EventStore, SetLibrary, SetNameError, SetNameProblem

ENGINE_ID = "Stub 1"
DEPTH = 6
"""Below `SHALLOW_DEPTH`: one search per user move unless a test wants the shallow check."""
ACCOUNT = Account(Platform.LICHESS, "Me", "me")
DAY_MS = 86_400_000
BASE_MS = 1_760_000_000_000  # 2025-10-09

Score = int | tuple[str, int]
"""Centipawns for the side to move, or `("mate", n)` (n < 0: being mated)."""


# --- the stub engine -----------------------------------------------------------------------


def pov(board: chesscore.Board, score: Score) -> uci_engine.PovScore:
    value: uci_engine.Score = (
        uci_engine.Mate(score[1]) if isinstance(score, tuple) else uci_engine.Cp(score)
    )
    return uci_engine.PovScore(value, board.turn)


class TableEngine:
    """Lines per position (EPD → `[(uci, score), …]`, best first); any other position gets
    `default(board)`. Records every search."""

    def __init__(
        self,
        table: Mapping[str, Sequence[tuple[str, Score]]] | None = None,
        default: Callable[[chesscore.Board], list[tuple[str, Score]]] | None = None,
    ) -> None:
        self.table = dict(table or {})
        self.default = default or quiet_default
        self.calls: list[tuple[str, int, int | None, object]] = []
        self.limits: list[uci_engine.Limit] = []
        self.options: dict[str, Any] = {}
        self.closed = False

    def configure(self, options: Mapping[str, Any]) -> None:
        self.options.update(options)

    def analyse(
        self,
        board: chesscore.Board,
        limit: uci_engine.Limit,
        *,
        multipv: int,
        game: object = None,
    ) -> list[dict[str, Any]]:
        epd = board.epd()
        self.calls.append((epd, multipv, limit.depth, game))
        self.limits.append(limit)
        found = self.table.get(epd)
        rows = list(found) if found is not None else self.default(board)
        for uci, _ in rows[:multipv]:
            assert board.is_legal(chesscore.Move.from_uci(uci)), f"{uci} in {board.fen()}"
        return [
            {"pv": [chesscore.Move.from_uci(uci)], "score": pov(board, score)}
            for uci, score in rows[:multipv]
        ]

    def quit(self) -> None:
        self.closed = True


def sorted_moves(board: chesscore.Board) -> list[chesscore.Move]:
    return sorted(board.legal_moves, key=lambda m: (m.from_square, m.to_square, m.promotion or 0))


def quiet_default(board: chesscore.Board) -> list[tuple[str, Score]]:
    """Equal moves: never unique."""
    return [(m.uci(), 0) for m in sorted_moves(board)]


def forcing_default(board: chesscore.Board) -> list[tuple[str, Score]]:
    """The first quiet move far ahead of the rest: always unique, never wins material."""
    return forcing(500, -500)(board)


def forcing(best: int, rest: int) -> Callable[[chesscore.Board], list[tuple[str, Score]]]:
    """Like `forcing_default`, the first quiet move at `best`, the others at `rest`."""

    def default(board: chesscore.Board) -> list[tuple[str, Score]]:
        moves = sorted(sorted_moves(board), key=board.is_capture)
        return [(m.uci(), best if i == 0 else rest) for i, m in enumerate(moves)]

    return default


def epd_after(fen: str, *ucis: str) -> str:
    board = chesscore.Board(fen)
    for uci in ucis:
        board.push_uci(uci)
    return board.epd()


class Factory:
    def __init__(self, make: Callable[[], TableEngine]) -> None:
        self.make = make
        self.engines: list[TableEngine] = []

    def __call__(self, path: str) -> TableEngine:
        engine = self.make()
        self.engines.append(engine)
        return engine


def candidate(
    fen: str, setup: str, *, game_id: str = "g1", ply: int = 10, played: str = "0000"
) -> Candidate:
    board = chesscore.Board(fen)
    move = chesscore.Move.from_uci(setup)
    return Candidate(make_game(game_id, []), ply, board, move, "", chesscore.Move.from_uci(played))


def extract(engine: TableEngine, cand: Candidate, depth: int = DEPTH) -> ExtractedPuzzle | None:
    found = extract_puzzle(Searcher(engine, depth), cand)
    if found is not None:
        assert len(found.puzzle.solution) % 2 == 1  # ends on a user move
    return found


def ucis(found: ExtractedPuzzle | None) -> list[str]:
    assert found is not None
    return [m.uci() for m in found.puzzle.solution]


# --- games, analyses and reports -----------------------------------------------------------


def make_game(game_id: str, moves: Sequence[str], *, day: int = 0, white: bool = True) -> Game:
    board = chesscore.Board()
    played = []
    for uci in moves:
        move = chesscore.Move.from_uci(uci)
        assert board.is_legal(move), uci
        board.push(move)
        played.append(move)
    me, other = Side("Me", 1500, ""), Side("Rival", 1500, "")
    return Game(
        id=game_id,
        platform=Platform.LICHESS,
        white=me if white else other,
        black=other if white else me,
        outcome=Outcome.WIN,
        termination=Termination.RESIGNATION,
        time_class=TimeClass.BLITZ,
        time_control="180+2",
        rated=True,
        end_time=BASE_MS + day * DAY_MS,
        opening=Opening("", "", 0),
        moves=tuple(played),
        clocks=(),
    )


GAME_MOVES = ["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6", "d2d3", "f8c5", "c2c3", "d7d6"]
"""Ten plies; the user's moves (White) are plies 1, 3, 5, 7, 9."""


def analysis(
    game: Game, errors: Mapping[int, tuple[str, int, int, str]] | None = None
) -> GameAnalysis:
    """Every move `best` at eval 0 (its best move the move played), except `errors`: ply →
    (class, eval before, eval after, best move)."""
    errors = errors or {}
    evals = [0] * (len(game.moves) + 1)
    plies = []
    for index, move in enumerate(game.moves):
        ply = index + 1
        if ply in errors:
            move_class, before, after, best = errors[ply]
            evals[index], evals[ply] = before, after
            plies.append(PlyAnalysis(move_class, 0.2, (best,)))
        else:
            plies.append(PlyAnalysis("best", 0.0, (move.uci(),)))
    return GameAnalysis(tuple(evals), tuple(plies))


WIN = 600
"""A winning eval (win% ≈ 90 for the side ahead: band "winning")."""
MISTAKE = ("mistake", WIN, 0, "a2a3")
"""A user (White) mistake that threw a win away, the engine preferring a2a3."""


def report_json(
    games: Sequence[Game],
    *,
    engine: bool = True,
    sampled: Sequence[str] = (),
    generated_at_ms: int = BASE_MS,
    utc_offset_s: int = 0,
) -> ReportJson:
    return cast(
        ReportJson,
        {
            "schema_version": 1,
            "algorithm_version": 2,
            "meta": {
                "player": {"platform": "lichess", "id": "me", "name": "Me"},
                "time_class": "blitz",
                "rated_only": True,
                "criteria": {"kind": "last_games", "n": 10},
                "requested_games": 10,
                "actual_games": len(games),
                "date_range": None,
                "generated_at_ms": generated_at_ms,
                "utc_offset_s": utc_offset_s,
                "engine": (
                    {"id": ENGINE_ID, "depth": DEPTH, "multipv": 3, "sampled_ids": list(sampled)}
                    if engine
                    else None
                ),
                "cache_age_ms": None,
                "excluded": {},
            },
            "games": [
                {
                    "id": g.id,
                    "end_time": g.end_time,
                    "color": "white" if g.white.name == "Me" else "black",
                    "outcome": "win",
                    "opp_rating": 1500,
                    "opening_family": None,
                }
                for g in games
            ],
            "sections": {},
            "warnings": [],
        },
    )


@pytest.fixture
def caches(tmp_path: Path) -> tuple[GameStore, AnalysisStore]:
    return GameStore(tmp_path / "games"), AnalysisStore(tmp_path / "analysis.sqlite3")


def store_games(
    caches: tuple[GameStore, AnalysisStore],
    games: Sequence[Game],
    analyses: Mapping[str, GameAnalysis],
) -> None:
    game_store, analysis_store = caches
    game_store.record_fetch(ACCOUNT, games, from_ms=BASE_MS - DAY_MS, to_ms=BASE_MS + 40 * DAY_MS)
    setting = EngineSetting(ENGINE_ID, DEPTH, 3)
    for game_id, value in analyses.items():
        analysis_store.put(Platform.LICHESS, game_id, setting, value)


def engine_config(tmp_path: Path, engines: int = 1) -> EngineConfig:
    path = tmp_path / "stockfish"
    path.write_text("stub", encoding="utf-8")
    return EngineConfig(str(path), engines=engines, threads=engines, depth=DEPTH)


# --- step 2: candidates --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("move_class", "before", "after", "color", "expected"),
    [
        ("mistake", WIN, 0, chesscore.WHITE, True),  # winning → equal
        ("blunder", 0, -WIN, chesscore.WHITE, True),  # equal → losing
        ("blunder", -WIN, -MATE_SCORE_CP + 3, chesscore.WHITE, True),  # losing → mated
        ("mistake", -WIN, WIN, chesscore.BLACK, True),  # Black: winning → losing
        ("mistake", 200, -100, chesscore.WHITE, False),  # equal both times
        ("blunder", -WIN, -2 * WIN, chesscore.WHITE, False),  # losing both times
        ("inaccuracy", 200, -50, chesscore.WHITE, False),  # equal both times
        ("inaccuracy", 400, 100, chesscore.WHITE, True),  # winning → equal
        ("good", WIN, 0, chesscore.WHITE, False),
        ("best", WIN, 0, chesscore.WHITE, False),
        # far ahead after the move anyway: only a quick mate is worth it
        ("blunder", MATE_SCORE_CP - 3, 1500, chesscore.WHITE, True),
        ("blunder", MATE_SCORE_CP - 5, 1500, chesscore.WHITE, True),
        ("blunder", MATE_SCORE_CP - 6, 1500, chesscore.WHITE, False),
        ("blunder", -(MATE_SCORE_CP - 6), -1500, chesscore.BLACK, False),
        ("inaccuracy", MATE_SCORE_CP - 9, 400, chesscore.WHITE, True),  # mate missed, still ahead
    ],
)
def test_missed_tactic_rules(
    move_class: str, before: int, after: int, color: chesscore.Color, expected: bool
) -> None:
    assert is_missed_tactic(move_class, before, after, color) is expected


def test_candidates_are_the_users_missed_tactics() -> None:
    game = make_game("g1", GAME_MOVES)
    errors = {
        1: MISTAKE,  # the first move has no setup move
        4: ("blunder", 0, WIN, "d7d5"),  # the opponent's
        5: MISTAKE,
        7: ("inaccuracy", 200, -50, "a2a3"),  # no outcome lost
        9: ("mistake", WIN, 0, "c2c3"),  # the move played was the best
    }
    found = find_candidates([AnalysedGame(game, chesscore.WHITE, analysis(game, errors))])
    assert [(c.ply, c.best_uci, c.setup_move.uci()) for c in found] == [(5, "a2a3", "b8c6")]
    before_setup = chesscore.Board()
    for uci in GAME_MOVES[:3]:
        before_setup.push_uci(uci)
    assert found[0].position.epd() == before_setup.epd()
    assert found[0].color == chesscore.WHITE
    assert found[0].puzzle_board().turn == chesscore.WHITE


def test_candidates_of_black() -> None:
    game = make_game("g1", GAME_MOVES, white=False)
    errors = {4: ("mistake", -WIN, 0, "a7a6"), 5: MISTAKE}
    found = find_candidates([AnalysedGame(game, chesscore.BLACK, analysis(game, errors))])
    assert [c.ply for c in found] == [4]
    assert found[0].color == chesscore.BLACK


def test_a_shot_missed_on_consecutive_moves_counts_once() -> None:
    game = make_game("g1", GAME_MOVES)
    again = {3: MISTAKE, 5: MISTAKE, 7: MISTAKE}
    found = find_candidates([AnalysedGame(game, chesscore.WHITE, analysis(game, again))])
    assert [c.ply for c in found] == [3]
    other = {3: MISTAKE, 5: ("mistake", WIN, 0, "h2h3"), 7: MISTAKE}
    found = find_candidates([AnalysedGame(game, chesscore.WHITE, analysis(game, other))])
    assert [c.ply for c in found] == [3, 5, 7]
    gap = {3: MISTAKE, 7: MISTAKE}  # not consecutive: missed again later
    found = find_candidates([AnalysedGame(game, chesscore.WHITE, analysis(game, gap))])
    assert [c.ply for c in found] == [3, 7]


def test_a_position_counts_once_in_the_report() -> None:
    first = make_game("g1", GAME_MOVES)
    second = make_game("g2", GAME_MOVES, day=1)
    errors = {5: MISTAKE}
    games = [
        AnalysedGame(first, chesscore.WHITE, analysis(first, errors)),
        AnalysedGame(second, chesscore.WHITE, analysis(second, errors | {9: MISTAKE})),
    ]
    found = find_candidates(games)
    assert [(c.game.id, c.ply) for c in found] == [("g1", 5), ("g2", 9)]


def test_load_analysed_games(caches: tuple[GameStore, AnalysisStore]) -> None:
    white = make_game("g1", GAME_MOVES, day=2)
    black = make_game("g2", GAME_MOVES, day=1, white=False)
    missing = make_game("g3", GAME_MOVES, day=3)  # no analysis
    short = make_game("g4", GAME_MOVES, day=4)  # an analysis of another length
    store_games(
        caches,
        [white, black, missing, short],
        {"g1": analysis(white), "g2": analysis(black), "g4": analysis(make_game("x", ["e2e4"]))},
    )
    games = [white, black, missing, short, make_game("g5", GAME_MOVES, day=5)]  # g5: not cached
    loaded = load_analysed_games(report_json(games), *caches)
    assert [(a.game.id, a.color) for a in loaded] == [
        ("g2", chesscore.BLACK),
        ("g1", chesscore.WHITE),
    ]
    sampled = load_analysed_games(report_json(games, sampled=["g1", "g3"]), *caches)
    assert [a.game.id for a in sampled] == ["g1"]
    assert load_analysed_games(report_json(games, engine=False), *caches) == ()


# --- step 3: lines -------------------------------------------------------------------------

MATE_IN_2 = "1k6/8/2K5/8/8/8/8/7R b - - 0 1"
"""Black plays Kb8-a8 (the setup); then 1. Kb6 Kb8 2. Rh8#."""
MATE_START = epd_after(MATE_IN_2, "b8a8")
MATE_SECOND = epd_after(MATE_IN_2, "b8a8", "c6b6", "a8b8")


def mate_table(second: Score = 900) -> dict[str, list[tuple[str, Score]]]:
    return {
        MATE_START: [("c6b6", ("mate", 2)), ("h1h7", second)],
        MATE_SECOND: [("h1h8", ("mate", 1)), ("b6c6", 900)],
    }


def test_a_mate_line() -> None:
    engine = TableEngine(mate_table())
    found = extract(engine, candidate(MATE_IN_2, "b8a8"))
    assert ucis(found) == ["c6b6", "a8b8", "h1h8"]
    assert found is not None and found.kind is PuzzleKind.MATE
    assert found.puzzle.setup_move == chesscore.Move.from_uci("b8a8")
    assert found.puzzle.position.epd() == chesscore.Board(MATE_IN_2).epd()
    # user moves at multipv 2, the opponent's reply at multipv 1, all to the report's depth
    assert [(multipv, depth) for _, multipv, depth, _ in engine.calls] == [
        (2, DEPTH),
        (1, DEPTH),
        (2, DEPTH),
    ]


@pytest.mark.parametrize(
    ("second", "unique"),
    [
        (900, True),
        (("mate", 2), False),
        (("mate", 2 + MATE_SLOWER_BY - 1), False),
        (("mate", 2 + MATE_SLOWER_BY), True),
    ],
)
def test_a_mate_must_be_the_fastest(second: Score, unique: bool) -> None:
    found = extract(TableEngine(mate_table(second)), candidate(MATE_IN_2, "b8a8"))
    assert (found is not None) is unique


def test_a_later_user_move_must_be_unique_too() -> None:
    # 1. Kb6 is forced and keeps a 59% game (+200, the rest 37%); then two equal moves
    table: dict[str, list[tuple[str, Score]]] = {
        MATE_START: [("c6b6", 200), ("h1h7", -150)],
        MATE_SECOND: [("h1h8", 200), ("h1h7", 200)],
    }
    assert extract(TableEngine(table), candidate(MATE_IN_2, "b8a8")) is None


def test_an_advantage_kept_ends_on_the_last_forced_move() -> None:
    # two mates in one after 1. Kb6 Kb8: the forced part is over, the user still mates
    table = mate_table()
    table[MATE_SECOND] = [("h1h8", ("mate", 1)), ("h1h7", ("mate", 1))]
    found = extract(TableEngine(table), candidate(MATE_IN_2, "b8a8"))
    assert ucis(found) == ["c6b6"]
    assert found is not None and found.kind is PuzzleKind.ADVANTAGE
    # winning (+500, about 86%) is enough; equal (+100) is not
    for score, kept in ((500, True), (100, False)):
        table[MATE_SECOND] = [("h1h8", score), ("h1h7", score)]
        table[MATE_START] = [("c6b6", 500), ("h1h7", -500)]
        assert (extract(TableEngine(table), candidate(MATE_IN_2, "b8a8")) is not None) is kept
    assert ADVANTAGE_WIN == 70.0


@pytest.mark.parametrize(
    ("best", "second", "unique"),
    [
        (300, 250, False),
        (0, -250, False),  # 50% vs 28%: within UNIQUE_WIN_GAP
        (0, -500, True),
        (300, -300, True),
        (("mate", 3), 2000, True),
        (-100, -900, True),
    ],
)
def test_uniqueness(best: Score, second: Score, unique: bool) -> None:
    board = chesscore.Board()

    def line(score: Score) -> lines.SearchLine:
        info = pov(board, score).relative.score(mate_score=MATE_SCORE_CP)
        assert info is not None
        return lines.SearchLine(chesscore.Move.null(), info)

    assert is_unique([line(best), line(second)]) is unique
    assert is_unique([line(best)])
    assert UNIQUE_WIN_GAP == 25.0
    # the shallow check's looser gap: 50% vs 32% passes it, 50% vs 37% does not
    assert is_unique([line(0), line(-200)], SHALLOW_UNIQUE_GAP)
    assert not is_unique([line(0), line(-200)])
    assert not is_unique([line(0), line(-150)], SHALLOW_UNIQUE_GAP)


def test_the_shallow_check_comes_first() -> None:
    depth = SHALLOW_DEPTH + 4
    shallow_says_no = TableEngine(mate_table(("mate", 2)))
    assert extract(shallow_says_no, candidate(MATE_IN_2, "b8a8"), depth) is None
    assert [(m, d) for _, m, d, _ in shallow_says_no.calls] == [(2, SHALLOW_DEPTH)]

    engine = TableEngine(mate_table())
    assert ucis(extract(engine, candidate(MATE_IN_2, "b8a8"), depth))[-1] == "h1h8"
    assert [(m, d) for _, m, d, _ in engine.calls] == [
        (2, SHALLOW_DEPTH),
        (2, depth),
        (1, depth),
        (2, depth),
    ]
    assert {limit.nodes for limit in engine.limits} == {MAX_NODES}


def test_the_shallow_check_is_looser() -> None:
    # at the shallow depth 1. Kb6 is only 18 points ahead (enough for it); at full depth it mates
    depth = SHALLOW_DEPTH + 4

    class Deeper(TableEngine):
        def analyse(
            self,
            board: chesscore.Board,
            limit: uci_engine.Limit,
            *,
            multipv: int,
            game: object = None,
        ) -> list[dict[str, Any]]:
            if limit.depth == SHALLOW_DEPTH:
                self.table[MATE_START] = [("c6b6", 0), ("h1h7", -200)]
            else:
                self.table[MATE_START] = mate_table()[MATE_START]
            return super().analyse(board, limit, multipv=multipv, game=game)

    engine = Deeper(mate_table())
    assert ucis(extract(engine, candidate(MATE_IN_2, "b8a8"), depth))[-1] == "h1h8"


LOOSE_QUEEN = "6k1/5ppp/8/8/8/8/1q3PPP/3R2K1 b - - 0 1"
"""Black plays Qb2-b1?? and White takes the loose queen."""


def test_a_material_line() -> None:
    engine = TableEngine({epd_after(LOOSE_QUEEN, "b2b1"): [("d1b1", 900), ("g1h1", -900)]})
    found = extract(engine, candidate(LOOSE_QUEEN, "b2b1"))
    assert ucis(found) == ["d1b1"]  # a plain capture of a loose piece stays
    assert found is not None and found.kind is PuzzleKind.MATERIAL


def test_a_single_recapture_is_no_puzzle() -> None:
    loose = "6k1/6pp/8/8/8/8/1r3PPP/5RK1 b - - 0 1"  # ...Rb1?? Rxb1: a loose rook, kept
    engine = TableEngine({epd_after(loose, "b2b1"): [("f1b1", 500), ("h2h3", -900)]})
    assert ucis(extract(engine, candidate(loose, "b2b1"))) == ["f1b1"]
    # ...Rxc1+?? Rxc1 wins the exchange (+2 since before the setup move), but only takes back
    trade = "2r3k1/6pp/8/8/8/8/6PP/R1B3K1 b - - 0 1"
    engine = TableEngine({epd_after(trade, "c8c1"): [("a1c1", 500), ("g1f2", -900)]})
    assert extract(engine, candidate(trade, "c8c1", played="g1f2")) is None
    assert len(engine.calls) == 1  # resolved on material at once, then refused
    # ...but when the user took back with the wrong piece (Qxc1), the right one is the point
    two = "2r3k1/6pp/8/8/8/8/3Q2PP/R1B3K1 b - - 0 1"
    table = {epd_after(two, "c8c1"): [("a1c1", 500), ("d2c1", 0)]}
    found = extract(TableEngine(table), candidate(two, "c8c1", played="d2c1"))
    assert ucis(found) == ["a1c1"]
    assert found is not None and found.kind is PuzzleKind.MATERIAL
    assert extract(TableEngine(table), candidate(two, "c8c1", played="g1f2")) is None


def test_net_gain_counts_the_immediate_recapture() -> None:
    start = chesscore.Board("4k3/8/2p5/3n4/8/8/8/3RK3 w - - 0 1")
    takes_defended = start.copy()
    takes_defended.push_uci("d1d5")  # RxN, then cxd5
    assert net_gain(start, takes_defended, chesscore.WHITE) == 3 - 5
    loose = chesscore.Board("4k3/8/8/3n4/8/8/8/3RK3 w - - 0 1")
    takes_loose = loose.copy()
    takes_loose.push_uci("d1d5")
    assert net_gain(loose, takes_loose, chesscore.WHITE) == 3


def test_only_one_legal_move_is_no_puzzle() -> None:
    engine = TableEngine()
    cand = candidate("7k/8/8/8/8/8/r7/K7 b - - 0 1", "a2b2")  # ...Rb2: Kxb2 is forced
    assert cand.puzzle_board().legal_moves.count() == 1
    assert extract(engine, cand) is None
    assert engine.calls == []


def test_an_unresolved_line_is_dropped() -> None:
    # unique quiet moves forever at 68% (the rest 37%): no mate, no material, not defending,
    # not winning
    engine = TableEngine(default=forcing(200, -150))
    assert extract(engine, candidate("7k/8/8/8/8/8/R7/K7 b - - 0 1", "h8g8")) is None
    assert [multipv for _, multipv, _, _ in engine.calls] == [2, 1] * MAX_USER_MOVES


def test_an_unresolved_line_that_stays_winning_is_kept() -> None:
    engine = TableEngine(default=forcing_default)  # 86% throughout
    found = extract(engine, candidate("7k/8/8/8/8/8/R7/K7 b - - 0 1", "h8g8"))
    assert found is not None and found.kind is PuzzleKind.ADVANTAGE
    assert len(found.puzzle.solution) == 2 * MAX_USER_MOVES - 1
    assert [multipv for _, multipv, _, _ in engine.calls] == [2, 1] * MAX_USER_MOVES


def test_a_defence_that_holds() -> None:
    fen = "7k/8/8/8/8/8/r7/2K4R b - - 0 1"
    start = epd_after(fen, "h8g8")
    # only Rh2 holds; then the defence is no longer forced (two equal moves)
    after = epd_after(fen, "h8g8", "h1h2", "a2a8")
    engine = TableEngine(
        {start: [("h1h2", 0), ("c1b1", -700)], after: [("h2h3", 0), ("h2h4", 0)]},
        default=lambda board: [(sorted_moves(board)[0].uci(), 0)],
    )
    engine.table[epd_after(fen, "h8g8", "h1h2")] = [("a2a8", 0)]
    found = extract(engine, candidate(fen, "h8g8"))
    assert ucis(found) == ["h1h2"]
    assert found is not None and found.kind is PuzzleKind.DEFENCE


def test_a_defence_by_a_drawn_position() -> None:
    fen = "7k/8/8/3N4/4p3/8/8/K7 b - - 0 1"  # ...e3, Nxe3: a lone knight cannot mate
    start = epd_after(fen, "e4e3")
    defending = TableEngine({start: [("d5e3", 0), ("a1b1", -800)]})
    found = extract(defending, candidate(fen, "e4e3"))
    assert ucis(found) == ["d5e3"]
    assert found is not None and found.kind is PuzzleKind.DEFENCE
    attacking = TableEngine({start: [("d5e3", 400), ("a1b1", -800)]})
    assert extract(attacking, candidate(fen, "e4e3")) is None  # a draw is no attack


def test_a_fresh_game_per_candidate() -> None:
    engine = TableEngine(mate_table())
    searcher = Searcher(engine, DEPTH)
    extract_puzzle(searcher, candidate(MATE_IN_2, "b8a8"))
    extract_puzzle(searcher, candidate(MATE_IN_2, "b8a8"))
    games = [game for _, _, _, game in engine.calls]
    assert len(games) == 6
    assert games[0] is games[1] is games[2]
    assert games[3] is games[4] is games[5]
    assert games[0] is not games[3]


def test_cancel_stops_before_the_next_search() -> None:
    cancel = threading.Event()
    cancel.set()
    engine = TableEngine(mate_table())
    with pytest.raises(FetchCancelled):
        extract_puzzle(Searcher(engine, DEPTH, cancel), candidate(MATE_IN_2, "b8a8"))
    assert engine.calls == []


# --- the whole run -------------------------------------------------------------------------


MATE_GAME = ["e2e4", "e7e5", "f1c4", "b8c6", "d1h5", "g8f6"]
"""After 3...Nf6?? White missed 4. Qxf7# (played something else)."""


def mate_game(game_id: str, day: int, last: str = "h2h3") -> tuple[Game, GameAnalysis]:
    game = make_game(game_id, [*MATE_GAME, last], day=day)
    return game, analysis(game, {7: ("blunder", MATE_SCORE_CP - 1, 0, "h5f7")})


def mate_engine() -> TableEngine:
    start = epd_after(chesscore.STARTING_FEN, *MATE_GAME)
    return TableEngine({start: [("h5f7", ("mate", 1)), ("h5e5", 300)]})


def test_generate_puzzles(tmp_path: Path) -> None:
    later, later_analysis = mate_game("late", 3)
    early = make_game("early", GAME_MOVES, day=1)
    analysed = [
        AnalysedGame(later, chesscore.WHITE, later_analysis),
        AnalysedGame(early, chesscore.WHITE, analysis(early, {5: MISTAKE})),
    ]
    seen: list[PuzzleProgress] = []
    factory = Factory(mate_engine)
    result = generate_puzzles(
        analysed,
        engine_config(tmp_path),
        depth=DEPTH,
        progress=seen.append,
        engine_factory=factory,
    )
    assert (result.games, result.candidates) == (2, 2)
    assert [p.puzzle.solution for p in result.puzzles] == [(chesscore.Move.from_uci("h5f7"),)]
    assert seen[0] == PuzzleProgress(0, 2, 0)
    assert seen[-1] == PuzzleProgress(2, 2, 1)
    assert len(factory.engines) == 1
    assert factory.engines[0].options == {"Threads": 1, "Hash": lines.HASH_MB}
    assert factory.engines[0].closed


def missed_mates(
    game_id: str, day: int, waits: Sequence[str], prefix: Sequence[str] = ()
) -> tuple[AnalysedGame, dict[str, list[tuple[str, Score]]]]:
    """A game where White misses Qxf7# in several positions, never on consecutive moves:
    after `prefix` and `MATE_GAME`, `waits` holds White's missing move, Black's reply, White's
    next (no error) and Black's, for each miss but the last, then the last missing move. Also
    the stub engine's lines for those positions."""
    moves = [*prefix, *MATE_GAME]
    errors = {}
    table: dict[str, list[tuple[str, Score]]] = {}
    for start in range(0, len(waits), 4):
        table[epd_after(chesscore.STARTING_FEN, *moves)] = [("h5f7", ("mate", 1)), ("h5e5", 300)]
        errors[len(moves) + 1] = ("blunder", MATE_SCORE_CP - 1, 0, "h5f7")
        moves += waits[start : start + 4]
    game = make_game(game_id, moves, day=day)
    return AnalysedGame(game, chesscore.WHITE, analysis(game, errors)), table


THREE_MISSES = ["h2h3", "a7a6", "g2g3", "h7h6", "c2c3", "a6a5", "b2b3", "b7b6", "a2a4"]
"""Misses at plies 7, 11 and 15."""


def test_puzzles_are_chronological_and_capped_per_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(generate, "MAX_PUZZLES_PER_GAME", 2)
    late, late_table = missed_mates(
        "b", 2, ["h2h3", "a7a6", "g2g3", "a6a5", "a2a4"], prefix=["b1c3", "h7h6"]
    )
    early, early_table = missed_mates("a", 1, THREE_MISSES)
    table = late_table | early_table
    for engines in (1, 3):
        seen: list[PuzzleProgress] = []
        result = generate_puzzles(
            [late, early],
            engine_config(tmp_path, engines),
            depth=DEPTH,
            progress=seen.append,
            engine_factory=Factory(lambda: TableEngine(table)),
        )
        assert [(p.candidate.game.id, p.candidate.ply) for p in result.puzzles] == [
            ("a", 7),
            ("a", 11),
            ("b", 9),
            ("b", 13),
        ]
        assert (result.games, result.candidates) == (2, 5)
        assert seen[-1] == PuzzleProgress(5, 5, 4)


def test_no_candidates_starts_no_engine(tmp_path: Path) -> None:
    game = make_game("g1", GAME_MOVES)
    factory = Factory(TableEngine)
    result = generate_puzzles(
        [AnalysedGame(game, chesscore.WHITE, analysis(game))],
        engine_config(tmp_path),
        depth=DEPTH,
        engine_factory=factory,
    )
    assert result == GeneratedPuzzles((), 1, 0)
    assert factory.engines == []


def test_cancel_closes_every_engine(tmp_path: Path) -> None:
    cancel = threading.Event()
    game, table = missed_mates("g1", 1, THREE_MISSES)
    factory = Factory(lambda: TableEngine(table))

    def on_progress(progress: PuzzleProgress) -> None:
        if progress.checked >= 1:
            cancel.set()

    with pytest.raises(FetchCancelled):
        generate_puzzles(
            [game],
            engine_config(tmp_path, 2),
            depth=DEPTH,
            cancel=cancel,
            progress=on_progress,
            engine_factory=factory,
        )
    assert factory.engines and all(e.closed for e in factory.engines)


def test_engine_failure(tmp_path: Path) -> None:
    class Broken(TableEngine):
        def analyse(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise uci_engine.EngineTerminatedError("gone")

    factory = Factory(Broken)
    with pytest.raises(EngineError):
        generate_puzzles(
            [missed_mates("g1", 1, THREE_MISSES[:5])[0]],
            engine_config(tmp_path, 2),
            depth=DEPTH,
            engine_factory=factory,
        )
    assert factory.engines and all(e.closed for e in factory.engines)

    def cannot_start(path: str) -> TableEngine:
        raise OSError("no such file")

    with pytest.raises(EngineError):
        generate_puzzles(
            [missed_mates("g1", 1, THREE_MISSES[:1])[0]],
            engine_config(tmp_path),
            depth=DEPTH,
            engine_factory=cannot_start,
        )


def test_preconditions(tmp_path: Path, caches: tuple[GameStore, AnalysisStore]) -> None:
    game, game_analysis = mate_game("g1", 1)
    config = engine_config(tmp_path)
    no_engine = EngineConfig(str(tmp_path / "missing"))
    assert unavailable_reason(report_json([game], engine=False), config) is (
        Unavailable.NO_ENGINE_ANALYSIS
    )
    assert unavailable_reason(report_json([game]), no_engine) is Unavailable.NO_ENGINE
    assert unavailable_reason(report_json([game]), config) is None
    for reason in Unavailable:
        assert tr(UNAVAILABLE_KEYS[reason]) != UNAVAILABLE_KEYS[reason]

    with pytest.raises(PuzzlesUnavailable) as caught:
        generate_from_report(report_json([game]), *caches, no_engine)
    assert caught.value.reason is Unavailable.NO_ENGINE
    with pytest.raises(PuzzlesUnavailable) as caught:
        generate_from_report(
            report_json([game]), *caches, config, engine_factory=Factory(mate_engine)
        )
    assert caught.value.reason is Unavailable.NO_ANALYSED_GAMES

    store_games(caches, [game], {"g1": game_analysis})
    result = generate_from_report(
        report_json([game]), *caches, config, engine_factory=Factory(mate_engine)
    )
    assert (result.games, len(result.puzzles)) == (1, 1)


# --- steps 4 and 5: the set ----------------------------------------------------------------


def generated(count: int) -> GeneratedPuzzles:
    game, _ = mate_game("g1", 1)
    board = chesscore.Board()
    for uci in MATE_GAME[:-1]:
        board.push_uci(uci)
    move = chesscore.Move.from_uci(MATE_GAME[-1])
    cand = Candidate(game, 7, board, move, "h5f7", game.moves[6])
    puzzle = Puzzle(normalize_board(board), cand.setup_move, (chesscore.Move.from_uci("h5f7"),))
    return GeneratedPuzzles(
        tuple(ExtractedPuzzle(cand, puzzle, PuzzleKind.MATE) for _ in range(count)), 1, count
    )


def test_build_puzzle_set() -> None:
    set_id = uuid.uuid4()
    report_id = uuid.uuid4()
    pset = build_puzzle_set(generated(45).puzzles, "Mine", set_id=set_id, report_id=report_id)
    assert (pset.set_id, pset.name, pset.tiers) == (set_id, "Mine", ("Missed tactics",))
    assert [(s.label, s.tier_index, s.count) for s in pset.sections] == [
        ("Missed tactics 1", 0, 20),
        ("Missed tactics 2", 0, 20),
        ("Missed tactics 3", 0, 5),
    ]
    assert pset.metadata == {"source": f"{build.SOURCE_PREFIX}{report_id}"}
    assert all(p.rating is None and p.themes == () for p in pset.puzzles)
    # deterministic: the same puzzles give the same bytes, and they read back
    again = build_puzzle_set(generated(45).puzzles, "Mine", set_id=set_id, report_id=report_id)
    assert encode_payload(again) == encode_payload(pset)
    back = loads(dumps(pset))
    assert back.puzzles == pset.puzzles
    assert (back.sections, back.metadata, back.version_minor) == (pset.sections, pset.metadata, 0)
    with pytest.raises(ValueError):
        build_puzzle_set((), "Empty", set_id=set_id)


@pytest.mark.parametrize(
    ("generated_at_ms", "utc_offset_s", "time_class", "name"),
    [
        (1_760_832_000_000, 0, "blitz", "19 Oct Blitz Puzzles"),  # 2025-10-19 00:00 UTC
        (1_760_832_000_000, -3600, "rapid", "18 Oct Rapid Puzzles"),
        (1_760_918_399_000, 3600, "bullet", "20 Oct Bullet Puzzles"),
    ],
)
def test_default_set_name(
    generated_at_ms: int, utc_offset_s: int, time_class: str, name: str
) -> None:
    report = report_json([], generated_at_ms=generated_at_ms, utc_offset_s=utc_offset_s)
    report["meta"]["time_class"] = time_class
    assert default_set_name(report) == name


@pytest.fixture
def library(tmp_path: Path, store: EventStore) -> SetLibrary:
    return SetLibrary(tmp_path / "sets", store, bundled=None)


def test_save_puzzle_set(library: SetLibrary, tmp_path: Path) -> None:
    result = generated(3)
    entry = save_puzzle_set(library, result, "  ", default_name="19 Oct Blitz Puzzles")
    assert entry.path == tmp_path / "sets" / "19 Oct Blitz Puzzles.wpset"
    assert entry.name == "19 Oct Blitz Puzzles"
    assert entry.path is not None
    read = loads(entry.path.read_bytes())
    assert read.name == "19 Oct Blitz Puzzles"
    assert read.puzzles == tuple(p.puzzle for p in result.puzzles)

    again = save_puzzle_set(library, result, "19 oct blitz puzzles.WPSET", default_name="x")
    assert again.path == tmp_path / "sets" / "19 oct blitz puzzles (2).wpset"
    assert again.name == "19 oct blitz puzzles (2)"
    assert again.set_id != entry.set_id
    assert {e.name for e in library.scan().sets} == {
        "19 Oct Blitz Puzzles",
        "19 oct blitz puzzles (2)",
    }


def test_save_refuses_a_bad_name(library: SetLibrary, tmp_path: Path) -> None:
    with pytest.raises(SetNameError) as caught:
        save_puzzle_set(library, generated(1), "AUX", default_name="x")
    assert caught.value.problem is SetNameProblem.RESERVED
    assert not (tmp_path / "sets").exists() or not any((tmp_path / "sets").iterdir())
    for problem in SetNameProblem:
        assert tr(SET_NAME_PROBLEM_KEYS[problem], max=100) != SET_NAME_PROBLEM_KEYS[problem]
    with pytest.raises(ValueError):
        save_puzzle_set(library, generated(0), "Fine", default_name="x")
