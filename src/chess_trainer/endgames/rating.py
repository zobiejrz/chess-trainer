"""The user's endgame rating: Glicko-2 over the rated endgame attempts. SPEC.md §12.11; DESIGN §11
of docs/endgames/DESIGN.md.

Pure and derived, never stored: the history is recomputed from the `endgame_attempts` rows with
`rated` set, in log order (SPEC §5.2, §16.1). Each rated attempt is one rating period against one
"opponent", the position at its stored `position_rating` with a fixed RD (`POSITION_RD`), scored
1 for a success and 0 for a failure. Before each attempt the deviation grows with the idle time
since the previous rated attempt: phi² += sigma² * days (days from `ts_ms`, clamped at 0, since a
merged log need not be in time order). The deviation is kept within `MIN_RD`..`MAX_RD`.

The period update is Glickman's "Example of the Glicko-2 system" (2013): steps 2 to 8, the new
volatility found with the Illinois algorithm to `CONVERGENCE`. The parameters are DESIGN §18's
recommendation 1 (open), each a named constant here.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

GLICKO2_SCALE = 173.7178
"""Glicko-2's factor between the rating scale and its own (400 / ln 10)."""
BASE_RATING = 1500.0
"""Rating 1500 is μ = 0 on Glicko-2's scale."""

START_RATING = 1000.0
START_RD = 350.0
START_VOLATILITY = 0.06
TAU = 0.5
"""The system constant τ: how much the volatility may change."""
POSITION_RD = 100.0
"""The fixed deviation of a position's rating, the "opponent" of an attempt."""
MAX_RD = 350.0
MIN_RD = 45.0
PROVISIONAL_RD = 110.0
"""A rating is provisional (shown with "?") while its RD is above this."""
SERVE_MIN, SERVE_MAX = 600, 2600
"""The range of the rating used to serve and condition an attempt."""
DAY_MS = 86_400_000
CONVERGENCE = 0.000001
"""ε of the volatility iteration (Glickman's value)."""


