"""The committed intermediate `candidates.jsonl.zst` (SPEC §12.7 step 7, DESIGN §4.4 step 4).

Line 1 is the header: format, the engine phase's date, the engines' identities (Stockfish's
`id name`, the Maia model, revision and checkpoint SHA-256), the label node budget, the
inputs, the quota and the engine phase's funnel counts. Every further line is a rated
candidate, in sampling-key order:

    {"key": <sampling key, hex>, "game": <Lichess id>, "ply": n, "month": "YYYY-MM",
     "position": <SPEC §3.5 encoding, hex>, "score": <Stockfish label score>,
     "r50": <raw r50>, "crossings": <0.5-crossings of f on the grid>}

Selection (`selection.py`) needs nothing else, so `--check` runs without engines or game files.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chess_trainer import chesscore
from chess_trainer.endgames.pool import encode_game_id
from chess_trainer.setfile import SetFileError, decode_position
from endgame_pool.common import read_jsonl_zst, write_jsonl_zst

FORMAT = 1
_HEX = re.compile(r"[0-9a-f]+")
_MONTH = re.compile(r"\d{4}-\d{2}")


class CandidatesError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Candidate:
    key: str
    game: str
    ply: int
    month: str
    position: str
    score: int
    r50: int
    crossings: int

    def board(self) -> chesscore.Board:
        return decode_position(bytes.fromhex(self.position))

    def to_json(self) -> dict[str, object]:
        return {
            "key": self.key,
            "game": self.game,
            "ply": self.ply,
            "month": self.month,
            "position": self.position,
            "score": self.score,
            "r50": self.r50,
            "crossings": self.crossings,
        }


def parse_candidate(row: Any) -> Candidate:
    """One candidate line, validated; `CandidatesError` (a ValueError) when malformed."""
    if not isinstance(row, dict) or set(row) != set(Candidate.__slots__):
        raise CandidatesError(f"bad candidate line: {row!r}")
    for name in ("ply", "score", "r50", "crossings"):
        if not isinstance(row[name], int) or isinstance(row[name], bool):
            raise CandidatesError(f"{name} is not an integer: {row!r}")
    for name in ("key", "game", "month", "position"):
        if not isinstance(row[name], str):
            raise CandidatesError(f"{name} is not a string: {row!r}")
    if len(row["key"]) != 64 or not _HEX.fullmatch(row["key"]):
        raise CandidatesError(f"bad key: {row!r}")
    if not _MONTH.fullmatch(row["month"]) or not _HEX.fullmatch(row["position"]):
        raise CandidatesError(f"bad month or position: {row!r}")
    encode_game_id(row["game"])  # PoolFileError (a ValueError) if malformed
    candidate = Candidate(**row)
    try:
        candidate.board()
    except SetFileError as exc:
        raise CandidatesError(f"bad position in {row!r}: {exc}") from None
    return candidate


def write_candidates(path: Path, header: dict[str, Any], rows: Sequence[Candidate]) -> None:
    ordered = sorted(rows, key=lambda c: c.key)
    write_jsonl_zst(path, [{"format": FORMAT, **header}, *(c.to_json() for c in ordered)])


def read_candidates(path: Path) -> tuple[dict[str, Any], list[Candidate]]:
    """The header and the candidates; `CandidatesError` (or `OSError`) on any problem."""
    lines: Iterator[Any] = read_jsonl_zst(path)
    try:
        header = next(lines)
    except StopIteration:
        raise CandidatesError(f"{path}: empty") from None
    except ValueError as exc:
        raise CandidatesError(f"{path}: {exc}") from None
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise CandidatesError(f"{path}: unsupported header {header!r}")
    try:
        rows = [parse_candidate(row) for row in lines]
    except ValueError as exc:  # json and game-id errors as well as CandidatesError
        raise CandidatesError(f"{path}: {exc}") from None
    keys = [c.key for c in rows]
    if keys != sorted(keys) or len(set(keys)) != len(keys):
        raise CandidatesError(f"{path}: candidates are not in strict key order")
    return header, rows
