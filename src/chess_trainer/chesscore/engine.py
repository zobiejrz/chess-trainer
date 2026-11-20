"""The UCI engine client (native DESIGN §13): pure Python, Qt-free, written from the UCI protocol
description and from what python-chess's `chess.engine` was observed to send and parse (§13.4).
Every engine the app starts runs on it (through `engines.process`, card 10b).

- **Process**: `popen_uci` starts the engine (hooks for its environment, working directory,
  creation flags, stderr lines and the moment it exists) and completes the handshake; `quit` asks
  it to stop and then terminates and kills it, `close` kills it at once. Every exit is waited
  for, so no zombie is left, and an engine still running when Python exits is killed then.
- **Threads**: the API is synchronous, for the app's worker threads. Each engine has one reader
  thread for its stdout (and one for its stderr) that parses every line as it arrives; callers
  wait on a condition with a timeout. `AnalysisResult.stop` may come from any thread. Commands
  from several threads run one at a time.
- **Untrusted output**: a line that is malformed, unknown, too long or not UTF-8 never stops the
  reader; a value that does not parse is logged and left out (§13.4 lists the rules). An engine
  that exits raises `EngineTerminatedError` in every waiting caller, once the stderr lines it
  wrote before exiting have reached `on_stderr`.
"""

from __future__ import annotations

import collections
import contextlib
import enum
import logging
import re
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, NamedTuple, Self, TypedDict, cast

from chess_trainer.chesscore._board import Board
from chess_trainer.chesscore._guard import IllegalMoveError, InvalidMoveError
from chess_trainer.chesscore._types import STARTING_FEN, Color, Move

_log = logging.getLogger(__name__)

ENGINE_TIMEOUT_S: Final = 10.0
"""The default wait for the handshake, `isready`, an implicit `stop` and `quit`."""
TERMINATE_TIMEOUT_S: Final = 2.0
"""How long `quit` waits after terminating the process before it kills it."""
MAX_LINE_BYTES: Final = 1 << 20
"""A longer line from the engine is dropped (logged), and reading goes on after it."""
MAX_MULTIPV_LINES: Final = 4096
"""An `info` numbered beyond this is streamed but not merged into a line (no unbounded list)."""
MANAGED_OPTIONS: Final = frozenset({"multipv", "ponder", "uci_chess960", "uci_variant"})
"""Options the client sets itself (case-insensitive); `configure` refuses them."""

_MOVE_TOKEN = re.compile(r"[a-h][1-8][a-h][1-8]|[PNBRQK]@[a-h][1-8]|0000\Z")
"""A token that starts like a UCI move: it belongs to a `pv`, `refutation` or `currline`."""
_OPTION_KEYWORDS = frozenset({"name", "type", "default", "min", "max", "var"})


class EngineError(RuntimeError):
    """The engine did something the client cannot use, or was asked something it refused."""


class EngineTerminatedError(EngineError):
    """The engine process has exited (or was closed)."""


# --- Scores --------------------------------------------------------------------------------------


class Score:
    """A score from one side's point of view: `Cp`, `Mate` or `MateGiven`."""

    __slots__ = ()

    def score(self, *, mate_score: int | None = None) -> int | None:
        """Centipawns; a mate as `mate_score` minus the moves (negative when mated), or `None`
        without `mate_score`."""
        raise NotImplementedError

    def mate(self) -> int | None:
        """Moves to mate (negative: being mated; 0 for a mate already on the board)."""
        raise NotImplementedError

    def is_mate(self) -> bool:
        return self.mate() is not None

    def __neg__(self) -> Score:
        raise NotImplementedError

    def _key(self) -> tuple[int, int]:
        """Ordering: mated soonest < … < mated latest < centipawns < mate latest < … soonest."""
        raise NotImplementedError

    def __lt__(self, other: Score) -> bool:
        return self._key() < other._key()

    def __le__(self, other: Score) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: Score) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: Score) -> bool:
        return self._key() >= other._key()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Score) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())


class Cp(Score):
    """Centipawns."""

    __slots__ = ("cp",)

    def __init__(self, cp: int) -> None:
        self.cp = cp

    def score(self, *, mate_score: int | None = None) -> int:
        return self.cp

    def mate(self) -> int | None:
        return None

    def __neg__(self) -> Cp:
        return Cp(-self.cp)

    def _key(self) -> tuple[int, int]:
        return (0, self.cp)

    def __repr__(self) -> str:
        return f"Cp({self.cp:+d})" if self.cp else "Cp(0)"

    def __str__(self) -> str:
        return f"{self.cp:+d}" if self.cp else "0"


class Mate(Score):
    """Mate in `moves` (negative: mated in `-moves`). `Mate(0)` is the side to move mated."""

    __slots__ = ("moves",)

    def __init__(self, moves: int) -> None:
        self.moves = moves

    def score(self, *, mate_score: int | None = None) -> int | None:
        if mate_score is None:
            return None
        return mate_score - self.moves if self.moves > 0 else -mate_score - self.moves

    def mate(self) -> int:
        return self.moves

    def __neg__(self) -> Score:
        return MateGiven if self.moves == 0 else Mate(-self.moves)

    def _key(self) -> tuple[int, int]:
        return (1, -self.moves) if self.moves > 0 else (-1, -self.moves)

    def __repr__(self) -> str:
        return f"Mate({self.moves:+d})" if self.moves else "Mate(-0)"

    def __str__(self) -> str:
        return f"#{self.moves:+d}" if self.moves else "#-0"


