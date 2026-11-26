"""chess.com Published-Data API adapter. See SPEC.md §13.8.

Endpoints (https://www.chess.com/news/view/published-data-api): `/pub/player/{u}`,
`/pub/player/{u}/stats`, `/pub/player/{u}/games/archives` and the monthly archives
`/pub/player/{u}/games/{YYYY}/{MM}`, which carry `ETag` / `Last-Modified` for conditional
refetching. Serial requests are never rate limited. The result-code table and the opening
parsing (name and book depth from the `eco` URL) are here too.
"""

from __future__ import annotations

import re
from collections.abc import Generator, Mapping
from typing import Any

from chess_trainer import chesscore
from chess_trainer.chesscore import pgn
from chess_trainer.player_eval.adapters.base import (
    AccountError,
    AccountProblem,
    FetchItem,
    Malformed,
    MonthFetched,
    ProfileStats,
    TimeClassStats,
    bad_response,
    ended_in,
    integer,
    obj,
    opt_int,
    opt_text,
    opt_time_ms,
    text,
    track,
)
from chess_trainer.player_eval.cache.game_store import Month, MonthValidators
from chess_trainer.player_eval.http import (
    ErrorKind,
    FetchContext,
    HttpClient,
    NetworkError,
    build_url,
    url_path_segments,
)
from chess_trainer.player_eval.models import (
    Account,
    Excluded,
    ExclusionReason,
    Game,
    Opening,
    Outcome,
    Platform,
    Side,
    Termination,
    TimeClass,
)

BASE_URL = "https://api.chess.com/pub"
RETRY_AFTER_S = 60.0
"""chess.com gives no default wait for a 429 (serial requests should never get one)."""

_USERNAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_ARCHIVE = re.compile(r"/games/(\d{4})/(\d{2})$")

WIN_RESULTS = frozenset({"win"})
DRAW_RESULTS = frozenset(
    {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}
)
LOSS_RESULTS = frozenset({"checkmated", "resigned", "timeout", "abandoned", "lose"})
VARIANT_RESULTS = frozenset({"kingofthehill", "threecheck", "bughousepartnerlose"})

TERMINATIONS: Mapping[str, Termination] = {
    "checkmated": Termination.CHECKMATE,
    "resigned": Termination.RESIGNATION,
    "timeout": Termination.TIMEOUT,
    "abandoned": Termination.ABANDONED,
    "agreed": Termination.AGREEMENT,
    "repetition": Termination.REPETITION,
    "stalemate": Termination.STALEMATE,
    "insufficient": Termination.INSUFFICIENT_MATERIAL,
    "50move": Termination.FIFTY_MOVES,
    "timevsinsufficient": Termination.TIMEOUT_VS_INSUFFICIENT,
    "lose": Termination.OTHER,
}

TIME_CLASSES: Mapping[str, TimeClass] = {
    "bullet": TimeClass.BULLET,
    "blitz": TimeClass.BLITZ,
    "rapid": TimeClass.RAPID,
    "daily": TimeClass.DAILY,
}
STATS_KEYS: Mapping[str, TimeClass] = {
    "chess_bullet": TimeClass.BULLET,
    "chess_blitz": TimeClass.BLITZ,
    "chess_rapid": TimeClass.RAPID,
    "chess_daily": TimeClass.DAILY,
}


