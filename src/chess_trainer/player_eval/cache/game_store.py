"""Downloaded games: the `.wpgames` month file, coverage bookkeeping, queries. SPEC.md §13.4-§13.5.

The file reuses the `.wpset` container (§3.1), primitives (§3.2) and move indices (§3.6) from
`setfile` (a game's moves are encoded and decoded in one native call, native DESIGN §10.4);
only the payload layout is its own. One file per `(platform, player, UTC month)`;
`coverage.json` beside them records which time range is known to be complete.

Everything here is a disposable cache: an unreadable file is logged and deleted, and the
player's coverage is reset so the games are downloaded again. Nothing is raised to the UI.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.clock import Instant
from chess_trainer.player_eval.models import (
    Account,
    Game,
    LastGames,
    Opening,
    Outcome,
    Platform,
    ReportCriteria,
    Side,
    Termination,
    TimeClass,
    day_bounds_ms,
)
from chess_trainer.player_eval.storage import write_bytes_atomic, write_text_atomic
from chess_trainer.setfile import SetFileError, compress, decompress
from chess_trainer.setfile.binary import Reader, write_str, write_varint
from chess_trainer.settings import AppPaths

_log = logging.getLogger(__name__)

MAGIC = b"WPGM"
VERSION_MAJOR = 1
VERSION_MINOR = 0
MAX_PLIES = 10_000
MAX_GAMES_PER_FILE = 1_000_000
FILE_SUFFIX = ".wpgames"
COVERAGE_FILE = "coverage.json"
COVERAGE_VERSION = 1

# Code tables (§13.4): a value's code is its index. Append only; never reorder.
PLATFORM_CODES = (Platform.CHESS_COM, Platform.LICHESS)
OUTCOME_CODES = (Outcome.WIN, Outcome.DRAW, Outcome.LOSS)
TERMINATION_CODES = (
    Termination.CHECKMATE,
    Termination.RESIGNATION,
    Termination.TIMEOUT,
    Termination.TIMEOUT_VS_INSUFFICIENT,
    Termination.ABANDONED,
    Termination.STALEMATE,
    Termination.INSUFFICIENT_MATERIAL,
    Termination.REPETITION,
    Termination.FIFTY_MOVES,
    Termination.AGREEMENT,
    Termination.OTHER,
)
TIME_CLASS_CODES = (
    TimeClass.BULLET,
    TimeClass.BLITZ,
    TimeClass.RAPID,
    TimeClass.CLASSICAL,
    TimeClass.DAILY,
)

_MONTH_NAME = re.compile(r"(\d{4})-(\d{2})")


class GameFileError(ValueError):
    """A `.wpgames` file or game that fails a §13.4 check."""


# --- month keys ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class Month:
    """A UTC calendar month."""

    year: int
    month: int

    def __post_init__(self) -> None:
        if not (1970 <= self.year <= 9999 and 1 <= self.month <= 12):
            raise GameFileError(f"invalid month {self.year}-{self.month}")

    @classmethod
    def of(cls, ts_ms: int) -> Month:
        moment = datetime.fromtimestamp(ts_ms / 1000, UTC)
        return cls(moment.year, moment.month)

    @classmethod
    def parse(cls, name: str) -> Month | None:
        match = _MONTH_NAME.fullmatch(name)
        if match is None:
            return None
        try:
            return cls(int(match[1]), int(match[2]))
        except GameFileError:
            return None

    def next(self) -> Month:
        return Month(self.year + self.month // 12, self.month % 12 + 1)

    @property
    def start_ms(self) -> int:
        return int(datetime(self.year, self.month, 1, tzinfo=UTC).timestamp()) * 1000

    @property
    def end_ms(self) -> int:
        """Exclusive."""
        return self.next().start_ms

    def __str__(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"


@dataclass(frozen=True, slots=True)
class MonthFile:
    """The decoded content of one `.wpgames` file: a player's games of one UTC month."""

    platform: Platform
    player_id: str
    month: Month
    games: tuple[Game, ...]
    """Sorted by `(end_time, id)`, ids unique."""
    version_minor: int = VERSION_MINOR