class _MateGiven(Score):
    """The side to move has mated (the opposite of `Mate(0)`)."""

    __slots__ = ()

    def score(self, *, mate_score: int | None = None) -> int | None:
        return mate_score

    def mate(self) -> int:
        return 0

    def __neg__(self) -> Score:
        return Mate(0)

    def _key(self) -> tuple[int, int]:
        return (2, 0)

    def __repr__(self) -> str:
        return "MateGiven"

    def __str__(self) -> str:
        return "#+0"


MateGiven: Final = _MateGiven()


class PovScore:
    """A score `relative` to the side `turn` (the side to move in the searched position)."""

    __slots__ = ("relative", "turn")

    def __init__(self, relative: Score, turn: Color) -> None:
        self.relative = relative
        self.turn = turn

    def pov(self, color: Color) -> Score:
        return self.relative if self.turn == color else -self.relative

    def white(self) -> Score:
        return self.pov(True)

    def black(self) -> Score:
        return self.pov(False)

    def is_mate(self) -> bool:
        return self.relative.is_mate()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, PovScore) and self.white() == other.white()

    def __hash__(self) -> int:
        return hash(self.white())

    def __repr__(self) -> str:
        return f"PovScore({self.relative!r}, {'WHITE' if self.turn else 'BLACK'})"


class Wdl(NamedTuple):
    """Win, draw and loss chances (per mille as the engine sent them)."""

    wins: int
    draws: int
    losses: int

    def total(self) -> int:
        return self.wins + self.draws + self.losses

    def __neg__(self) -> Wdl:
        return Wdl(self.losses, self.draws, self.wins)


class PovWdl:
    """A `Wdl` `relative` to the side `turn`."""

    __slots__ = ("relative", "turn")

    def __init__(self, relative: Wdl, turn: Color) -> None:
        self.relative = relative
        self.turn = turn

    def pov(self, color: Color) -> Wdl:
        return self.relative if self.turn == color else -self.relative

    def white(self) -> Wdl:
        return self.pov(True)

    def black(self) -> Wdl:
        return self.pov(False)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, PovWdl) and self.white() == other.white()

    def __hash__(self) -> int:
        return hash(self.white())

    def __repr__(self) -> str:
        return f"PovWdl({self.relative!r}, {'WHITE' if self.turn else 'BLACK'})"


# --- Requests and results ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Limit:
    """When a search ends: `go depth … nodes … mate … movetime …` (none: `go`)."""

    time: float | None = None
    """Seconds (`movetime`, in whole milliseconds)."""
    depth: int | None = None
    nodes: int | None = None
    mate: int | None = None


class Info(enum.IntFlag):
    """Which `info` fields to keep. Every flag but `NONE` keeps the basic ones."""

    NONE = 0
    BASIC = 1
    SCORE = 2
    PV = 4
    REFUTATION = 8
    CURRLINE = 16
    ALL = BASIC | SCORE | PV | REFUTATION | CURRLINE


INFO_NONE: Final = Info.NONE
INFO_BASIC: Final = Info.BASIC
INFO_SCORE: Final = Info.SCORE
INFO_PV: Final = Info.PV
INFO_REFUTATION: Final = Info.REFUTATION
INFO_CURRLINE: Final = Info.CURRLINE
INFO_ALL: Final = Info.ALL


class InfoDict(TypedDict, total=False):
    """One `info` line, or the merged lines of one MultiPV line."""

    depth: int
    seldepth: int
    multipv: int
    score: PovScore
    lowerbound: bool
    upperbound: bool
    wdl: PovWdl
    nodes: int
    nps: int
    time: float
    """Seconds."""
    hashfull: int
    tbhits: int
    cpuload: int
    ebf: float
    currmove: Move
    currmovenumber: int
    pv: list[Move]
    refutation: dict[Move, list[Move]]
    currline: dict[int, list[Move]]
    string: str


class Option(NamedTuple):
    """An option the engine declared."""

    name: str
    type: str
    """`check`, `spin`, `combo`, `button` or `string`."""
    default: Any
    min: int | None
    max: int | None
    var: list[str]

    def parse(self, value: object) -> Any:
        """`value` as this option takes it; `EngineError` if it does not."""
        if self.type == "check":
            if isinstance(value, str) and value.lower() in ("true", "false"):
                return value.lower() == "true"
            return bool(value)
        if self.type == "spin":
            try:
                number = int(value)  # type: ignore[call-overload]
            except TypeError, ValueError:
                raise EngineError(
                    f"expected integer for spin option {self.name!r}, got: {value!r}"
                ) from None
            if self.min is not None and number < self.min:
                raise EngineError(
                    f"expected value for option {self.name!r} to be at least {self.min}, "
                    f"got: {number}"
                )
            if self.max is not None and number > self.max:
                raise EngineError(
                    f"expected value for option {self.name!r} to be at most {self.max}, "
                    f"got: {number}"
                )
            return number
        if self.type == "combo":
            text = str(value)
            if text not in self.var:
                raise EngineError(
                    f"invalid value for combo option {self.name!r}, got: {text} "
                    f"(available: {', '.join(self.var)})"
                )
            return text
        if self.type == "button":
            return None
        return str(value)

    def text(self, value: Any) -> str:
        """The `setoption` value text of a parsed value."""
        if self.type == "check":
            return "true" if value else "false"
        return str(value)


