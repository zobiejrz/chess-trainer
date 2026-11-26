"""What every platform adapter provides. See SPEC.md §13.8.

Adapters turn platform API data into the normalized model (`models.py`) and reach the network
only through `http.HttpClient`. Anything in a downloaded game they cannot map becomes an
`Excluded`; a profile they cannot read raises `NetworkError(BAD_RESPONSE)`.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Generator, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from chess_trainer.player_eval.cache.game_store import Month, MonthValidators
from chess_trainer.player_eval.http import ErrorKind, FetchContext, NetworkError
from chess_trainer.player_eval.models import (
    Account,
    Excluded,
    ExclusionReason,
    Game,
    Platform,
    TimeClass,
)


class AccountProblem(StrEnum):
    NOT_FOUND = "not_found"
    CLOSED = "closed"
    TOS_VIOLATION = "tos_violation"


class AccountError(Exception):
    """The account cannot be added: it does not exist, is closed, or was banned."""

    def __init__(self, problem: AccountProblem, username: str) -> None:
        super().__init__(f"{problem.value}: {username}")
        self.problem = problem
        self.username = username


@dataclass(frozen=True, slots=True)
class TimeClassStats:
    """`None` where the platform does not say."""

    rating: int | None = None
    best: int | None = None
    games: int | None = None
    wins: int | None = None
    draws: int | None = None
    losses: int | None = None


@dataclass(frozen=True, slots=True)
class ProfileStats:
    account: Account
    real_name: str | None = None
    avatar_url: str | None = None
    joined_ms: int | None = None
    last_online_ms: int | None = None
    country: str | None = None
    """Two-letter code as the platform gives it (lichess may use others, e.g. `_earth`)."""
    per_class: Mapping[TimeClass, TimeClassStats] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MonthFetched:
    """chess.com: one monthly archive is done (all its games in range were yielded before
    this), with the validators for a later conditional refetch."""

    month: Month
    validators: MonthValidators
    not_modified: bool
    """The server answered 304: the cached games of the month are still complete."""


FetchItem = Game | Excluded | MonthFetched


class PlatformAdapter(Protocol):
    platform: Platform

    def validate_account(self, username: str, ctx: FetchContext) -> Account:
        """The account for `username`; `AccountError` if it cannot be added."""
        ...

    def get_profile_stats(self, account: Account, ctx: FetchContext) -> ProfileStats: ...

    def probe_game_count(self, account: Account, ctx: FetchContext) -> int | None:
        """The platform's count of the account's standard-chess games (one cheap request),
        for comparing with the cached count (staleness, SPEC §13.5)."""
        ...

    def fetch_games(
        self,
        account: Account,
        since_ms: int,
        until_ms: int,
        ctx: FetchContext,
        *,
        validators: Mapping[Month, MonthValidators] | None = None,
    ) -> Generator[FetchItem]:
        """Every finished game of the account that ended in `[since_ms, until_ms]`, newest
        first, as `Game` or `Excluded`. Closing the iterator early stops the download."""
        ...


@dataclass(frozen=True, slots=True)
class FetchedGames:
    games: tuple[Game, ...]
    excluded: Counter[ExclusionReason]
    months: tuple[MonthFetched, ...]


def collect(items: Iterable[FetchItem]) -> FetchedGames:
    """Drain a fetch: the games, the excluded count per reason, the finished months."""
    games: list[Game] = []
    excluded: Counter[ExclusionReason] = Counter()
    months: list[MonthFetched] = []
    for item in items:
        if isinstance(item, Game):
            games.append(item)
        elif isinstance(item, Excluded):
            excluded[item.reason] += 1
        else:
            months.append(item)
    return FetchedGames(tuple(games), excluded, tuple(months))


def track(item: Game | Excluded, ctx: FetchContext) -> Game | Excluded:
    """Count a parsed game in the fetch's progress."""
    if isinstance(item, Game):
        ctx.games += 1
    else:
        ctx.excluded += 1
    ctx.report()
    return item


def ended_in(item: Game | Excluded, since_ms: int, until_ms: int) -> bool:
    """Whether a parsed game ended in `[since_ms, until_ms]` (§13.8); an excluded game whose
    end time is unknown is kept, so it is still counted."""
    if isinstance(item, Game):
        return since_ms <= item.end_time <= until_ms
    return item.ended_in(since_ms, until_ms)


# --- defensive JSON access -----------------------------------------------------------------


class Malformed(Exception):
    """A required field is missing or has the wrong type (internal to the adapters)."""


def nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value).replace("\x00", "")


def obj(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise Malformed
    return value


def text(value: Any) -> str:
    if not isinstance(value, str):
        raise Malformed
    return nfc(value)


def opt_text(value: Any) -> str | None:
    return text(value) if isinstance(value, str) and value else None


def integer(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Malformed
    return value


def opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


MAX_TIME_MS = 253_402_300_799_999
"""The end of year 9999 (UTC): a later time cannot be shown as a date."""


def opt_time_ms(value: Any, *, unit_ms: int = 1) -> int | None:
    """A platform time in `unit_ms` milliseconds as epoch ms; `None` when absent or outside
    1970 … 9999, which no real account has and no date can show."""
    count = opt_int(value)
    if count is None:
        return None
    time_ms = count * unit_ms
    return time_ms if 0 <= time_ms <= MAX_TIME_MS else None


def bad_response(url: str) -> NetworkError:
    return NetworkError(ErrorKind.BAD_RESPONSE, url)
