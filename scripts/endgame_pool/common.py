"""Constants, profiles and file helpers shared by the pool pipeline (SPEC §12.7, DESIGN §2-§4).

Where DESIGN §18 leaves a question open, the recommendation is a named constant here.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import zstandard

ROOT = Path(__file__).resolve().parents[2]
WORK_ROOT = ROOT / "data" / "endgame_pool"
"""Gitignored work files: mined entry points per month and hash shard."""
DEV_SYZYGY = ROOT / "data" / "syzygy"

# --- the opponent and the model (DESIGN §3, §5.1) ---
OPPONENT_ELO = 2400
MAIA_MODEL = "5m"
MAIA_REVISION = "b6559de2398d7140b985f28fd2c19fb5e47ddabe"
MAIA_SHA256 = "ba14208b2992d85502f5fb501934abf6aaaeb355e9f3fdf90e326911f562524f"

# --- labels (DESIGN §2) ---
LABEL_NODES = 50_000
WIN_CP = 200
DRAW_CP = 50
MATE_SCORE = 100_000
"""A mate in n scores ±(MATE_SCORE - n) from the mover's view (DESIGN §8)."""

# --- rating (DESIGN §3) ---
ELO_MIN = 0
ELO_MAX = 3000
MAX_R50 = 2600
"""r50 at or above this is dropped: above Maia's training range."""

# --- bands and selection (DESIGN §3, §18 #5) ---
BAND_FLOOR = 600
"""Open (DESIGN §18 #5): positions stored below 600 are dropped, not clamped into [600, 700)."""
BAND_WIDTH = 100
BAND_COUNT = 20
QUOTA = 5000
CANDIDATE_FACTOR = 1.2
"""The intermediate keeps up to this many times each band's quota (refitted offsets move
positions between bands). WP 3b lowered it from 2 mid-run to finish in a day: bands that had
already collected more keep their extra candidates."""

# --- mining (DESIGN §2) ---
MAX_ENTRIES_PER_GAME = 2
MIN_CLOCK_S = 30
MAX_MAJORS_MINORS = 6
MIN_BASE_PLUS_40_INC_S = 180
ELO_LIMITS = (600, 2800)
SHARDS = 256
"""Mined entries are split by the first byte of their sampling key."""

POOL_LICENSE = "CC0-1.0"
POOL_SOURCE = "Lichess game database, https://database.lichess.org/ (CC0-1.0)"
LICHESS_URL = "https://database.lichess.org/standard/"
ZSTD_LEVEL = 19


def sampling_key(game_id: str, ply: int) -> bytes:
    """SHA-256 of the ASCII string `<game id>:<ply>`: the order of sampling and engine work
    (SPEC §12.7)."""
    return hashlib.sha256(f"{game_id}:{ply}".encode("ascii")).digest()


def pick_key(game_id: str, ply: int) -> bytes:
    """SHA-256 of the ASCII string `pick:<game id>:<ply>`: which ≤ 2 entry points of a game are
    kept (SPEC §12.7). Independent of the sampling key, so a game with many entry points is not
    early in the sampling order more often than a game with one."""
    return hashlib.sha256(f"pick:{game_id}:{ply}".encode("ascii")).digest()


@dataclass(frozen=True, slots=True)
class Profile:
    """Where one pool's inputs, intermediate and output live."""

    name: str
    folder: Path
    """Holds inputs.json, offsets.json and candidates.jsonl.zst."""
    pool_file: Path
    quota: int

    @property
    def inputs_file(self) -> Path:
        return self.folder / "inputs.json"

    @property
    def offsets_file(self) -> Path:
        return self.folder / "offsets.json"

    @property
    def candidates_file(self) -> Path:
        return self.folder / "candidates.jsonl.zst"

    @property
    def work_dir(self) -> Path:
        return WORK_ROOT / self.name

    @property
    def candidate_cap(self) -> int:
        return round(CANDIDATE_FACTOR * self.quota)


PROFILES = {
    "main": Profile(
        "main",
        ROOT / "scripts" / "endgame_pool",
        ROOT / "src" / "chess_trainer" / "resources" / "endgames" / "pool.wpend",
        QUOTA,
    ),
    "small": Profile(
        "small",
        ROOT / "tests" / "data" / "endgame_pool",
        ROOT / "tests" / "data" / "endgame_pool" / "small.wpend",
        25,
    ),
}
"""`main`: the bundled pool (built by WP 3b). `small`: the test pool of WP 3/4's tests."""


def canonical_json(value: Any) -> str:
    """Compact JSON with sorted keys: the same value always gives the same text."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def write_jsonl_zst(path: Path, rows: Iterable[Any]) -> None:
    """Write one canonical JSON line per row, zstd level 19 with a checksum, atomically."""
    cctx = zstandard.ZstdCompressor(level=ZSTD_LEVEL, write_checksum=True)
    text = "".join(canonical_json(row) + "\n" for row in rows).encode("utf-8")
    atomic_write(path, cctx.compress(text))


def read_jsonl_zst(path: Path) -> Iterator[Any]:
    """The rows of a file written by `write_jsonl_zst` (or a streamed equivalent)."""
    with path.open("rb") as raw:
        reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
        buffer = b""
        while chunk := reader.read(1 << 20):
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                if line:
                    yield json.loads(line)
        if buffer.strip():
            yield json.loads(buffer)


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)  # mkstemp creates 0600
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