class OptionMap(Mapping[str, Option]):
    """The declared options by name, looked up ignoring case."""

    def __init__(self) -> None:
        self._items: dict[str, Option] = {}

    def _set(self, option: Option) -> None:
        self._items[option.name.casefold()] = option

    def __getitem__(self, name: str) -> Option:
        return self._items[name.casefold()]

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.casefold() in self._items

    def __iter__(self) -> Iterator[str]:
        return (option.name for option in self._items.values())

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:
        return f"OptionMap({dict(self.items())!r})"


@dataclass(frozen=True, slots=True)
class BestMove:
    """A search's `bestmove`: `None` for `(none)` or no move."""

    move: Move | None
    ponder: Move | None


@dataclass(frozen=True, slots=True)
class PlayResult:
    """What `play` returns: the best move, the move to ponder and the last `info` kept."""

    move: Move | None
    ponder: Move | None
    info: InfoDict


# --- Parsing -------------------------------------------------------------------------------------


def parse_info(text: str, board: Board, selector: Info = INFO_ALL) -> InfoDict:
    """The fields of an `info` line (`text` is what follows `info`) for a search of `board`.
    A field that does not parse is logged and left out, and parsing goes on after it."""
    info: dict[str, Any] = {}
    if not selector:
        return InfoDict()
    tokens = [(m.group(), m.end()) for m in re.finditer(r"\S+", text)]
    words = [word for word, _ in tokens]
    count = len(words)
    i = 0

    def fail(field: str) -> None:
        _log.warning("cannot parse %s from info: %r", field, text)

    while i < count:
        key = words[i]
        i += 1
        if key == "string":
            info["string"] = text[tokens[i - 1][1] :].lstrip()
            break
        if key in _INT_FIELDS:
            value = words[i] if i < count else None
            i += 1
            try:
                number = int(value)  # type: ignore[arg-type]
            except TypeError, ValueError:
                fail(key)
                continue
            info[key] = number / 1000 if key == "time" else number
        elif key == "ebf":
            value = words[i] if i < count else None
            i += 1
            try:
                info["ebf"] = float(value)  # type: ignore[arg-type]
            except TypeError, ValueError:
                fail(key)
        elif key == "score":
            kind = words[i] if i < count else ""
            value = words[i + 1] if i + 1 < count else None
            i += 2
            if i < count and words[i] in ("lowerbound", "upperbound"):
                if selector & INFO_SCORE:
                    info[words[i]] = True
                i += 1
            if not selector & INFO_SCORE:
                continue
            if kind not in ("cp", "mate"):
                _log.warning("unknown score kind %r in info: %r", kind, text)
                continue
            try:
                number = int(value)  # type: ignore[arg-type]
            except TypeError, ValueError:
                fail("score")
                continue
            relative: Score = Cp(number) if kind == "cp" else Mate(number)
            info["score"] = PovScore(relative, board.turn)
        elif key == "wdl":
            values = words[i : i + 3]
            i += 3
            try:
                wins, draws, losses = (int(value) for value in values)
            except ValueError:
                fail(key)
                continue
            info["wdl"] = PovWdl(Wdl(wins, draws, losses), board.turn)
        elif key == "currmove":
            value = words[i] if i < count else ""
            i += 1
            try:
                info["currmove"] = Move.from_uci(value)
            except InvalidMoveError:
                fail(key)
        elif key in ("pv", "refutation", "currline"):
            cpu: int | None = None
            if key == "currline":
                value = words[i] if i < count else None
                i += 1
                with contextlib.suppress(TypeError, ValueError):
                    cpu = int(value)  # type: ignore[arg-type]
            start = i
            while i < count and _MOVE_TOKEN.match(words[i]):
                i += 1
            line = words[start:i]
            if key == "pv":
                if selector & INFO_PV:
                    moves = _line(board, line, exact=True)
                    if moves is None:
                        fail(key)
                    else:
                        info["pv"] = moves
            elif key == "refutation":
                if selector & INFO_REFUTATION:
                    refutation = info.setdefault("refutation", {})
                    moves = _line(board, line, exact=False) if line else None
                    if moves is None:
                        fail(key)
                    else:
                        refutation[moves[0]] = moves[1:]
            elif selector & INFO_CURRLINE:
                currline = info.setdefault("currline", {})
                moves = _line(board, line, exact=False) if cpu is not None else None
                if moves is None or cpu is None:
                    fail(key)
                else:
                    currline[cpu] = moves
        # anything else is skipped, one token at a time
    return cast(InfoDict, info)


_INT_FIELDS: Final = frozenset(
    {
        "depth",
        "seldepth",
        "multipv",
        "nodes",
        "nps",
        "time",
        "hashfull",
        "tbhits",
        "cpuload",
        "currmovenumber",
    }
)


