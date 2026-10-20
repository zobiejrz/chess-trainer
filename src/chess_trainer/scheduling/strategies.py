"""Pluggable cycle-schedule strategies and the default daily quota. See SPEC.md §6.3, §6.4.

A strategy is an immutable object registered by `kind`; its JSON config (from `to_config`) is
what the event log stores. New strategies are added with `@register_strategy`. Every strategy
plans a fixed number of cycles: a run ends when the last one is complete (§6.2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Protocol, Self

MAX_DAYS = 3650
"""Upper bound for any configured day count (keeps date arithmetic in range)."""
MAX_PER_DAY = 1_000_000
MAX_CYCLES = 100
"""Upper bound for a planned number of cycles."""
DEFAULT_CYCLES = 6
"""Planned cycles of the strategies without a list of their own (as many as halving), and of
their configs recorded before the number of cycles was required (§6.3)."""


@dataclass(frozen=True, slots=True)
class QuotaContext:
    """Inputs to the daily quota, fixed at the start of the local day `today` (§6.4)."""

    today: date
    deadline_day: date
    remaining: int
    """Puzzles unsolved in the cycle at the start of `today`."""
    remaining_days: int
    """`max(1, deadline_day - today + 1)`."""
    puzzle_count: int
    program_cycle: int


def default_daily_quota(ctx: QuotaContext) -> int:
    """`ceil(remaining / remaining_days)` (§6.4)."""
    return -(-ctx.remaining // ctx.remaining_days)


class ScheduleStrategy(Protocol):
    kind: ClassVar[str]

    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int: ...

    def daily_quota(self, ctx: QuotaContext) -> int: ...

    @property
    def planned_cycles(self) -> int:
        """Cycles in the run's plan; the run ends when the last one is complete (§6.2)."""
        ...

    def to_config(self) -> dict[str, object]:
        """JSON-serialisable config, including `"kind"`."""
        ...

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self: ...


class StrategyConfigError(ValueError):
    """A strategy config is malformed or names an unknown kind."""


_REGISTRY: dict[str, type[ScheduleStrategy]] = {}


def register_strategy[S: type[ScheduleStrategy]](cls: S) -> S:
    """Class decorator: make `cls` loadable by `strategy_from_config`."""
    if cls.kind in _REGISTRY:
        raise ValueError(f"strategy kind {cls.kind!r} is already registered")
    _REGISTRY[cls.kind] = cls
    return cls


def registered_kinds() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def strategy_from_config(config: Mapping[str, object]) -> ScheduleStrategy:
    kind = config.get("kind")
    if not isinstance(kind, str):
        raise StrategyConfigError(f"strategy config has no kind: {dict(config)!r}")
    try:
        cls = _REGISTRY[kind]
    except KeyError:
        raise StrategyConfigError(f"unknown strategy kind {kind!r}") from None
    return cls.from_config(config)


def default_strategy() -> ScheduleStrategy:
    return HalvingStrategy()


# --- validation helpers ------------------------------------------------------------------


def _fields(
    cls: type[ScheduleStrategy],
    config: Mapping[str, object],
    *names: str,
    optional: tuple[str, ...] = (),
) -> None:
    if config.get("kind", cls.kind) != cls.kind:
        raise StrategyConfigError(f"not a {cls.kind!r} config: {dict(config)!r}")
    unknown = set(config) - {"kind", *names, *optional}
    missing = {*names} - set(config)
    if unknown or missing:
        extra = f" (optionally {sorted(optional)})" if optional else ""
        raise StrategyConfigError(
            f"{cls.kind!r} config needs exactly {sorted(names)}{extra}: {dict(config)!r}"
        )


def _cycles(value: object) -> int:
    """A planned number of cycles; a config without one (recorded before it was required)
    plans `DEFAULT_CYCLES`."""
    return DEFAULT_CYCLES if value is None else _count(value, "cycles", MAX_CYCLES)


