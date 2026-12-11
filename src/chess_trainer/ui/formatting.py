"""Small display formats shared by the views. See SPEC.md §8."""

from __future__ import annotations

from chess_trainer.i18n import tr, tr_key
from chess_trainer.scheduling import CycleState
from chess_trainer.stats import Streak

SIDE_NAMES = {True: tr_key("openings.white"), False: tr_key("openings.black")}
"""The headers of an opening side (`chess.WHITE`, `chess.BLACK`), §14.4."""


def format_elapsed(milliseconds: int) -> str:
    """`m:ss`, or `h:mm:ss` from one hour on."""
    seconds = max(0, milliseconds) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def cycle_name(cycle: CycleState) -> str:
    """`Cycle 2 of 6` (its place in the run's plan), or `Cycle 7` beyond or without a plan.

    Cycles are numbered within their run (the program cycle, §6.2), not across runs.
    """
    number, planned = cycle.program_cycle, cycle.strategy.planned_cycles
    if number <= planned:
        return tr("cycle.number_of", cycle=number, planned=planned)
    return tr("cycle.number", cycle=number)


def next_cycle_question(set_name: str, cycle: CycleState) -> tuple[str, str, str]:
    """`(title, text, action)` for `Dialogs.confirm` before the run's cycle after the complete
    `cycle` starts (§8): a started cycle cannot be undone, so a stray click must not start it."""
    number = cycle.program_cycle + 1
    days = cycle.strategy.cycle_length_days(number, cycle.puzzle_count)
    return (
        tr("cycle.start_title", cycle=number),
        tr("cycle.start_text", count=days, cycle=number, set=set_name),
        tr("cycle.start", cycle=number),
    )


def streak_text(streak: Streak) -> str:
    """`Streak 12 · best 24`, or `Streak 25 · new best!` when it beats every earlier streak
    (§5.5)."""
    if streak.new_best:
        return tr("streak.line_new_best", current=streak.current)
    return tr("streak.line", current=streak.current, best=streak.best)


def format_score(ratio: float) -> str:
    """A whole percent, but 100% only for exactly 1.0: a score that is not perfect is never
    rounded up to it (§12.12)."""
    return "100%" if ratio >= 1.0 else f"{min(99, round(ratio * 100))}%"


def format_size(size: int) -> str:
    """`815 bytes`, `215 KB`, `2.4 MB` (decimal units, as file managers show them).

    Truncated, never rounded up: a size is never shown bigger than it is (999,999 bytes is
    `999 KB`, not `1000 KB`)."""
    if size < 1000:
        return tr("data.size_bytes", count=size)
    if size < 1_000_000:
        return tr("data.size_kb", value=size // 1000)
    return tr("data.size_mb", value=size // 100_000 / 10)
