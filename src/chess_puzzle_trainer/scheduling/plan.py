"""Cycle plans: a strategy's cycles as rows, and a run's start day. See SPEC.md §6.2, §6.3, §8.

A run is planned before it starts: the "Plan your cycles" dialog picks a strategy (with its
parameters), shows one row per planned cycle — its length and the resulting puzzles per day —
and a start day. Editing a row turns the plan into a `custom` one. Everything here is pure, so
the dialog only renders it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from chess_puzzle_trainer.scheduling.strategies import (
    MAX_CYCLES,
    CustomStrategy,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    ScheduleStrategy,
)

DEFAULT_CYCLES = 6
"""Planned cycles for the strategies that have no list of their own (as many as halving)."""
DEFAULT_FIXED_DAYS = 14
DEFAULT_PER_DAY = 25
MAX_START_AHEAD_DAYS = 365
"""How far ahead a run may be planned to start."""


@dataclass(frozen=True, slots=True)
class PlannedCycle:
    number: int
    """1-based position in the run (the program cycle)."""
    days: int
    per_day: int
    """Puzzles a day the cycle asks for when every day is used."""


@dataclass(frozen=True, slots=True)
class Plan:
    """What the plan dialog returns: the run's strategy and its first day."""

    strategy: ScheduleStrategy
    start_day: date


def per_day(strategy: ScheduleStrategy, days: int, puzzle_count: int) -> int:
    """Puzzles a day for a cycle of `days` days."""
    if isinstance(strategy, FixedPerDayStrategy):
        return min(strategy.per_day, puzzle_count)
    return -(-puzzle_count // days)


def plan_rows(strategy: ScheduleStrategy, puzzle_count: int) -> list[PlannedCycle]:
    """One row per planned cycle (`DEFAULT_CYCLES` for an open-ended strategy)."""
    count = strategy.planned_cycles or DEFAULT_CYCLES
    rows = []
    for number in range(1, count + 1):
        days = strategy.cycle_length_days(number, puzzle_count)
        rows.append(PlannedCycle(number, days, per_day(strategy, days, puzzle_count)))
    return rows


def custom_plan(days: list[int] | tuple[int, ...]) -> CustomStrategy:
    """The `custom` strategy with these cycle lengths (what editing a row produces)."""
    if not 1 <= len(days) <= MAX_CYCLES:
        raise ValueError(f"a plan has 1..{MAX_CYCLES} cycles: {len(days)}")
    return CustomStrategy(tuple(days))


def with_cycles(strategy: ScheduleStrategy, cycles: int) -> ScheduleStrategy:
    """`strategy` planned for `cycles` cycles (list-based strategies keep their own list)."""
    if isinstance(strategy, FixedDaysStrategy):
        return FixedDaysStrategy(strategy.days, cycles)
    if isinstance(strategy, FixedPerDayStrategy):
        return FixedPerDayStrategy(strategy.per_day, cycles)
    return strategy


def preset(kind: str) -> ScheduleStrategy:
    """The plan a strategy kind starts from in the dialog."""
    match kind:
        case HalvingStrategy.kind:
            return HalvingStrategy()
        case FixedDaysStrategy.kind:
            return FixedDaysStrategy(DEFAULT_FIXED_DAYS, DEFAULT_CYCLES)
        case FixedPerDayStrategy.kind:
            return FixedPerDayStrategy(DEFAULT_PER_DAY, DEFAULT_CYCLES)
        case CustomStrategy.kind:
            return CustomStrategy(HalvingStrategy.DAYS)
    raise ValueError(f"unknown strategy kind {kind!r}")


def total_days(rows: list[PlannedCycle]) -> int:
    return sum(row.days for row in rows)


def end_day(start_day: date, rows: list[PlannedCycle]) -> date:
    """The last day of the plan if every cycle starts the day after the previous one ends."""
    return start_day + timedelta(days=max(1, total_days(rows)) - 1)
