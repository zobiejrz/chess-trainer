"""Missed tactics, step 1 and 2: a report's analysed games and the user's moves worth a
puzzle, from the caches alone (no engine). SPEC.md §13.16.

A candidate is a user move the engine pass (§13.10) found weak where the best move would
have changed the outcome: the user's outcome band (`move_review.outcome_band`: being mated,
losing, equal, winning, mating) after the best move is better than after the move played.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.player_eval.cache.analysis_store import (
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
)
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.engine_pass import analysis_fits
from chess_trainer.player_eval.live_eval import mate_in
from chess_trainer.player_eval.models import Account, Game, Platform, TimeClass
from chess_trainer.player_eval.move_review import mover_win_percent, outcome_band
from chess_trainer.player_eval.report_schema import ReportJson
from chess_trainer.player_eval.stats.move_quality import BLUNDER, INACCURACY, MISTAKE

FAR_AHEAD_WIN = 90.0
"""The user's win% after the move played above which a missed shot is no puzzle (they won
anyway)..."""
FAR_AHEAD_MATE = 5
"""...unless the best move mated in at most this many moves."""


@dataclass(frozen=True, slots=True)
class AnalysedGame:
    """One of the report's games with its cached analysis, and the user's colour in it."""

    game: Game
    color: chesscore.Color
    analysis: GameAnalysis


@dataclass(frozen=True, slots=True)
class Candidate:
    """A user move that missed a tactic: the puzzle starts before the opponent's move that
    preceded it."""

    game: Game
    ply: int
    """The user's move, 1-based; the opponent's setup move is ply `ply - 1`."""
    position: chesscore.Board
    """The position before the setup move (owned by this candidate; do not mutate)."""
    setup_move: chesscore.Move
    best_uci: str
    """The engine pass's best move for the user (the first move it expects)."""
    played: chesscore.Move
    """The user's move in the game (ply `ply`), which missed it."""

    @property
    def color(self) -> chesscore.Color:
        """The user's colour: the side to move after the setup move."""
        return not self.position.turn

    def puzzle_board(self) -> chesscore.Board:
        """A fresh board at the position after the setup move (the user to move)."""
        board = self.position.copy(stack=False)
        board.push(self.setup_move)
        return board


def report_account(report: ReportJson) -> Account:
    player = report["meta"]["player"]
    return Account(Platform(player["platform"]), player["name"], player["id"])


def report_engine_setting(report: ReportJson) -> EngineSetting | None:
    """The engine setting the report's analysis is cached under; `None` without one."""
    engine = report["meta"]["engine"]
    if engine is None:
        return None
    return EngineSetting(engine["id"], engine["depth"], engine["multipv"])


def load_analysed_games(
    report: ReportJson, games: GameStore, analyses: AnalysisStore
) -> tuple[AnalysedGame, ...]:
    """The report's games (only the sampled ones when its analysis was sampled) that are still
    in the game cache with an analysis under the report's engine setting, oldest first (end
    time, then id). Empty for a report without engine analysis."""
    setting = report_engine_setting(report)
    engine = report["meta"]["engine"]
    if setting is None or engine is None or not report["games"]:
        return ()
    sampled = set(engine["sampled_ids"])
    rows = {row["id"]: row for row in report["games"] if not sampled or row["id"] in sampled}
    if not rows:
        return ()
    account = report_account(report)
    cached = games.games(
        account,
        time_class=TimeClass(report["meta"]["time_class"]),
        start_ms=min(row["end_time"] for row in rows.values()),
        end_ms=max(row["end_time"] for row in rows.values()) + 1,
    )
    found = {g.id: g for g in cached if g.id in rows and g.end_time == rows[g.id]["end_time"]}
    stored = analyses.get_many(account.platform, found, setting)
    out = [
        AnalysedGame(game, rows[game.id]["color"] == "white", stored[game.id])
        for game in found.values()
        if game.id in stored and analysis_fits(game, stored[game.id])
    ]
    return tuple(sorted(out, key=lambda a: (a.game.end_time, a.game.id)))


def user_mate_in(white_cp: int, color: chesscore.Color) -> int | None:
    """Moves to mate for `color` if `white_cp` says it mates, else `None`."""
    mate = mate_in(white_cp)
    if mate is None:
        return None
    moves = mate if color == chesscore.WHITE else -mate
    return moves if moves > 0 else None


def is_missed_tactic(
    move_class: str, before_cp: int, after_cp: int, color: chesscore.Color
) -> bool:
    """Whether a user move of `move_class` missed a tactic: `before_cp` is the position's
    White-relative eval (what the best move keeps), `after_cp` the eval after the move played.

    A mistake or blunder (a miss is one of them, or an inaccuracy, that lost the outcome)
    counts if the best move's outcome band beats the played move's; an inaccuracy only if the
    best move mates or the band improves. Not when the user stayed far ahead anyway
    (`FAR_AHEAD_WIN`), unless the best move mated quickly (`FAR_AHEAD_MATE`).
    """
    mate = user_mate_in(before_cp, color)
    better = outcome_band(before_cp, color) > outcome_band(after_cp, color)
    if move_class in (MISTAKE, BLUNDER):
        missed = better
    elif move_class == INACCURACY:
        missed = better or mate is not None
    else:
        return False
    if not missed:
        return False
    far_ahead = mover_win_percent(after_cp, color) > FAR_AHEAD_WIN
    return not far_ahead or (mate is not None and mate <= FAR_AHEAD_MATE)


def find_candidates(games: Iterable[AnalysedGame]) -> list[Candidate]:
    """The user's missed tactics in `games`, in the order given and by ply.

    A shot missed again on the user's next move (the same best move) is kept only the first
    time; a position (EPD) already found, in this game or an earlier one, is not kept again.
    """
    seen: set[str] = set()
    out: list[Candidate] = []
    for item in games:
        out += _game_candidates(item, seen)
    return out


def _game_candidates(item: AnalysedGame, seen: set[str]) -> list[Candidate]:
    game, color, analysis = item.game, item.color, item.analysis
    board = chesscore.Board()
    before_setup: chesscore.Board | None = None
    previous_miss: str | None = None
    out: list[Candidate] = []
    for index, move in enumerate(game.moves):
        ply = index + 1
        if board.turn == color:
            plied = analysis.plies[index]
            best = plied.top_uci[0] if plied.top_uci else None
            missed = (
                best is not None
                and best != move.uci()
                and is_missed_tactic(
                    plied.move_class, analysis.evals[index], analysis.evals[ply], color
                )
            )
            if missed and best is not None and before_setup is not None:
                key = board.epd()
                if best != previous_miss and key not in seen:
                    seen.add(key)
                    out.append(
                        Candidate(game, ply, before_setup, game.moves[index - 1], best, move)
                    )
            previous_miss = best if missed else None
        before_setup = board.copy(stack=False)
        board.push(move)
    return out


def candidate_order(candidate: Candidate) -> tuple[int, str, int]:
    """Chronological: the game's end time (then id), then the ply."""
    return candidate.game.end_time, candidate.game.id, candidate.ply
