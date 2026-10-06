"""Shared plumbing of the tactic statistics (forks, skewers): per-ply views of the cached
engine analysis, and found-vs-missed tallies. See SPEC.md §13.10.

Ported from the report notebook's `chess_report/tactics.py`. The engine pass
(`engine_pass.py`) is the expensive part and runs once per game; spotting a tactic pattern at
an analysed position is cheap and purely geometric, so every detector reads the same cached
analysis.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import chess

from chess_puzzle_trainer.player_eval.cache.analysis_store import GameAnalysis
from chess_puzzle_trainer.player_eval.models import Account, Game, Platform
from chess_puzzle_trainer.player_eval.stats.move_quality import (
    GOOD_CLASSIFICATIONS,
    move_accuracy,
)
from chess_puzzle_trainer.player_eval.stats.stats import Color, opening_phase_end_ply, player_color

Analyses = Mapping[tuple[Platform, str], GameAnalysis]
Detector = Callable[[chess.Board, chess.Move], chess.PieceType | None]


@dataclass(frozen=True, slots=True)
class PlyResult:
    ply: int
    """1-based."""
    color: Color
    move: chess.Move
    classification: str
    win_percent_loss: float
    accuracy: float
    top_moves: tuple[chess.Move, ...]
    """The engine's best moves in the position before this ply, best first."""


def ply_results(game: Game, analysis: GameAnalysis) -> list[PlyResult]:
    """Every ply of `game` with its cached judgment."""
    results = []
    for index, (move, ply) in enumerate(zip(game.moves, analysis.plies, strict=True)):
        win_percent_loss = ply.win_loss * 100
        results.append(
            PlyResult(
                ply=index + 1,
                color="white" if index % 2 == 0 else "black",
                move=move,
                classification=ply.move_class,
                win_percent_loss=win_percent_loss,
                accuracy=move_accuracy(win_percent_loss),
                top_moves=tuple(chess.Move.from_uci(uci) for uci in ply.top_uci),
            )
        )
    return results


@dataclass(frozen=True, slots=True)
class GameTactics:
    """One analysed game as the notebook's tactics pass returned it."""

    game: Game
    color: Color
    """The player's colour."""
    ply_analysis: list[PlyResult]
    """The plies after the opening phase."""
    evaluations: list[int]
    """White-relative centipawns after every ply of the game."""


def analysed_games(games: Sequence[Game], analyses: Analyses) -> list[Game]:
    """The games that have an analysis, in order (others were not analysed: cancelled,
    sampled out, or the engine failed)."""
    return [game for game in games if game.key in analyses]


def games_tactics_analysis(
    games: Sequence[Game], analyses: Analyses, player: Account
) -> list[GameTactics]:
    """The tactics view of every analysed game, in the order of `games`."""
    result = []
    for game in analysed_games(games, analyses):
        analysis = analyses[game.key]
        start_ply = opening_phase_end_ply(game) + 1
        result.append(
            GameTactics(
                game=game,
                color=player_color(game, player),
                ply_analysis=[p for p in ply_results(game, analysis) if p.ply >= start_ply],
                evaluations=list(analysis.evals[1:]),
            )
        )
    return result


def tally_tactic(
    games_analysis: Sequence[GameTactics], detect_piece_type: Detector
) -> tuple[Counter[str], Counter[str]]:
    """Found vs missed occurrences of a geometric pattern, keyed by piece name ("knight").

    `detect_piece_type(board, move)` returns the moving piece's type if `move` creates the
    pattern in `board` (before the move), else `None`.

    *Found* (credited to the piece that moved): the player's move makes the pattern and is
    classed best, excellent or good. *Missed* (credited to the piece that could have): the
    player's move does not make it, is worse than good, and one of the engine's top moves
    there does, so it was the engine's own idea. Anything else is not counted.
    """
    found: Counter[str] = Counter()
    missed: Counter[str] = Counter()

    for game_data in games_analysis:
        analysis_by_ply = {entry.ply: entry for entry in game_data.ply_analysis}
        board = chess.Board()

        for ply_index, move in enumerate(game_data.game.moves):
            entry = analysis_by_ply.get(ply_index + 1)

            if entry is None or entry.color != game_data.color:
                board.push(move)
                continue

            played_piece = detect_piece_type(board, move)
            is_good_move = entry.classification in GOOD_CLASSIFICATIONS

            if played_piece is not None and is_good_move:
                found[chess.piece_name(played_piece)] += 1
            elif played_piece is None and not is_good_move:
                for candidate in entry.top_moves:
                    if not board.is_legal(candidate):
                        continue  # a damaged cache row; the engine only proposes legal moves
                    candidate_piece = detect_piece_type(board, candidate)
                    if candidate_piece is not None:
                        missed[chess.piece_name(candidate_piece)] += 1
                        break

            board.push(move)

    return found, missed
