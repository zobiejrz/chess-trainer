"""The bundled Pure Endgames positions. See SPEC.md §12.17.

`resources/pure_endgames/positions.json`, built by `scripts/build_pure_endgames.py`: per card
(K+Q vs K … Lucena, Philidor) its material, its task and a few dozen positions with the trainee
to move. `load_positions` reads and validates it once per run; anything wrong with the file is a
`PureEndgamesError`.
"""

from __future__ import annotations

import enum
import functools
import json
import re
from dataclasses import dataclass
from importlib import resources

from chess_trainer import chesscore
from chess_trainer.chesscore.syzygy import calc_key

SCHEMA_VERSION = 1
POSITIONS_FILE = "positions.json"
_MATERIAL = re.compile(r"K[QRBNP]*vK[QRBNP]*")
_CARD_KEYS = frozenset({"id", "material", "task", "positions"})
_POSITION_KEYS = frozenset({"fen", "source", "ply"})
_OPTIONAL_POSITION_KEYS = frozenset({"reply"})


class PureEndgamesError(RuntimeError):
    """The positions file does not read or is not a valid positions file."""


class Task(enum.StrEnum):
    WIN = "win"
    """Win: mate without stalemate, losing the win or the 50-move rule."""
    DRAW = "draw"
    """Hold the draw."""


@dataclass(frozen=True, slots=True)
class Position:
    fen: str
    """The position, the trainee to move, clocks reset."""
    trainee: chesscore.Color
    """The side the trainee plays (the side to move)."""
    source: str
    """Lichess puzzle or game URL."""
    ply: int
    """Plies from the source's start (a puzzle's FEN, a game's first move) to the position, or
    to the position before `reply`."""
    reply: str | None = None
    """Syzygy's defence (UCI) played after the source position, if any."""


@dataclass(frozen=True, slots=True)
class Card:
    id: str
    material: str
    """Syzygy material key, the stronger side first (`KRPvKR`)."""
    task: Task
    positions: tuple[Position, ...]

    @property
    def trainee_strong(self) -> bool:
        """Win cards are played by the stronger side, draw cards by the weaker."""
        return self.task is Task.WIN

    @property
    def wins_by_promotion(self) -> bool:
        """K+R+P v K+R played to win (the Lucena card): a promotion that keeps the win
        succeeds (SPEC §12.19)."""
        return self.task is Task.WIN and self.material == "KRPvKR"


@dataclass(frozen=True, slots=True)
class PureEndgames:
    cards: tuple[Card, ...]
    source: dict[str, object]
    """The inputs the file was built from (names, SHA-256, licence)."""

    def card(self, card_id: str) -> Card:
        for card in self.cards:
            if card.id == card_id:
                return card
        raise KeyError(card_id)


def _position(raw: object, card_id: str, material: str, task: Task) -> Position:
    where = f"card {card_id!r}"
    if not isinstance(raw, dict) or not raw.keys() >= _POSITION_KEYS:
        raise PureEndgamesError(f"{where}: a position needs {sorted(_POSITION_KEYS)}")
    if extra := raw.keys() - _POSITION_KEYS - _OPTIONAL_POSITION_KEYS:
        raise PureEndgamesError(f"{where}: unknown position keys {sorted(extra)}")
    fen, source, ply, reply = raw["fen"], raw["source"], raw["ply"], raw.get("reply")
    if not isinstance(fen, str) or not isinstance(source, str) or not source:
        raise PureEndgamesError(f"{where}: fen and source must be strings")
    if type(ply) is not int or ply < 0:
        raise PureEndgamesError(f"{where}: bad ply {ply!r}")
    if reply is not None and not isinstance(reply, str):
        raise PureEndgamesError(f"{where}: bad reply {reply!r}")
    try:
        board = chesscore.Board(fen)
        valid = board.is_valid()
        over = valid and board.is_game_over()
        key = calc_key(board) if valid else ""
    except (ValueError, chesscore.NativePanicError) as exc:
        raise PureEndgamesError(f"{where}: bad FEN {fen!r}: {exc}") from None
    if not valid or over:
        raise PureEndgamesError(f"{where}: {fen!r} is not a legal position with a move to play")
    white, _, black = key.partition("v")
    if material == f"{white}v{black}":
        strong = chesscore.WHITE
    elif material == f"{black}v{white}":
        strong = chesscore.BLACK
    else:
        raise PureEndgamesError(f"{where}: {fen!r} is {key}, not {material}")
    trainee = strong if task is Task.WIN else not strong
    if board.turn != trainee:
        raise PureEndgamesError(f"{where}: in {fen!r} the trainee is not to move")
    return Position(fen, trainee, source, ply, reply)


def _card(raw: object) -> Card:
    if not isinstance(raw, dict) or raw.keys() != _CARD_KEYS:
        raise PureEndgamesError(f"a card needs exactly the keys {sorted(_CARD_KEYS)}")
    card_id, material, task, positions = raw["id"], raw["material"], raw["task"], raw["positions"]
    if not isinstance(card_id, str) or not card_id:
        raise PureEndgamesError(f"bad card id {card_id!r}")
    if not isinstance(material, str) or not _MATERIAL.fullmatch(material):
        raise PureEndgamesError(f"card {card_id!r}: bad material {material!r}")
    if task not in {t.value for t in Task}:
        raise PureEndgamesError(f"card {card_id!r}: unknown task {task!r}")
    if not isinstance(positions, list) or not positions:
        raise PureEndgamesError(f"card {card_id!r}: needs a non-empty list of positions")
    parsed = tuple(_position(p, card_id, material, Task(task)) for p in positions)
    if len({p.fen.rsplit(" ", 2)[0] for p in parsed}) != len(parsed):
        raise PureEndgamesError(f"card {card_id!r}: a position appears twice")
    return Card(card_id, material, Task(task), parsed)


def loads(data: bytes | str) -> PureEndgames:
    """Parse and validate a positions file (SPEC §12.17)."""
    try:
        doc = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise PureEndgamesError(f"not JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise PureEndgamesError("the file is not a JSON object")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise PureEndgamesError(f"unsupported schema_version {doc.get('schema_version')!r}")
    source, cards = doc.get("source"), doc.get("cards")
    if not isinstance(source, dict):
        raise PureEndgamesError("source must be an object")
    if not isinstance(cards, list) or not cards:
        raise PureEndgamesError("cards must be a non-empty list")
    parsed = tuple(_card(card) for card in cards)
    if len({card.id for card in parsed}) != len(parsed):
        raise PureEndgamesError("two cards have the same id")
    return PureEndgames(parsed, source)


def read_positions_bytes() -> bytes:
    return (
        resources.files("chess_trainer.resources")
        .joinpath("pure_endgames", POSITIONS_FILE)
        .read_bytes()
    )


@functools.cache
def load_positions() -> PureEndgames:
    """The bundled positions, read once per run; raises `PureEndgamesError` if they do not
    read."""
    try:
        data = read_positions_bytes()
    except OSError as exc:
        raise PureEndgamesError(f"{POSITIONS_FILE} does not read: {exc}") from exc
    return loads(data)


__all__ = [
    "SCHEMA_VERSION",
    "Card",
    "Position",
    "PureEndgames",
    "PureEndgamesError",
    "Task",
    "load_positions",
    "loads",
]