def _line(board: Board, tokens: Sequence[str], *, exact: bool) -> list[Move] | None:
    """The moves `tokens` play from `board`, or `None` if one is not legal there. `exact`: each
    must be written as the core writes it (a principal variation); otherwise castling may be
    given as the king taking its rook (a refutation or current line)."""
    if not tokens:
        return []
    work = board.copy(stack=False)
    moves = []
    for token in tokens:
        try:
            move = work.parse_uci(token)
        except InvalidMoveError, IllegalMoveError, ValueError:
            return None
        if exact and move.uci() != token:
            return None
        work.push(move)
        moves.append(move)
    return moves


def parse_option(text: str) -> Option:
    """An `option` declaration (`text` is what follows `option`); `EngineError` if its type is
    unknown or its default does not fit the type."""
    found = list(re.finditer(r"\S+", text))
    parts: dict[str, str] = {}
    var: list[str] = []
    key: str | None = None
    start = 0

    def close(end: int) -> None:
        if key is None:
            return
        value = text[start:end].strip()
        if key == "var":
            var.append(value)
        else:
            parts[key] = value

    for match in found:
        if match.group() in _OPTION_KEYWORDS:
            close(match.start())
            key = match.group()
            start = match.end()
    close(len(text))
    name, kind = parts.get("name", ""), parts.get("type", "")
    raw = parts.get("default")
    low, high = _int_or_none(parts.get("min")), _int_or_none(parts.get("max"))
    default: Any
    if kind == "spin":
        try:
            default = int(raw or "")
        except ValueError:
            raise EngineError(
                f"expected integer for spin option {name!r}, got: {raw or ''!r}"
            ) from None
        Option(name, kind, default, low, high, var).parse(default)  # within its bounds
    elif kind == "check":
        default = "" if not raw else raw != "false"
    elif kind == "combo":
        default = raw or ""
        if default not in var:
            raise EngineError(
                f"invalid value for combo option {name!r}, got: {default} "
                f"(available: {', '.join(var)})"
            )
    elif kind == "button":
        default = None
    elif kind == "string":
        default = raw or ""
    else:
        raise EngineError(f"unknown option type: {kind!r}")
    return Option(name, kind, default, low, high, var)


def _int_or_none(text: str | None) -> int | None:
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def position_command(board: Board) -> str:
    """`position startpos|fen … [moves …]` for `board` with its whole move stack, so that the
    engine sees the moves that led to the position (repetitions included). The FEN keeps the
    en passant square as the board has it. A stack holding a null move is not sent (UCI has
    none): the position alone is, as a FEN."""
    stack = board.move_stack
    if any(not move for move in stack):
        _log.warning("not sending the history of a position with null moves")
        root, stack = board, []
    else:
        root = board.copy()
        for _ in stack:
            root.pop()
    fen = root.fen(en_passant="fen")
    command = "position startpos" if fen == STARTING_FEN else f"position fen {fen}"
    if stack:
        command += " moves " + " ".join(move.uci() for move in stack)
    return command


def go_command(limit: Limit | None, *, ponder: bool = False) -> str:
    """`go …` for `limit` (`None`: `go infinite`)."""
    parts = ["go"]
    if ponder:
        parts.append("ponder")
    if limit is None:
        parts.append("infinite")
        return " ".join(parts)
    if limit.depth is not None:
        parts += ["depth", str(int(limit.depth))]
    if limit.nodes is not None:
        parts += ["nodes", str(int(limit.nodes))]
    if limit.mate is not None:
        parts += ["mate", str(int(limit.mate))]
    if limit.time is not None:
        parts += ["movetime", str(round(limit.time * 1000))]
    return " ".join(parts)


def parse_bestmove(text: str, board: Board) -> BestMove:
    """A `bestmove` line's moves (`text` is what follows `bestmove`); `EngineError` if the best
    move is not a legal move of `board`. An unusable ponder move is `None`."""
    words = text.split()
    if not words or words[0] == "(none)":
        return BestMove(None, None)
    try:
        move = board.parse_uci(words[0])
    except (InvalidMoveError, IllegalMoveError, ValueError) as exc:
        raise EngineError(str(exc)) from None
    ponder = None
    if move and len(words) >= 3 and words[1] == "ponder" and words[2] != "(none)":
        after = board.copy(stack=False)
        after.push(move)
        try:
            ponder = after.parse_uci(words[2])
        except InvalidMoveError, IllegalMoveError, ValueError:
            ponder = None
    return BestMove(move, ponder)


# --- The connection ------------------------------------------------------------------------------


class _Search:
    """One `go` until its `bestmove`; its fields are guarded by the connection's condition."""

    def __init__(self, board: Board, selector: Info) -> None:
        self.board = board
        self.selector = selector
        self.slots: list[InfoDict] = [InfoDict()]
        self.pending: collections.deque[InfoDict] = collections.deque()
        self.last: InfoDict = InfoDict()
        self.stop_sent = False
        self.finished = False
        self.best: BestMove | None = None
        self.error: EngineError | None = None

    def add(self, info: InfoDict) -> None:
        if not info:
            return
        index = info.get("multipv", 1) - 1
        if index < 0:
            index += len(self.slots)
        if 0 <= index < MAX_MULTIPV_LINES:
            while len(self.slots) <= index:
                self.slots.append(InfoDict())
            self.slots[index].update(info)
        self.last = info
        self.pending.append(info)