# --- encoding ------------------------------------------------------------------------------


def _code[T](table: tuple[T, ...], value: T, what: str) -> int:
    try:
        return table.index(value)
    except ValueError:
        raise GameFileError(f"no {what} code for {value!r}") from None


def _write_side(out: bytearray, side: Side) -> None:
    write_str(out, side.name)
    if side.rating is not None and side.rating < 0:
        raise GameFileError(f"negative rating {side.rating}")
    write_varint(out, 0 if side.rating is None else side.rating + 1)
    write_str(out, side.result_code)


def encode_game(game: Game) -> bytes:
    """One record body (without its length prefix), validating the move list."""
    if game.end_time % 1000:
        raise GameFileError(f"game {game.id}: end_time must be whole seconds")
    if len(game.moves) > MAX_PLIES:
        raise GameFileError(f"game {game.id}: more than {MAX_PLIES} plies")
    out = bytearray()
    write_str(out, game.id)
    write_varint(out, game.end_time // 1000)
    _write_side(out, game.white)
    _write_side(out, game.black)
    out.append(_code(OUTCOME_CODES, game.outcome, "outcome"))
    out.append(_code(TERMINATION_CODES, game.termination, "termination"))
    out.append(_code(TIME_CLASS_CODES, game.time_class, "time class"))
    out.append(1 if game.rated else 0)
    write_str(out, game.time_control)
    write_str(out, game.opening.eco)
    write_str(out, game.opening.name)
    write_varint(out, game.opening.book_ply)
    write_varint(out, len(game.moves))
    try:
        out += chesscore.encode_game_moves([move.packed for move in game.moves])
    except chesscore.SetRecordError as exc:
        raise SetFileError(str(exc)) from None
    out.append(1 if game.clocks else 0)
    for clock in game.clocks:
        write_varint(out, 0 if clock is None else clock + 1)
    return bytes(out)


def encode_month(month_file: MonthFile) -> bytes:
    """The canonical payload: same games, same bytes (records sorted by `(end_time, id)`)."""
    month = month_file.month
    games = sorted(month_file.games, key=lambda g: (g.end_time, g.id))
    ids = [g.id for g in games]
    if len(set(ids)) != len(ids):
        raise GameFileError("duplicate game ids")
    out = bytearray(MAGIC)
    out += bytes((VERSION_MAJOR, VERSION_MINOR))
    out.append(_code(PLATFORM_CODES, month_file.platform, "platform"))
    write_str(out, month_file.player_id)
    write_varint(out, month.year)
    out.append(month.month)
    write_varint(out, len(games))
    for game in games:
        if game.platform is not month_file.platform:
            raise GameFileError(f"game {game.id} is from {game.platform}")
        if not month.start_ms <= game.end_time < month.end_ms:
            raise GameFileError(f"game {game.id} did not end in {month}")
        record = encode_game(game)
        write_varint(out, len(record))
        out += record
    return bytes(out)


def dumps(month_file: MonthFile) -> bytes:
    try:
        return compress(encode_month(month_file))
    except SetFileError as exc:
        raise GameFileError(str(exc)) from None


# --- decoding ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GameHead:
    """The fields of a record before its moves: enough for counting and listing without
    replaying."""

    id: str
    end_time: int
    white: Side
    black: Side
    outcome: Outcome
    termination: Termination
    time_class: TimeClass
    rated: bool


def _table[T](table: tuple[T, ...], code: int, what: str) -> T:
    if code >= len(table):
        raise GameFileError(f"unknown {what} code {code}")
    return table[code]


def _flag(reader: Reader, what: str) -> bool:
    value = reader.u8()
    if value > 1:
        raise GameFileError(f"{what} must be 0 or 1: {value}")
    return value == 1


def _read_side(reader: Reader) -> Side:
    name = reader.str()
    rating = reader.varint()
    return Side(name, rating - 1 if rating else None, reader.str())


def _read_head(reader: Reader) -> GameHead:
    game_id = reader.str()
    if not game_id:
        raise GameFileError("empty game id")
    end_time = reader.varint() * 1000
    white, black = _read_side(reader), _read_side(reader)
    return GameHead(
        game_id,
        end_time,
        white,
        black,
        _table(OUTCOME_CODES, reader.u8(), "outcome"),
        _table(TERMINATION_CODES, reader.u8(), "termination"),
        _table(TIME_CLASS_CODES, reader.u8(), "time class"),
        _flag(reader, "rated"),
    )


def _read_game(reader: Reader, platform: Platform) -> Game:
    head = _read_head(reader)
    time_control = reader.str()
    eco = reader.str()
    opening = Opening(reader.str(), eco, reader.varint())
    ply_count = reader.varint()
    if ply_count > MAX_PLIES:
        raise GameFileError(f"more than {MAX_PLIES} plies")
    available = min(ply_count, reader.remaining)
    try:
        packed = chesscore.decode_game_moves(reader.take(available))
    except chesscore.SetRecordError as exc:
        raise SetFileError(str(exc)) from None
    if available < ply_count:
        reader.u8()  # the end of data, at the offset a byte-by-byte read reports
    moves = tuple(map(chesscore.Move.from_packed, packed))
    clocks: list[int | None] = []
    if _flag(reader, "has_clocks"):
        for _ in range(ply_count):
            value = reader.varint()
            clocks.append(value - 1 if value else None)
    # Remaining bytes are the record extension (§13.4, as §3.8); v1.x readers ignore them.
    try:
        return Game(
            head.id,
            platform,
            head.white,
            head.black,
            head.outcome,
            head.termination,
            head.time_class,
            time_control,
            head.rated,
            head.end_time,
            opening,
            moves,
            tuple(clocks),
        )
    except ValueError as exc:
        raise GameFileError(str(exc)) from None


def _records(payload: bytes) -> tuple[Platform, str, Month, int, Iterable[Reader]]:
    reader = Reader(payload)
    if reader.take(4) != MAGIC:
        raise GameFileError("not a .wpgames payload (bad magic)")
    major, minor = reader.u8(), reader.u8()
    if major != VERSION_MAJOR:
        raise GameFileError(f"unsupported format version {major}.{minor}")
    platform = _table(PLATFORM_CODES, reader.u8(), "platform")
    player_id = reader.str()
    month = Month(reader.varint(), reader.u8())
    count = reader.varint()
    if count > MAX_GAMES_PER_FILE:
        raise GameFileError(f"more than {MAX_GAMES_PER_FILE} games")

    def iterate() -> Iterable[Reader]:
        for _ in range(count):
            yield reader.sub(reader.varint())
        if reader.remaining:
            raise GameFileError(f"{reader.remaining} trailing bytes after last record")

    return platform, player_id, month, minor, iterate()


def _check_order(previous: tuple[int, str] | None, head: GameHead, month: Month) -> tuple[int, str]:
    key = (head.end_time, head.id)
    if previous is not None and key <= previous:
        raise GameFileError(f"records not sorted by (end_time, id) at {head.id}")
    if not month.start_ms <= head.end_time < month.end_ms:
        raise GameFileError(f"game {head.id} did not end in {month}")
    return key


def decode_month(payload: bytes) -> MonthFile:
    """Decode and fully validate a payload; `GameFileError` on any violation."""
    try:
        platform, player_id, month, minor, records = _records(payload)
        games = []
        previous = None
        for record in records:
            start = record.pos
            previous = _check_order(previous, _read_head(record), month)
            record.pos = start
            games.append(_read_game(record, platform))
    except SetFileError as exc:
        raise GameFileError(str(exc)) from None
    return MonthFile(platform, player_id, month, tuple(games), minor)


def decode_heads(payload: bytes) -> tuple[Platform, str, Month, tuple[GameHead, ...]]:
    """The records' fields before their moves, checking everything but the moves (no replay,
    so cheap); `GameFileError` on any violation found."""
    heads = []
    try:
        platform, player_id, month, _minor, records = _records(payload)
        previous = None
        for record in records:
            head = _read_head(record)
            previous = _check_order(previous, head, month)
            heads.append(head)
    except SetFileError as exc:
        raise GameFileError(str(exc)) from None
    return platform, player_id, month, tuple(heads)


def count_month(payload: bytes) -> Counter[TimeClass]:
    """Games per time class, checking everything but the moves (no replay, so cheap)."""
    return Counter(head.time_class for head in decode_heads(payload)[3])


def loads(data: bytes) -> MonthFile:
    try:
        payload = decompress(data)
    except SetFileError as exc:
        raise GameFileError(str(exc)) from None
    return decode_month(payload)


# --- coverage ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MonthValidators:
    """HTTP validators of a chess.com monthly archive, for a conditional refetch."""

    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True, slots=True)