class ChessComAdapter:
    platform = Platform.CHESS_COM

    def __init__(self, client: HttpClient, base_url: str = BASE_URL) -> None:
        self._client = client
        self._base = base_url

    def _player_url(self, username: str, *path: str) -> str:
        return build_url(self._base, "player", username.lower(), *path)

    def _get(self, url: str, ctx: FetchContext) -> Any:
        return self._client.get_json(url, ctx, default_retry_after_s=RETRY_AFTER_S).data

    def validate_account(self, username: str, ctx: FetchContext) -> Account:
        username = username.strip()
        if not _USERNAME.fullmatch(username):
            raise AccountError(AccountProblem.NOT_FOUND, username)
        url = self._player_url(username)
        try:
            data = obj(self._get(url, ctx))
        except NetworkError as exc:
            if exc.kind is ErrorKind.NOT_FOUND:
                raise AccountError(AccountProblem.NOT_FOUND, username) from None
            raise
        except Malformed:
            raise bad_response(url) from None
        status = data.get("status")
        if status == "closed:fair_play_violations":
            raise AccountError(AccountProblem.TOS_VIOLATION, username)
        if isinstance(status, str) and status.startswith("closed"):
            raise AccountError(AccountProblem.CLOSED, username)
        try:
            player_id = integer(data["player_id"])
            # `username` is lower case; the profile URL keeps the user's own capitalization
            shown = text(data.get("url", "")).rstrip("/").rsplit("/", 1)[-1]
            name = shown if shown.lower() == text(data["username"]).lower() else username
            return Account(Platform.CHESS_COM, name, str(player_id))
        except Malformed, KeyError, ValueError:
            raise bad_response(url) from None

    def get_profile_stats(self, account: Account, ctx: FetchContext) -> ProfileStats:
        profile_url = self._player_url(account.username)
        stats_url = self._player_url(account.username, "stats")
        profile, stats = self._get(profile_url, ctx), self._get(stats_url, ctx)
        try:
            profile, stats = obj(profile), obj(stats)
            per_class = {tc: _class_stats(stats.get(key)) for key, tc in STATS_KEYS.items()}
            country = opt_text(profile.get("country"))
            return ProfileStats(
                account,
                real_name=opt_text(profile.get("name")),
                avatar_url=opt_text(profile.get("avatar")),
                joined_ms=opt_time_ms(profile.get("joined"), unit_ms=1000),
                last_online_ms=opt_time_ms(profile.get("last_online"), unit_ms=1000),
                country=country.rstrip("/").rsplit("/", 1)[-1] if country else None,
                per_class={tc: s for tc, s in per_class.items() if s is not None},
            )
        except Malformed:
            raise bad_response(stats_url) from None

    def probe_game_count(self, account: Account, ctx: FetchContext) -> int | None:
        url = self._player_url(account.username, "stats")
        try:
            stats = obj(self._get(url, ctx))
        except Malformed:
            raise bad_response(url) from None
        counts = [_class_stats(stats.get(key)) for key in STATS_KEYS]
        games = [s.games for s in counts if s is not None and s.games is not None]
        return sum(games) if games else 0

    def fetch_games(
        self,
        account: Account,
        since_ms: int,
        until_ms: int,
        ctx: FetchContext,
        *,
        validators: Mapping[Month, MonthValidators] | None = None,
    ) -> Generator[FetchItem]:
        """Monthly archives from newest to oldest; each month ends with a `MonthFetched`."""
        url = self._player_url(account.username, "games", "archives")
        try:
            archives = obj(self._get(url, ctx))["archives"]
            if not isinstance(archives, list):
                raise Malformed
        except Malformed, KeyError:
            raise bad_response(url) from None
        first, last = Month.of(max(0, since_ms)), Month.of(max(0, until_ms))
        months = sorted({m for m in map(_archive_month, archives) if m and first <= m <= last})
        for month in reversed(months):
            yield from self._fetch_month(account, month, since_ms, until_ms, ctx, validators)

    def _fetch_month(
        self,
        account: Account,
        month: Month,
        since_ms: int,
        until_ms: int,
        ctx: FetchContext,
        validators: Mapping[Month, MonthValidators] | None,
    ) -> Generator[FetchItem]:
        known = (validators or {}).get(month, MonthValidators())
        url = self._player_url(account.username, "games", f"{month.year:04d}", f"{month.month:02d}")
        result = self._client.get_json(
            url,
            ctx,
            etag=known.etag,
            last_modified=known.last_modified,
            default_retry_after_s=RETRY_AFTER_S,
        )
        if result.not_modified:
            yield MonthFetched(month, known, not_modified=True)
            return
        try:
            games = obj(result.data)["games"]
            if not isinstance(games, list):
                raise Malformed
        except Malformed, KeyError:
            raise bad_response(url) from None
        parsed = [parse_game(raw, account) for raw in games]
        in_range = [item for item in parsed if ended_in(item, since_ms, until_ms)]
        in_range.sort(key=lambda i: i.end_time or 0, reverse=True)
        for item in in_range:
            ctx.check_cancel()
            yield track(item, ctx)
        yield MonthFetched(month, MonthValidators(result.etag, result.last_modified), False)


