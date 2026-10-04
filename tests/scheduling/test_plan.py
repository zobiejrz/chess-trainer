"""Plan rows from strategies, and the optional cycle counts (SPEC.md §6.3, §8)."""

from datetime import date

import pytest

from chess_puzzle_trainer.scheduling import (
    DEFAULT_CYCLES,
    MAX_CYCLES,
    CustomStrategy,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    PlannedCycle,
    StrategyConfigError,
    custom_plan,
    end_day,
    plan_rows,
    preset,
    strategy_from_config,
    total_days,
    with_cycles,
)


def test_halving_rows() -> None:
    rows = plan_rows(HalvingStrategy(), 500)
    assert [row.days for row in rows] == [28, 14, 7, 4, 2, 1]
    assert [row.per_day for row in rows] == [18, 36, 72, 125, 250, 500]
    assert rows[0] == PlannedCycle(1, 28, 18)
    assert total_days(rows) == 56


def test_fixed_days_rows_follow_the_cycle_count() -> None:
    assert len(plan_rows(FixedDaysStrategy(10), 100)) == DEFAULT_CYCLES  # open-ended
    rows = plan_rows(FixedDaysStrategy(10, 3), 100)
    assert [(row.number, row.days, row.per_day) for row in rows] == [
        (1, 10, 10),
        (2, 10, 10),
        (3, 10, 10),
    ]


def test_fixed_per_day_rows() -> None:
    rows = plan_rows(FixedPerDayStrategy(30, 2), 100)
    assert [(row.days, row.per_day) for row in rows] == [(4, 30), (4, 30)]
    assert plan_rows(FixedPerDayStrategy(500, 1), 100)[0].per_day == 100  # never above the set


def test_custom_rows_and_plan() -> None:
    plan = custom_plan([7, 3])
    assert plan == CustomStrategy((7, 3))
    assert [row.days for row in plan_rows(plan, 21)] == [7, 3]
    with pytest.raises(ValueError):
        custom_plan([])
    with pytest.raises(ValueError):
        custom_plan([1] * (MAX_CYCLES + 1))


def test_presets_and_cycle_counts() -> None:
    assert preset("halving") == HalvingStrategy()
    assert preset("fixed_days") == FixedDaysStrategy(14, DEFAULT_CYCLES)
    assert preset("fixed_per_day") == FixedPerDayStrategy(25, DEFAULT_CYCLES)
    assert preset("custom") == CustomStrategy(HalvingStrategy.DAYS)
    with pytest.raises(ValueError):
        preset("lunar")
    assert with_cycles(FixedDaysStrategy(5), 2) == FixedDaysStrategy(5, 2)
    assert with_cycles(FixedPerDayStrategy(5), 2) == FixedPerDayStrategy(5, 2)
    assert with_cycles(HalvingStrategy(), 2) == HalvingStrategy()


def test_end_day_assumes_back_to_back_cycles() -> None:
    rows = plan_rows(CustomStrategy((3, 2)), 10)
    assert end_day(date(2026, 10, 3), rows) == date(2026, 10, 7)


@pytest.mark.parametrize(
    "strategy",
    [FixedDaysStrategy(7, 4), FixedPerDayStrategy(20, 3), FixedDaysStrategy(7)],
)
def test_cycle_counts_round_trip(strategy: FixedDaysStrategy | FixedPerDayStrategy) -> None:
    config = strategy.to_config()
    assert ("cycles" in config) == (strategy.cycles is not None)
    assert strategy_from_config(config) == strategy
    assert strategy.planned_cycles == strategy.cycles


@pytest.mark.parametrize(
    "config",
    [
        {"kind": "fixed_days", "days": 7, "cycles": 0},
        {"kind": "fixed_days", "days": 7, "cycles": MAX_CYCLES + 1},
        {"kind": "fixed_per_day", "per_day": 5, "cycles": "6"},
        {"kind": "fixed_days", "days": 7, "rounds": 3},
        {"kind": "custom", "days": [1] * (MAX_CYCLES + 1)},
    ],
)
def test_invalid_plans_are_rejected(config: dict[str, object]) -> None:
    with pytest.raises(StrategyConfigError):
        strategy_from_config(config)
