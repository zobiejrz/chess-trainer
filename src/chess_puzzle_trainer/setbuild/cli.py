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

from chess_puzzle_trainer.setbuild.assemble import (
    assemble_set,
    parse_rating_tiers,
    rating_tier_index,
)
from chess_puzzle_trainer.setbuild.lichess import read_lichess_csv
from chess_puzzle_trainer.setbuild.pgn import SetupMode, read_pgn
from chess_puzzle_trainer.setbuild.source import (
    ConversionError,
    ImportResult,
    SourcePuzzle,
    nfc,
    open_text,
)
from chess_puzzle_trainer.setfile import (
    SetFileError,
    content_digest,
    decode_payload,
    decompress,
    read_file,
    write_set,
)

type Reader = Callable[[TextIO, str, str], Iterator[ImportResult]]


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
    set_id = args.set_id or uuid.uuid4()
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
        payload = write_set(args.output, pset)
    except (SetFileError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    count = len(pset.puzzles)
    print(f"wrote {args.output}: {count:,} puzzles, {len(pset.sections)} sections")
    print(f"  set id    {set_id}")
    print(f"  file      {_per_puzzle(args.output.stat().st_size, count)}")
    print(f"  payload   {_per_puzzle(len(payload), count)}")
    if synthetic:
        print(f"  {synthetic:,} puzzles got a synthesised setup move")
    if errors:
        print(f"  {errors:,} entries skipped (see stderr)")
    return 0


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
        index = 0
        for section in pset.sections:
            tier = pset.tiers[section.tier_index]
            print(f"  section   [{tier}] {section.label}: {section.count:,} puzzles")
            if args.list:
                for puzzle in pset.puzzles[index : index + section.count]:
                    line = " ".join(move.uci() for move in puzzle.solution)
                    print(
                        f"    {index + 1:>6}  {puzzle.position.fen()}  "
                        f"{puzzle.setup_move.uci()} | {line}"
                    )
                    index += 1
            else:
                index += section.count
    return status


def _add_build_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-o", "--output", type=Path, required=True, help="output .wpset file")
    parser.add_argument("--name", help="set name (default: study name or input file name)")
    parser.add_argument(
        "--set-id", type=uuid.UUID, help="keep this set id when rebuilding (default: new UUID)"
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
