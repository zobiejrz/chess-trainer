"""Grouping keys for win/draw/loss by day of week and time of day. See SPEC.md §13.9.

Ported from the report notebook's `chess_report/schedule.py`. Keys are numbers, not labels
(the UI names them per language): weekday 0 = Monday … 6 = Sunday, and four 6-hour buckets
of the day. Both come from the game's end time shifted by `utc_offset_s`; the notebook used
UTC, which is `utc_offset_s=0`. Use with `stats.summarize_record`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from chess_puzzle_trainer.player_eval.models import Game

DAYS_OF_WEEK = 7
TIME_OF_DAY_BUCKETS = ((0, 6), (6, 12), (12, 18), (18, 24))
"""`(start hour inclusive, end hour exclusive)`: night, morning, afternoon, evening."""


def _end(game: Game, utc_offset_s: int) -> datetime:
    return datetime.fromtimestamp(game.end_time / 1000, UTC) + timedelta(seconds=utc_offset_s)


def day_of_week(game: Game, utc_offset_s: int = 0) -> int:
    """The weekday the game ended on (0 = Monday)."""
    return _end(game, utc_offset_s).weekday()


def time_of_day_bucket(game: Game, utc_offset_s: int = 0) -> int:
    """Index into `TIME_OF_DAY_BUCKETS` of the hour the game ended in."""
    hour = _end(game, utc_offset_s).hour
    for index, (start_hour, end_hour) in enumerate(TIME_OF_DAY_BUCKETS):
        if start_hour <= hour < end_hour:
            return index
    raise AssertionError(f"unreachable: hour {hour} not in any bucket")
