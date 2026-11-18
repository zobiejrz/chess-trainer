"""Analysis files: reading and writing PGN, the analysis folder, the autosave. SPEC.md §15.1.

Every file and paste is untrusted: whatever cannot be read becomes a `PgnError` with a reason,
never another exception. Nothing here imports Qt.
"""

from __future__ import annotations

import io
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

from chess_trainer.analysis.tree import NodePath
from chess_trainer.player_eval.storage import write_text_atomic

MAX_FILE_BYTES = 16 * 1024 * 1024
PGN_SUFFIX = ".pgn"
MAX_NAME_CHARS = 100
AUTOSAVE_PGN = ".autosave.pgn"
AUTOSAVE_STATE = ".autosave.json"
AUTOSAVE_VERSION = 1
STANDARD_VARIANTS = frozenset({"", "standard", "chess", "from position"})

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"{d}{n}" for d in ("COM", "LPT") for n in range(1, 10))}
)
"""Windows device names, which are not files there whatever the extension."""
_HEADER_LINE = re.compile(r'^\s*\[\w+\s+"', re.MULTILINE)
_log = logging.getLogger(__name__)


class PgnError(Exception):
    """No usable game in a file or a text; the message says why."""


@dataclass(frozen=True, slots=True)
class GameHeader:
    """One game of a PGN text, for the picker."""

    offset: int
    """Where the game starts in the text (for `load_game`)."""
    white: str
    black: str
    event: str
    date: str
    result: str


@dataclass(frozen=True, slots=True)
class LoadedGame:
    game: chess.pgn.Game
    dropped: bool
    """Moves that are not legal were left out (the analysis starts changed)."""


def decode(data: bytes) -> str:
    """UTF-8 (a BOM dropped), else Latin-1, which reads any bytes."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def read_pgn_file(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise PgnError("the file is larger than 16 MB")
        return decode(path.read_bytes())
    except OSError as exc:
        raise PgnError(exc.strerror or str(exc)) from exc


def list_games(text: str) -> list[GameHeader]:
    """The games of `text`, in order."""
    stream = io.StringIO(text)
    games: list[GameHeader] = []
    while True:
        offset = stream.tell()
        headers = chess.pgn.read_headers(stream)
        if headers is None:
            return games
        games.append(
            GameHeader(
                offset,
                headers.get("White", "?"),
                headers.get("Black", "?"),
                headers.get("Event", "?"),
                headers.get("Date", "?"),
                headers.get("Result", "*"),
            )
        )


def load_game(text: str, offset: int = 0) -> LoadedGame:
    """The game of `text` starting at `offset`; `PgnError` if there is none, it is not
    standard chess or its `FEN` is not a legal position."""
    stream = io.StringIO(text)
    stream.seek(offset)
    try:
        game = chess.pgn.read_game(stream)
    except Exception as exc:  # python-chess records errors, but a bug must not reach the UI
        raise PgnError(str(exc)) from exc
    if game is None:
        raise PgnError("no game found")
    variant = game.headers.get("Variant", "").strip().casefold()
    if variant not in STANDARD_VARIANTS:
        raise PgnError(f"not standard chess ({game.headers['Variant']})")
    if "FEN" in game.headers:
        try:
            _position(game.headers["FEN"])
        except ValueError as exc:
            raise PgnError(f"invalid FEN ({exc})") from exc
    return LoadedGame(game, dropped=bool(game.errors))


def _position(fen: str) -> chess.Board:
    """The board of `fen`; `ValueError` if it does not parse or is not a legal position
    (`chess.Board.is_valid`: e.g. a missing king). A game's `FEN` and a pasted FEN alike."""
    board = chess.Board(fen)
    status = board.status()
    if status != chess.STATUS_VALID:
        reasons = ", ".join(str(flag.name).lower().replace("_", " ") for flag in status)
        raise ValueError(f"not a legal position: {reasons}")
    return board


def fen_game(text: str) -> chess.pgn.Game | None:
    """A new game from the position of `text` if it is one valid FEN, else `None`."""
    lines = text.strip().splitlines()
    if len(lines) != 1:
        return None
    try:
        board = _position(lines[0].strip())
    except ValueError:
        return None
    game = chess.pgn.Game()
    game.setup(board)
    return game


def looks_like_pgn(text: str) -> bool:
    """`text` has a header line, or moves that parse."""
    if _HEADER_LINE.search(text):
        return True
    try:
        return bool(load_game(text).game.variations)
    except PgnError:
        return False


# -- the folder ------------------------------------------------------------------------------------


def file_name(name: str) -> str:
    """A safe file name for `name` (§15.1); `ValueError` if nothing is left of it."""
    name = _UNSAFE.sub("_", name.strip())
    if name.casefold().endswith(PGN_SUFFIX):
        name = name[: -len(PGN_SUFFIX)]
    name = name.strip().strip(".")[:MAX_NAME_CHARS].strip()
    if not name:
        raise ValueError("empty file name")
    base, dot, rest = name.partition(".")
    if base.rstrip().upper() in _RESERVED:  # on every system: the folder may go to Windows
        name = f"{base.rstrip()}_{dot}{rest}"
    return name + PGN_SUFFIX


def file_stem(name: str) -> str:
    """A file name without its `.pgn`."""
    return name[: -len(PGN_SUFFIX)] if name.casefold().endswith(PGN_SUFFIX) else name


def existing_file(folder: Path, name: str) -> Path | None:
    """The file in `folder` whose name equals `name` ignoring case, if any."""
    try:
        for path in folder.iterdir():
            if path.name.casefold() == name.casefold():
                return path
    except OSError:
        return None
    return None


def save_pgn(path: Path, text: str) -> None:
    """Write `text` atomically, UTF-8 with `\\n` line ends."""
    write_text_atomic(path, text)


@dataclass(frozen=True, slots=True)
class AutosaveState:
    file: str | None
    """The bound file's name in the folder; `None`: unbound."""
    changed: bool
    node: NodePath
    orientation: chess.Color


def write_autosave(folder: Path, pgn: str, state: AutosaveState) -> None:
    data = {
        "version": AUTOSAVE_VERSION,
        "file": state.file,
        "changed": state.changed,
        "node": list(state.node),
        "orientation": "white" if state.orientation == chess.WHITE else "black",
    }
    save_pgn(folder / AUTOSAVE_PGN, pgn)
    write_text_atomic(folder / AUTOSAVE_STATE, json.dumps(data) + "\n")


def read_autosave(folder: Path) -> tuple[chess.pgn.Game, AutosaveState] | None:
    """The autosaved analysis; `None` without one, or (logged) when it is unreadable."""
    pgn_path, state_path = folder / AUTOSAVE_PGN, folder / AUTOSAVE_STATE
    if not pgn_path.exists() and not state_path.exists():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        game = load_game(read_pgn_file(pgn_path)).game
        file, node = data["file"], data["node"]
        if (
            data["version"] != AUTOSAVE_VERSION
            or not (file is None or (isinstance(file, str) and file == Path(file).name))
            or not isinstance(data["changed"], bool)
            or not isinstance(node, list)
            or not all(isinstance(i, int) and not isinstance(i, bool) and i >= 0 for i in node)
            or data["orientation"] not in ("white", "black")
        ):
            raise ValueError("unexpected values")
        state = AutosaveState(file, data["changed"], tuple(node), data["orientation"] == "white")
    except (OSError, ValueError, KeyError, TypeError, PgnError) as exc:
        _log.warning("the analysis autosave is unreadable: %s", exc)
        return None
    return game, state
