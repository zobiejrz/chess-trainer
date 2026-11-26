"""Normalized game model, accounts and report criteria. See SPEC.md §13.2 and §13.3.

Every statistic reads only these types; the platform adapters map raw API data onto them and
turn anything they cannot map into an `Excluded` instead of raising.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from chess_trainer import chesscore
from chess_trainer.clock import Clock, check_rollover_hour

MIN_LAST_GAMES = 10
MAX_LAST_GAMES = 1000
MAX_WINDOW_YEARS = 5

_MS_PER_DAY = 86_400_000
_MS_PER_HOUR = 3_600_000
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_PLATFORM_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class Platform(StrEnum):
    CHESS_COM = "chess.com"
    LICHESS = "lichess"


class Outcome(StrEnum):
    """A game's result from one player's side."""

    WIN = "win"
    DRAW = "draw"
    LOSS = "loss"

    def flipped(self) -> Outcome:
        if self is Outcome.WIN:
            return Outcome.LOSS
        if self is Outcome.LOSS:
            return Outcome.WIN
        return self


class Termination(StrEnum):
    CHECKMATE = "checkmate"
    RESIGNATION = "resignation"
    TIMEOUT = "timeout"
    TIMEOUT_VS_INSUFFICIENT = "timeout_vs_insufficient"
    ABANDONED = "abandoned"
    STALEMATE = "stalemate"
    INSUFFICIENT_MATERIAL = "insufficient_material"
    REPETITION = "repetition"
    FIFTY_MOVES = "fifty_moves"
    AGREEMENT = "agreement"
    OTHER = "other"


class TimeClass(StrEnum):
    BULLET = "bullet"
    BLITZ = "blitz"
    RAPID = "rapid"
    CLASSICAL = "classical"
    DAILY = "daily"


class ExclusionReason(StrEnum):
    """Why an adapter did not turn a downloaded game into a `Game` (counted per reason)."""

    UNKNOWN_RESULT = "unknown_result"
    VARIANT = "variant"
    START_POSITION = "start_position"
    BAD_MOVES = "bad_moves"
    NOT_PLAYED = "not_played"
    """Aborted, never started, or still in progress."""
    COMPUTER_OPPONENT = "computer_opponent"
    MALFORMED = "malformed"
    """A required field is missing or has an unexpected value."""


@dataclass(frozen=True, slots=True)
class Excluded:
    reason: ExclusionReason
    game_id: str | None = None
    end_time: int | None = None
    """When the game ended (UTC ms), if the platform's record says: adapters drop excluded
    games outside the fetched range like games (§13.8), unknown ones always count."""

    def ended_in(self, since_ms: int, until_ms: int) -> bool:
        """Whether the game ended in `[since_ms, until_ms]`, or the end time is unknown."""
        return self.end_time is None or since_ms <= self.end_time <= until_ms


@dataclass(frozen=True, slots=True)
class Account:
    """One of the user's own accounts (§13.3). Identity is `(platform, platform_id)`."""

    platform: Platform
    username: str
    platform_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.platform, Platform):
            raise ValueError(f"unknown platform: {self.platform!r}")
        if not isinstance(self.username, str) or not _PLATFORM_ID.fullmatch(self.username):
            raise ValueError(f"invalid username: {self.username!r}")
        if not isinstance(self.platform_id, str) or not _PLATFORM_ID.fullmatch(self.platform_id):
            raise ValueError(f"invalid platform id: {self.platform_id!r}")

    @property
    def key(self) -> tuple[Platform, str]:
        return self.platform, self.platform_id


@dataclass(frozen=True, slots=True)
class Side:
    name: str
    rating: int | None
    result_code: str
    """The platform's own result code for this side, kept for diagnostics."""


@dataclass(frozen=True, slots=True)
class Opening:
    name: str
    eco: str
    book_ply: int

    def __post_init__(self) -> None:
        if self.book_ply < 0:
            raise ValueError(f"book_ply must be >= 0: {self.book_ply}")


