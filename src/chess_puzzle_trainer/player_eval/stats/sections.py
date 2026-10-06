"""The report's non-engine sections (SPEC.md §13.2, §13.9).

`build_basic_sections` turns a report's games into the `sections` of the report JSON: per
statistic either `{"status": "ok", "n": …, …}` with exactly what the charts and the PDF need,
or `{"status": "insufficient", "n": k, "min": m}`. Values are JSON-safe: numbers, strings,
lists; an interval is `[lower, upper]` or `null`; no infinities, no display text.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

from chess_puzzle_trainer.player_eval.models import Account, Game, Outcome, ReportCriteria
from chess_puzzle_trainer.player_eval.report_schema import SectionJson, WarningJson
from chess_puzzle_trainer.player_eval.stats.confidence import wilson_interval
from chess_puzzle_trainer.player_eval.stats.rating_trend import fit_rating_trend
from chess_puzzle_trainer.player_eval.stats.schedule import (
    DAYS_OF_WEEK,
    TIME_OF_DAY_BUCKETS,
    day_of_week,
    time_of_day_bucket,
)
from chess_puzzle_trainer.player_eval.stats.stats import (
    group_opening_records_by_family,
    player_color,
    rating_history,
    summarize_opponent_rating_by_outcome,
    summarize_record,
    summarize_termination_by_color,
)
from chess_puzzle_trainer.player_eval.stats.time_management import (
    OVERALL,
    PHASES,
    TIME_ADVANTAGE_BUCKETS,
    PhaseTime,
    analyze_time_advantage_record,
    analyze_time_management_by_phase,
)

OUTCOMES = (Outcome.WIN, Outcome.DRAW, Outcome.LOSS)
CATEGORIES = ("checkmate", "resignation", "timeout", "abandonment", "draw", "other")

MIN_GAMES: dict[str, int] = {
    "results_by_color": 1,
    "openings": 1,
    "terminations": 1,
    "opponent_rating": 1,
    "rating_history": 2,
    "day_of_week": 1,
    "time_of_day": 1,
    "time_by_phase": 1,
    "time_advantage": 1,
}
"""Fewer games than this make a section `insufficient`."""
LOW_SAMPLE_GAMES = 20
"""An `ok` section with fewer games gets a `low_sample` warning."""


def build_basic_sections(
    games: Sequence[Game], criteria: ReportCriteria, *, utc_offset_s: int = 0
) -> dict[str, SectionJson]:
    """Every non-engine section for `games`, the report's selection (already filtered by the
    criteria's time class, rated flag and range) of `criteria.player`'s games, oldest first.
    `utc_offset_s` places the day-of-week and time-of-day buckets (0 = UTC, as the notebook)."""
    player = criteria.player
    n = len(games)
    sections: dict[str, SectionJson] = {}

    def add(name: str, used: int, build: Any) -> None:
        if used < MIN_GAMES[name]:
            sections[name] = {"status": "insufficient", "n": used, "min": MIN_GAMES[name]}
        else:
            sections[name] = {"status": "ok", "n": used, **build()}

    add("results_by_color", n, lambda: _results_by_color(games, player))
    add("openings", n, lambda: _openings(games, player))
    add("terminations", n, lambda: _terminations(games, player))
    rated_opponents = sum(1 for g in games if g.opponent_of(player).rating is not None)
    add("opponent_rating", rated_opponents, lambda: _opponent_rating(games, player))
    history = rating_history(games, player)
    add("rating_history", len(history), lambda: _rating_history(history))
    add(
        "day_of_week",
        n,
        lambda: (
            _schedule(games, player, lambda g: day_of_week(g, utc_offset_s), DAYS_OF_WEEK)
            | {"utc_offset_s": utc_offset_s}
        ),
    )
    add(
        "time_of_day",
        n,
        lambda: (
            _schedule(
                games,
                player,
                lambda g: time_of_day_bucket(g, utc_offset_s),
                len(TIME_OF_DAY_BUCKETS),
            )
            | {"utc_offset_s": utc_offset_s}
        ),
    )
    by_phase, skipped = analyze_time_management_by_phase(games, player)
    add("time_by_phase", n - skipped, lambda: _time_by_phase(by_phase, skipped))
    advantage, excluded = analyze_time_advantage_record(games, player)
    add(
        "time_advantage",
        n - excluded,
        lambda: {
            "excluded": excluded,
            "rows": [_record_row(bucket, advantage[bucket]) for bucket in TIME_ADVANTAGE_BUCKETS],
        },
    )
    return sections


def low_sample_warnings(
    sections: dict[str, SectionJson], threshold: int = LOW_SAMPLE_GAMES
) -> list[WarningJson]:
    """A `low_sample` warning for each `ok` section built from fewer than `threshold` games."""
    return [
        {"code": "low_sample", "section": name, "n": section["n"]}
        for name, section in sections.items()
        if section["status"] == "ok" and section["n"] < threshold
    ]


# --- builders ------------------------------------------------------------------------------


def interval_json(interval: tuple[float, float] | None) -> list[float] | None:
    if interval is None or not all(math.isfinite(v) for v in interval):
        return None
    return [interval[0], interval[1]]


def _floats(values: list[float] | None) -> list[float] | None:
    if values is None or not all(math.isfinite(v) for v in values):
        return None
    return values


def _record(tally: Counter[Outcome]) -> dict[str, Any]:
    """Wins, draws, losses, games, and a Wilson interval on the win rate."""
    total = tally.total()
    return {
        "win": tally[Outcome.WIN],
        "draw": tally[Outcome.DRAW],
        "loss": tally[Outcome.LOSS],
        "games": total,
        "win_rate_ci": interval_json(wilson_interval(tally[Outcome.WIN], total)),
    }


def _record_row(key: object, tally: Counter[Outcome]) -> dict[str, Any]:
    return {"key": key, **_record(tally)}


def _results_by_color(games: Sequence[Game], player: Account) -> dict[str, Any]:
    by_color = summarize_record(games, player, lambda g: player_color(g, player))
    overall: Counter[Outcome] = Counter(g.outcome_for(player) for g in games)
    rows = [_record_row(color, by_color.get(color, Counter())) for color in ("white", "black")]
    return {"rows": [*rows, _record_row("all", overall)]}


def _openings(games: Sequence[Game], player: Account) -> dict[str, Any]:
    return {
        "families": [
            {
                "family": family.family,
                "eco": family.eco,
                **_record(family.tally),
                "children": [
                    {"label": child.label, "eco": child.eco, **_record(child.tally)}
                    for child in family.children
                ],
            }
            for family in group_opening_records_by_family(games, player)
        ]
    }


def _terminations(games: Sequence[Game], player: Account) -> dict[str, Any]:
    breakdown = summarize_termination_by_color(games, player)
    rows = [
        {"color": color, "reason": reason, "outcome": outcome.value, "games": count}
        for color in ("white", "black")
        for reason in CATEGORIES
        for outcome in OUTCOMES
        if (count := breakdown[color][(reason, outcome)])
    ]
    return {"rows": rows}


def _opponent_rating(games: Sequence[Game], player: Account) -> dict[str, Any]:
    by_outcome = summarize_opponent_rating_by_outcome(games, player)
    return {
        "rows": [
            {
                "outcome": outcome.value,
                "games": stats.count,
                "mean": stats.avg_rating,
                "ci": interval_json(stats.avg_rating_ci),
            }
            for outcome in OUTCOMES
            if (stats := by_outcome.get(outcome)) is not None
        ]
    }


def _rating_history(history: list[tuple[int, int]]) -> dict[str, Any]:
    trend = fit_rating_trend([(ms / 1000, rating) for ms, rating in history])
    return {
        "points": [[ms, rating] for ms, rating in history],
        "trend": {
            "slope_per_day": trend.slope_per_day,
            "slope_per_week": trend.slope_per_week,
            "slope_per_week_ci": interval_json(trend.slope_per_week_ci),
            "direction": trend.direction.value,
            "fitted": trend.fitted_ratings,
            "fitted_lower": _floats(trend.fitted_ratings_lower),
            "fitted_upper": _floats(trend.fitted_ratings_upper),
        },
    }


def _schedule(games: Sequence[Game], player: Account, key: Any, buckets: int) -> dict[str, Any]:
    records = summarize_record(games, player, key)
    return {"rows": [_record_row(i, records.get(i, Counter())) for i in range(buckets)]}


def _phase_time(time: PhaseTime) -> dict[str, Any]:
    return {
        "mean_s": time.avg_seconds_per_move,
        "moves": time.moves,
        "ci": interval_json(time.avg_seconds_per_move_ci),
    }


def _time_by_phase(by_phase: dict[str, dict[str, PhaseTime]], skipped: int) -> dict[str, Any]:
    return {
        "skipped": skipped,
        "phases": {
            phase: {who: _phase_time(by_phase[phase][who]) for who in ("user", "opponent")}
            for phase in (*PHASES, OVERALL)
        },
    }