class Coverage:
    """Which games of one player the cache holds completely (§13.5).

    Every game of the player (all time classes) that ended in `[covered_from_ms,
    covered_to_ms]` is cached. The range is contiguous; `account_start_reached` extends it
    back to the account's first game.
    """

    covered_from_ms: int | None = None
    covered_to_ms: int | None = None
    """When the newest fetch ended: nothing is known after it."""
    high_water_ms: int | None = None
    """End time of the newest cached game."""
    account_start_reached: bool = False
    month_validators: Mapping[str, MonthValidators] = field(default_factory=dict)
    """Keyed `YYYY-MM`."""
    cached_counts: Mapping[TimeClass, int] = field(default_factory=dict)
    probe_count: int | None = None
    """The platform's game count (`probe_game_count`) when the newest fetch ended; a different
    count now means new games (staleness, §13.5)."""

    def __post_init__(self) -> None:
        if (self.covered_from_ms is None) != (self.covered_to_ms is None):
            raise ValueError("coverage needs both ends or neither")
        if (
            self.covered_from_ms is not None
            and self.covered_to_ms is not None
            and self.covered_to_ms < self.covered_from_ms
        ):
            raise ValueError("coverage ends before it starts")

    @property
    def empty(self) -> bool:
        return self.covered_to_ms is None

    def reaches_back_to(self, ts_ms: int) -> bool:
        if self.covered_from_ms is None:
            return False
        return self.account_start_reached or self.covered_from_ms <= ts_ms

    def covers(self, start_ms: int, end_ms: int) -> bool:
        """Whether every game that ended in `[start_ms, end_ms)` is cached."""
        if self.covered_to_ms is None:
            return False
        return end_ms <= start_ms or (
            self.reaches_back_to(start_ms) and end_ms - 1 <= self.covered_to_ms
        )

    def holds_month(self, month: Month) -> bool:
        """Whether every game of `month` up to `covered_to_ms` is cached: only then can a
        "not modified" answer for its archive vouch for the cache (§13.5)."""
        return self.covered_to_ms is not None and self.reaches_back_to(month.start_ms)

    def usable_validators(self) -> dict[Month, MonthValidators]:
        """The month validators to send with a refetch: those of months the coverage holds.
        A month fetched only in part (a window starting mid-month) must be fetched whole."""
        return {
            month: v
            for name, v in self.month_validators.items()
            if (month := Month.parse(name)) is not None and self.holds_month(month)
        }

    def age_ms(self, now_ms: int) -> int | None:
        """Staleness: how long ago the newest fetch ended; `None` if nothing is cached."""
        return None if self.covered_to_ms is None else max(0, now_ms - self.covered_to_ms)

    def extended(self, from_ms: int, to_ms: int) -> Coverage:
        """Coverage plus a complete fetch of `[from_ms, to_ms]`; it must touch or overlap."""
        if to_ms < from_ms:
            raise ValueError(f"fetch range ends before it starts: {from_ms}..{to_ms}")
        if self.covered_from_ms is None or self.covered_to_ms is None:
            return replace(self, covered_from_ms=from_ms, covered_to_ms=to_ms)
        if from_ms > self.covered_to_ms + 1 or to_ms < self.covered_from_ms - 1:
            raise ValueError("a fetch must touch the covered range (coverage stays contiguous)")
        return replace(
            self,
            covered_from_ms=min(from_ms, self.covered_from_ms),
            covered_to_ms=max(to_ms, self.covered_to_ms),
        )


