"""`wpset` command line: build `.wpset` files from Lichess CSV or PGN, inspect them.

See SPEC.md §10.
"""

from __future__ import annotations

import argparse
import functools
import sys
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import TextIO

from chess_trainer.setbuild.assemble import (
    assemble_set,
    parse_rating_tiers,
    rating_tier_index,
)
from chess_trainer.setbuild.lichess import read_lichess_csv
from chess_trainer.setbuild.pgn import SetupMode, read_pgn
from chess_trainer.setbuild.source import (
    ConversionError,
    ImportResult,
    SourcePuzzle,
    nfc,
    open_text,
)
from chess_trainer.setfile import (
    PuzzleSet,
    SetFileError,
    content_digest,
    decode_payload,
    decompress,
    lines_digest,
    read_file,
    read_set,
    theme_table,
    write_set,
)

type Reader = Callable[[TextIO, str, str], Iterator[ImportResult]]

OPENING_SIDE_KEY = "opening.side"
"""Metadata that marks a set as an opening (§14.1; `openings.library.SIDE_KEY`), whose lines
may grow under its set id (§3.7)."""


def _stem(path: Path) -> str:
    name = path.name
    for suffix in (".zst", ".csv", ".pgn"):
        name = name.removesuffix(suffix)
    return nfc(name)


def _read_inputs(paths: Sequence[Path], reader: Reader) -> Iterator[ImportResult]:
    for path in paths:
        with open_text(path) as stream:
            yield from reader(stream, path.name, _stem(path))


def _metadata(args: argparse.Namespace) -> dict[str, str]:
    metadata = {}
    for item in args.meta:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SystemExit(f"error: --meta expects KEY=VALUE, got {item!r}")
        metadata[nfc(key)] = nfc(value)
    for key in ("author", "description", "license", "source", "created"):
        if (value := getattr(args, key)) is not None:
            metadata[key] = nfc(value)
    return metadata


def _per_puzzle(size: int, count: int) -> str:
    return f"{size:,} bytes ({size / count:.2f} bytes/puzzle)"


