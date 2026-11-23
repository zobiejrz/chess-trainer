"""Build the bundled rated-puzzle pool from the Lichess puzzle database. See SPEC.md §17.2.

First download https://database.lichess.org/lichess_db_puzzle.csv.zst (CC0-1.0) to data/:

    .venv/bin/python scripts/build_rated_puzzle_pool.py [--check]

Lichess's ratings are trusted as they are. Well-established puzzles (RD, popularity, plays) are
bucketed into rating bands of `BAND` and up to `PER_BAND` are taken from each, ranked by a
seeded hash of the puzzle id, so the selection is deterministic for one CSV. Puzzles where
another move also mates are dropped (strict solving, SPEC §7). The pool is sorted by rating
(then id), one section per band. A published pool's lines are immutable (SPEC §3.7): this
script refuses to overwrite them under the same SET_ID; change SET_ID and CREATED to publish
different puzzles. `--check` verifies the bundled file reads, is sorted and has this SET_ID.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import sys
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path

from chess_trainer.setbuild.curate import (
    LichessRow,
    alternative_mate,
    read_lichess_rows,
    selection_key,
)
from chess_trainer.setbuild.lichess import puzzle_from_lichess
from chess_trainer.setbuild.source import ConversionError, open_text
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    SetFileError,
    content_digest,
    decode_payload,
    decompress,
    encode_payload,
    lines_digest,
    write_set,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = ROOT / "data" / "lichess_db_puzzle.csv.zst"
DEFAULT_OUTPUT = ROOT / "src" / "chess_trainer" / "resources" / "puzzles" / "rated_pool.wpset"

SET_ID = uuid.UUID("5c1f0f7e-9d0a-4b8e-a6f4-2f3c8f1d7a91")
CREATED = "2026-11-23"
NAME = "Rated puzzle pool"
SEED = "rated-pool-1"
MIN_RATING, MAX_RATING = 400, 3000
BAND = 50
PER_BAND = 2000
MAX_RATING_DEVIATION = 80
MIN_POPULARITY = 80
MIN_PLAYS = 500


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _rows(path: Path, skipped: list[ConversionError]) -> Iterator[LichessRow]:
    with open_text(path) as stream:
        for row in read_lichess_rows(stream, path.name):
            if isinstance(row, ConversionError):
                skipped.append(row)
            else:
                yield row


def _eligible(row: LichessRow) -> bool:
    return (
        MIN_RATING <= row.rating < MAX_RATING
        and row.rating_deviation <= MAX_RATING_DEVIATION
        and row.popularity >= MIN_POPULARITY
        and row.plays >= MIN_PLAYS
    )


def _band_label(band: int) -> str:
    low = MIN_RATING + band * BAND
    return f"{low}-{low + BAND - 1}"


def select(rows: Iterator[LichessRow]) -> dict[int, list[tuple[LichessRow, Puzzle]]]:
    """Per band, the chosen rows and their puzzles, sorted by rating then id."""
    candidates: dict[int, list[tuple[bytes, LichessRow]]] = collections.defaultdict(list)
    for row in rows:
        if _eligible(row):
            band = (row.rating - MIN_RATING) // BAND
            candidates[band].append((selection_key(SEED, row.puzzle_id), row))
    chosen: dict[int, list[tuple[LichessRow, Puzzle]]] = {}
    for band in sorted(candidates):
        picks: list[tuple[LichessRow, Puzzle]] = []
        for _, row in sorted(candidates[band], key=lambda item: item[0]):
            try:
                puzzle = puzzle_from_lichess(row.fen, row.moves, row.ref, rating=row.rating)
            except ConversionError as exc:
                print(f"skipped {exc}", file=sys.stderr)
                continue
            if alternative_mate(puzzle) is not None:
                continue
            picks.append((row, puzzle))
            if len(picks) == PER_BAND:
                break
        picks.sort(key=lambda pick: (pick[0].rating, pick[0].puzzle_id))
        chosen[band] = picks
    return chosen


def assemble(chosen: dict[int, list[tuple[LichessRow, Puzzle]]], source_sha256: str) -> PuzzleSet:
    bands = [band for band in sorted(chosen) if chosen[band]]
    return PuzzleSet(
        set_id=SET_ID,
        name=NAME,
        tiers=("Pool",),
        sections=tuple(Section(_band_label(b), 0, len(chosen[b])) for b in bands),
        puzzles=tuple(puzzle for b in bands for _, puzzle in chosen[b]),
        metadata={
            "author": "lichess.org puzzle database",
            "created": CREATED,
            "description": (
                f"Up to {PER_BAND} well-established Lichess puzzles per {BAND}-point rating band"
                f" ({MIN_RATING}-{MAX_RATING - 1}), with Lichess's ratings. Selected by"
                " scripts/build_rated_puzzle_pool.py."
            ),
            "license": "CC0-1.0",
            "source": "https://database.lichess.org/#puzzles",
            "source_sha256": source_sha256,
        },
    )


def check(path: Path) -> list[str]:
    """Problems with the bundled pool (empty: it is fine)."""
    try:
        pset = decode_payload(decompress(path.read_bytes()))
    except (OSError, SetFileError) as exc:
        return [f"{path} does not read: {exc}"]
    problems = []
    if pset.set_id != SET_ID:
        problems.append(f"set id {pset.set_id} is not {SET_ID}")
    ratings = [p.rating for p in pset.puzzles]
    if any(r is None for r in ratings):
        problems.append("a puzzle has no rating")
    elif ratings != sorted(ratings):  # type: ignore[type-var]
        problems.append("puzzles are not sorted by rating")
    return problems


def _summary(pset: PuzzleSet, out: Path) -> None:
    counts = [s.count for s in pset.sections]
    print(f"puzzles   {len(pset.puzzles):,} in {len(counts)} bands")
    print(
        f"  smallest band {min(counts)}  ({[s.label for s in pset.sections if s.count < PER_BAND]})"
    )
    data = out.read_bytes()
    per_puzzle = len(data) / len(pset.puzzles)
    print(f"file      {out}\n  size    {len(data):,} bytes ({per_puzzle:.1f}/puzzle)")
    print(f"  digest  {content_digest(decompress(data)).hex()}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Lichess puzzle CSV")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="the .wpset to write")
    parser.add_argument("--check", action="store_true", help="only verify the bundled pool")
    args = parser.parse_args(argv)
    out: Path = args.output
    if args.check:
        problems = check(out)
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1 if problems else 0
    if not args.input.is_file():
        print(f"error: {args.input} not found; download it from", file=sys.stderr)
        print("  https://database.lichess.org/lichess_db_puzzle.csv.zst", file=sys.stderr)
        return 1

    source_sha256 = _sha256_file(args.input)
    print(f"input     {args.input}\n  sha256  {source_sha256}")
    skipped: list[ConversionError] = []
    pset = assemble(select(_rows(args.input, skipped)), source_sha256)
    for error in skipped:
        print(f"skipped {error}", file=sys.stderr)
    payload = encode_payload(pset)
    decode_payload(payload)  # validates structure and replays every line

    if out.exists():
        old_payload = decompress(out.read_bytes())
        old = decode_payload(old_payload)
        if old.set_id == SET_ID and lines_digest(old.puzzles) != lines_digest(pset.puzzles):
            print(
                f"error: {out} already holds pool {SET_ID} with different lines (SPEC §3.7):"
                " change SET_ID and CREATED in this script to publish different puzzles.",
                file=sys.stderr,
            )
            return 1
        if old_payload == payload:
            print("unchanged: the bundled pool already has this exact payload")
            _summary(pset, out)
            return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    write_set(out, pset)
    if decompress(out.read_bytes()) != payload:
        print(f"error: {out} does not read back", file=sys.stderr)
        return 1
    problems = check(out)
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    _summary(pset, out)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
