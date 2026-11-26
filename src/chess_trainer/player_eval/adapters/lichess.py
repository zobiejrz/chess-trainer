"""lichess API adapter. See SPEC.md §13.8.

Endpoints (https://lichess.org/api, spec in github.com/lichess-org/api): `GET /api/user/{u}`,
`GET /api/user/{u}/perf/{perf}` (per-perf W/D/L and best rating) and the ND-JSON game export
`GET /api/games/user/{u}` (`since`/`until` in ms filter by *creation* time; `clocks` are
centiseconds; `opening.ply` is the book depth). Only one request at a time; after a 429 wait
a full minute.
"""

from __future__ import annotations

import re
from collections.abc import Generator, Mapping
from typing import Any

from chess_trainer import chesscore
from chess_trainer.player_eval.adapters.base import (
    AccountError,
    AccountProblem,
    FetchItem,
    Malformed,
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

BASE_URL = "https://lichess.org"
RETRY_AFTER_S = 60.0
"""lichess: "waiting one minute before retrying will be sufficient" after a 429."""
MIN_TIMESTAMP_MS = 1_356_998_400_070
"""The export's documented minimum for `since` / `until`."""
CREATED_LOOKBACK_MS = 2 * 86_400_000
"""`since` filters by creation time: ask for games created this much earlier, so a game that
started before `since_ms` but ended after it is still found (§13.8)."""

_USERNAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

SPEEDS: Mapping[str, TimeClass] = {
    "ultraBullet": TimeClass.BULLET,
    "bullet": TimeClass.BULLET,
    "blitz": TimeClass.BLITZ,
    "rapid": TimeClass.RAPID,
    "classical": TimeClass.CLASSICAL,
    "correspondence": TimeClass.DAILY,
}
PERFS: Mapping[str, TimeClass] = {
    "bullet": TimeClass.BULLET,
    "blitz": TimeClass.BLITZ,
    "rapid": TimeClass.RAPID,
    "classical": TimeClass.CLASSICAL,
    "correspondence": TimeClass.DAILY,
}
"""The perf shown per time class (ultraBullet games count as bullet but have their own perf)."""

NOT_PLAYED = frozenset({"created", "started", "aborted", "noStart"})
TERMINATIONS: Mapping[str, Termination] = {
    "mate": Termination.CHECKMATE,
    "resign": Termination.RESIGNATION,
    "stalemate": Termination.STALEMATE,
    "timeout": Termination.ABANDONED,  # lichess: the opponent left the game
    "outoftime": Termination.TIMEOUT,
    "cheat": Termination.OTHER,
    "insufficientMaterialClaim": Termination.INSUFFICIENT_MATERIAL,
}
DECISIVE = frozenset({"mate", "resign", "cheat"})


class LichessAdapter:
    platform = Platform.LICHESS

    def __init__(self, client: HttpClient, base_url: str = BASE_URL) -> None:
        self._client = client
        self._base = base_url

    def _url(self, *path: str, **query: str) -> str:
        return build_url(self._base, *path, **query)

    def _get(self, url: str, ctx: FetchContext) -> Any:
        return self._client.get_json(url, ctx, default_retry_after_s=RETRY_AFTER_S).data

    def _user(self, username: str, ctx: FetchContext) -> Mapping[str, Any]:
        url = self._url("api", "user", username)
        try:
            return obj(self._get(url, ctx))
        except Malformed:
            raise bad_response(url) from None

    def validate_account(self, username: str, ctx: FetchContext) -> Account:
        username = username.strip()
        if not _USERNAME.fullmatch(username):
            raise AccountError(AccountProblem.NOT_FOUND, username)
        try:
            user = self._user(username.lower(), ctx)
        except NetworkError as exc:
            if exc.kind is ErrorKind.NOT_FOUND:
                raise AccountError(AccountProblem.NOT_FOUND, username) from None
            raise
        if user.get("tosViolation") is True:
            raise AccountError(AccountProblem.TOS_VIOLATION, username)
        if user.get("disabled") is True:
            raise AccountError(AccountProblem.CLOSED, username)
        try:
            return Account(Platform.LICHESS, text(user["username"]), text(user["id"]))
        except Malformed, KeyError, ValueError:
            raise bad_response(self._url("api", "user", username)) from None

    def get_profile_stats(self, account: Account, ctx: FetchContext) -> ProfileStats:
        user = self._user(account.platform_id, ctx)
        perfs = user.get("perfs")
        perfs = perfs if isinstance(perfs, Mapping) else {}
        per_class: dict[TimeClass, TimeClassStats] = {}
        for perf, time_class in PERFS.items():
            summary = perfs.get(perf)
            if not isinstance(summary, Mapping):
                continue
            games = opt_int(summary.get("games"))
            stats = TimeClassStats(rating=opt_int(summary.get("rating")), games=games)
            if games:
                stats = self._perf_stats(account, perf, stats, ctx)
            per_class[time_class] = stats
        profile = user.get("profile")
        profile = profile if isinstance(profile, Mapping) else {}
        return ProfileStats(
            account,
            real_name=opt_text(profile.get("realName")),
            avatar_url=None,  # lichess has no avatars
            joined_ms=opt_time_ms(user.get("createdAt")),
            last_online_ms=opt_time_ms(user.get("seenAt")),
            country=opt_text(profile.get("flag")),
            per_class=per_class,
        )

    def _perf_stats(
        self, account: Account, perf: str, summary: TimeClassStats, ctx: FetchContext
    ) -> TimeClassStats:
        url = self._url("api", "user", account.platform_id, "perf", perf)
        try:
            stat = obj(obj(self._get(url, ctx))["stat"])
            count = obj(stat["count"])
            highest = stat.get("highest")
            return TimeClassStats(
                rating=summary.rating,
                best=opt_int(highest.get("int")) if isinstance(highest, Mapping) else None,
                games=opt_int(count.get("all")),
                wins=opt_int(count.get("win")),
                draws=opt_int(count.get("draw")),
                losses=opt_int(count.get("loss")),
            )
        except Malformed, KeyError:
            raise bad_response(url) from None

    def probe_game_count(self, account: Account, ctx: FetchContext) -> int | None:
        """Sum of the standard-chess perfs' game counts (`count.all` includes variants)."""
        perfs = self._user(account.platform_id, ctx).get("perfs")
        if not isinstance(perfs, Mapping):
            return 0
        counts = (p.get("games") for p in (perfs.get(s) for s in SPEEDS) if isinstance(p, Mapping))
        return sum(n for n in counts if isinstance(n, int) and not isinstance(n, bool))

    def fetch_games(
        self,
        account: Account,
        since_ms: int,
        until_ms: int,
        ctx: FetchContext,
        *,
        validators: Mapping[Month, MonthValidators] | None = None,
    ) -> Generator[FetchItem]:
        """The export, newest first, filtered to games that *ended* in the range."""
        url = self._url(
            "api",
            "games",
            "user",
            account.platform_id,
            since=str(max(MIN_TIMESTAMP_MS, since_ms - CREATED_LOOKBACK_MS)),
            until=str(max(MIN_TIMESTAMP_MS, until_ms)),
            moves="true",
            clocks="true",
            opening="true",
            finished="true",
            ongoing="false",
            sort="dateDesc",
        )
        for raw in self._client.stream_ndjson(url, ctx, default_retry_after_s=RETRY_AFTER_S):
            item = parse_game(raw, account)
            if not ended_in(item, since_ms, until_ms):
                continue
            yield track(item, ctx)


# --- games ---------------------------------------------------------------------------------


class _Exclude(Exception):
    def __init__(self, reason: ExclusionReason) -> None:
        self.reason = reason


def parse_game(raw: Any, account: Account) -> Game | Excluded:
    """One exported game object as a `Game`, or why it is excluded."""
    game_id = raw.get("id") if isinstance(raw, Mapping) else None
    game_id = game_id if isinstance(game_id, str) and game_id else None
    try:
        return _parse(obj(raw), account, game_id)
    except _Exclude as exc:
        return Excluded(exc.reason, game_id, _end_ms(raw))
    except Malformed, KeyError, TypeError, ValueError:
        return Excluded(ExclusionReason.MALFORMED, game_id, _end_ms(raw))


def _end_ms(raw: Any) -> int | None:
    """An excluded game's end time as `Game.end_time` would be (`lastMoveAt`, whole
    seconds), if usable."""
    last_move = opt_int(raw.get("lastMoveAt")) if isinstance(raw, Mapping) else None
    return None if last_move is None else last_move // 1000 * 1000


def _parse(raw: Mapping[str, Any], account: Account, game_id: str | None) -> Game:
    variant = raw.get("variant")
    if variant == "fromPosition":
        raise _Exclude(ExclusionReason.START_POSITION)
    if variant != "standard":
        raise _Exclude(ExclusionReason.VARIANT)
    initial = raw.get("initialFen")
    if isinstance(initial, str) and initial and initial != chesscore.STARTING_FEN:
        raise _Exclude(ExclusionReason.START_POSITION)
    status = text(raw["status"])
    if status in NOT_PLAYED:
        raise _Exclude(ExclusionReason.NOT_PLAYED)
    if status == "variantEnd":
        raise _Exclude(ExclusionReason.VARIANT)
    if game_id is None:
        raise Malformed
    players = obj(raw["players"])
    white, black = obj(players["white"]), obj(players["black"])
    if "aiLevel" in white or "aiLevel" in black:
        raise _Exclude(ExclusionReason.COMPUTER_OPPONENT)
    time_class = SPEEDS.get(raw.get("speed", ""))
    if time_class is None:
        raise Malformed

    board = chesscore.Board()
    moves = []
    try:
        for san in text(raw.get("moves", "")).split():
            moves.append(board.push_san(san))
    except ValueError, chesscore.NativePanicError:  # a panic: untrusted text, never a crash
        raise _Exclude(ExclusionReason.BAD_MOVES) from None

    winner = raw.get("winner")
    outcome = {"white": Outcome.WIN, "black": Outcome.LOSS, None: Outcome.DRAW}.get(winner)
    if outcome is None:
        raise Malformed
    termination = _termination(status, outcome, board)
    clocks = raw.get("clocks")
    clock_values: tuple[int | None, ...] = ()
    if isinstance(clocks, list) and len(clocks) == len(moves):
        clock_values = tuple(max(0, integer(c)) for c in clocks)
    opening = raw.get("opening")
    opening = opening if isinstance(opening, Mapping) else {}

    game = Game(
        id=game_id,
        platform=Platform.LICHESS,
        white=_side(white, status),
        black=_side(black, status),
        outcome=outcome,
        termination=termination,
        time_class=time_class,
        time_control=_time_control(raw),
        rated=raw.get("rated") is True,
        end_time=integer(raw["lastMoveAt"]) // 1000 * 1000,  # the cache stores whole seconds
        opening=Opening(
            text(opening.get("name", "")),
            text(opening.get("eco", "")),
            max(0, opt_int(opening.get("ply")) or 0),
        ),
        moves=tuple(moves),
        clocks=clock_values,
    )
    game.color_of(account)  # raises ValueError (→ MALFORMED) if the player is not a side
    return game


def _side(player: Mapping[str, Any], status: str) -> Side:
    user = obj(player["user"])
    return Side(text(user["name"]), opt_int(player.get("rating")), status)


def _termination(status: str, outcome: Outcome, board: chesscore.Board) -> Termination:
    if status == "draw":  # lichess does not say which kind; the final position does
        if board.is_insufficient_material():
            return Termination.INSUFFICIENT_MATERIAL
        if board.is_repetition(3):
            return Termination.REPETITION
        if board.halfmove_clock >= 100:
            return Termination.FIFTY_MOVES
        return Termination.AGREEMENT
    if status == "outoftime" and outcome is Outcome.DRAW:
        return Termination.TIMEOUT_VS_INSUFFICIENT
    if status in DECISIVE and outcome is Outcome.DRAW:
        raise _Exclude(ExclusionReason.UNKNOWN_RESULT)
    termination = TERMINATIONS.get(status)
    if termination is None:
        raise _Exclude(ExclusionReason.UNKNOWN_RESULT)
    return termination


def _time_control(raw: Mapping[str, Any]) -> str:
    """chess.com's notation: `initial+increment` in seconds, or `1/seconds-per-move`."""
    clock = raw.get("clock")
    if isinstance(clock, Mapping):
        return f"{integer(clock['initial'])}+{integer(clock['increment'])}"
    days = opt_int(raw.get("daysPerTurn"))
    return f"1/{days * 86_400}" if days else "-"