@dataclass(frozen=True, slots=True)
class Game:
    """A finished standard-chess game from the initial position. Identity: `(platform, id)`."""

    id: str
    platform: Platform
    white: Side
    black: Side
    outcome: Outcome
    """From White's side; use `outcome_for` for a player's view."""
    termination: Termination
    time_class: TimeClass
    time_control: str
    rated: bool
    end_time: int
    """UTC epoch ms."""
    opening: Opening
    moves: tuple[chesscore.Move, ...]
    clocks: tuple[int | None, ...]
    """Remaining centiseconds after each ply, `None` where missing; empty: no clock data."""

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("game id must not be empty")
        if self.end_time < 0:
            raise ValueError(f"end_time must be >= 0: {self.end_time}")
        if self.clocks and len(self.clocks) != len(self.moves):
            raise ValueError(f"{len(self.clocks)} clocks for {len(self.moves)} plies")
        if any(c is not None and c < 0 for c in self.clocks):
            raise ValueError("clock values must be >= 0")

    @property
    def key(self) -> tuple[Platform, str]:
        return self.platform, self.id

    def color_of(self, player: Account) -> chesscore.Color:
        """The colour `player` had; `ValueError` if they did not play this game."""
        if player.platform is self.platform:
            name = player.username.casefold()
            if self.white.name.casefold() == name:
                return chesscore.WHITE
            if self.black.name.casefold() == name:
                return chesscore.BLACK
        raise ValueError(f"{player.username} did not play game {self.id}")

    def outcome_for(self, player: Account) -> Outcome:
        return self.outcome if self.color_of(player) == chesscore.WHITE else self.outcome.flipped()

    def opponent_of(self, player: Account) -> Side:
        return self.black if self.color_of(player) == chesscore.WHITE else self.white


class WindowKind(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"
    CUSTOM = "custom"


@dataclass(frozen=True, slots=True)
class LastGames:
    """The player's `n` most recent matching games."""

    n: int

    def __post_init__(self) -> None:
        if isinstance(self.n, bool) or not isinstance(self.n, int):
            raise ValueError(f"game count must be an integer: {self.n!r}")
        if not MIN_LAST_GAMES <= self.n <= MAX_LAST_GAMES:
            raise ValueError(f"game count must be in {MIN_LAST_GAMES}..{MAX_LAST_GAMES}: {self.n}")


@dataclass(frozen=True, slots=True)
class Window:
    """A range of local days: the last day/week/… up to today, or a custom `start..end`.

    `start` and `end` (both inclusive) are given for `CUSTOM` only.
    """

    kind: WindowKind
    start: date | None = None
    end: date | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, WindowKind):
            raise ValueError(f"unknown window kind: {self.kind!r}")
        if self.kind is not WindowKind.CUSTOM:
            if self.start is not None or self.end is not None:
                raise ValueError(f"a {self.kind} window takes no dates")
            return
        if self.start is None or self.end is None:
            raise ValueError("a custom window needs a start and an end")
        if self.end < self.start:
            raise ValueError(f"window ends before it starts: {self.start}..{self.end}")
        if self.end >= add_months(self.start, 12 * MAX_WINDOW_YEARS):
            raise ValueError(f"a window spans at most {MAX_WINDOW_YEARS} years")

    def days(self, today: date) -> tuple[date, date]:
        """The first and last local day (inclusive) when the local day is `today`."""
        if self.kind is WindowKind.CUSTOM:
            assert self.start is not None and self.end is not None
            return self.start, self.end
        if self.kind is WindowKind.DAY:
            return today, today
        if self.kind is WindowKind.WEEK:
            return today - timedelta(days=6), today
        months = {WindowKind.MONTH: 1, WindowKind.QUARTER: 3, WindowKind.YEAR: 12}[self.kind]
        return add_months(today, -months) + timedelta(days=1), today

    def resolve(self, clock: Clock, rollover_hour: int) -> tuple[date, date]:
        """`days` for the current local day of `clock` (§6.1 rollover)."""
        return self.days(clock.now().local_day(rollover_hour))


Selection = LastGames | Window


@dataclass(frozen=True, slots=True)
class ReportCriteria:
    """What one report covers: one player, one time class, and a game selection (§13.2)."""

    player: Account
    time_class: TimeClass
    selection: Selection
    rated_only: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.time_class, TimeClass):
            raise ValueError(f"unknown time class: {self.time_class!r}")
        if not isinstance(self.selection, LastGames | Window):
            raise ValueError(f"unknown selection: {self.selection!r}")


def add_months(day: date, months: int) -> date:
    """`day` moved by whole calendar months, clamped to the end of a shorter month."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def day_bounds_ms(
    first: date, last: date, utc_offset_s: int, rollover_hour: int
) -> tuple[int, int]:
    """UTC epoch ms `[start, end)` of the local days `first..last` (§6.1)."""
    check_rollover_hour(rollover_hour)

    def start_of(day: date) -> int:
        local_ms = (day.toordinal() - _EPOCH_ORDINAL) * _MS_PER_DAY + rollover_hour * _MS_PER_HOUR
        return local_ms - utc_offset_s * 1000

    return start_of(first), start_of(last + timedelta(days=1))
