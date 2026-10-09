"""Engine analysis cache: one row per analysed game and engine setting. See SPEC.md §13.6.

A rebuildable cache, separate from reports. Moves are UCI strings, never `chess.Move`, so a row
can be read without the game. Values are a zstd frame (§3.1, via `setfile`) of canonical JSON.
A damaged row or database is logged and treated as missing; nothing is raised to the UI.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chess_trainer.player_eval.models import Platform
from chess_trainer.setfile import SetFileError, compress, decompress
from chess_trainer.settings import AppPaths

_log = logging.getLogger(__name__)

MATE_SCORE_CP = 100_000
"""A mate is stored as ±this many centipawns (the notebook's `MATE_SCORE_CP`)."""
DB_FILE = "analysis.sqlite3"
SCHEMA_VERSION = 1

_UCI = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?")
_CLASS = re.compile(r"[a-z][a-z_]{0,31}")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS analysis (
    platform  TEXT    NOT NULL,
    game_id   TEXT    NOT NULL,
    engine_id TEXT    NOT NULL,
    depth     INTEGER NOT NULL CHECK (depth >= 1),
    multipv   INTEGER NOT NULL CHECK (multipv >= 1),
    data      BLOB    NOT NULL,
    PRIMARY KEY (platform, game_id, engine_id, depth, multipv)
) WITHOUT ROWID;
"""


@dataclass(frozen=True, slots=True)
class EngineSetting:
    """What an analysis depends on besides the game. `engine_id` is the UCI `id name`."""

    engine_id: str
    depth: int
    multipv: int

    def __post_init__(self) -> None:
        if not self.engine_id or self.depth < 1 or self.multipv < 1:
            raise ValueError(f"invalid engine setting {self!r}")


@dataclass(frozen=True, slots=True)
class PlyAnalysis:
    move_class: str
    """Classification of the move played (e.g. `best`, `inaccuracy`, `blunder`)."""
    win_loss: float
    """Expected-score loss of the move played, 0..1."""
    top_uci: tuple[str, ...]
    """The engine's best moves before this ply, best first (up to `multipv`)."""

    def __post_init__(self) -> None:
        if not _CLASS.fullmatch(self.move_class):
            raise ValueError(f"invalid move class {self.move_class!r}")
        if not 0.0 <= self.win_loss <= 1.0:
            raise ValueError(f"win_loss must be in 0..1: {self.win_loss}")
        for uci in self.top_uci:
            if not isinstance(uci, str) or not _UCI.fullmatch(uci):
                raise ValueError(f"not a UCI move: {uci!r}")


@dataclass(frozen=True, slots=True)
class GameAnalysis:
    evals: tuple[int, ...]
    """White-relative centipawns for each position (start and after every ply); mate = ±
    `MATE_SCORE_CP`."""
    plies: tuple[PlyAnalysis, ...]

    def __post_init__(self) -> None:
        for value in self.evals:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"eval must be an integer: {value!r}")
            if abs(value) > MATE_SCORE_CP:
                raise ValueError(f"eval out of range: {value}")


def analysis_to_json(analysis: GameAnalysis) -> dict[str, Any]:
    return {
        "evals": list(analysis.evals),
        "plies": [
            {"class": p.move_class, "win_loss": p.win_loss, "top_uci": list(p.top_uci)}
            for p in analysis.plies
        ],
    }


def analysis_from_json(data: object) -> GameAnalysis:
    """`ValueError` (or `KeyError`/`TypeError`) if `data` is not a valid analysis."""
    if not isinstance(data, Mapping) or set(data) != {"evals", "plies"}:
        raise ValueError("not an analysis object")
    plies = []
    for ply in data["plies"]:
        if not isinstance(ply, Mapping) or set(ply) != {"class", "win_loss", "top_uci"}:
            raise ValueError(f"bad ply {ply!r}")
        win_loss = ply["win_loss"]
        if isinstance(win_loss, bool) or not isinstance(win_loss, int | float):
            raise ValueError(f"bad win_loss {win_loss!r}")
        if not isinstance(ply["top_uci"], list):
            raise ValueError("top_uci must be a list")
        plies.append(PlyAnalysis(ply["class"], float(win_loss), tuple(ply["top_uci"])))
    if not isinstance(data["evals"], list):
        raise ValueError("evals must be a list")
    return GameAnalysis(tuple(data["evals"]), tuple(plies))


