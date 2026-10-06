"""Time management: seconds per move by phase, and results by who had more time at the start
of the endgame. See SPEC.md §13.9.

Ported from the report notebook's `chess_report/time_management.py`; the clocks come from
`Game.clocks` (remaining centiseconds after each ply) instead of PGN `[%clk]` comments. The
phase boundaries are the same as every other phase-based stat: the opening ends at
`opening_phase_end_ply`, the endgame starts after `capitalization_window_end_ply`.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from chess_puzzle_trainer.player_eval.models import Account, Game, Outcome
from chess_puzzle_trainer.player_eval.stats.confidence import t_interval_mean
from chess_puzzle_trainer.player_eval.stats.stats import (
    Color,
    capitalization_window_end_ply,
    opening_phase_end_ply,
    player_color,
    player_outcome,
)

PHASES = ("opening", "middlegame", "endgame")
OVERALL = "overall"
TIME_ADVANTAGE_BUCKETS = ("ahead", "behind", "even")

_TIME_CONTROL = re.compile(r"^(\d+)(?:\+(\d+))?$")


def parse_time_control(time_control: str) -> tuple[int, int] | None:
    """`(base seconds, increment seconds)` of a real-time control ("600" or "600+5"); `None`
    for anything else (e.g. a daily "1/259200"), whose games are skipped: the clock
    bookkeeping assumes a fixed allotment plus a fixed increment."""
    match = _TIME_CONTROL.match(time_control)
    if not match:
        return None
    return int(match[1]), int(match[2]) if match[2] else 0


def clock_seconds_by_ply(game: Game) -> dict[int, float]:
    """`{ply: seconds remaining}` for every ply with a clock reading, 1-based (ply 1 = White's
    first move)."""
    return {ply: cs / 100 for ply, cs in enumerate(game.clocks, start=1) if cs is not None}


def _phase(ply: int, opening_end_ply: int, endgame_start_ply: int) -> str:
    if ply <= opening_end_ply:
        return "opening"
    if ply <= endgame_start_ply:
        return "middlegame"
    return "endgame"


def _time_spent_per_ply(
    clocks_by_ply: Mapping[int, float], base_seconds: int, increment_seconds: int
) -> Iterator[tuple[int, Color, float]]:
    """`(ply, colour, seconds spent)` for every ply whose own reading is known and whose
    previous same-colour reading is known or is that colour's first move (timed against the
    starting allotment). A ply after a gap is skipped: the gap's time cannot be split."""
    for ply in sorted(clocks_by_ply):
        current = clocks_by_ply[ply]
        color: Color = "white" if ply % 2 == 1 else "black"

        previous_ply = ply - 2
        previous = base_seconds if previous_ply < 1 else clocks_by_ply.get(previous_ply)
        if previous is None:
            continue

        spent = previous - current + increment_seconds
        yield ply, color, max(spent, 0.0)


@dataclass(frozen=True, slots=True)
class PhaseTime:
    avg_seconds_per_move: float
    moves: int
    avg_seconds_per_move_ci: tuple[float, float] | None
    """t interval on the mean, each timed move a sample. Moves of a game are not independent
    (a slow move often follows another), so it is approximate. `None` under 2 moves."""


def _average(times: Sequence[float]) -> PhaseTime:
    moves = len(times)
    ci = t_interval_mean(times)
    return PhaseTime(
        avg_seconds_per_move=sum(times) / moves if moves else 0.0,
        moves=moves,
        avg_seconds_per_move_ci=(ci[1], ci[2]) if ci else None,
    )


def analyze_time_management_by_phase(
    games: Sequence[Game], player: Account
) -> tuple[dict[str, dict[str, PhaseTime]], int]:
    """Average seconds per move in each phase for the player (`"user"`) and the opponent,
    plus `"overall"` from the pooled moves (not the mean of the phase means). Games without a
    real-time control or without clock data are skipped. Returns `(by_phase, games_skipped)`."""
    totals: dict[str, dict[str, list[float]]] = {
        phase: {"user": [], "opponent": []} for phase in PHASES
    }
    games_skipped = 0

    for game in games:
        parsed_time_control = parse_time_control(game.time_control)
        clocks_by_ply = clock_seconds_by_ply(game)
        if parsed_time_control is None or not clocks_by_ply:
            games_skipped += 1
            continue
        base_seconds, increment_seconds = parsed_time_control

        user_color = player_color(game, player)
        opening_end_ply = opening_phase_end_ply(game)
        endgame_start_ply = capitalization_window_end_ply(game)

        for ply, color, spent in _time_spent_per_ply(
            clocks_by_ply, base_seconds, increment_seconds
        ):
            phase = _phase(ply, opening_end_ply, endgame_start_ply)
            who = "user" if color == user_color else "opponent"
            totals[phase][who].append(spent)

    by_phase = {
        phase: {who: _average(totals[phase][who]) for who in ("user", "opponent")}
        for phase in PHASES
    }
    by_phase[OVERALL] = {
        who: _average([spent for phase in PHASES for spent in totals[phase][who]])
        for who in ("user", "opponent")
    }
    return by_phase, games_skipped


def _clock_at_or_before(
    clocks_by_ply: Mapping[int, float], max_ply: int, color: Color
) -> float | None:
    """`color`'s reading at its last move at or before `max_ply`; `None` if there is none
    (the game, or its clock data, did not get that far)."""
    color_moved_at_max_ply = (max_ply % 2 == 1) == (color == "white")
    target_ply = max_ply if color_moved_at_max_ply else max_ply - 1
    if target_ply < 1:
        return None
    return clocks_by_ply.get(target_ply)


def analyze_time_advantage_record(
    games: Sequence[Game], player: Account
) -> tuple[dict[str, Counter[Outcome]], int]:
    """Win/draw/loss by whether the player had more (`"ahead"`), less (`"behind"`) or exactly
    as much (`"even"`) time as the opponent at the start of the endgame. Games that never got
    there or lack clock / time-control data are excluded and counted.
    Returns `(record, games_excluded)`."""
    record: dict[str, Counter[Outcome]] = {bucket: Counter() for bucket in TIME_ADVANTAGE_BUCKETS}
    games_excluded = 0

    for game in games:
        parsed_time_control = parse_time_control(game.time_control)
        clocks_by_ply = clock_seconds_by_ply(game)
        if parsed_time_control is None or not clocks_by_ply:
            games_excluded += 1
            continue

        user_color = player_color(game, player)
        opponent_color: Color = "black" if user_color == "white" else "white"
        endgame_start_ply = capitalization_window_end_ply(game)

        user_remaining = _clock_at_or_before(clocks_by_ply, endgame_start_ply, user_color)
        opponent_remaining = _clock_at_or_before(clocks_by_ply, endgame_start_ply, opponent_color)
        if user_remaining is None or opponent_remaining is None:
            games_excluded += 1
            continue

        if user_remaining > opponent_remaining:
            bucket = "ahead"
        elif user_remaining < opponent_remaining:
            bucket = "behind"
        else:
            bucket = "even"

        record[bucket][player_outcome(game, player)] += 1

    return record, games_excluded
