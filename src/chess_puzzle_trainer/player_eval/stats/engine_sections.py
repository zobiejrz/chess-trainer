"""The report's engine sections (SPEC.md §13.2, §13.10), from cached engine analyses.

Same conventions as `sections.py`: per statistic `{"status": "ok", "n": analysed games, …}` or
`insufficient`; JSON-safe values, intervals `[lower, upper]` or `null`, keys not text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

import chess

from chess_puzzle_trainer.player_eval.models import Game, Outcome, ReportCriteria
from chess_puzzle_trainer.player_eval.report_schema import SectionJson
from chess_puzzle_trainer.player_eval.stats.advantage import (
    ThresholdRecord,
    analyze_advantage_and_resourcefulness,
)
from chess_puzzle_trainer.player_eval.stats.forks import analyze_forks
from chess_puzzle_trainer.player_eval.stats.mistakes import (
    OVERALL,
    PHASES,
    PhaseMistakes,
    analyze_mistakes_by_phase,
)
from chess_puzzle_trainer.player_eval.stats.move_quality import (
    CLASSIFICATION_SEVERITY_ORDER,
    MISTAKE_CLASSIFICATIONS,
)
from chess_puzzle_trainer.player_eval.stats.opening_quality import (
    RankedFamily,
    analyze_opening_quality_by_family,
    classification_breakdown,
    main_issue,
    rank_opening_families,
    split_by_color,
)
from chess_puzzle_trainer.player_eval.stats.sections import interval_json
from chess_puzzle_trainer.player_eval.stats.skewers import analyze_skewers
from chess_puzzle_trainer.player_eval.stats.tactics import (
    Analyses,
    analysed_games,
    games_tactics_analysis,
)

ENGINE_SECTIONS = ("opening_quality", "forks", "skewers", "advantage", "mistakes_by_phase")
MIN_ANALYSED_GAMES = 1
PIECES = tuple(chess.piece_name(p) for p in chess.PIECE_TYPES)


def build_engine_sections(
    games: Sequence[Game], criteria: ReportCriteria, analyses: Analyses
) -> dict[str, SectionJson]:
    """The engine sections for the report's `games`; only games with an entry in `analyses`
    (the engine pass's result) count, and `n` is how many."""
    player = criteria.player
    analysed = analysed_games(games, analyses)
    n = len(analysed)
    if n < MIN_ANALYSED_GAMES:
        return {
            name: {"status": "insufficient", "n": n, "min": MIN_ANALYSED_GAMES}
            for name in ENGINE_SECTIONS
        }

    tactics = games_tactics_analysis(analysed, analyses, player)
    opening_quality = analyze_opening_quality_by_family(analysed, analyses, player)
    by_color = split_by_color(opening_quality)
    forks_found, forks_missed = analyze_forks(tactics)
    skewers_found, skewers_missed = analyze_skewers(tactics)
    capitalization, resourcefulness = analyze_advantage_and_resourcefulness(tactics, player)
    mistakes = analyze_mistakes_by_phase(n, opening_quality, tactics)

    def ok(content: dict[str, Any]) -> SectionJson:
        return {"status": "ok", "n": n, **content}

    return {
        "opening_quality": ok(
            {
                "colors": {
                    color: [_family_row(f) for f in rank_opening_families(by_color[color])]
                    for color in ("white", "black")
                }
            }
        ),
        "forks": ok({"rows": _tactic_rows(forks_found, forks_missed)}),
        "skewers": ok({"rows": _tactic_rows(skewers_found, skewers_missed)}),
        "advantage": ok(
            {
                "capitalization": [_threshold_row(r) for r in capitalization],
                "resourcefulness": [_threshold_row(r) for r in resourcefulness],
            }
        ),
        "mistakes_by_phase": ok(
            {"phases": {phase: _phase_row(mistakes[phase]) for phase in (*PHASES, OVERALL)}}
        ),
    }


def _family_row(ranked: RankedFamily) -> dict[str, Any]:
    stats = ranked.stats
    breakdown = dict(classification_breakdown(stats.moves))
    return {
        "family": ranked.family,
        "avg_accuracy": ranked.avg_accuracy,
        "ci": interval_json(ranked.avg_accuracy_ci),
        "games": stats.game_count,
        "moves": len(stats.moves),
        "classes": {label: breakdown.get(label, 0) for label in CLASSIFICATION_SEVERITY_ORDER},
        "main_issue": main_issue(stats.moves),
        "win": stats.outcomes[Outcome.WIN],
        "draw": stats.outcomes[Outcome.DRAW],
        "loss": stats.outcomes[Outcome.LOSS],
    }


def _tactic_rows(found: Counter[str], missed: Counter[str]) -> list[dict[str, Any]]:
    return [{"piece": p, "found": found[p], "missed": missed[p]} for p in PIECES]


def _threshold_row(record: ThresholdRecord) -> dict[str, Any]:
    return {
        "threshold": record.threshold,
        "games": record.games,
        "converted": record.converted,
        "rate_ci": interval_json(record.rate_ci),
    }


def _phase_row(phase: PhaseMistakes) -> dict[str, Any]:
    return {
        "user": {c: phase.user[c] for c in MISTAKE_CLASSIFICATIONS},
        "opponent": {c: phase.opponent[c] for c in MISTAKE_CLASSIFICATIONS},
        "user_ci": {c: interval_json(phase.user_ci[c]) for c in MISTAKE_CLASSIFICATIONS},
        "opponent_ci": {c: interval_json(phase.opponent_ci[c]) for c in MISTAKE_CLASSIFICATIONS},
        "user_total_ci": interval_json(phase.user_total_ci),
        "opponent_total_ci": interval_json(phase.opponent_total_ci),
    }
