"""Build the bundled Hard Endgames Set from the Lichess puzzle database. See SPEC.md §10.5.

First download https://database.lichess.org/lichess_db_puzzle.csv.zst (CC0-1.0) to data/:

    .venv/bin/python scripts/build_hard_endgames_set.py

The selection is deterministic: the same CSV and recipe always give the same payload. A
published set's lines are immutable (SPEC §3.7), so this script refuses to overwrite the
bundled file with different lines under the same SET_ID; to publish different puzzles,
change SET_ID (and CREATED) below.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import statistics
import sys
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.setbuild.assemble import assemble_set
from chess_trainer.setbuild.curate import CurationError, LichessRow, Pick, read_lichess_rows
from chess_trainer.setbuild.endgame_mix import EndgameRecipe, Family, FamilyResult, select_endgames
from chess_trainer.setbuild.source import ConversionError, SourcePuzzle, open_text
from chess_trainer.setfile import (
    PuzzleSet,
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
DEFAULT_OUTPUT = ROOT / "src" / "chess_trainer" / "resources" / "sets" / "hard_endgames.wpset"

SET_ID = uuid.UUID("fed59f48-70a0-40cc-8d1c-03ee2f2b17a8")
CREATED = "2026-10-20"
NAME = "Hard Endgames Set"
TIER = "Endgames"
SECTION_SIZE = 50

RECIPE = EndgameRecipe(
    quotas={
        # Pure endgames, 55 %.
        Family.ROOK: 150,
        Family.PAWN: 120,
        Family.BISHOP: 70,
        Family.KNIGHT: 70,
        Family.QUEEN: 70,
        Family.ROOK_MINOR: 70,
        # Imbalanced endgames, 45 %.
        Family.ROOK_V_MINOR: 120,
        Family.EXTRA_PIECE: 100,
        Family.KNIGHT_V_BISHOP: 80,
        Family.QUEEN_V_OTHER: 80,
        Family.ROOK_MINOR_B_V_N: 70,
    },
    seed="woodpecker-endgames-sample-1",  # the seed of the draft the set was approved from
    min_rating=2400,
    max_rating=2800,
    rating_bins=4,
    max_solution_plies=9,
    min_popularity=90,
    min_plays=1000,
    max_rating_deviation=80,
)

DESCRIPTION = (
    f"{sum(RECIPE.quotas.values()):,} popular Lichess endgame puzzles rated "
    f"{RECIPE.min_rating}-{RECIPE.max_rating - 1}, pure and imbalanced endgames by the "
    "material on the board. Selected by scripts/build_hard_endgames_set.py."
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _ordered(results: Sequence[FamilyResult]) -> list[Pick]:
    """Set order: ascending rating, then puzzle id, families interleaved."""
    picks = (pick for result in results for pick in result.picks)
    return sorted(picks, key=lambda pick: (pick.row.rating, pick.row.puzzle_id))


def _verify(pset: PuzzleSet, payload: bytes, picks: Sequence[Pick]) -> None:
    """Replay the decoded payload against the source CSV rows (position, every move, rating
    and themes)."""
    decoded = decode_payload(payload)  # validates structure and replays every line
    if decoded.set_id != pset.set_id or len(decoded.puzzles) != len(picks):
        raise SetFileError("decoded set does not match what was encoded")
    for index, (puzzle, pick) in enumerate(zip(decoded.puzzles, picks, strict=True)):
        row = pick.row
        line = " ".join(move.uci() for move in (puzzle.setup_move, *puzzle.solution))
        if (
            puzzle.position.epd() != chesscore.Board(row.fen).epd()
            or line != row.moves
            or puzzle.rating != row.rating
            or puzzle.themes != tuple(sorted(row.themes))
        ):
            raise SetFileError(f"puzzle {index} does not round-trip: {row.ref}")


def _summary(results: Sequence[FamilyResult], out: Path, data: bytes, payload: bytes) -> None:
    width = (RECIPE.max_rating - RECIPE.min_rating) // RECIPE.rating_bins
    bins = [f"{RECIPE.min_rating + i * width}+" for i in range(RECIPE.rating_bins)]
    print(
        f"{'family':<24} {'puzzles':>7} {'pool':>6} {'mean':>5}  "
        + " ".join(f"{b:>5}" for b in bins)
        + "  rejected"
    )
    for result in results:
        ratings = [pick.row.rating for pick in result.picks]
        per_bin = collections.Counter(RECIPE.rating_bin(r) for r in ratings)
        reasons = collections.Counter(reason for _, reason, _ in result.rejected)
        print(
            f"{result.family:<24} {len(result.picks):>7} {result.pool_size:>6} "
            f"{statistics.mean(ratings):>5.0f}  "
            + " ".join(f"{per_bin[i]:>5}" for i in range(RECIPE.rating_bins))
            + "  "
            + ", ".join(f"{n} {reason}" for reason, n in reasons.items())
        )
    picks = [pick for result in results for pick in result.picks]
    plies = collections.Counter(pick.row.solution_plies for pick in picks)
    print(
        f"{'total':<24} {len(picks):>7}   solution plies "
        + ", ".join(f"{n}: {plies[n]}" for n in sorted(plies))
    )
    print(f"file      {out}")
    print(f"  size    {len(data):,} bytes ({len(data) / len(picks):.1f} bytes/puzzle)")
    print(f"  payload {len(payload):,} bytes ({len(payload) / len(picks):.1f} bytes/puzzle)")
    print(f"  digest  {content_digest(payload).hex()}")


def _rows(path: Path, skipped: list[ConversionError]) -> Iterator[LichessRow]:
    with open_text(path) as stream:
        for row in read_lichess_rows(stream, path.name):
            if isinstance(row, ConversionError):
                skipped.append(row)
            else:
                yield row


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Lichess puzzle CSV")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="the .wpset to write")
    args = parser.parse_args(argv)
    if not args.input.is_file():
        print(f"error: {args.input} not found; download it from", file=sys.stderr)
        print("  https://database.lichess.org/lichess_db_puzzle.csv.zst", file=sys.stderr)
        return 1

    source_sha256 = _sha256_file(args.input)
    print(f"input     {args.input}\n  sha256  {source_sha256}")
    skipped: list[ConversionError] = []
    try:
        results = select_endgames(_rows(args.input, skipped), RECIPE)
    except CurationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for error in skipped:
        print(f"skipped {error}", file=sys.stderr)

    picks = _ordered(results)
    pset = assemble_set(
        [SourcePuzzle(pick.puzzle, pick.row.ref, "") for pick in picks],
        set_id=SET_ID,
        name=NAME,
        tiers=[TIER],
        section_size=SECTION_SIZE,
        metadata={
            "author": "lichess.org puzzle database",
            "created": CREATED,
            "description": DESCRIPTION,
            "license": "CC0-1.0",
            "source": "https://database.lichess.org/#puzzles",
            "source_sha256": source_sha256,
        },
    )
    payload = encode_payload(pset)
    _verify(pset, payload, picks)

    out: Path = args.output
    if out.exists():
        old_payload = decompress(out.read_bytes())
        old = decode_payload(old_payload)
        if old.set_id == SET_ID and lines_digest(old.puzzles) != lines_digest(pset.puzzles):
            print(
                f"error: {out} already holds set {SET_ID} with different lines. A published"
                " set's lines are immutable (SPEC §3.7): change SET_ID and CREATED in this"
                " script to publish different puzzles.",
                file=sys.stderr,
            )
            return 1
        if old_payload == payload:
            print("unchanged: the bundled set already has this exact payload")
            _summary(results, out, out.read_bytes(), payload)
            return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    write_set(out, pset)
    data = out.read_bytes()
    if decompress(data) != payload:
        print(f"error: {out} does not read back", file=sys.stderr)
        return 1
    _summary(results, out, data, payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
