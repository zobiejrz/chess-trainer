"""Mine one pinned month into entry-point shards (SPEC §12.7 steps 1-3, DESIGN §4.4 step 2).

Output (gitignored): `<work>/mined/<month>/<xx>.jsonl.zst`, one file per first byte `xx` of
the sampling key, each line `{"key", "game", "ply", "fen"}`, plus `done.json` with the input's
digest and the funnel counts. Shards are written to a temporary folder and moved into place only
after the input's SHA-256 verified, so a month is either fully mined from the pinned bytes or not
at all. Lines within a shard are in no particular order; the engine phase sorts by key.
"""

from __future__ import annotations

import io
import itertools
import json
import multiprocessing
import shutil
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import zstandard

from endgame_pool.common import SHARDS, canonical_json
from endgame_pool.inputs import MonthInput, decompressed_lines, open_compressed
from endgame_pool.pgn import Entry, Game, mine_games, split_games

GAMES_PER_TASK = 2000
DONE_FILE = "done.json"


@dataclass(frozen=True, slots=True)
class MinedMonth:
    month: str
    stats: dict[str, int]
    seconds: float


def mined_dir(work_dir: Path, month: MonthInput) -> Path:
    return work_dir / "mined" / month.month


def read_done(work_dir: Path, month: MonthInput) -> MinedMonth | None:
    """The finished mining of `month` from exactly its pinned bytes, or None."""
    path = mined_dir(work_dir, month) / DONE_FILE
    try:
        done = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if done.get("input") != month.describe():
        return None
    return MinedMonth(month.month, done["stats"], done["seconds"])


def _chunks(games: Iterator[Game]) -> Iterator[list[Game]]:
    while chunk := list(itertools.islice(games, GAMES_PER_TASK)):
        yield chunk


def mine_month(
    month: MonthInput, work_dir: Path, local_dir: Path | None, jobs: int, log: bool = True
) -> MinedMonth:
    """Mine `month` (skipped when already done from the same pinned input)."""
    if (done := read_done(work_dir, month)) is not None:
        if log:
            print(f"{month.month}: already mined ({done.stats.get('entries', 0):,} entries)")
        return done
    final = mined_dir(work_dir, month)
    tmp = final.with_name(final.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    start = time.perf_counter()
    stats: Counter[str] = Counter()
    files = [(tmp / f"{i:02x}.jsonl.zst").open("wb") for i in range(SHARDS)]
    # One compressor per stream: a ZstdCompressor runs one operation at a time.
    writers = [
        zstandard.ZstdCompressor(level=3, write_checksum=True).stream_writer(f, closefd=False)
        for f in files
    ]
    try:
        with open_compressed(month, local_dir) as compressed:
            games = split_games(decompressed_lines(io.BufferedReader(compressed)))
            with multiprocessing.Pool(jobs) as pool:
                for entries, chunk_stats in pool.imap(mine_games, _chunks(games)):
                    stats.update(chunk_stats)
                    for entry in entries:
                        _write(writers, entry)
                    if log and stats["games"] % 200_000 < GAMES_PER_TASK:
                        rate = stats["games"] / (time.perf_counter() - start)
                        print(f"  {month.month}: {stats['games']:,} games ({rate:,.0f}/s)")
            compressed.drain()
            compressed.verify()
    finally:
        for writer in writers:
            writer.close()  # type: ignore[no-untyped-call]
        for f in files:
            f.close()
    seconds = time.perf_counter() - start
    record = {"input": month.describe(), "stats": dict(stats), "seconds": seconds}
    done_text = canonical_json(record)
    (tmp / DONE_FILE).write_text(done_text + "\n", encoding="utf-8")
    shutil.rmtree(final, ignore_errors=True)
    tmp.rename(final)
    if log:
        print(
            f"{month.month}: {stats['games']:,} games, {stats['entries']:,} entries "
            f"in {seconds:.0f} s ({stats['games'] / max(seconds, 1e-9):,.0f} games/s)"
        )
    return MinedMonth(month.month, dict(stats), seconds)


def _write(writers: list[zstandard.ZstdCompressionWriter], entry: Entry) -> None:
    key = entry.key
    row = {"key": key.hex(), "game": entry.game_id, "ply": entry.ply, "fen": entry.fen}
    writers[key[0] * SHARDS // 256].write((canonical_json(row) + "\n").encode("utf-8"))


def read_shard(work_dir: Path, month: MonthInput, shard: int) -> Iterator[dict[str, object]]:
    path = mined_dir(work_dir, month) / f"{shard:02x}.jsonl.zst"
    with path.open("rb") as raw:
        reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
        for line in reader.read().splitlines():
            yield json.loads(line)
