"""Build the bundled Pure Endgames positions from Lichess puzzles and games. See SPEC.md §12.17.

Needs, under data/ (dev-only): the Lichess puzzle DB `lichess_db_puzzle.csv.zst`, the month of
games pinned in `scripts/endgame_pool/inputs.json` (in `data/endgame_pool/lichess/`) and the
full 3-4-5 Syzygy tables in `data/syzygy` (`scripts/fetch_tablebases.py`):

    .venv/bin/python scripts/build_pure_endgames.py [--check]

The puzzles' solution lines are replayed first; every position with a card's material is
checked against the card (trainee to move, pattern, Syzygy result), a win card's position with
the defender to move after Syzygy's best defence. Cards still short of `QUOTA` positions are
topped up from the games, scanned only until each has enough choice. The selection is a seeded
hash order over buckets (`pure_endgames.select`), so the same inputs give the same bytes.
`--check` verifies the bundled file (it needs none of the inputs).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.chesscore.syzygy import Tablebase
from chess_trainer.pure_endgames import SCHEMA_VERSION, PureEndgamesError, loads
from chess_trainer.setbuild.curate import LichessRow, read_lichess_rows
from chess_trainer.setbuild.source import ConversionError, open_text
from endgame_pool.inputs import InputError, load_inputs
from pure_endgames.cards import CARDS, Candidate, material
from pure_endgames.mine import Found, scan_games, scan_puzzles
from pure_endgames.select import QUOTA, enough_for_topup, ordered, select, shortfall

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PUZZLES = ROOT / "data" / "lichess_db_puzzle.csv.zst"
DEFAULT_GAMES_DIR = ROOT / "data" / "endgame_pool" / "lichess"
DEFAULT_INPUTS = ROOT / "scripts" / "endgame_pool" / "inputs.json"
DEFAULT_SYZYGY = ROOT / "data" / "syzygy"
DEFAULT_OUTPUT = ROOT / "src" / "chess_trainer" / "resources" / "pure_endgames" / "positions.json"
MIN_POSITIONS = 30
"""A card with fewer positions is reported (SPEC §12.17)."""


def canonical_json(doc: object) -> str:
    """Sorted keys, indent 1, ASCII-only, a trailing newline: one document, one text."""
    return json.dumps(doc, sort_keys=True, indent=1, ensure_ascii=True) + "\n"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _rows(path: Path) -> Iterator[LichessRow]:
    with open_text(path) as stream:
        for row in read_lichess_rows(stream, path.name):
            if isinstance(row, ConversionError):
                print(f"skipped {row}", file=sys.stderr)
            else:
                yield row


def _position(candidate: Candidate) -> dict[str, object]:
    out: dict[str, object] = {"fen": candidate.fen, "source": candidate.source}
    out["ply"] = candidate.ply
    if candidate.reply is not None:
        out["reply"] = candidate.reply
    return out


def choose(puzzles: Found, games: Found) -> dict[str, list[Candidate]]:
    """Per card, its puzzle picks topped up with game picks, in file order."""
    chosen: dict[str, list[Candidate]] = {}
    for card in CARDS:
        picks = select(puzzles.get(card.id, {}).values())
        if len(picks) < QUOTA:
            picks += select(
                games.get(card.id, {}).values(), QUOTA - len(picks), {c.epd for c in picks}
            )
        chosen[card.id] = ordered(picks)
    return chosen


def document(chosen: dict[str, list[Candidate]], source: dict[str, object]) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "cards": [
            {
                "id": card.id,
                "material": card.material,
                "task": card.task,
                "positions": [_position(c) for c in chosen[card.id]],
            }
            for card in CARDS
        ],
    }


def check(path: Path) -> list[str]:
    """Problems with the bundled file (empty: it is fine)."""
    try:
        data = path.read_bytes()
        parsed = loads(data)
    except (OSError, PureEndgamesError) as exc:
        return [f"{path} does not read: {exc}"]
    problems = []
    if data.decode("utf-8") != canonical_json(json.loads(data)):
        problems.append("the file is not canonical JSON")
    expected = [(c.id, c.material, c.task) for c in CARDS]
    if [(c.id, c.material, c.task.value) for c in parsed.cards] != expected:
        problems.append("the cards are not the script's cards in its order")
    for card, spec in zip(parsed.cards, CARDS, strict=False):
        if len(card.positions) > QUOTA:
            problems.append(f"{card.id}: {len(card.positions)} positions, more than {QUOTA}")
        if spec.pattern is None:
            continue
        for position in card.positions:
            board = chesscore.Board(position.fen)
            found = material(board)
            if found is None or not spec.pattern(board, found[1]):
                problems.append(f"{card.id}: {position.fen} does not fit the pattern")
    return problems


def _summary(chosen: dict[str, list[Candidate]]) -> list[str]:
    short = []
    for card in CARDS:
        picks = chosen[card.id]
        games = sum(not c.source.startswith("https://lichess.org/training/") for c in picks)
        mates = sum(c.mate_in_one for c in picks)
        print(
            f"  {card.id:9} {len(picks):3}  puzzles {len(picks) - games:3}  games {games:3}"
            f"  mate-in-1 {mates}  sources {len({c.source for c in picks})}"
        )
        if len(picks) < MIN_POSITIONS:
            short.append(card.id)
    return short


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--puzzles", type=Path, default=DEFAULT_PUZZLES, help="Lichess puzzle CSV")
    parser.add_argument("--games-dir", type=Path, default=DEFAULT_GAMES_DIR, help="month files")
    parser.add_argument("--inputs", type=Path, default=DEFAULT_INPUTS, help="pinned months")
    parser.add_argument("--syzygy", type=Path, default=DEFAULT_SYZYGY, help="3-4-5 Syzygy tables")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="the JSON to write")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="game workers")
    parser.add_argument("--check", action="store_true", help="only verify the bundled file")
    args = parser.parse_args(argv)
    out: Path = args.output
    if args.check:
        problems = check(out)
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1 if problems else 0
    for path in (args.puzzles, args.syzygy):
        if not path.exists():
            print(f"error: {path} not found (see this script's docstring)", file=sys.stderr)
            return 1
    try:
        months = load_inputs(args.inputs)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    tb = Tablebase()
    if tb.add_directory(args.syzygy) < 290:
        print(f"error: {args.syzygy} does not hold the full 3-4-5 tables", file=sys.stderr)
        return 1
    puzzles_sha256 = _sha256_file(args.puzzles)
    print(f"puzzles   {args.puzzles}\n  sha256  {puzzles_sha256}")
    puzzles = scan_puzzles(_rows(args.puzzles), tb)
    source: dict[str, object] = {
        "license": "CC0-1.0",
        "puzzles": {
            "name": args.puzzles.name,
            "sha256": puzzles_sha256,
            "url": "https://database.lichess.org/#puzzles",
        },
    }
    need = {card: n for card, n in shortfall(puzzles, [c.id for c in CARDS]).items() if n}
    games: Found = {}
    if need:
        print(f"short after the puzzles: {need}")
        used = []
        for month in months:
            print(f"games     {args.games_dir / month.name}")
            try:
                read = scan_games(
                    month,
                    args.games_dir,
                    args.syzygy,
                    frozenset(need),
                    games,
                    lambda found: enough_for_topup(found, need),
                    args.jobs,
                )
            except InputError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            used.append(
                month.describe() | {"games_read": read, "url": "https://database.lichess.org/"}
            )
            if enough_for_topup(games, need):
                break
        source["games"] = used

    chosen = choose(puzzles, games)
    text = canonical_json(document(chosen, source))
    loads(text)  # validates what is about to be written
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.read_text(encoding="utf-8") == text:
        print(f"unchanged: {out}")
    else:
        tmp = out.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, out)
        print(f"wrote     {out} ({len(text.encode()):,} bytes)")
    short = _summary(chosen)
    problems = check(out)
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if short:
        print(f"warning: fewer than {MIN_POSITIONS} positions: {', '.join(short)}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
