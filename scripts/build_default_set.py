"""Build the bundled default puzzle set from the Lichess puzzle database. See SPEC.md §10.4.

First download https://database.lichess.org/lichess_db_puzzle.csv.zst (CC0-1.0) to data/:

    .venv/bin/python scripts/build_default_set.py

The selection is deterministic: the same CSV and recipe always give the same payload. The
Lichess DB changes monthly (new puzzles, updated ratings), so a newer download usually picks
different puzzles. A published set's lines are immutable (SPEC §3.7), so this script refuses
to overwrite the bundled file with different lines under the same SET_ID (a changed header,
ratings or themes keep it); to publish different puzzles, change SET_ID (and CREATED) below.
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
from chess_trainer.setbuild.curate import (
    CurationError,
    LichessRow,
    Recipe,
    TierResult,
    TierSpec,
    assemble_curated,
    curate,
    read_lichess_rows,
)
from chess_trainer.setbuild.source import ConversionError, open_text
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
DEFAULT_OUTPUT = ROOT / "src" / "chess_trainer" / "resources" / "sets" / "default.wpset"

SET_ID = uuid.UUID("b7f24997-55f4-4e72-ba0c-07779105f719")
CREATED = "2026-10-03"
NAME = "WP Puzzle Set"
SECTION_SIZE = 50

# Lichess themes naming a recognisable tactical idea or mating pattern. Every puzzle needs at
# least one (about a third of the DB has none: just "crushing endgame short" and the like).
MOTIFS = frozenset(
    [
        "advancedPawn",
        "attackingF2F7",
        "attraction",
        "backRankMate",
        "capturingDefender",
        "castling",
        "clearance",
        "defensiveMove",
        "deflection",
        "discoveredAttack",
        "discoveredCheck",
        "doubleCheck",
        "enPassant",
        "exposedKing",
        "fork",
        "hangingPiece",
        "interference",
        "intermezzo",
        "kingsideAttack",
        "pin",
        "promotion",
        "queensideAttack",
        "quietMove",
        "sacrifice",
        "skewer",
        "trappedPiece",
        "underPromotion",
        "xRayAttack",
        "zugzwang",
        # Named mating patterns
        "anastasiaMate",
        "arabianMate",
        "balestraMate",
        "blindSwineMate",
        "bodenMate",
        "cornerMate",
        "doubleBishopMate",
        "dovetailMate",
        "epauletteMate",
        "hookMate",
        "killBoxMate",
        "morphysMate",
        "operaMate",
        "pillsburysMate",
        "smotheredMate",
        "swallowstailMate",
        "triangleMate",
        "vukovicMate",
    ]
)

RECIPE = Recipe(
    tiers=(
        TierSpec("Easy", 222, min_rating=1200, max_rating=1600, max_solution_plies=5),
        TierSpec("Intermediate", 762, min_rating=1600, max_rating=2000, max_solution_plies=7),
        TierSpec("Advanced", 144, min_rating=2000, max_rating=2400, max_solution_plies=9),
    ),
    seed="woodpecker-default-1",
    min_popularity=93,
    min_plays=3000,
    max_rating_deviation=80,
    motifs=MOTIFS,
    theme_caps={
        # No single motif dominates a tier (forks alone are ~15% of candidates).
        **dict.fromkeys(MOTIFS, 0.10),
        "mate": 0.35,
        "oneMove": 0.15,
        "opening": 0.15,
        "middlegame": 0.60,
        "endgame": 0.45,
    },
    rating_bins=8,
)

DESCRIPTION = (
    "Popular, well-established Lichess puzzles in three tiers by puzzle rating: "
    + ", ".join(f"{tier.label} {tier.min_rating}-{tier.max_rating - 1}" for tier in RECIPE.tiers)
    + ". Selected by scripts/build_default_set.py."
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _verify(pset: PuzzleSet, payload: bytes, results: Sequence[TierResult]) -> None:
    """Replay the decoded payload against the source CSV rows (position, every move, rating
    and themes)."""
    decoded = decode_payload(payload)  # validates structure and replays every line
    rows = [pick.row for result in results for pick in result.picks]
    if decoded.set_id != pset.set_id or len(decoded.puzzles) != len(rows):
        raise SetFileError("decoded set does not match what was encoded")
    for index, (puzzle, row) in enumerate(zip(decoded.puzzles, rows, strict=True)):
        line = " ".join(move.uci() for move in (puzzle.setup_move, *puzzle.solution))
        if (
            puzzle.position.epd() != chesscore.Board(row.fen).epd()
            or line != row.moves
            or puzzle.rating != row.rating
            or puzzle.themes != tuple(sorted(row.themes))
        ):
            raise SetFileError(f"puzzle {index} does not round-trip: {row.ref}")


def _summary(results: Sequence[TierResult], out: Path, data: bytes, payload: bytes) -> None:
    count = sum(len(result.picks) for result in results)
    print(f"{'tier':<13} {'puzzles':>7}  {'rating':<11} {'mean':>4}  {'plies':<9} candidates")
    for result in results:
        ratings = [pick.row.rating for pick in result.picks]
        plies = collections.Counter(pick.row.solution_plies for pick in result.picks)
        print(
            f"{result.spec.label:<13} {len(result.picks):>7}  "
            f"{min(ratings)}-{max(ratings):<6} {statistics.mean(ratings):>4.0f}  "
            f"{'/'.join(str(plies[n]) for n in range(1, 10, 2)):<9} {result.pool_size:,}"
        )
        reasons = collections.Counter(reason for _, reason, _ in result.rejected)
        if reasons:
            print("  rejected: " + ", ".join(f"{n} {reason}" for reason, n in reasons.items()))
        themes = collections.Counter(
            theme for pick in result.picks for theme in pick.row.themes if theme in RECIPE.motifs
        )
        print("  motifs:   " + ", ".join(f"{t} {n}" for t, n in themes.most_common(10)))
    print(f"{'total':<13} {count:>7}   (plies column: 1/3/5/7/9-ply solutions)")
    print(f"file      {out}")
    print(f"  size    {len(data):,} bytes ({len(data) / count:.1f} bytes/puzzle)")
    print(f"  payload {len(payload):,} bytes ({len(payload) / count:.1f} bytes/puzzle)")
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
        results = curate(_rows(args.input, skipped), RECIPE)
    except CurationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for error in skipped:
        print(f"skipped {error}", file=sys.stderr)

    pset = assemble_curated(
        results,
        set_id=SET_ID,
        name=NAME,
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
    _verify(pset, payload, results)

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