def _build(args: argparse.Namespace, results: Iterable[ImportResult], default_name: str) -> int:
    metadata = _metadata(args)
    try:
        rating_tiers = parse_rating_tiers(args.rating_tiers) if args.rating_tiers else None
    except ValueError as exc:
        print(f"error: --rating-tiers: {exc}", file=sys.stderr)
        return 2
    items: list[SourcePuzzle] = []
    errors = synthetic = 0
    for result in results:
        if isinstance(result, ConversionError):
            errors += 1
            print(f"skipped {result}", file=sys.stderr)
            if args.strict:
                return 1
            continue
        items.append(result)
        synthetic += result.synthetic_setup
        if args.limit is not None and len(items) >= args.limit:
            break
    if not items:
        print("error: no puzzles converted", file=sys.stderr)
        return 1

    tier_of: Callable[[SourcePuzzle], int] | None = None
    tiers = [args.tier or "Puzzles"]
    if rating_tiers is not None:
        tiers = [tier.label for tier in rating_tiers]
        tier_of = functools.partial(rating_tier_index, rating_tiers)
    previous = None if args.set_id or args.new_id else _previous_set(args.output)
    set_id = args.set_id or (previous.set_id if previous else uuid.uuid4())
    try:
        pset = assemble_set(
            items,
            set_id=set_id,
            name=nfc(args.name or items[0].group or default_name),
            tiers=[nfc(tier) for tier in tiers],
            tier_of=tier_of,
            section_size=args.section_size,
            metadata=metadata,
        )
        if previous is not None and (problem := _changed_lines(args.output, previous, pset)):
            print(f"error: {problem}", file=sys.stderr)
            return 1
        payload = write_set(args.output, pset)
    except (SetFileError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    count = len(pset.puzzles)
    print(f"wrote {args.output}: {count:,} puzzles, {len(pset.sections)} sections")
    kept = ""
    if previous is not None:
        added = count - len(previous.puzzles)
        kept = f" (kept from the existing file{f'; {added:,} lines appended' if added else ''})"
    print(f"  set id    {set_id}{kept}")
    print(f"  file      {_per_puzzle(args.output.stat().st_size, count)}")
    print(f"  payload   {_per_puzzle(len(payload), count)}")
    if synthetic:
        print(f"  {synthetic:,} puzzles got a synthesised setup move")
    if errors:
        print(f"  {errors:,} entries skipped (see stderr)")
    return 0


def _previous_set(output: Path) -> PuzzleSet | None:
    """The set already at `output`, whose id a rebuild keeps (§10); `None` if there is none."""
    if not output.exists():
        return None
    try:
        return read_set(output)
    except (SetFileError, OSError) as exc:
        print(
            f"note: {output} is not a readable set ({exc}); it gets a new set id", file=sys.stderr
        )
        return None


def _changed_lines(output: Path, previous: PuzzleSet, pset: PuzzleSet) -> str | None:
    """Why `pset` cannot keep the id of `previous` (§3.7), or `None` if it can: the same lines,
    or for an opening the same lines followed by new ones."""
    old, new = previous.puzzles, pset.puzzles
    if len(new) >= len(old) and lines_digest(new[: len(old)]) == lines_digest(old):
        if len(new) == len(old) or OPENING_SIDE_KEY in pset.metadata:
            return None
        return (
            f"{output} has set id {previous.set_id} and {len(new) - len(old):,} puzzles would be "
            "appended; only an opening's lines can grow under its set id. Pass --new-id to "
            "build a new set (its progress starts at 0)"
        )
    first = next(
        (
            i
            for i, (a, b) in enumerate(zip(old, new, strict=False))
            if lines_digest([a]) != lines_digest([b])
        ),
        min(len(old), len(new)),
    )
    what = f"line {first + 1} differs" if first < len(new) else f"line {first + 1} was removed"
    return (
        f"{output} has set id {previous.set_id} and different lines ({what}); the app keys its "
        "progress by that id. Pass --new-id to build a new set (its progress starts at 0), "
        "or write to another file"
    )


def _cmd_lichess(args: argparse.Namespace) -> int:
    return _build(args, _read_inputs(args.inputs, read_lichess_csv), _stem(args.inputs[0]))


def _cmd_pgn(args: argparse.Namespace) -> int:
    mode = SetupMode(args.setup_move)

    def reader(stream: TextIO, source: str, group: str) -> Iterator[ImportResult]:
        return read_pgn(stream, source, group, mode)

    return _build(args, _read_inputs(args.inputs, reader), _stem(args.inputs[0]))


def _cmd_info(args: argparse.Namespace) -> int:
    status = 0
    for path in args.files:
        try:
            data = read_file(path)
            payload = decompress(data)
            pset = decode_payload(payload)
        except OSError as exc:
            print(f"{path}: cannot read: {exc}")
            status = 1
            continue
        except SetFileError as exc:
            print(f"{path}: invalid: {exc}")
            status = 1
            continue
        count = len(pset.puzzles)
        print(f"{path}")
        print(f"  name      {pset.name}")
        print(f"  set id    {pset.set_id}")
        print(f"  version   1.{pset.version_minor}")
        print(f"  digest    {content_digest(payload).hex()}")
        print(f"  puzzles   {count:,} in {len(pset.sections)} sections, {len(pset.tiers)} tiers")
        print(f"  file      {_per_puzzle(len(data), count)}")
        print(f"  payload   {_per_puzzle(len(payload), count)}")
        for key, value in pset.metadata.items():
            print(f"  meta      {key} = {value}")
        ratings = [p.rating for p in pset.puzzles if p.rating is not None]
        if ratings:
            print(f"  ratings   {min(ratings)}-{max(ratings)} ({len(ratings):,} puzzles rated)")
        if themes := theme_table(pset.puzzles):
            print(f"  themes    {len(themes)}: {' '.join(themes)}")
        index = 0
        for section in pset.sections:
            tier = pset.tiers[section.tier_index]
            print(f"  section   [{tier}] {section.label}: {section.count:,} puzzles")
            if args.list:
                for puzzle in pset.puzzles[index : index + section.count]:
                    line = " ".join(move.uci() for move in puzzle.solution)
                    extra = "" if puzzle.rating is None else f"  [{puzzle.rating}]"
                    if puzzle.themes:
                        extra += f"  {' '.join(puzzle.themes)}"
                    print(
                        f"    {index + 1:>6}  {puzzle.position.fen()}  "
                        f"{puzzle.setup_move.uci()} | {line}{extra}"
                    )
                    index += 1
            else:
                index += section.count
    return status


def _add_build_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-o", "--output", type=Path, required=True, help="output .wpset file")
    parser.add_argument("--name", help="set name (default: study name or input file name)")
    ids = parser.add_mutually_exclusive_group()
    ids.add_argument(
        "--set-id",
        type=uuid.UUID,
        help="use this set id (default: the id of an existing OUTPUT file, else a new UUID)",
    )
    ids.add_argument(
        "--new-id",
        action="store_true",
        help="give the set a new UUID even if OUTPUT exists (its progress starts at 0)",
    )
    parser.add_argument("--tier", help="label of the single tier (default: Puzzles)")
    parser.add_argument(
        "--section-size", type=int, metavar="N", help="split each tier into sections of N"
    )
    parser.add_argument("--limit", type=int, metavar="N", help="stop after N puzzles")
    parser.add_argument("--strict", action="store_true", help="fail on the first bad entry")
    for key in ("author", "description", "license", "source", "created"):
        parser.add_argument(f"--{key}", help=f"'{key}' metadata")
    parser.add_argument(
        "--meta", action="append", default=[], metavar="KEY=VALUE", help="extra metadata"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wpset", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    lichess = commands.add_parser(
        "from-lichess", help="convert Lichess puzzle DB CSV rows (.csv or .csv.zst)"
    )
    lichess.add_argument("inputs", type=Path, nargs="+")
    _add_build_options(lichess)
    lichess.add_argument(
        "--rating-tiers",
        metavar="SPEC",
        help='tiers by rating, e.g. "Easy:1500,Intermediate:2000,Advanced" (bounds exclusive)',
    )
    lichess.set_defaults(func=_cmd_lichess)

    pgn = commands.add_parser("from-pgn", help="convert PGN games with FEN headers")
    pgn.add_argument("inputs", type=Path, nargs="+")
    _add_build_options(pgn)
    pgn.add_argument(
        "--setup-move",
        choices=[mode.value for mode in SetupMode],
        default=SetupMode.AUTO.value,
        help="how to find the opponent's setup move (default: auto)",
    )
    pgn.set_defaults(func=_cmd_pgn, rating_tiers=None)

    info = commands.add_parser("info", help="validate and describe .wpset files")
    info.add_argument("files", type=Path, nargs="+")
    info.add_argument("--list", action="store_true", help="list every puzzle")
    info.set_defaults(func=_cmd_info)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    for option in ("section_size", "limit"):
        if (value := getattr(args, option, None)) is not None and value < 1:
            raise SystemExit(f"error: --{option.replace('_', '-')} must be ≥ 1")
    if getattr(args, "rating_tiers", None) and args.tier is not None:
        raise SystemExit("error: --tier and --rating-tiers are mutually exclusive")
    func: Callable[[argparse.Namespace], int] = args.func
    try:
        return func(args)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
