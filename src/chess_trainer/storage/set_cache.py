"""Decoded puzzle sets kept between runs. See SPEC.md §4.2 (decoded-set cache).

Decoding a `.wpset` replays every move through python-chess's legal-move generator, which is
slow (a quarter of a second for the bundled set). A set that decoded and validated once is
written to `<user_cache_dir>/sets/<payload digest>.json` as plain positions (FEN), moves (UCI),
ratings and themes, which read back several times faster. The key is the SHA-256 of the
decompressed payload (§3.1), so a changed file is a different key and never reads a stale
entry.

A disposable cache: an entry that cannot be read or parsed is a miss (the set is decoded again
and the entry rewritten); writing one that fails is logged. Nothing is raised to the caller.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

import chess

from chess_trainer.setfile import Puzzle, PuzzleSet, Section

_log = logging.getLogger(__name__)

FORMAT = 2
SUFFIX = ".json"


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
                p.position.fen(en_passant="fen"),
                p.setup_move.uci(),
                [move.uci() for move in p.solution],
                p.rating,
                list(p.themes),
            ]
            for p in pset.puzzles
        ],
    }


def set_from_json(data: Any, digest: bytes) -> PuzzleSet:
    """The cached set; `ValueError` (or `KeyError`/`TypeError`) if the entry is unusable."""
    if not isinstance(data, dict) or data["format"] != FORMAT or data["digest"] != digest.hex():
        raise ValueError("not a cached set for this digest")
    metadata = data["metadata"]
    if not isinstance(metadata, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in metadata.items()
    ):
        raise ValueError("bad metadata")
    shared: dict[tuple[str, ...], tuple[str, ...]] = {}  # one tuple per combination of themes
    puzzles = tuple(
        Puzzle(
            chess.Board(fen),
            chess.Move.from_uci(setup),
            tuple(chess.Move.from_uci(move) for move in solution),
            None if rating is None else int(rating),
            shared.setdefault(names := tuple(str(theme) for theme in themes), names),
        )
        for fen, setup, solution, rating, themes in data["puzzles"]
    )
    sections = tuple(
        Section(str(label), int(tier), int(count)) for label, tier, count in data["sections"]
    )
    if sum(s.count for s in sections) != len(puzzles) or not puzzles:
        raise ValueError("sections do not cover the puzzles")
    return PuzzleSet(
        uuid.UUID(data["set_id"]),
        str(data["name"]),
        tuple(str(tier) for tier in data["tiers"]),
        sections,
        puzzles,
        metadata,
        int(data["version_minor"]),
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
        except (OSError, UnicodeDecodeError) as exc:
            _log.warning("cannot read the cached set %s (%s)", path, exc)
            return None
        try:
            return set_from_json(json.loads(text), digest)
        except (ValueError, KeyError, TypeError, IndexError, RecursionError) as exc:
            _log.warning("unusable cached set %s (%s); decoding the file again", path, exc)
            return None

    def put(self, digest: bytes, pset: PuzzleSet) -> None:
        """Write the entry atomically (a temp file, then `os.replace`)."""
        path = self._path(digest)
        text = json.dumps(set_to_json(pset, digest), ensure_ascii=False, separators=(",", ":"))
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                os.replace(tmp, path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as exc:
            _log.warning("cannot write the cached set %s (%s)", path, exc)