def _archive_month(url: object) -> Month | None:
    if not isinstance(url, str):
        return None
    match = _ARCHIVE.search(url)
    return Month.parse(f"{match[1]}-{match[2]}") if match else None


def _class_stats(value: Any) -> TimeClassStats | None:
    if not isinstance(value, Mapping):
        return None
    last, best, record = value.get("last"), value.get("best"), value.get("record")
    wins = draws = losses = None
    if isinstance(record, Mapping):
        wins, draws, losses = (opt_int(record.get(k)) for k in ("win", "draw", "loss"))
    counts = [n for n in (wins, draws, losses) if n is not None]
    return TimeClassStats(
        rating=opt_int(last.get("rating")) if isinstance(last, Mapping) else None,
        best=opt_int(best.get("rating")) if isinstance(best, Mapping) else None,
        games=sum(counts) if len(counts) == 3 else None,
        wins=wins,
        draws=draws,
        losses=losses,
    )


# --- games ---------------------------------------------------------------------------------


def parse_game(raw: Any, account: Account) -> Game | Excluded:
    """One archive game object as a `Game`, or why it is excluded."""
    game_id = raw.get("url") if isinstance(raw, Mapping) else None
    game_id = _game_id(game_id) if isinstance(game_id, str) else None
    try:
        return _parse(obj(raw), account, game_id)
    except _Exclude as exc:
        return Excluded(exc.reason, game_id, _end_ms(raw))
    except Malformed, KeyError, TypeError, ValueError:
        return Excluded(ExclusionReason.MALFORMED, game_id, _end_ms(raw))


def _end_ms(raw: Any) -> int | None:
    """An excluded game's end time (UTC ms), if its `end_time` (seconds) is usable."""
    seconds = opt_int(raw.get("end_time")) if isinstance(raw, Mapping) else None
    return None if seconds is None else seconds * 1000


class _Exclude(Exception):
    def __init__(self, reason: ExclusionReason) -> None:
        self.reason = reason


def _game_id(url: str) -> str | None:
    """`live/123456` or `daily/789` from the game URL (the two number spaces overlap)."""
    path = url_path_segments(url)
    if len(path) >= 3 and path[-3] == "game":
        return f"{path[-2]}/{path[-1]}"
    return None


def _parse(raw: Mapping[str, Any], account: Account, game_id: str | None) -> Game:
    if raw.get("rules") != "chess":
        raise _Exclude(ExclusionReason.VARIANT)
    if game_id is None:
        raise Malformed
    white, black = obj(raw["white"]), obj(raw["black"])
    white_result, black_result = text(white["result"]), text(black["result"])
    if {white_result, black_result} & VARIANT_RESULTS:
        raise _Exclude(ExclusionReason.VARIANT)
    outcome = _outcome(white_result, black_result)
    detail = white_result if white_result != "win" else black_result
    termination = TERMINATIONS.get(detail, Termination.OTHER)
    time_class = TIME_CLASSES.get(raw.get("time_class", ""))
    if time_class is None:
        raise Malformed

    initial = raw.get("initial_setup")
    if isinstance(initial, str) and initial and initial != chesscore.STARTING_FEN:
        raise _Exclude(ExclusionReason.START_POSITION)
    record = next(pgn.read_mainlines(text(raw["pgn"])), None)  # the text's first game
    if record is None or record.errors:
        raise _Exclude(ExclusionReason.BAD_MOVES)
    headers = record.headers
    if headers.get("SetUp") == "1" or headers.get("FEN", chesscore.STARTING_FEN) != (
        chesscore.STARTING_FEN
    ):
        raise _Exclude(ExclusionReason.START_POSITION)
    clocks = [None if seconds is None else round(seconds * 100) for seconds in record.clocks]

    game = Game(
        id=game_id,
        platform=Platform.CHESS_COM,
        white=Side(text(white["username"]), opt_int(white.get("rating")), white_result),
        black=Side(text(black["username"]), opt_int(black.get("rating")), black_result),
        outcome=outcome,
        termination=termination,
        time_class=time_class,
        time_control=text(raw.get("time_control", "")),
        rated=raw.get("rated") is True,
        end_time=integer(raw["end_time"]) * 1000,
        opening=Opening(
            opening_name(raw.get("eco")),
            text(headers.get("ECO", "")),
            book_depth(raw.get("eco")),
        ),
        moves=record.moves,
        clocks=tuple(clocks) if any(c is not None for c in clocks) else (),
    )
    game.color_of(account)  # raises ValueError (→ MALFORMED) if the player is not a side
    return game


