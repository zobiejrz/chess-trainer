"""Select the pool from the intermediate and write it (SPEC §12.7 steps 6-7, DESIGN §4.4 step 5).

Uses only `candidates.jsonl.zst` and `offsets.json`, so `--check` needs no engines and no game
files: the rebuilt payload must equal the committed pool's decompressed payload.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from chess_trainer._chess_bridge import board_from_native
from chess_trainer.endgames.pool import (
    Pool,
    PoolFileError,
    PoolPosition,
    Target,
    Task,
    encode_pool,
    loads,
)
from chess_trainer.setfile import compress, decompress
from endgame_pool.candidates import Candidate
from endgame_pool.common import (
    BAND_COUNT,
    BAND_FLOOR,
    BAND_WIDTH,
    MAIA_MODEL,
    MAX_R50,
    POOL_LICENSE,
    POOL_SOURCE,
    Profile,
    atomic_write,
    canonical_json,
)
from endgame_pool.label import label_of
from endgame_pool.offsets import Offsets

_TOP = BAND_FLOOR + BAND_COUNT * BAND_WIDTH


@dataclass(frozen=True, slots=True)
class Selection:
    positions: list[PoolPosition]
    drops: Counter[str]
    per_band: list[Counter[Target]]


def select(rows: Sequence[Candidate], offsets: Offsets, quota: int) -> Selection:
    """Apply the drops, offsets, duplicate rule and per-band quotas to `rows`."""
    drops: Counter[str] = Counter()
    kept: dict[bytes, tuple[Candidate, PoolPosition]] = {}
    for row in rows:
        target = label_of(row.score)
        if target is None:
            drops["label"] += 1
            continue
        if row.crossings != 1:
            drops["crossings"] += 1
            continue
        if row.r50 >= MAX_R50:
            drops["r50_top"] += 1
            continue
        rating = offsets.stored(target, row.r50)
        if rating < BAND_FLOOR:
            drops["stored_below"] += 1
            continue
        if rating >= _TOP:
            drops["stored_top"] += 1
            continue
        board = board_from_native(row.board())  # bridge: removed by card 07b
        entry = PoolPosition(board, Task(target, board.turn), rating, row.game, row.ply)
        pid = entry.position_id
        if (other := kept.get(pid)) is not None:
            drops["duplicate"] += 1
            if (row.month, row.game, row.ply) >= (other[0].month, other[0].game, other[0].ply):
                continue
        kept[pid] = (row, entry)
    by_band: list[list[tuple[Candidate, PoolPosition]]] = [[] for _ in range(BAND_COUNT)]
    for row, entry in kept.values():
        by_band[(entry.rating - BAND_FLOOR) // BAND_WIDTH].append((row, entry))
    positions: list[PoolPosition] = []
    per_band: list[Counter[Target]] = []
    for band in by_band:
        band.sort(key=lambda pair: pair[0].key)
        drops["quota"] += max(0, len(band) - quota)
        chosen = [entry for _row, entry in band[:quota]]
        positions += chosen
        per_band.append(Counter(entry.task.target for entry in chosen))
    return Selection(positions, drops, per_band)


def metadata(header: dict[str, Any], offsets: Offsets) -> dict[str, str]:
    maia = header["maia"]
    return {
        "license": POOL_LICENSE,
        "source": POOL_SOURCE,
        "created": str(header["created"]),
        "maia.model": MAIA_MODEL,
        "maia.revision": str(maia["revision"]),
        "maia.sha256": str(maia["sha256"]),
        "opponent_elo": str(header["opponent_elo"]),
        "stockfish": str(header["stockfish"]),
        "offsets": offsets.metadata(),
        "inputs": canonical_json(header["inputs"]),
    }


def build_payload(
    header: dict[str, Any], rows: Sequence[Candidate], offsets: Offsets, quota: int
) -> tuple[bytes, Selection]:
    selection = select(rows, offsets, quota)
    payload = encode_pool(
        metadata(header, offsets),
        selection.positions,
        band_floor=BAND_FLOOR,
        band_width=BAND_WIDTH,
        band_count=BAND_COUNT,
    )
    return payload, selection


def write_pool(profile: Profile, payload: bytes) -> None:
    Pool(payload).validate()  # every record decodes: a reader accepts the file
    atomic_write(profile.pool_file, compress(payload))


def check_pool(profile: Profile, payload: bytes) -> str | None:
    """None if the committed pool holds exactly `payload`, else the problem."""
    try:
        committed = profile.pool_file.read_bytes()
    except OSError as exc:
        return f"cannot read {profile.pool_file}: {exc}"
    try:
        pool = loads(committed)
    except PoolFileError as exc:
        return f"{profile.pool_file}: {exc}"
    if decompress(committed) != payload:
        return f"{profile.pool_file} is out of date ({len(pool)} records); rebuild it"
    return None


def report(
    selection: Selection, header: dict[str, Any], seconds: dict[str, float] | None = None
) -> str:
    """The markdown build report: positions per band and target, drops by reason, time."""
    lines = ["| Band | Win | Draw | Total |", "|---|---|---|---|"]
    for band, counts in enumerate(selection.per_band):
        low = BAND_FLOOR + band * BAND_WIDTH
        win, draw = counts[Target.WIN], counts[Target.DRAW]
        lines.append(f"| {low}-{low + BAND_WIDTH - 1} | {win} | {draw} | {win + draw} |")
    total_win = sum(c[Target.WIN] for c in selection.per_band)
    total_draw = sum(c[Target.DRAW] for c in selection.per_band)
    lines.append(f"| **all** | {total_win} | {total_draw} | {total_win + total_draw} |")
    lines += ["", "Engine phase (from the intermediate):", ""]
    lines += [f"- {name}: {value:,}" for name, value in sorted(header.get("stats", {}).items())]
    lines += ["", "Selection drops:", ""]
    lines += [f"- {name}: {value:,}" for name, value in sorted(selection.drops.items())]
    if seconds:
        lines += ["", "Time:", ""]
        lines += [f"- {name}: {value:,.1f} s" for name, value in sorted(seconds.items())]
    return "\n".join(lines) + "\n"
