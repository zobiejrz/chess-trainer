"""Advantage capitalization and resourcefulness. See SPEC.md §13.10.

Ported from the report notebook's `chess_report/advantage.py`: how well the player converts an
early lead into a win, and fights back from a deficit, from the peak swing of their own-side
evaluation in the opening and middlegame (`capitalization_window_end_ply`). Later evals drift
to extremes as a decided game is converted, which would make almost every clean win look like
a big early lead.

Thresholds are cumulative pools, not a partition: a game peaking at +4.5 counts toward every
advantage threshold, so the game counts across thresholds do not add up to the game count.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from chess_puzzle_trainer.player_eval.models import Account, Outcome
from chess_puzzle_trainer.player_eval.stats.confidence import wilson_interval
from chess_puzzle_trainer.player_eval.stats.stats import (
    Color,
    capitalization_window_end_ply,
    player_outcome,
)
from chess_puzzle_trainer.player_eval.stats.tactics import GameTactics

CENTIPAWNS_PER_PAWN = 100
ADVANTAGE_THRESHOLDS = (1.5, 2.0, 3.0, 4.0)
"""Pawns ahead at the peak."""
RESOURCEFULNESS_THRESHOLDS = (-1.5, -2.0, -3.0, -4.0)
"""Pawns behind at the low point."""


def player_eval_history(white_perspective_evals: Sequence[int], color: Color) -> list[float]:
    """White-relative centipawns as the player's own pawns (positive = the player is ahead)."""
    sign = 1 if color == "white" else -1
    return [sign * cp / CENTIPAWNS_PER_PAWN for cp in white_perspective_evals]


@dataclass(frozen=True, slots=True)
class ThresholdRecord:
    threshold: float
    games: int
    """Games whose peak cleared the threshold."""
    converted: int
    """Of those, wins (capitalization) or wins and draws (resourcefulness)."""
    rate_ci: tuple[float, float] | None
    """Wilson interval on `converted / games`; `None` without games."""


def analyze_advantage_and_resourcefulness(
    games_analysis: Sequence[GameTactics], player: Account
) -> tuple[list[ThresholdRecord], list[ThresholdRecord]]:
    """`(capitalization, resourcefulness)`, one record per threshold in display order."""
    capitalization = {t: [0, 0] for t in ADVANTAGE_THRESHOLDS}
    resourcefulness = {t: [0, 0] for t in RESOURCEFULNESS_THRESHOLDS}

    for game_analysis in games_analysis:
        game = game_analysis.game
        outcome = player_outcome(game, player)

        window_end_ply = capitalization_window_end_ply(game)
        windowed_evals = game_analysis.evaluations[:window_end_ply]
        player_evals = player_eval_history(windowed_evals, game_analysis.color)

        peak_advantage = max(player_evals, default=0.0)
        peak_disadvantage = min(player_evals, default=0.0)

        for threshold, bucket in capitalization.items():
            if peak_advantage >= threshold:
                bucket[0] += 1
                bucket[1] += outcome is Outcome.WIN

        for threshold, bucket in resourcefulness.items():
            if peak_disadvantage <= threshold:
                bucket[0] += 1
                bucket[1] += outcome in (Outcome.WIN, Outcome.DRAW)

    def records(buckets: dict[float, list[int]]) -> list[ThresholdRecord]:
        return [
            ThresholdRecord(t, games, converted, wilson_interval(converted, games))
            for t, (games, converted) in buckets.items()
        ]

    return records(capitalization), records(resourcefulness)
