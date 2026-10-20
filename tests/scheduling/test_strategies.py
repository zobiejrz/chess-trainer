import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Self

import pytest

from chess_trainer.scheduling import (
    CustomStrategy,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    QuotaContext,
    ScheduleStrategy,
    StrategyConfigError,
    default_daily_quota,
    default_strategy,
    register_strategy,
    registered_kinds,
    strategy_from_config,
)
from chess_trainer.scheduling import strategies as strategies_module


def ctx(remaining: int, remaining_days: int) -> QuotaContext:
    today = date(2026, 10, 3)
    return QuotaContext(today, today, remaining, remaining_days, 1128, 1)


def lengths(strategy: ScheduleStrategy, puzzle_count: int = 1128, cycles: int = 8) -> list[int]:
    return [strategy.cycle_length_days(n, puzzle_count) for n in range(1, cycles + 1)]


def test_halving_is_the_default() -> None:
    strategy = default_strategy()
    assert strategy == HalvingStrategy()
    assert lengths(strategy) == [28, 14, 7, 4, 2, 1, 1, 1]
    assert strategy.planned_cycles == 6
    assert strategy.to_config() == {"kind": "halving"}


def test_fixed_days() -> None:
    strategy = FixedDaysStrategy(5)
    assert lengths(strategy, cycles=3) == [5, 5, 5]
    assert strategy.planned_cycles == 6  # every plan ends
    assert strategy.to_config() == {"kind": "fixed_days", "days": 5, "cycles": 6}
    assert FixedDaysStrategy(5, 3).planned_cycles == 3


def test_fixed_per_day() -> None:
    strategy = FixedPerDayStrategy(25)
    assert strategy.cycle_length_days(1, 1128) == 46  # ceil(1128 / 25)
    assert strategy.cycle_length_days(3, 100) == 4
    assert strategy.planned_cycles == 6
    assert strategy.daily_quota(ctx(remaining=100, remaining_days=1)) == 25
    assert strategy.daily_quota(ctx(remaining=7, remaining_days=3)) == 7
    assert strategy.to_config() == {"kind": "fixed_per_day", "per_day": 25, "cycles": 6}


def test_configs_without_cycles_plan_six() -> None:
    """Recorded before the number of cycles was required (§6.3)."""
    assert strategy_from_config({"kind": "fixed_days", "days": 7}) == FixedDaysStrategy(7, 6)
    assert strategy_from_config({"kind": "fixed_per_day", "per_day": 9}).planned_cycles == 6


@pytest.mark.parametrize("cycles", [None, 0, 101, True])
def test_cycles_are_required(cycles: object) -> None:
    with pytest.raises(StrategyConfigError):
        FixedDaysStrategy(7, cycles)  # type: ignore[arg-type]


def test_custom() -> None:
    strategy = CustomStrategy((10, 5, 3))
    assert lengths(strategy, cycles=5) == [10, 5, 3, 3, 3]
    assert strategy.planned_cycles == 3
    assert strategy.to_config() == {"kind": "custom", "days": [10, 5, 3]}
    assert CustomStrategy([10, 5, 3]) == strategy  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("remaining", "days", "quota"),
    [(1128, 28, 41), (1128, 1, 1128), (10, 4, 3), (8, 4, 2), (0, 5, 0), (1, 30, 1)],
)
def test_default_daily_quota(remaining: int, days: int, quota: int) -> None:
    assert default_daily_quota(ctx(remaining, days)) == quota
    assert HalvingStrategy().daily_quota(ctx(remaining, days)) == quota
    assert FixedDaysStrategy(3).daily_quota(ctx(remaining, days)) == quota
    assert CustomStrategy((3,)).daily_quota(ctx(remaining, days)) == quota


def test_program_cycle_must_be_positive() -> None:
    with pytest.raises(ValueError):
        HalvingStrategy().cycle_length_days(0, 10)


@pytest.mark.parametrize(
    "strategy",
    [HalvingStrategy(), FixedDaysStrategy(9), FixedPerDayStrategy(40), CustomStrategy((7, 1))],
)
def test_config_round_trip(strategy: ScheduleStrategy) -> None:
    config = json.loads(json.dumps(strategy.to_config()))
    assert strategy_from_config(config) == strategy
    assert type(strategy).from_config(config) == strategy


def test_registry() -> None:
    assert set(registered_kinds()) >= {"halving", "fixed_days", "fixed_per_day", "custom"}


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"kind": 3},
        {"kind": "nope"},
        {"kind": "halving", "days": 3},
        {"kind": "fixed_days"},
        {"kind": "fixed_days", "days": 0},
        {"kind": "fixed_days", "days": 2.0},
        {"kind": "fixed_days", "days": True},
        {"kind": "fixed_days", "days": "3"},
        {"kind": "fixed_days", "days": 3651},
        {"kind": "fixed_days", "days": 3, "extra": 1},
        {"kind": "fixed_days", "days": 3, "cycles": 0},
        {"kind": "fixed_per_day", "per_day": 0},
        {"kind": "custom", "days": []},
        {"kind": "custom", "days": "28"},
        {"kind": "custom", "days": [28, 0]},
        {"kind": "custom", "days": 28},
    ],
)
def test_invalid_configs(config: Mapping[str, object]) -> None:
    with pytest.raises(StrategyConfigError):
        strategy_from_config(config)


def test_from_config_checks_kind() -> None:
    with pytest.raises(StrategyConfigError):
        FixedDaysStrategy.from_config({"kind": "custom", "days": 3})
    assert FixedDaysStrategy.from_config({"days": 3}) == FixedDaysStrategy(3)


@pytest.mark.parametrize(
    "build",
    [
        lambda: FixedDaysStrategy(0),
        lambda: FixedPerDayStrategy(-1),
        lambda: CustomStrategy(()),
        lambda: CustomStrategy((3, 0)),
    ],
)
def test_constructors_validate(build: Callable[[], ScheduleStrategy]) -> None:
    with pytest.raises(StrategyConfigError):
        build()


def test_register_a_new_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(strategies_module, "_REGISTRY", dict(strategies_module._REGISTRY))

    @register_strategy
    @dataclass(frozen=True)
    class Weekly:
        kind: ClassVar[str] = "weekly"

        def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int:
            return 7

        def daily_quota(self, ctx: QuotaContext) -> int:
            return ctx.remaining

        @property
        def planned_cycles(self) -> int:
            return 4

        def to_config(self) -> dict[str, object]:
            return {"kind": self.kind}

        @classmethod
        def from_config(cls, config: Mapping[str, object]) -> Self:
            return cls()

    assert strategy_from_config({"kind": "weekly"}) == Weekly()
    with pytest.raises(ValueError, match="already registered"):
        register_strategy(Weekly)
