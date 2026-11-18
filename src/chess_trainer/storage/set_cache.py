"""Decoded puzzle sets kept between runs. See SPEC.md §4.2 (decoded-set cache).

Decoding a `.wpset` replays every move through python-chess's legal-move generator, which is
slow (a quarter of a second for the bundled set). A set that decoded and validated once is
written to `<user_cache_dir>/sets/<payload digest>.json` with each position as its bitboards and
each move as one integer, which read back about twenty times faster than decoding (and several
times faster than FEN and UCI). The key is the SHA-256 of the decompressed payload (§3.1), so a
changed file is a different key and never reads a stale entry.

A disposable cache: an entry that cannot be read or parsed, or that is not a valid set, is a
miss, whatever the error (the set is decoded again and the entry rewritten), so an entry can
never make a valid file fail; writing one that fails is logged. Nothing is raised to the caller.
`set_from_json` checks what is cheap (types, ranges, the §3 invariants of each field) but does
not replay the moves: that is what the cache saves.
Entries not read for `MAX_AGE_DAYS` (older versions of a set) are removed by `prune`.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import chess

from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.setfile.codec import MAX_PLIES, MAX_TIERS

_log = logging.getLogger(__name__)

FORMAT = 3
SUFFIX = ".json"
MAX_AGE_DAYS = 90
"""An entry not read for this long is removed (`prune`)."""
_DAY_S = 86_400
_BITBOARD = (1 << 64) - 1
_NO_SQUARE = -1


def board_to_json(board: chess.Board) -> list[int]:
    """The board's state as integers: piece and colour bitboards, promoted pieces, side to
    move, castling rights, en passant square (-1: none) and clocks."""
    return [
        board.pawns,
        board.knights,
        board.bishops,
        board.rooks,
        board.queens,
        board.kings,
        board.occupied_co[chess.WHITE],
        board.occupied_co[chess.BLACK],
        board.promoted,
        int(board.turn),
        board.castling_rights,
        _NO_SQUARE if board.ep_square is None else board.ep_square,
        board.halfmove_clock,
        board.fullmove_number,
    ]


def board_from_json(values: Any) -> chess.Board:
    """`board_to_json`'s board; `ValueError` unless the values are a consistent board (each
    square holds at most one piece, the pieces are exactly the coloured squares)."""
    if not isinstance(values, list) or len(values) != 14 or not all(type(v) is int for v in values):
        raise ValueError("not a cached board")
    pawns, knights, bishops, rooks, queens, kings, white, black, promoted = values[:9]
    turn, castling, ep, halfmove, fullmove = values[9:]
    pieces = (pawns, knights, bishops, rooks, queens, kings)
    if not all(0 <= mask <= _BITBOARD for mask in (*pieces, white, black, promoted)):
        raise ValueError("bitboard out of range")
    if sum(mask.bit_count() for mask in pieces) != (white | black).bit_count() or white & black:
        raise ValueError("pieces overlap")
    if pawns | knights | bishops | rooks | queens | kings != white | black:
        raise ValueError("pieces and colours differ")
    if turn not in (0, 1) or not 0 <= castling <= _BITBOARD or not _NO_SQUARE <= ep < 64:
        raise ValueError("bad board state")
    if halfmove < 0 or fullmove < 1:
        raise ValueError("bad clocks")
    board = chess.Board.empty()
    board.pawns, board.knights, board.bishops = pawns, knights, bishops
    board.rooks, board.queens, board.kings = rooks, queens, kings
    board.occupied_co[chess.WHITE], board.occupied_co[chess.BLACK] = white, black
    board.occupied = white | black
    board.promoted = promoted
    board.turn = bool(turn)
    board.castling_rights = castling
    board.ep_square = None if ep == _NO_SQUARE else ep
    board.halfmove_clock, board.fullmove_number = halfmove, fullmove
    return board


def move_to_json(move: chess.Move) -> int:
    """`from | to << 6 | promotion << 12` (no drops: standard chess)."""
    return move.from_square | move.to_square << 6 | (move.promotion or 0) << 12


def move_from_json(value: Any) -> chess.Move:
    if type(value) is not int or not 0 <= value < 7 << 12:
        raise ValueError(f"not a cached move: {value!r}")
    promotion = value >> 12
    if promotion in (chess.PAWN, chess.KING):
        raise ValueError(f"cannot promote to piece type {promotion}")
    return chess.Move(value & 63, value >> 6 & 63, promotion or None)


def set_to_json(pset: PuzzleSet, digest: bytes) -> dict[str, object]:
    return {
        "format": FORMAT,
        "digest": digest.hex(),
        "set_id": str(pset.set_id),
        "name": pset.name,
        "tiers": list(pset.tiers),
        "sections": [[s.label, s.tier_index, s.count] for s in pset.sections],
        "metadata": dict(pset.metadata),
        "version_minor": pset.version_minor,
        "puzzles": [
            [
                board_to_json(p.position),
                move_to_json(p.setup_move),
                [move_to_json(move) for move in p.solution],
                p.rating,
                list(p.themes),
            ]
            for p in pset.puzzles
        ],
    }


def set_from_json(data: Any, digest: bytes) -> PuzzleSet:
    """The cached set; `ValueError` (or another exception) if the entry is unusable: not of
    this format and digest, or not a valid set (§3.3, §3.4), short of replaying the moves."""
    if not isinstance(data, dict) or data["format"] != FORMAT or data["digest"] != digest.hex():
        raise ValueError("not a cached set for this digest")
    set_id, name, version_minor = data["set_id"], data["name"], data["version_minor"]
    if type(set_id) is not str or str(uuid.UUID(set_id)) != set_id:
        raise ValueError(f"bad set id: {set_id!r}")
    if type(name) is not str or not name:
        raise ValueError("bad set name")
    if type(version_minor) is not int or version_minor < 0:
        raise ValueError(f"bad minor version: {version_minor!r}")
    metadata = data["metadata"]
    if not isinstance(metadata, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in metadata.items()
    ):
        raise ValueError("bad metadata")
    tiers, sections_data, puzzles_data = data["tiers"], data["sections"], data["puzzles"]
    if not all(isinstance(values, list) for values in (tiers, sections_data, puzzles_data)):
        raise ValueError("tiers, sections and puzzles must be lists")
    if not 1 <= len(tiers) <= MAX_TIERS or not all(type(tier) is str for tier in tiers):
        raise ValueError("bad tiers")
    sections = tuple(_section_from_json(section, len(tiers)) for section in sections_data)
    shared: dict[tuple[str, ...], tuple[str, ...]] = {}  # one tuple per combination of themes
    puzzles = tuple(_puzzle_from_json(record, shared) for record in puzzles_data)
    if sum(s.count for s in sections) != len(puzzles) or not sections:
        raise ValueError("sections do not cover the puzzles")
    return PuzzleSet(
        uuid.UUID(set_id), name, tuple(tiers), sections, puzzles, metadata, version_minor
    )


def _section_from_json(values: Any, tier_count: int) -> Section:
    label, tier, count = values
    if type(label) is not str or type(tier) is not int or type(count) is not int:
        raise ValueError(f"bad section: {values!r}")
    if not 0 <= tier < tier_count or count < 1:
        raise ValueError(f"section {label!r}: tier index or count out of range")
    return Section(label, tier, count)


def _puzzle_from_json(values: Any, shared: dict[tuple[str, ...], tuple[str, ...]]) -> Puzzle:
    """One puzzle; `shared` maps each combination of themes, once checked, to its one tuple."""
    board, setup, solution, rating, themes = values
    if not isinstance(solution, list) or not (
        1 <= len(solution) <= MAX_PLIES and len(solution) % 2
    ):
        raise ValueError(f"solution must have an odd number of plies in 1..{MAX_PLIES}")
    if rating is not None and (type(rating) is not int or rating < 0):
        raise ValueError(f"bad rating: {rating!r}")
    if not isinstance(themes, list):
        raise ValueError("bad themes")
    names = tuple(themes)
    if (checked := shared.get(names)) is None:
        if not all(type(theme) is str and theme and " " not in theme for theme in names):
            raise ValueError(f"bad theme names: {names!r}")
        if any(a >= b for a, b in itertools.pairwise(names)):
            raise ValueError(f"themes not sorted and unique: {names!r}")
        checked = shared[names] = names
    return Puzzle(
        board_from_json(board),
        move_from_json(setup),
        tuple(move_from_json(move) for move in solution),
        rating,
        checked,
    )


class DecodedSetCache:
    """`<directory>/<digest hex>.json` per decoded set."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, digest: bytes) -> Path:
        return self.directory / f"{digest.hex()}{SUFFIX}"

    def get(self, digest: bytes) -> PuzzleSet | None:
        path = self._path(digest)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except Exception as exc:
            _log.warning("cannot read the cached set %s (%s)", path, exc)
            return None
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get("format") != FORMAT:
                # written by another version of the app (once after an update): no warning
                _log.info(
                    "cached set %s has format %r; decoding the file again", path, data.get("format")
                )
                return None
            pset = set_from_json(data, digest)
        except Exception as exc:  # whatever is wrong with the entry: never with the file
            _log.warning(
                "unusable cached set %s (%s: %s); decoding the file again",
                path,
                type(exc).__name__,
                exc,
            )
            return None
        self._touch(path)
        return pset

    @staticmethod
    def _touch(path: Path) -> None:
        """Mark the entry as used (at most once a day: no write on every start), for `prune`."""
        try:
            if time.time() - path.stat().st_mtime > _DAY_S:
                os.utime(path)
        except OSError:
            pass  # only `prune` would remove it early: the set is decoded again then

    def prune(self, max_age_days: int = MAX_AGE_DAYS) -> int:
        """Remove the entries not read for `max_age_days` (an older version of a set, a set
        no longer in the library) and left-over temp files; how many were removed."""
        oldest = time.time() - max_age_days * _DAY_S
        removed = 0
        try:
            paths = list(self.directory.iterdir())
        except OSError:
            return 0
        for path in paths:
            stale_tmp = path.name.startswith(".") and path.suffix == ".tmp"
            if path.suffix != SUFFIX and not stale_tmp:
                continue
            try:
                if path.stat().st_mtime < (time.time() - _DAY_S if stale_tmp else oldest):
                    path.unlink()
                    removed += 1
            except OSError as exc:
                _log.warning("cannot remove the cached set %s (%s)", path, exc)
        return removed

    def put(self, digest: bytes, pset: PuzzleSet) -> None:
        """Write the entry atomically (a temp file, then `os.replace`)."""
        path = self._path(digest)
        try:
            text = json.dumps(set_to_json(pset, digest), ensure_ascii=False, separators=(",", ":"))
            self.directory.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                os.replace(tmp, path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except Exception as exc:  # the set itself is fine: it is only not cached
            _log.warning("cannot write the cached set %s (%s)", path, exc)
