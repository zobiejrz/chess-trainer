"""Confidence intervals for the report's rates, means and trends. See SPEC.md §13.9.

Ported from the report notebook's `chess_report/confidence.py`, without numpy or scipy.
Headline numbers come from small samples (a few dozen games, often a handful once split by
opening, colour or time bucket), so every one is reported with an interval:

- proportions (win rates): the Wilson score interval, which stays inside [0, 1] and behaves
  at small n or near 0% / 100%, unlike the normal ("Wald") approximation;
- means (opponent rating, seconds per move): a t-distribution interval, assuming roughly
  symmetric values; an approximation for bounded or skewed data, standard practice here;
- trends: ordinary least squares with a t interval for the slope and a confidence band for
  the fitted line (the mean response, not a prediction band).

`CONFIDENCE_LEVEL` (95%) is shared by every interval, so every chart shows the same level.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist

from chess_puzzle_trainer.player_eval.stats.tdist import t_ppf

CONFIDENCE_LEVEL = 0.95


def _z_score(confidence: float) -> float:
    return NormalDist().inv_cdf(1 - (1 - confidence) / 2)


def wilson_interval(
    successes: float, n: int, confidence: float = CONFIDENCE_LEVEL
) -> tuple[float, float] | None:
    """Wilson score interval for `successes` out of `n` (e.g. games won out of played), as
    fractions in [0, 1]; `None` when `n == 0` (there is no rate to estimate)."""
    if n == 0:
        return None

    z = _z_score(confidence)
    p_hat = successes / n

    denominator = 1 + z**2 / n
    center = (p_hat + z**2 / (2 * n)) / denominator
    half_width = (z / denominator) * math.sqrt(p_hat * (1 - p_hat) / n + z**2 / (4 * n**2))

    return max(0.0, center - half_width), min(1.0, center + half_width)


def t_interval_mean(
    values: Sequence[float], confidence: float = CONFIDENCE_LEVEL
) -> tuple[float, float, float] | None:
    """`(mean, lower, upper)` of a t interval for the mean of `values`; `None` with fewer than
    2 values (a variance needs at least 2 points)."""
    n = len(values)
    if n < 2:
        return None

    mean = sum(values) / n
    variance = sum((x - mean) ** 2 for x in values) / (n - 1)
    std_error = math.sqrt(variance / n)
    if std_error == 0:
        return mean, mean, mean

    t_crit = t_ppf(1 - (1 - confidence) / 2, n - 1)
    margin = t_crit * std_error
    return mean, mean - margin, mean + margin


@dataclass(frozen=True, slots=True)
class Regression:
    slope: float
    intercept: float
    slope_ci: tuple[float, float]
    """`(-inf, inf)` when every x is equal (no slope can be estimated)."""
    fitted: list[float]
    """The fitted y at each input x (same order)."""
    fitted_lower: list[float]
    fitted_upper: list[float]
    """The confidence band around `fitted` (infinite when every x is equal)."""


def least_squares(x: Sequence[float], y: Sequence[float]) -> tuple[float, float]:
    """`(slope, intercept)` of the OLS line; slope 0 when every x is equal."""
    n = len(x)
    x_mean, y_mean = sum(x) / n, sum(y) / n
    sum_sq_x = sum((xi - x_mean) ** 2 for xi in x)
    if sum_sq_x == 0:
        return 0.0, y_mean
    slope = sum((xi - x_mean) * (yi - y_mean) for xi, yi in zip(x, y, strict=True)) / sum_sq_x
    return slope, y_mean - slope * x_mean


def linear_regression_with_ci(
    x: Sequence[float], y: Sequence[float], confidence: float = CONFIDENCE_LEVEL
) -> Regression | None:
    """OLS fit of `y = slope·x + intercept` with a confidence interval for the slope and a
    confidence band for the fitted line. `None` with fewer than 3 points (the residual
    variance needs one degree of freedom after fitting two parameters)."""
    n = len(x)
    if n < 3:
        return None

    slope, intercept = least_squares(x, y)
    fitted = [slope * xi + intercept for xi in x]

    dof = n - 2
    residual_sum_sq = sum((yi - fi) ** 2 for yi, fi in zip(y, fitted, strict=True))
    residual_se = math.sqrt(residual_sum_sq / dof)

    x_mean = sum(x) / n
    sum_sq_x = sum((xi - x_mean) ** 2 for xi in x)
    t_crit = t_ppf(1 - (1 - confidence) / 2, dof)

    if sum_sq_x == 0:
        slope_ci = (-math.inf, math.inf)
        band = [math.inf] * n
    else:
        slope_margin = t_crit * residual_se / math.sqrt(sum_sq_x)
        slope_ci = (slope - slope_margin, slope + slope_margin)
        band = [t_crit * residual_se * math.sqrt(1 / n + (xi - x_mean) ** 2 / sum_sq_x) for xi in x]

    return Regression(
        slope=slope,
        intercept=intercept,
        slope_ci=slope_ci,
        fitted=fitted,
        fitted_lower=[f - h for f, h in zip(fitted, band, strict=True)],
        fitted_upper=[f + h for f, h in zip(fitted, band, strict=True)],
    )