class RatedAttempt(Protocol):
    """What the rating reads of an endgame attempt (`storage.EndgameAttempt`)."""

    @property
    def rated(self) -> bool: ...
    @property
    def ts_ms(self) -> int: ...
    @property
    def position_rating(self) -> int: ...
    @property
    def success(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Game:
    """One result of a rating period: the opponent's rating and RD, and the score (0..1)."""

    rating: float
    rd: float
    score: float


def _round(value: float) -> int:
    """Half up, as a rating is shown (not Python's round-half-even)."""
    return math.floor(value + 0.5)


@dataclass(frozen=True, slots=True)
class Rating:
    """A Glicko-2 rating on the rating scale: rating, deviation (RD) and volatility sigma."""

    rating: float = START_RATING
    rd: float = START_RD
    volatility: float = START_VOLATILITY

    @property
    def shown(self) -> int:
        """The rating as shown: a whole number."""
        return _round(self.rating)

    @property
    def provisional(self) -> bool:
        """Shown with "?" while the RD is above `PROVISIONAL_RD`."""
        return self.rd > PROVISIONAL_RD

    @property
    def serving(self) -> int:
        """The rating an attempt is served and conditioned at: the shown rating within
        `SERVE_MIN`..`SERVE_MAX`."""
        return min(SERVE_MAX, max(SERVE_MIN, self.shown))


def _clamp_rd(rd: float) -> float:
    return min(MAX_RD, max(MIN_RD, rd))


def idle(rating: Rating, days: float) -> Rating:
    """`rating` after `days` without a rated attempt: phi² grows by sigma² per day, the RD within
    `MIN_RD`..`MAX_RD`. Negative days count as 0."""
    if days <= 0:
        return rating
    phi = rating.rd / GLICKO2_SCALE
    grown = math.sqrt(phi * phi + rating.volatility**2 * days) * GLICKO2_SCALE
    return Rating(rating.rating, _clamp_rd(grown), rating.volatility)


def _g(phi: float) -> float:
    return 1 / math.sqrt(1 + 3 * phi * phi / (math.pi * math.pi))


def _new_volatility(sigma: float, phi: float, v: float, delta: float, tau: float) -> float:
    """Step 5: the new volatility, by the Illinois algorithm."""
    a = math.log(sigma * sigma)

    def f(x: float) -> float:
        ex = math.exp(x)
        return ex * (delta * delta - phi * phi - v - ex) / (2 * (phi * phi + v + ex) ** 2) - (
            x - a
        ) / (tau * tau)

    big_a = a
    if delta * delta > phi * phi + v:
        big_b = math.log(delta * delta - phi * phi - v)
    else:
        k = 1
        while f(a - k * tau) < 0:
            k += 1
        big_b = a - k * tau
    f_a, f_b = f(big_a), f(big_b)
    while abs(big_b - big_a) > CONVERGENCE:
        big_c = big_a + (big_a - big_b) * f_a / (f_b - f_a)
        f_c = f(big_c)
        if f_c * f_b <= 0:
            big_a, f_a = big_b, f_b
        else:
            f_a /= 2
        big_b, f_b = big_c, f_c
    return math.exp(big_a / 2)


def rate(rating: Rating, games: Sequence[Game], *, tau: float = TAU) -> Rating:
    """`rating` after one rating period with `games` (Glickman, steps 2 to 8), without clamping.
    A period without games only widens the deviation (step 6)."""
    mu = (rating.rating - BASE_RATING) / GLICKO2_SCALE
    phi = rating.rd / GLICKO2_SCALE
    sigma = rating.volatility
    if not games:
        return Rating(rating.rating, math.sqrt(phi * phi + sigma * sigma) * GLICKO2_SCALE, sigma)
    v_inverse = 0.0
    total = 0.0
    for game in games:
        mu_j = (game.rating - BASE_RATING) / GLICKO2_SCALE
        g_j = _g(game.rd / GLICKO2_SCALE)
        expected = 1 / (1 + math.exp(-g_j * (mu - mu_j)))
        v_inverse += g_j * g_j * expected * (1 - expected)
        total += g_j * (game.score - expected)
    v = 1 / v_inverse
    delta = v * total
    sigma_new = _new_volatility(sigma, phi, v, delta, tau)
    phi_star = math.sqrt(phi * phi + sigma_new * sigma_new)
    phi_new = 1 / math.sqrt(1 / (phi_star * phi_star) + 1 / v)
    mu_new = mu + phi_new * phi_new * total
    return Rating(mu_new * GLICKO2_SCALE + BASE_RATING, phi_new * GLICKO2_SCALE, sigma_new)


def expected_score(rating: float, opponent: float, opponent_rd: float = POSITION_RD) -> float:
    """Glicko-2's expected score of `rating` against `opponent` (with that RD)."""
    mu = (rating - BASE_RATING) / GLICKO2_SCALE
    mu_j = (opponent - BASE_RATING) / GLICKO2_SCALE
    return 1 / (1 + math.exp(-_g(opponent_rd / GLICKO2_SCALE) * (mu - mu_j)))


@dataclass(frozen=True, slots=True)
class RatingPoint:
    """The rating after one rated attempt, at its `ts_ms`."""

    ts_ms: int
    rating: Rating
    before: Rating
    """The rating it was played at (after the idle growth)."""


def update(rating: Rating, position_rating: float, success: bool, days_idle: float) -> Rating:
    """`rating` after one rated attempt (§12.11): idle growth for `days_idle`, then one period
    against the position at `position_rating` with RD `POSITION_RD`, the RD kept within
    `MIN_RD`..`MAX_RD`."""
    before = idle(rating, days_idle)
    after = rate(before, [Game(position_rating, POSITION_RD, 1.0 if success else 0.0)])
    return Rating(after.rating, _clamp_rd(after.rd), after.volatility)


def history(attempts: Iterable[RatedAttempt]) -> tuple[RatingPoint, ...]:
    """The rating after each rated attempt of `attempts` (in log order); unrated ones are
    skipped, also for the idle time."""
    points: list[RatingPoint] = []
    current = Rating()
    previous_ms: int | None = None
    for attempt in attempts:
        if not attempt.rated:
            continue
        days = 0.0 if previous_ms is None else max(0, attempt.ts_ms - previous_ms) / DAY_MS
        before = idle(current, days)
        current = update(current, attempt.position_rating, attempt.success, days)
        points.append(RatingPoint(attempt.ts_ms, current, before))
        previous_ms = attempt.ts_ms
    return tuple(points)


def current(points: Sequence[RatingPoint], now_ms: int | None = None) -> Rating:
    """The rating after the last point (the start rating with none); with `now_ms`, grown by
    the idle time since then, as the next attempt would play it."""
    if not points:
        return Rating()
    last = points[-1]
    if now_ms is None:
        return last.rating
    return idle(last.rating, max(0, now_ms - last.ts_ms) / DAY_MS)
