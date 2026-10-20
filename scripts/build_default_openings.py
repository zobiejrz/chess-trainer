"""Build the bundled default openings from their checked-in PGN files. See SPEC.md §14.2.

    .venv/bin/python scripts/build_default_openings.py [--check]

Each opening's lines are the games of `scripts/openings/<file>.pgn`, in file order: a `FEN`
header with the position before the opponent's setup move, then the setup move and the user's
repertoire moves (§14.1); runs of games with the same `StudyName` header are the sections,
labelled by it (one section `Lines` without one). The build is deterministic: the same PGN and
recipe always give the same bytes. A published opening's lines may only grow at the end under
its SET_ID (SPEC §3.7), so this script refuses to overwrite a bundled file whose lines would
change or be removed; to publish different lines, give the opening a new SET_ID (its progress
starts at 0).
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from chess_trainer.openings import FEN_KEY, SIDE_KEY, check_opening
from chess_trainer.setbuild.assemble import assemble_set
from chess_trainer.setbuild.pgn import SetupMode, read_pgn
from chess_trainer.setbuild.source import ConversionError
from chess_trainer.setfile import (
    PuzzleSet,
    compress,
    encode_payload,
    lines_digest,
    read_set,
    write_set,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "scripts" / "openings"
OUTPUT_DIR = ROOT / "src" / "chess_trainer" / "resources" / "openings"
TIER = "Lines"


@dataclass(frozen=True, slots=True)
class BundledOpening:
    file: str
    """`<file>.pgn` in SOURCE_DIR builds `<file>.wpset` in OUTPUT_DIR."""
    set_id: uuid.UUID
    name: str
    side: str
    fen: str
    """`opening.fen`: the card's position (§14.1)."""
    license: str = "CC0-1.0"


OPENINGS: tuple[BundledOpening, ...] = (
    BundledOpening(
        "alien_gambit",
        uuid.UUID("08d225b7-fe06-4a13-b906-3eea690d148c"),
        "Alien Gambit",
        "white",
        "rnbqkb1r/pp2pNp1/2p2n1p/8/3P4/8/PPP2PPP/R1BQKBNR b KQkq - 0 6",
    ),
    BundledOpening(
        "counter_damiano_defense",
        uuid.UUID("9d540e09-ae3c-4202-b349-f07e77f67b30"),
        "Counter Damiano Defense",
        "white",
        "rnbqkbnr/pppp2pp/5p2/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 0 3",
    ),
    BundledOpening(
        "halloween_gambit",
        uuid.UUID("61d0fa8e-959a-4cef-afad-e3a76177abdb"),
        "Halloween Gambit",
        "white",
        "r1bqkb1r/pppp1ppp/2n2n2/4N3/4P3/2N5/PPPP1PPP/R1BQKB1R b KQkq - 0 4",
    ),
)


def build(opening: BundledOpening, source_dir: Path = SOURCE_DIR) -> PuzzleSet:
    """The opening's set, from its PGN; raises `ConversionError` for a line that does not
    convert and `SetFileError` for a set that is not an opening."""
    path = source_dir / f"{opening.file}.pgn"
    with path.open(encoding="utf-8") as stream:
        results = list(read_pgn(stream, path.name, opening.name, SetupMode.FIRST_MOVE))
    for result in results:
        if isinstance(result, ConversionError):
            raise result
    items = [result for result in results if not isinstance(result, ConversionError)]
    pset = assemble_set(
        items,
        set_id=opening.set_id,
        name=opening.name,
        tiers=[TIER],
        metadata={"license": opening.license, SIDE_KEY: opening.side, FEN_KEY: opening.fen},
    )
    check_opening(pset)
    return pset


def _changed_lines(out: Path, pset: PuzzleSet) -> str | None:
    """Why `pset` may not replace the bundled file at `out` (§3.7), or `None` if it may."""
    if not out.exists():
        return None
    old = read_set(out)
    if old.set_id != pset.set_id:
        return None
    kept = pset.puzzles[: len(old.puzzles)]
    if len(pset.puzzles) >= len(old.puzzles) and lines_digest(kept) == lines_digest(old.puzzles):
        return None
    return (
        f"{out} already holds opening {pset.set_id} with other lines; a published opening's"
        " lines may only grow at the end (SPEC §3.7). Give it a new SET_ID to publish them."
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="only verify that the bundled files are up to date"
    )
    args = parser.parse_args(argv)
    status = 0
    for opening in OPENINGS:
        out = OUTPUT_DIR / f"{opening.file}.wpset"
        try:
            pset = build(opening)
        except Exception as exc:
            print(f"error: {opening.file}.pgn: {exc}", file=sys.stderr)
            status = 1
            continue
        data = compress(encode_payload(pset))
        if out.exists() and out.read_bytes() == data:
            print(f"unchanged {out.name}: {len(pset.puzzles)} lines")
            continue
        if args.check:
            print(f"error: {out.name} is out of date; run this script", file=sys.stderr)
            status = 1
            continue
        if problem := _changed_lines(out, pset):
            print(f"error: {problem}", file=sys.stderr)
            status = 1
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        write_set(out, pset)
        print(f"wrote {out.name}: {len(pset.puzzles)} lines, set id {pset.set_id}")
    return status


if __name__ == "__main__":
    sys.exit(main())
