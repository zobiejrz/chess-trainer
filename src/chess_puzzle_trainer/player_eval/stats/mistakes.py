"""Inaccuracies, mistakes and blunders per game, by phase, the player against the opponents.
See SPEC.md §13.10.

Ported from the report notebook's `chess_report/mistakes.py`. Built from the opening-quality
judgments (opening window, book moves included and never mistakes) and the tactics view
(after it), split into middlegame and endgame at `capitalization_window_end_ply`, as the
advantage statistic does. Intervals: a Wilson interval on "this move was a <class>" over the
moves analysed, scaled to per game by the average moves per game; moves of a game are not
independent, so they are approximate.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from chess_puzzle_trainer.player_eval.stats.confidence import wilson_interval
from chess_puzzle_trainer.player_eval.stats.move_quality import MISTAKE_CLASSIFICATIONS
from chess_puzzle_trainer.player_eval.stats.opening_quality import FamilyQuality
from chess_puzzle_trainer.player_eval.stats.stats import Color, capitalization_window_end_ply
from chess_puzzle_trainer.player_eval.stats.tactics import GameTactics

PHASES = ("opening", "middlegame", "endgame")
OVERALL = "overall"

Counts = dict[str, float]
Intervals = dict[str, tuple[float, float] | None]


def _empty_counts() -> Counts:
    return {classification: 0 for classification in MISTAKE_CLASSIFICATIONS}


def _opening_mistake_totals(
    opening_quality: Mapping[tuple[Color, str], FamilyQuality],
) -> tuple[Counts, Counts, int, int]:
    """Mistake counts and total opening-window moves, player and opponents, over every
    `(colour, family)`."""
    user_counts, opponent_counts = _empty_counts(), _empty_counts()
    user_total_moves = opponent_total_moves = 0
    for stats in opening_quality.values():
        for move in stats.moves:
            if move.classification in user_counts:
                user_counts[move.classification] += 1
        user_total_moves += len(stats.moves)
        for move in stats.opponent_moves:
            if move.classification in opponent_counts:
                opponent_counts[move.classification] += 1
        opponent_total_moves += len(stats.opponent_moves)
    return user_counts, opponent_counts, user_total_moves, opponent_total_moves


@dataclass(slots=True)
class _PhaseTotals:
    user: Counts
    opponent: Counts
    user_total_moves: int = 0
    opponent_total_moves: int = 0


def _middlegame_endgame_mistake_totals(
    games_analysis: Sequence[GameTactics],
) -> dict[str, _PhaseTotals]:
    totals = {phase: _PhaseTotals(_empty_counts(), _empty_counts()) for phase in PHASES[1:]}
    for game_analysis in games_analysis:
        middlegame_end_ply = capitalization_window_end_ply(game_analysis.game)
        for move_info in game_analysis.ply_analysis:
            phase = totals["middlegame" if move_info.ply <= middlegame_end_ply else "endgame"]
            if move_info.color == game_analysis.color:
                phase.user_total_moves += 1
                counts = phase.user
            else:
                phase.opponent_total_moves += 1
                counts = phase.opponent
            if move_info.classification in counts:
                counts[move_info.classification] += 1
    return totals


def _average_counts(counts: Counts, game_count: int) -> Counts:
    if not game_count:
        return {classification: 0.0 for classification in counts}
    return {classification: count / game_count for classification, count in counts.items()}


def _sum_counts(*counts_dicts: Counts) -> Counts:
    return {c: sum(counts[c] for counts in counts_dicts) for c in MISTAKE_CLASSIFICATIONS}


def _rate_cis_as_per_game(counts: Counts, total_moves: int, game_count: int) -> Intervals:
    avg_moves_per_game = total_moves / game_count if game_count else 0.0
    cis: Intervals = {}
    for classification, count in counts.items():
        rate_ci = wilson_interval(count, total_moves)
        cis[classification] = (
            (rate_ci[0] * avg_moves_per_game, rate_ci[1] * avg_moves_per_game) if rate_ci else None
        )
    return cis


def _total_rate_ci_as_per_game(
    counts: Counts, total_moves: int, game_count: int
) -> tuple[float, float] | None:
    """As `_rate_cis_as_per_game` for "any of the three" (one whisker per bar)."""
    total_count = sum(counts.values())
    avg_moves_per_game = total_moves / game_count if game_count else 0.0
    rate_ci = wilson_interval(total_count, total_moves)
    return (rate_ci[0] * avg_moves_per_game, rate_ci[1] * avg_moves_per_game) if rate_ci else None


@dataclass(frozen=True, slots=True)
class PhaseMistakes:
    user: Counts
    """Average per game, per class."""
    opponent: Counts
    user_ci: Intervals
    opponent_ci: Intervals
    user_total_ci: tuple[float, float] | None
    opponent_total_ci: tuple[float, float] | None


def _phase(
    user: Counts, opponent: Counts, user_moves: int, opponent_moves: int, game_count: int
) -> PhaseMistakes:
    return PhaseMistakes(
        user=_average_counts(user, game_count),
        opponent=_average_counts(opponent, game_count),
        user_ci=_rate_cis_as_per_game(user, user_moves, game_count),
        opponent_ci=_rate_cis_as_per_game(opponent, opponent_moves, game_count),
        user_total_ci=_total_rate_ci_as_per_game(user, user_moves, game_count),
        opponent_total_ci=_total_rate_ci_as_per_game(opponent, opponent_moves, game_count),
    )


def analyze_mistakes_by_phase(
    game_count: int,
    opening_quality: Mapping[tuple[Color, str], FamilyQuality],
    games_analysis: Sequence[GameTactics],
) -> dict[str, PhaseMistakes]:
    """Per phase (and `"overall"`, the sum over phases): average inaccuracies, mistakes and
    blunders per game for the player and the opponents, with intervals. `game_count` is the
    number of analysed games."""
    opening_user, opening_opponent, opening_user_moves, opening_opponent_moves = (
        _opening_mistake_totals(opening_quality)
    )
    mid_end = _middlegame_endgame_mistake_totals(games_analysis)

    result = {
        "opening": _phase(
            opening_user, opening_opponent, opening_user_moves, opening_opponent_moves, game_count
        )
    }
    for phase in PHASES[1:]:
        totals = mid_end[phase]
        result[phase] = _phase(
            totals.user,
            totals.opponent,
            totals.user_total_moves,
            totals.opponent_total_moves,
            game_count,
        )

    overall_user_moves = opening_user_moves + sum(mid_end[p].user_total_moves for p in PHASES[1:])
    overall_opponent_moves = opening_opponent_moves + sum(
        mid_end[p].opponent_total_moves for p in PHASES[1:]
    )
    overall_user = _sum_counts(*(result[phase].user for phase in PHASES))
    overall_opponent = _sum_counts(*(result[phase].opponent for phase in PHASES))
    # per-game averages back to raw counts before using them as a binomial numerator again
    overall_user_raw = {c: v * game_count for c, v in overall_user.items()}
    overall_opponent_raw = {c: v * game_count for c, v in overall_opponent.items()}

    result[OVERALL] = PhaseMistakes(
        user=overall_user,
        opponent=overall_opponent,
        user_ci=_rate_cis_as_per_game(overall_user_raw, overall_user_moves, game_count),
        opponent_ci=_rate_cis_as_per_game(overall_opponent_raw, overall_opponent_moves, game_count),
        user_total_ci=_total_rate_ci_as_per_game(overall_user_raw, overall_user_moves, game_count),
        opponent_total_ci=_total_rate_ci_as_per_game(
            overall_opponent_raw, overall_opponent_moves, game_count
        ),
    )
    return result