def coverage_to_json(coverage: Coverage) -> dict[str, object]:
    return {
        "version": COVERAGE_VERSION,
        "covered_from": coverage.covered_from_ms,
        "covered_to": coverage.covered_to_ms,
        "high_water_ms": coverage.high_water_ms,
        "account_start_reached": coverage.account_start_reached,
        "month_etags": {
            month: {"etag": v.etag, "last_modified": v.last_modified}
            for month, v in sorted(coverage.month_validators.items())
        },
        "cached_counts": {tc.value: n for tc, n in sorted(coverage.cached_counts.items()) if n},
        "probe_count": coverage.probe_count,
    }


def coverage_from_json(data: object) -> Coverage:
    """Parse `coverage.json`; `ValueError` if it is not a valid version-1 document."""
    if not isinstance(data, dict) or data.get("version") != COVERAGE_VERSION:
        raise ValueError("not a version 1 coverage document")

    def opt_int(key: str) -> int | None:
        value = data.get(key) if key == "probe_count" else data[key]
        if value is None or (isinstance(value, int) and not isinstance(value, bool)):
            return value
        raise ValueError(f"{key}: {value!r}")

    def opt_str(value: object) -> str | None:
        if value is None or isinstance(value, str):
            return value
        raise ValueError(f"validator: {value!r}")

    flag = data["account_start_reached"]
    etags, counts = data["month_etags"], data["cached_counts"]
    if not isinstance(flag, bool) or not isinstance(etags, dict) or not isinstance(counts, dict):
        raise ValueError("bad coverage fields")
    validators = {}
    for month, value in etags.items():
        if Month.parse(month) is None or not isinstance(value, dict):
            raise ValueError(f"month_etags.{month}")
        validators[month] = MonthValidators(opt_str(value["etag"]), opt_str(value["last_modified"]))
    cached = {}
    for name, n in counts.items():
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise ValueError(f"cached_counts.{name}")
        cached[TimeClass(name)] = n
    return Coverage(
        opt_int("covered_from"),
        opt_int("covered_to"),
        opt_int("high_water_ms"),
        flag,
        validators,
        cached,
        opt_int("probe_count"),
    )


