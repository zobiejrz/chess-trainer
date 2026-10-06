"""Line of best fit through a player's rating history: up, down or flat. See SPEC.md §13.9.

Ported from the report notebook's `chess_report/rating_trend.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from chess_puzzle_trainer.player_eval.stats.confidence import (
    least_squares,
    linear_regression_with_ci,
)

FLAT_THRESHOLD_PER_WEEK = 1.0
"""Below this weekly rate, in either direction, the trend is "flat": likely just noise."""


class Direction(StrEnum):
    UP = "up"
    DOWN = "down"
    FLAT = "flat"


@dataclass(frozen=True, slots=True)
class RatingTrend:
    slope_per_day: float
    slope_per_week: float
    slope_per_week_ci: tuple[float, float] | None
    direction: Direction
    fitted_ratings: list[float]
    """The line's value at each input point."""
    fitted_ratings_lower: list[float] | None
    fitted_ratings_upper: list[float] | None
    """A 95% band around `fitted_ratings`; `None` with too few points to estimate one."""


def fit_rating_trend(rating_history: Sequence[tuple[float, float]]) -> RatingTrend:
    """Fit a line to `rating_history` (`(unix seconds, rating)`, oldest first).

    `ValueError` with fewer than 2 points.
    """
    if len(rating_history) < 2:
        raise ValueError("need at least 2 rating points to fit a trend")

    first = rating_history[0][0]
    days_elapsed = [(timestamp - first) / 86400.0 for timestamp, _ in rating_history]
    ratings = [float(rating) for _, rating in rating_history]
    regression = linear_regression_with_ci(days_elapsed, ratings)

    fitted_lower: list[float] | None
    fitted_upper: list[float] | None
    if regression:
        slope = regression.slope
        fitted_ratings = regression.fitted
        fitted_lower = regression.fitted_lower
        fitted_upper = regression.fitted_upper
        low, high = regression.slope_ci
        slope_per_week_ci: tuple[float, float] | None = (low * 7, high * 7)
    else:
        slope, intercept = least_squares(days_elapsed, ratings)
        fitted_ratings = [slope * day + intercept for day in days_elapsed]
        fitted_lower = fitted_upper = None
        slope_per_week_ci = None

    slope_per_week = slope * 7
    if slope_per_week > FLAT_THRESHOLD_PER_WEEK:
        direction = Direction.UP
    elif slope_per_week < -FLAT_THRESHOLD_PER_WEEK:
        direction = Direction.DOWN
    else:
        direction = Direction.FLAT

    return RatingTrend(
        slope_per_day=slope,
        slope_per_week=slope_per_week,
        slope_per_week_ci=slope_per_week_ci,
        direction=direction,
        fitted_ratings=fitted_ratings,
        fitted_ratings_lower=fitted_lower,
        fitted_ratings_upper=fitted_upper,
    )