def _outcome(white_result: str, black_result: str) -> Outcome:
    if white_result in WIN_RESULTS and black_result in LOSS_RESULTS:
        return Outcome.WIN
    if black_result in WIN_RESULTS and white_result in LOSS_RESULTS:
        return Outcome.LOSS
    if white_result in DRAW_RESULTS and black_result in DRAW_RESULTS:
        return Outcome.DRAW
    raise _Exclude(ExclusionReason.UNKNOWN_RESULT)


# --- openings from the `eco` URL --------------------------------------------------------------


def _opening_slug(eco_url: object) -> str | None:
    """The last path segment of the game's opening URL, if any."""
    if not isinstance(eco_url, str) or not eco_url:
        return None
    segments = url_path_segments(eco_url)
    return segments[-1] if segments else None


def _split_opening_slug(slug: str) -> tuple[str, str]:
    """Split "<Opening-Name><move-list>" into (name, moves): opening names never contain
    digits, so the move list starts at the first digit (minus a "-"/"." right before it)."""
    match = re.search(r"\d", slug)
    split_at = match.start() if match else len(slug)
    while split_at > 0 and slug[split_at - 1] in ".-":
        split_at -= 1
    return slug[:split_at], slug[split_at:].lstrip(".-")


_DANGLING_TRAILING_WORDS = frozenset({"with", "and", "or", "in", "vs", "via", "for", "to"})
"""Connectors left at the end of a name cut right before the move it introduced."""

_POSSESSIVE_NAME_FIXES = {
    "Kings": "King's",
    "Queens": "Queen's",
    "Birds": "Bird's",
    "Owens": "Owen's",
    "Petrovs": "Petrov's",
    "Alekhines": "Alekhine's",
    "Steinitzs": "Steinitz's",
    "OKelly": "O'Kelly",
}
"""chess.com slugs drop apostrophes; restore the known possessive opening words."""
_POSSESSIVE_NAME = re.compile(
    r"\b(" + "|".join(re.escape(word) for word in _POSSESSIVE_NAME_FIXES) + r")\b"
)


def opening_name(eco_url: object) -> str:
    """A readable opening name from the opening URL; empty when there is none."""
    slug = _opening_slug(eco_url)
    if slug is None:
        return ""
    name_part, _ = _split_opening_slug(slug)
    words = name_part.replace("-", " ").split()
    while len(words) > 1 and words[-1].lower() in _DANGLING_TRAILING_WORDS:
        words.pop()
    name = _POSSESSIVE_NAME.sub(lambda m: _POSSESSIVE_NAME_FIXES[m[1]], " ".join(words))
    return name or slug.replace("-", " ")


_NUMBERED_MOVE_TOKEN = re.compile(r"^(\d+)(\.+)")


def book_depth(eco_url: object) -> int:
    """Plies confirmed as book by the move list in the opening URL ("…5.Nc3-Be7-6.Bc4-O-O-7.O-O"
    is book through White's 7th move, ply 13). Conservative: book moves implied by the name
    but not listed are not counted."""
    slug = _opening_slug(eco_url)
    if slug is None:
        return 0
    _, moves_part = _split_opening_slug(slug)
    if not moves_part:
        return 0
    # castling's hyphens are also the list separator
    protected = moves_part.replace("O-O-O", "OOO").replace("O-O", "OO")
    ply = 0
    for token in filter(None, protected.split("-")):
        match = _NUMBERED_MOVE_TOKEN.match(token)
        if match:
            # "N." is White's move N (ply 2N-1); "N..." is Black's move N (ply 2N)
            number = int(match[1])
            ply = number * 2 - 1 if match[2] == "." else number * 2
        elif ply:
            ply += 1
    return ply