def encode_analysis(analysis: GameAnalysis) -> bytes:
    text = json.dumps(
        analysis_to_json(analysis), sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return compress(text.encode("utf-8"))


def decode_analysis(blob: bytes) -> GameAnalysis:
    try:
        return analysis_from_json(json.loads(decompress(blob).decode("utf-8")))
    except (SetFileError, UnicodeDecodeError, KeyError, TypeError) as exc:
        raise ValueError(str(exc)) from exc


class AnalysisStore:
    """`analysis.sqlite3` (WAL). Key: `(platform, game_id, engine_id, depth, multipv)`."""

    def __init__(self, path: Path | None) -> None:
        """`path=None` keeps the cache in memory (tests). The store may be opened in one
        thread and used in another (a report job), but by one thread at a time."""
        self.path = path
        self._conn = self._open()

    @classmethod
    def for_paths(cls, paths: AppPaths) -> AnalysisStore:
        return cls(paths.player_eval_cache_dir / DB_FILE)

    def _open(self) -> sqlite3.Connection:
        if self.path is None:
            return self._init(sqlite3.connect(":memory:", check_same_thread=False))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            return self._init(sqlite3.connect(self.path, check_same_thread=False))
        except sqlite3.DatabaseError as exc:
            _log.warning("damaged analysis cache %s (%s); starting a new one", self.path, exc)
            for suffix in ("", "-wal", "-shm"):
                Path(f"{self.path}{suffix}").unlink(missing_ok=True)
            return self._init(sqlite3.connect(self.path, check_same_thread=False))

    @staticmethod
    def _init(conn: sqlite3.Connection) -> sqlite3.Connection:
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                conn.execute("DROP TABLE IF EXISTS analysis")  # a cache: rebuild, never migrate
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")  # a rebuildable cache
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        except BaseException:
            conn.close()
            raise
        return conn

    def close(self) -> None:
        self._conn.close()

    def get(self, platform: Platform, game_id: str, setting: EngineSetting) -> GameAnalysis | None:
        return self.get_many(platform, [game_id], setting).get(game_id)

    def get_many(
        self, platform: Platform, game_ids: Iterable[str], setting: EngineSetting
    ) -> dict[str, GameAnalysis]:
        """The cached analyses of `game_ids` under `setting`; missing or damaged ones left out."""
        found: dict[str, GameAnalysis] = {}
        for game_id in dict.fromkeys(game_ids):
            row = self._conn.execute(
                "SELECT data FROM analysis WHERE platform = ? AND game_id = ? AND engine_id = ?"
                " AND depth = ? AND multipv = ?",
                (platform.value, game_id, setting.engine_id, setting.depth, setting.multipv),
            ).fetchone()
            if row is None:
                continue
            try:
                found[game_id] = decode_analysis(row[0])
            except ValueError as exc:
                _log.warning(
                    "damaged analysis row for %s %s (%s); ignoring it", platform, game_id, exc
                )
        return found

    def put(
        self, platform: Platform, game_id: str, setting: EngineSetting, analysis: GameAnalysis
    ) -> None:
        """Store (or replace) one game's analysis."""
        if not game_id:
            raise ValueError("game id must not be empty")
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO analysis"
                " (platform, game_id, engine_id, depth, multipv, data) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    platform.value,
                    game_id,
                    setting.engine_id,
                    setting.depth,
                    setting.multipv,
                    encode_analysis(analysis),
                ),
            )

    def count(self) -> int:
        return int(self._conn.execute("SELECT count(*) FROM analysis").fetchone()[0])

    def clear(self) -> None:
        """Drop every cached analysis (the user's "clear" action)."""
        with self._conn:
            self._conn.execute("DELETE FROM analysis")