class _Connection:
    """The process, its reader threads and the protocol state. The `UciEngine` that owns it may
    be garbage collected; then (or at exit) the process is killed (`weakref.finalize`)."""

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        on_stderr: Callable[[str], None] | None,
    ) -> None:
        self.process = process
        self.on_stderr = on_stderr
        self.cond = threading.Condition()
        self.write_lock = threading.Lock()
        self.terminated = False
        self.closing = False
        self.exit_message = "engine process has exited"
        # handshake
        self.uciok = False
        self.id: dict[str, str] = {}
        self.options = OptionMap()
        self.handshake_error: EngineError | None = None
        # protocol
        self.readyok = 0
        self.search: _Search | None = None
        self.reader = threading.Thread(target=self._read, name="uci-stdout", daemon=True)
        self.stderr_reader: threading.Thread | None = None
        if process.stderr is not None:
            self.stderr_reader = threading.Thread(
                target=self._read_stderr, name="uci-stderr", daemon=True
            )

    def start(self) -> None:
        self.reader.start()
        if self.stderr_reader is not None:
            self.stderr_reader.start()

    # -- reading ---------------------------------------------------------------------------------

    def _lines(self, stream: Any) -> Iterator[str]:
        """The stream's lines without their line breaks; overlong lines dropped."""
        while True:
            try:
                chunk: bytes = stream.readline(MAX_LINE_BYTES + 1)
            except OSError, ValueError:
                return
            if not chunk:
                return
            if len(chunk) > MAX_LINE_BYTES and not chunk.endswith(b"\n"):
                while chunk and not chunk.endswith(b"\n"):
                    try:
                        chunk = stream.readline(MAX_LINE_BYTES + 1)
                    except OSError, ValueError:
                        return
                _log.warning("engine line longer than %d bytes dropped", MAX_LINE_BYTES)
                continue
            yield chunk.decode("utf-8", "replace").rstrip("\r\n")

    def _read(self) -> None:
        try:
            for line in self._lines(self.process.stdout):
                with self.cond:
                    try:
                        self._line(line)
                    except Exception:  # nothing the engine says may stop the reading
                        _log.exception("engine line not understood: %r", line[:200])
                    self.cond.notify_all()
        finally:
            self._ended()

    def _read_stderr(self) -> None:
        for line in self._lines(self.process.stderr):
            if self.on_stderr is not None:
                try:
                    self.on_stderr(line)
                except Exception:  # a hook's failure must not stop the reading
                    _log.exception("engine stderr hook failed")
            else:
                _log.warning("engine stderr: %s", line)

    def _ended(self) -> None:
        """Stdout reached its end: the process is exiting (or was killed). The stderr reader is
        waited for first (bounded), so that what the engine said before it exited (a traceback,
        Maia-3's checkpoint lines) has reached `on_stderr` when the waiters learn of the exit."""
        try:
            code: int | None = self.process.wait(TERMINATE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            code = None
        if self.stderr_reader is not None and self.stderr_reader.ident is not None:
            self.stderr_reader.join(TERMINATE_TIMEOUT_S)
        self._terminated(code)

    def _terminated(self, code: int | None) -> None:
        """The process is gone: every waiter wakes to `EngineTerminatedError` (idempotent)."""
        with self.cond:
            if self.terminated:
                return
            if not self.closing:
                self.exit_message = (
                    f"engine process died unexpectedly (exit code: {code})"
                    if code is not None
                    else "engine process closed its output"
                )
            self.terminated = True
            search = self.search
            if search is not None and not search.finished:
                search.finished = True
                search.error = EngineTerminatedError(self.exit_message)
            self.cond.notify_all()

    def _line(self, line: str) -> None:
        """Handle one stdout line (the condition held)."""
        words = line.split(None, 1)
        if not words:
            return
        command, rest = words[0], words[1] if len(words) > 1 else ""
        if not self.uciok:
            if line.strip() == "uciok":
                self.uciok = True
            elif command == "id":
                key, _, value = rest.partition(" ")
                if key:
                    self.id[key] = value.strip()
            elif command == "option" and self.handshake_error is None:
                try:
                    self.options._set(parse_option(rest))
                except EngineError as exc:
                    self.handshake_error = exc
            return
        search = self.search
        if command == "info" and search is not None and not search.finished:
            search.add(parse_info(rest, search.board, search.selector))
        elif command == "bestmove" and search is not None and not search.finished:
            search.finished = True
            try:
                search.best = parse_bestmove(rest, search.board)
            except EngineError as exc:
                search.error = exc
            except Exception as exc:  # e.g. NativePanicError: still a move it cannot use
                search.error = EngineError(f"bestmove {rest}: {exc}")
        elif line.strip() == "readyok":
            self.readyok += 1
        # anything else: banners, chatter, answers nobody waits for

    # -- waiting and writing ---------------------------------------------------------------------

    def wait_for(self, done: Callable[[], bool], timeout: float | None) -> None:
        """Wait (the condition held) until `done()`; `TimeoutError` after `timeout` seconds,
        `EngineTerminatedError` once the process has ended."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while not done():
            if self.terminated:
                raise EngineTerminatedError(self.exit_message)
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise TimeoutError
            self.cond.wait(remaining)

    def send(self, line: str) -> None:
        """Write one line; `EngineTerminatedError` if the process is gone (with its exit code
        once the reader has seen it exit, waited for briefly)."""
        if "\n" in line or "\r" in line:
            raise EngineError(f"a line break in a command: {line!r}")
        with self.write_lock:
            if self.terminated:
                raise EngineTerminatedError(self.exit_message)
            stdin = self.process.stdin
            assert stdin is not None
            try:
                stdin.write(line.encode("utf-8") + b"\n")
                stdin.flush()
                failed = False
            except OSError, ValueError:
                failed = True
        if failed:
            with self.cond:
                self.cond.wait_for(lambda: self.terminated, TERMINATE_TIMEOUT_S)
                raise EngineTerminatedError(self.exit_message)
        _log.debug("engine << %s", line)

    # -- the end ---------------------------------------------------------------------------------

    def kill(self) -> None:
        """Kill the process now, reap it and stop the reader threads (idempotent)."""
        with self.cond:
            self.closing = True
            if not self.terminated:
                self.exit_message = "engine closed"
        _signal(self.process, kill=True)
        self.reap()

    def reap(self) -> None:
        """Wait for the killed or exiting process and the reader threads; close the pipes. A
        process the engine started itself (a wrapper script's engine) may keep the pipes open
        after the engine is gone: closing its input makes a UCI engine quit, and the reader
        threads (daemons) are not waited for longer than `TERMINATE_TIMEOUT_S`."""
        code: int | None = None
        with contextlib.suppress(OSError):
            code = self.process.wait()
        self._terminated(code)
        with self.write_lock, contextlib.suppress(OSError, ValueError):
            if self.process.stdin is not None:
                self.process.stdin.close()
        current = threading.current_thread()
        ended = True
        for thread in (self.reader, self.stderr_reader):
            if thread is not None and thread is not current:
                thread.join(TERMINATE_TIMEOUT_S)
                ended = ended and not thread.is_alive()
        if not ended:
            _log.warning("engine pipes still open after it exited (a process it started?)")
            return
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


def _signal(process: subprocess.Popen[bytes], *, kill: bool) -> None:
    if process.poll() is not None:
        return
    try:
        if kill:
            process.kill()
        else:
            process.terminate()
    except OSError:  # it exited since the poll
        pass


def _finalize(connection: _Connection) -> None:
    """An engine nobody closed, collected or still running when Python exits: kill it."""
    if connection.process.poll() is None:
        _signal(connection.process, kill=True)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            connection.process.wait(TERMINATE_TIMEOUT_S)


def _default_creationflags() -> int:
    """No console window for the engine on Windows."""
    if sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW
    return 0


# --- The engine ----------------------------------------------------------------------------------


class UciEngine:
    """A running UCI engine. Commands block the calling thread; one runs at a time (callers
    from several threads take turns), and `AnalysisResult.stop` may come from any thread."""

    def __init__(self, connection: _Connection, timeout: float) -> None:
        self._connection = connection
        self._command = threading.RLock()
        self.timeout = timeout
        """The default wait for the handshake, `isready`, an implicit `stop` and `quit`."""
        self.id: dict[str, str] = dict(connection.id)
        """`id name`, `id author`, … as the engine sent them."""
        self.options: OptionMap = connection.options
        self._config: dict[str, Any] = {
            key: option.default for key, option in connection.options._items.items()
        }
        self._first_search = True
        self._game: object = None
        self._finalizer = weakref.finalize(self, _finalize, connection)

    @classmethod
    def popen(
        cls,
        command: str | Sequence[str],
        *,
        timeout: float = ENGINE_TIMEOUT_S,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        on_stderr: Callable[[str], None] | None = None,
        on_spawned: Callable[[], None] | None = None,
        creationflags: int | None = None,
    ) -> Self:
        """Start `command` and complete the handshake within `timeout` seconds.

        `env` (`None`: this process's) and `cwd` are the process's; `on_stderr` gets each
        stderr line from a thread of its own (without it they are logged); `on_spawned` is
        called as soon as the process exists, before the handshake; `creationflags` defaults to
        no console window on Windows. Raises `OSError` (`FileNotFoundError`, …) if it cannot
        start, `TimeoutError` without `uciok` in time, `EngineTerminatedError` if it exits, and
        `EngineError` for an option declaration it cannot use; the process is gone then."""
        args = [command] if isinstance(command, str) else list(command)
        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=None if env is None else dict(env),
            cwd=cwd,
            creationflags=_default_creationflags() if creationflags is None else creationflags,
        )
        connection = _Connection(process, on_stderr)
        try:
            if on_spawned is not None:
                on_spawned()
            connection.start()
            connection.send("uci")
            with connection.cond:
                connection.wait_for(lambda: connection.uciok, timeout)
                if connection.handshake_error is not None:
                    raise connection.handshake_error
        except BaseException:
            connection.kill()
            raise
        return cls(connection, timeout)

    # -- state -----------------------------------------------------------------------------------

    @property
    def pid(self) -> int:
        return self._connection.process.pid

    @property
    def returncode(self) -> int | None:
        """The exit code once the process has exited, else `None`."""
        return self._connection.process.poll()

    @property
    def terminated(self) -> bool:
        """The process has ended (or was closed): every call raises `EngineTerminatedError`."""
        return self._connection.terminated

    @property
    def config(self) -> Mapping[str, Any]:
        """The value each option has as far as the client knows (its default until set)."""
        return {self.options[key].name: value for key, value in self._config.items()}

    # -- commands --------------------------------------------------------------------------------

    def configure(self, options: Mapping[str, object], *, timeout: float | None = None) -> None:
        """Set options; only values that differ from what the engine has are sent. Raises
        `EngineError` (nothing sent) for an unknown option, a managed one (`MultiPV`, `Ponder`,
        `UCI_Chess960`, `UCI_Variant`) or a value the option does not take, and
        `EngineTerminatedError` once the engine has ended, even with nothing to send."""
        changes: list[tuple[str, Option, Any]] = []
        for name, value in options.items():
            if name.casefold() in MANAGED_OPTIONS:
                raise EngineError(f"cannot set {name} which is automatically managed")
            option = self.options.get(name)
            if option is None:
                available = ", ".join(self.options)
                raise EngineError(
                    f"engine does not support option {name} (available options: {available})"
                )
            parsed = option.parse(value)
            if option.type != "button" and any(c in option.text(parsed) for c in "\r\n"):
                raise EngineError(f"a line break in the value of option {name}")
            changes.append((name, option, parsed))
        with self._command:
            self._settle(self._budget(timeout))
            if self._connection.terminated:
                raise EngineTerminatedError(self._connection.exit_message)
            for name, option, value in changes:
                self._set(name, option, value)

    def ping(self, *, timeout: float | None = None) -> None:
        """`isready`, then wait for `readyok`."""
        with self._command:
            budget = self._budget(timeout)
            self._settle(budget)
            self._ping(budget)

    def analyse(
        self,
        board: Board,
        limit: Limit,
        *,
        multipv: int | None = None,
        game: object = None,
        info: Info = INFO_ALL,
        timeout: float | None = None,
    ) -> Any:
        """Search `board` (with its move stack) until `limit` and return the last `info` of
        each line, merged: an `InfoDict`, or with `multipv` a list of them (every line the
        engine reported). `timeout` bounds the whole call; it defaults to none, or the limit's
        time plus the engine's timeout."""
        if timeout is None and limit.time is not None:
            timeout = limit.time + self.timeout
        budget = self._budget(timeout)
        result = self._go(
            board, limit, multipv=multipv, game=game, info=info, analysing=True, budget=budget
        )
        result.wait(None if timeout is None else budget())
        return result.info if multipv is None else result.multipv

    def analysis(
        self,
        board: Board,
        limit: Limit | None = None,
        *,
        multipv: int | None = None,
        game: object = None,
        info: Info = INFO_ALL,
        timeout: float | None = None,
    ) -> AnalysisResult:
        """Start searching `board` (with its move stack) until `limit` (`None`: until stopped,
        `go infinite`); the result streams each `info` as the engine sends it. `timeout` bounds
        what comes before the search (a running search's end, the `isready` of a new game),
        the engine's timeout for each of them when `None`."""
        return self._go(
            board,
            limit,
            multipv=multipv,
            game=game,
            info=info,
            analysing=True,
            budget=self._budget(timeout),
        )

    def play(
        self,
        board: Board,
        limit: Limit,
        *,
        game: object = None,
        info: Info = INFO_NONE,
        timeout: float | None = None,
    ) -> PlayResult:
        """Search `board` for a move to play (no pondering). `timeout` bounds the whole call, as
        for `analyse`."""
        if timeout is None and limit.time is not None:
            timeout = limit.time + self.timeout
        budget = self._budget(timeout)
        result = self._go(
            board, limit, multipv=None, game=game, info=info, analysing=False, budget=budget
        )
        best = result.wait(None if timeout is None else budget())
        return PlayResult(best.move, best.ponder, result.last)

    def quit(self, *, timeout: float | None = None) -> None:
        """Send `quit` and wait for the process to exit; terminate it, then kill it, if it does
        not within `timeout` (default: the engine's timeout) and `TERMINATE_TIMEOUT_S`. A search
        under way ends with `EngineTerminatedError`. Never raises for an engine already gone."""
        connection = self._connection
        with connection.cond:
            connection.closing = True
            if not connection.terminated:
                connection.exit_message = "engine has quit"
        with contextlib.suppress(EngineError):
            connection.send("quit")
        process = connection.process
        for step in ("wait", "terminate", "kill"):
            if step != "wait":
                _signal(process, kill=step == "kill")
            try:
                process.wait(
                    (self.timeout if timeout is None else timeout)
                    if step == "wait"
                    else TERMINATE_TIMEOUT_S
                )
                break
            except subprocess.TimeoutExpired:
                continue
        connection.reap()
        self._finalizer.detach()

    def close(self) -> None:
        """Kill the process now (idempotent)."""
        self._connection.kill()
        self._finalizer.detach()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.quit()

    def __repr__(self) -> str:
        return f"<UciEngine pid={self.pid} {self.id.get('name', '')!r}>"

    # -- inside ----------------------------------------------------------------------------------

    def _budget(self, timeout: float | None) -> Callable[[], float]:
        """How long each wait of a command may take: what is left of `timeout` (one bound for
        the whole command), or the engine's timeout for each wait when `None`."""
        if timeout is None:
            return lambda: self.timeout
        deadline = time.monotonic() + timeout
        return lambda: max(0.0, deadline - time.monotonic())

    def _settle(self, budget: Callable[[], float]) -> None:
        """A search still under way is stopped (`stop`, as a new command must) and its
        `bestmove` awaited, so that the next command finds the engine idle."""
        connection = self._connection
        with connection.cond:
            search = connection.search
            if search is None or search.finished:
                return
        connection.send("stop")
        with connection.cond:
            connection.wait_for(lambda: search.finished, budget())

    def _ping(self, budget: Callable[[], float]) -> None:
        connection = self._connection
        with connection.cond:
            target = connection.readyok + 1
        connection.send("isready")
        with connection.cond:
            connection.wait_for(lambda: connection.readyok >= target, budget())

    def _set(self, name: str, option: Option, value: Any) -> None:
        key = option.name.casefold()
        if option.type == "button":
            self._connection.send(f"setoption name {name}")
            return
        if self._config.get(key) == value and key in self._config:
            return
        self._connection.send(f"setoption name {name} value {option.text(value)}")
        self._config[key] = value

    def _managed(self, name: str, value: Any) -> None:
        """Set a managed option to `value` if the engine has it and it differs."""
        option = self.options.get(name)
        if option is not None:
            self._set(option.name, option, option.parse(value))

    def _go(
        self,
        board: Board,
        limit: Limit | None,
        *,
        multipv: int | None,
        game: object,
        info: Info,
        analysing: bool,
        budget: Callable[[], float],
    ) -> AnalysisResult:
        """Send the search; `budget` bounds the waits before it (a running search's end, the
        `isready` after `ucinewgame`)."""
        connection = self._connection
        with self._command:
            self._settle(budget)
            self._managed("Ponder", False)
            self._managed("UCI_AnalyseMode", analysing)
            option = self.options.get("MultiPV")
            lines = (multipv or 1) if analysing else option.default if option is not None else 1
            if option is None and lines != 1:
                available = ", ".join(self.options)
                raise EngineError(
                    f"engine does not support option MultiPV (available options: {available})"
                )
            if option is not None:
                self._set(option.name, option, option.parse(lines))
            if self._first_search or game != self._game:
                connection.send("ucinewgame")
                self._ping(budget)
                self._first_search = False
                self._game = game
            self._managed("UCI_Variant", "chess")
            self._managed("UCI_Chess960", False)
            search = _Search(board.copy(stack=False), info)
            command = position_command(board)
            with connection.cond:
                if connection.terminated:
                    raise EngineTerminatedError(connection.exit_message)
                connection.search = search
            connection.send(command)
            connection.send(go_command(limit))
        return AnalysisResult(connection, search)


class AnalysisResult:
    """A search under way: iterate it for each `info` line kept (until `bestmove`), `stop` it
    from any thread, `wait` for its best move. Leaving a `with` block stops it."""

    def __init__(self, connection: _Connection, search: _Search) -> None:
        self._connection = connection
        self._search = search

    @property
    def multipv(self) -> list[InfoDict]:
        """The last `info` of each line, merged (copies)."""
        with self._connection.cond:
            return [InfoDict(**slot) for slot in self._search.slots]

    @property
    def info(self) -> InfoDict:
        """The first line's merged `info` (a copy)."""
        return self.multipv[0]

    @property
    def last(self) -> InfoDict:
        """The last `info` line kept."""
        with self._connection.cond:
            return self._search.last

    @property
    def finished(self) -> bool:
        with self._connection.cond:
            return self._search.finished

    def stop(self) -> None:
        """Send `stop` unless the search has ended or was stopped already (any thread)."""
        connection = self._connection
        with connection.cond:
            if self._search.finished or self._search.stop_sent:
                return
            self._search.stop_sent = True
        with contextlib.suppress(EngineTerminatedError):
            connection.send("stop")

    def wait(self, timeout: float | None = None) -> BestMove:
        """Wait for `bestmove`; `TimeoutError` after `timeout` seconds, `EngineTerminatedError`
        if the engine exits first, `EngineError` if its best move is not legal."""
        connection = self._connection
        search = self._search
        with connection.cond:
            connection.wait_for(lambda: search.finished, timeout)
            if search.error is not None:
                raise search.error
            assert search.best is not None
            return search.best

    def next(self, timeout: float | None = None) -> InfoDict | None:
        """The next `info` kept, or `None` once `bestmove` has come and every `info` was
        taken; `TimeoutError` after `timeout` seconds, `EngineTerminatedError` if the engine
        exited before `bestmove`."""
        connection = self._connection
        search = self._search
        with connection.cond:
            try:
                connection.wait_for(lambda: bool(search.pending) or search.finished, timeout)
            except EngineTerminatedError:
                if not search.pending:
                    raise
            if search.pending:
                return search.pending.popleft()
            if isinstance(search.error, EngineTerminatedError):
                raise search.error
            return None

    def __iter__(self) -> Iterator[InfoDict]:
        return self

    def __next__(self) -> InfoDict:
        info = self.next()
        if info is None:
            raise StopIteration
        return info

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def popen_uci(
    command: str | Sequence[str],
    *,
    timeout: float = ENGINE_TIMEOUT_S,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    on_stderr: Callable[[str], None] | None = None,
    on_spawned: Callable[[], None] | None = None,
    creationflags: int | None = None,
) -> UciEngine:
    """`UciEngine.popen`."""
    return UciEngine.popen(
        command,
        timeout=timeout,
        env=env,
        cwd=cwd,
        on_stderr=on_stderr,
        on_spawned=on_spawned,
        creationflags=creationflags,
    )