def _count(value: object, what: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise StrategyConfigError(f"{what} must be an integer in 1..{maximum}: {value!r}")
    return value


def _day_list(value: object) -> tuple[int, ...]:
    if isinstance(value, str | bytes) or not isinstance(value, Sequence) or not value:
        raise StrategyConfigError(f"days must be a non-empty list: {value!r}")
    if len(value) > MAX_CYCLES:
        raise StrategyConfigError(f"days lists at most {MAX_CYCLES} cycles: {len(value)}")
    return tuple(_count(d, "days", MAX_DAYS) for d in value)


def _from_list(days: tuple[int, ...], program_cycle: int) -> int:
    if program_cycle < 1:
        raise ValueError(f"program cycle must be ≥ 1: {program_cycle}")
    return days[min(program_cycle, len(days)) - 1]


# --- built-in strategies (§6.3) ----------------------------------------------------------


@register_strategy
@dataclass(frozen=True, slots=True)
class HalvingStrategy:
    """The book schedule: six cycles of 28, 14, 7, 4, 2 and 1 days."""

    kind: ClassVar[str] = "halving"
    DAYS: ClassVar[tuple[int, ...]] = (28, 14, 7, 4, 2, 1)

    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int:
        return _from_list(self.DAYS, program_cycle)

    def daily_quota(self, ctx: QuotaContext) -> int:
        return default_daily_quota(ctx)

    @property
    def planned_cycles(self) -> int:
        return len(self.DAYS)

    def to_config(self) -> dict[str, object]:
        return {"kind": self.kind}

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self:
        _fields(cls, config)
        return cls()


@register_strategy
@dataclass(frozen=True, slots=True)
class FixedDaysStrategy:
    """Every cycle lasts `days` days, for `cycles` cycles."""

    kind: ClassVar[str] = "fixed_days"
    days: int
    cycles: int = DEFAULT_CYCLES

    def __post_init__(self) -> None:
        _count(self.days, "days", MAX_DAYS)
        _count(self.cycles, "cycles", MAX_CYCLES)

    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int:
        return self.days

    def daily_quota(self, ctx: QuotaContext) -> int:
        return default_daily_quota(ctx)

    @property
    def planned_cycles(self) -> int:
        return self.cycles

    def to_config(self) -> dict[str, object]:
        return {"kind": self.kind, "days": self.days, "cycles": self.cycles}

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self:
        _fields(cls, config, "days", optional=("cycles",))
        return cls(_count(config["days"], "days", MAX_DAYS), _cycles(config.get("cycles")))


@register_strategy
@dataclass(frozen=True, slots=True)
class FixedPerDayStrategy:
    """`per_day` puzzles every day, for `cycles` cycles; the cycle length is nominal."""

    kind: ClassVar[str] = "fixed_per_day"
    per_day: int
    cycles: int = DEFAULT_CYCLES

    def __post_init__(self) -> None:
        _count(self.per_day, "per_day", MAX_PER_DAY)
        _count(self.cycles, "cycles", MAX_CYCLES)

    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int:
        return -(-puzzle_count // self.per_day)

    def daily_quota(self, ctx: QuotaContext) -> int:
        return min(self.per_day, ctx.remaining)

    @property
    def planned_cycles(self) -> int:
        return self.cycles

    def to_config(self) -> dict[str, object]:
        return {"kind": self.kind, "per_day": self.per_day, "cycles": self.cycles}

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self:
        _fields(cls, config, "per_day", optional=("cycles",))
        return cls(_count(config["per_day"], "per_day", MAX_PER_DAY), _cycles(config.get("cycles")))


@register_strategy
@dataclass(frozen=True, slots=True)
class CustomStrategy:
    """Cycle *n* lasts `days[n - 1]` days; the plan has `len(days)` cycles."""

    kind: ClassVar[str] = "custom"
    days: tuple[int, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "days", _day_list(self.days))

    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int:
        return _from_list(self.days, program_cycle)

    def daily_quota(self, ctx: QuotaContext) -> int:
        return default_daily_quota(ctx)

    @property
    def planned_cycles(self) -> int:
        return len(self.days)

    def to_config(self) -> dict[str, object]:
        return {"kind": self.kind, "days": list(self.days)}

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self:
        _fields(cls, config, "days")
        return cls(_day_list(config["days"]))