# --- the store -----------------------------------------------------------------------------


class GameStore:
    """Per-player month files and coverage under `root/<platform>/<platform_id>/`."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._decoded: dict[Path, tuple[int, int, tuple[Game, ...]]] = {}
        """Decoded month files by path, with the `(mtime_ns, size)` they were read at:
        decoding replays every move, so views asking again stay fast."""
        self._heads: dict[Path, tuple[int, int, tuple[GameHead, ...]]] = {}
        """The same for the records' heads alone: what counting needs (no replay)."""

    @classmethod
    def for_paths(cls, paths: AppPaths) -> GameStore:
        return cls(paths.player_eval_cache_dir / "games")

    def player_dir(self, account: Account) -> Path:
        return self.root / account.platform.value / account.platform_id

    # coverage

    def coverage(self, account: Account) -> Coverage:
        path = self.player_dir(account) / COVERAGE_FILE
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return Coverage()
        except (OSError, UnicodeDecodeError) as exc:
            _log.warning("cannot read %s (%s); treating the cache as empty", path, exc)
            return Coverage()
        try:
            return coverage_from_json(json.loads(text))
        except (ValueError, KeyError, TypeError) as exc:
            _log.warning("invalid %s (%s); treating the cache as empty", path, exc)
            return Coverage()

    def _save_coverage(self, account: Account, coverage: Coverage) -> None:
        text = json.dumps(coverage_to_json(coverage), indent=1, sort_keys=True)
        write_text_atomic(self.player_dir(account) / COVERAGE_FILE, text + "\n")

    def staleness_ms(self, account: Account, now_ms: int) -> int | None:
        return self.coverage(account).age_ms(now_ms)

    # writing

    def record_fetch(
        self,
        account: Account,
        games: Iterable[Game],
        *,
        from_ms: int,
        to_ms: int,
        account_start_reached: bool = False,
        month_validators: Mapping[Month, MonthValidators] | None = None,
        probe_count: int | None = None,
    ) -> int:
        """Store a complete fetch: `games` are *all* of the player's games that ended in
        `[from_ms, to_ms]`. Extends the coverage; returns how many games were new.
        `probe_count`, when given, is the platform's game count at the time of the fetch.

        A game already cached (same id) is replaced. Month files are written before
        `coverage.json`, so an interrupted write never claims games it lacks.
        """
        by_month: dict[Month, list[Game]] = {}
        for game in games:
            if game.platform is not account.platform:
                raise ValueError(f"game {game.id} is from {game.platform}")
            game.color_of(account)  # raises if the player did not play it
            if not from_ms <= game.end_time <= to_ms:
                raise ValueError(f"game {game.id} ended outside the fetched range")
            by_month.setdefault(Month.of(game.end_time), []).append(game)

        # Read the touched months first: a damaged one resets the coverage read below.
        cached = {month: self._month_games(account, month) for month in by_month}
        coverage = self.coverage(account)
        updated = coverage.extended(from_ms, to_ms)  # checks contiguity before any write

        counts = Counter(coverage.cached_counts)
        new = 0
        high_water = coverage.high_water_ms
        for month, fetched in sorted(by_month.items()):
            old = {g.id: g for g in cached[month]}
            merged = dict(old)
            merged.update((g.id, g) for g in fetched)
            new += len(merged) - len(old)
            counts.subtract(g.time_class for g in old.values())
            counts.update(g.time_class for g in merged.values())
            month_file = MonthFile(
                account.platform, account.platform_id, month, tuple(merged.values())
            )
            write_bytes_atomic(self._month_path(account, month), dumps(month_file))
            newest = max(g.end_time for g in fetched)
            high_water = newest if high_water is None else max(high_water, newest)

        validators = dict(updated.month_validators)
        validators.update((str(m), v) for m, v in (month_validators or {}).items())
        # keep validators only for months the coverage holds whole: a month fetched in part
        # answering "not modified" later would vouch for games never downloaded
        start_reached = coverage.account_start_reached or account_start_reached
        held = replace(updated, account_start_reached=start_reached, month_validators=validators)
        validators = {str(m): v for m, v in held.usable_validators().items()}
        self._save_coverage(
            account,
            replace(
                updated,
                high_water_ms=high_water,
                account_start_reached=start_reached,
                month_validators=validators,
                cached_counts={tc: n for tc, n in counts.items() if n > 0},
                probe_count=updated.probe_count if probe_count is None else probe_count,
            ),
        )
        return new

    def clear(self, account: Account) -> None:
        """Delete the player's cached games and coverage."""
        directory = self.player_dir(account)
        self._decoded = {p: v for p, v in self._decoded.items() if directory not in p.parents}
        self._heads = {p: v for p, v in self._heads.items() if directory not in p.parents}
        if not directory.is_dir():
            return
        for path in directory.iterdir():
            if path.suffix == FILE_SUFFIX or path.name == COVERAGE_FILE or path.suffix == ".tmp":
                path.unlink(missing_ok=True)

    # reading

    def months(self, account: Account) -> list[Month]:
        """Months with a cached file, oldest first."""
        try:
            names = [p.name for p in self.player_dir(account).iterdir()]
        except OSError:
            return []
        months = (
            Month.parse(n.removesuffix(FILE_SUFFIX)) for n in names if n.endswith(FILE_SUFFIX)
        )
        return sorted(m for m in months if m is not None)

    def games(
        self,
        account: Account,
        *,
        time_class: TimeClass | None = None,
        rated_only: bool = False,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> tuple[Game, ...]:
        """Cached games matching the filters, ended in `[start_ms, end_ms)`, oldest first."""
        out: list[Game] = []
        for month in self.months(account):
            if (start_ms is not None and month.end_ms <= start_ms) or (
                end_ms is not None and month.start_ms >= end_ms
            ):
                continue
            out += (
                g
                for g in self._month_games(account, month)
                if _matches(g, time_class, rated_only)
                and (start_ms is None or g.end_time >= start_ms)
                and (end_ms is None or g.end_time < end_ms)
            )
        return tuple(out)

    def last_games(
        self,
        account: Account,
        n: int,
        *,
        time_class: TimeClass | None = None,
        rated_only: bool = False,
    ) -> tuple[Game, ...]:
        """The `n` most recent matching games inside the coverage (fewer if it holds fewer),
        oldest first. Reads months newest first and stops once it has enough.

        Games outside the coverage (left from before a reset, §13.5) are skipped: below a gap
        they are not the most recent ones.
        """
        bounds = self._covered_bounds(account)
        if bounds is None or n <= 0:
            return ()
        start_ms, end_ms = bounds
        found: list[Game] = []
        for month in reversed(self.months(account)):
            if month.start_ms >= end_ms:
                continue
            matching = [
                g
                for g in self._month_games(account, month)
                if _matches(g, time_class, rated_only)
                and (start_ms is None or g.end_time >= start_ms)
                and g.end_time < end_ms
            ]
            found = matching + found
            if len(found) >= n or (start_ms is not None and month.start_ms <= start_ms):
                break
        return tuple(found[-n:])

    def newest_heads(
        self,
        account: Account,
        offset: int,
        limit: int,
        *,
        time_class: TimeClass | None = None,
    ) -> tuple[GameHead, ...]:
        """The heads of the cached games `offset` to `offset + limit` counted from the newest,
        newest first (§13.12's game list), only those of `time_class` if given. Reads heads
        only, newest month first, and stops once it has enough."""
        if limit <= 0 or offset < 0:
            return ()
        found: list[GameHead] = []
        for month in reversed(self.months(account)):
            found += (
                h
                for h in reversed(self._month_heads(account, month))
                if time_class is None or h.time_class is time_class
            )
            if len(found) >= offset + limit:
                break
        return tuple(found[offset : offset + limit])

    def game(self, account: Account, end_time: int, game_id: str) -> Game | None:
        """The cached game `game_id` that ended at `end_time`; `None` if it is not cached (or
        its month file turned out to be damaged)."""
        month = Month.of(end_time)
        return next(
            (
                g
                for g in self._month_games(account, month)
                if g.id == game_id and g.end_time == end_time
            ),
            None,
        )

    def count_games(
        self,
        account: Account,
        *,
        time_class: TimeClass | None = None,
        rated_only: bool = False,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> int:
        """`len(games(...))` with the same filters, from the records' heads: no move is
        replayed, so the views can ask on the UI thread. (A month whose moves turn out to be
        damaged is dropped when its games are read.)"""
        count = 0
        for month in self.months(account):
            if (start_ms is not None and month.end_ms <= start_ms) or (
                end_ms is not None and month.start_ms >= end_ms
            ):
                continue
            count += sum(
                1
                for h in self._month_heads(account, month)
                if (time_class is None or h.time_class is time_class)
                and (h.rated or not rated_only)
                and (start_ms is None or h.end_time >= start_ms)
                and (end_ms is None or h.end_time < end_ms)
            )
        return count

    def count_last(
        self,
        account: Account,
        n: int,
        *,
        time_class: TimeClass | None = None,
        rated_only: bool = False,
    ) -> int:
        """`len(last_games(...))`, from the records' heads (see `count_games`): only games
        inside the coverage count."""
        bounds = self._covered_bounds(account)
        if bounds is None or n <= 0:
            return 0
        start_ms, end_ms = bounds
        count = self.count_games(
            account, time_class=time_class, rated_only=rated_only, start_ms=start_ms, end_ms=end_ms
        )
        return min(n, count)

    def _covered_bounds(self, account: Account) -> tuple[int | None, int] | None:
        """The coverage as `[start_ms, end_ms)` for `games` / `count_games` (`start_ms` `None`
        back to the account's start); `None` when nothing is covered."""
        coverage = self.coverage(account)
        if coverage.covered_from_ms is None or coverage.covered_to_ms is None:
            return None
        start = None if coverage.account_start_reached else coverage.covered_from_ms
        return start, coverage.covered_to_ms + 1

    def satisfies(self, criteria: ReportCriteria, now: Instant, rollover_hour: int) -> bool:
        """Whether the cache alone can build a report for `criteria` (§13.5).

        Freshness is separate (`staleness_ms`): games after the newest fetch are not asked for.
        """
        account = criteria.player
        coverage = self.coverage(account)
        if coverage.empty:
            return False
        selection = criteria.selection
        if isinstance(selection, LastGames):
            if coverage.account_start_reached:
                return True
            found = self.count_last(
                account, selection.n, time_class=criteria.time_class, rated_only=criteria.rated_only
            )
            # games found inside a contiguous coverage are the newest ones there are
            return found >= selection.n
        first, last = selection.days(now.local_day(rollover_hour))
        start_ms, end_ms = day_bounds_ms(first, last, now.utc_offset_s, rollover_hour)
        assert coverage.covered_to_ms is not None
        if coverage.covered_to_ms < start_ms:
            return False  # the window lies after the newest fetch
        return coverage.covers(start_ms, min(end_ms, coverage.covered_to_ms + 1))

    # internals

    def _month_path(self, account: Account, month: Month) -> Path:
        return self.player_dir(account) / f"{month}{FILE_SUFFIX}"

    def _month_games(self, account: Account, month: Month) -> tuple[Game, ...]:
        path = self._month_path(account, month)
        try:
            stat = path.stat()
            known = self._decoded.get(path)
            if known is not None and known[:2] == (stat.st_mtime_ns, stat.st_size):
                return known[2]
            data = path.read_bytes()
        except FileNotFoundError:
            self._decoded.pop(path, None)
            return ()
        except OSError as exc:
            _log.warning("cannot read %s (%s)", path, exc)
            return ()
        try:
            month_file = loads(data)
            if (month_file.platform, month_file.player_id, month_file.month) != (
                account.platform,
                account.platform_id,
                month,
            ):
                raise GameFileError("file does not match its folder and name")
        except GameFileError as exc:
            self._discard(account, path, exc)
            return ()
        self._decoded[path] = (stat.st_mtime_ns, stat.st_size, month_file.games)
        return month_file.games

    def _month_heads(self, account: Account, month: Month) -> tuple[GameHead, ...]:
        path = self._month_path(account, month)
        try:
            stat = path.stat()
            known = self._heads.get(path)
            if known is not None and known[:2] == (stat.st_mtime_ns, stat.st_size):
                return known[2]
            games = self._decoded.get(path)
            if games is not None and games[:2] == (stat.st_mtime_ns, stat.st_size):
                return tuple(_head_of(g) for g in games[2])
            data = path.read_bytes()
        except FileNotFoundError:
            self._heads.pop(path, None)
            return ()
        except OSError as exc:
            _log.warning("cannot read %s (%s)", path, exc)
            return ()
        try:
            platform, player_id, file_month, heads = decode_heads(decompress(data))
            if (platform, player_id, file_month) != (account.platform, account.platform_id, month):
                raise GameFileError("file does not match its folder and name")
        except (SetFileError, GameFileError) as exc:
            self._discard(account, path, exc)
            return ()
        self._heads[path] = (stat.st_mtime_ns, stat.st_size, heads)
        return heads

    def _discard(self, account: Account, path: Path, reason: Exception) -> None:
        """Drop a damaged month file and the coverage it was part of; recount the rest."""
        _log.warning("damaged game cache %s (%s); deleting it", path, reason)
        path.unlink(missing_ok=True)
        counts: Counter[TimeClass] = Counter()
        for month in self.months(account):
            other = self._month_path(account, month)
            try:
                counts += count_month(decompress(other.read_bytes()))
            except (OSError, SetFileError, GameFileError) as exc:
                _log.warning("damaged game cache %s (%s); deleting it", other, exc)
                other.unlink(missing_ok=True)
        self._save_coverage(account, Coverage(cached_counts=dict(counts)))


def _head_of(game: Game) -> GameHead:
    return GameHead(
        game.id,
        game.end_time,
        game.white,
        game.black,
        game.outcome,
        game.termination,
        game.time_class,
        game.rated,
    )


def _matches(game: Game, time_class: TimeClass | None, rated_only: bool) -> bool:
    return (time_class is None or game.time_class is time_class) and (game.rated or not rated_only)
