"""Write the Syzygy download manifest, `resources/tablebases/manifest.json`. See SPEC.md §12.13.

The manifest lists every file of `scripts/tablebases.sha256` (the full 3-4-5 piece set, written
by `fetch_tablebases.py`) with its SHA-256 and its size, read from the dev cache `data/syzygy/`.
A file the dev cache lacks keeps the size the manifest already gives it (an error when it gives
none). Output is deterministic: sorted by file name, two-space indented JSON.

`--check` compares instead of writing: the manifest must list exactly the files and digests of
`tablebases.sha256`, with the dev cache's size for every file the cache holds (the cache is
optional, so the check also runs without it).

    .venv/bin/python scripts/build_tablebase_manifest.py [--check]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from chess_trainer.tablebase.manifest import (
    MANIFEST_VERSION,
    ManifestError,
    TableFile,
)
from chess_trainer.tablebase.manifest import parse_manifest as parse_bundled
from fetch_tablebases import DEFAULT_DEST, DEFAULT_MANIFEST, FetchError, parse_manifest

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ROOT / "src" / "chess_trainer" / "resources" / "tablebases" / "manifest.json"


class BuildError(Exception):
    """A size is unknown, or a source file cannot be read."""


def render(files: Sequence[TableFile]) -> str:
    """The manifest's text for `files` (sorted by name)."""
    tables = [
        {"file": f.name, "size": f.size, "sha256": f.sha256}
        for f in sorted(files, key=lambda f: f.name)
    ]
    return json.dumps({"schema_version": MANIFEST_VERSION, "tables": tables}, indent=2) + "\n"


def cache_sizes(cache: Path, names: Sequence[str]) -> dict[str, int]:
    """The sizes of the files of `names` that the dev cache holds."""
    sizes: dict[str, int] = {}
    for name in names:
        path = cache / name
        if path.is_file():
            sizes[name] = path.stat().st_size
    return sizes


def build(
    digests: Mapping[str, str], sizes: Mapping[str, int], previous: Sequence[TableFile]
) -> list[TableFile]:
    """One entry per file of `digests`, sized from the cache or else from `previous`."""
    known = {f.name: f.size for f in previous}
    files = []
    for name in sorted(digests):
        size = sizes.get(name, known.get(name))
        if size is None:
            raise BuildError(f"no size for {name}: fetch it into the dev cache first")
        files.append(TableFile(name, size, digests[name]))
    return files


def check(
    manifest: Sequence[TableFile], digests: Mapping[str, str], sizes: Mapping[str, int]
) -> list[str]:
    """What is wrong with `manifest` (empty when it is up to date)."""
    problems = []
    listed = {f.name: f for f in manifest}
    for name in sorted(set(digests) - set(listed)):
        problems.append(f"{name} is missing from the manifest")
    for name in sorted(set(listed) - set(digests)):
        problems.append(f"{name} is not in tablebases.sha256")
    for name, entry in sorted(listed.items()):
        if name in digests and entry.sha256 != digests[name]:
            problems.append(f"{name}: digest differs from tablebases.sha256")
        if name in sizes and entry.size != sizes[name]:
            problems.append(f"{name}: size {entry.size}, the dev cache has {sizes[name]}")
    if [f.name for f in manifest] != sorted(listed):
        problems.append("the manifest is not sorted by file name")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="compare instead of writing")
    parser.add_argument("--cache", type=Path, default=DEFAULT_DEST, help="dev tablebase cache")
    parser.add_argument("--digests", type=Path, default=DEFAULT_MANIFEST, help="sha256 list")
    parser.add_argument("--output", type=Path, default=BUNDLED, help="manifest to write")
    args = parser.parse_args(argv)
    try:
        digests = parse_manifest(args.digests.read_text(encoding="utf-8"))
        sizes = cache_sizes(args.cache, sorted(digests))
        previous: tuple[TableFile, ...] = ()
        if args.output.exists():
            previous = parse_bundled(args.output.read_text(encoding="utf-8"))
        if args.check:
            problems = check(previous, digests, sizes)
            if problems:
                print("\n".join(problems), file=sys.stderr)
                print(f"{args.output} is out of date: rerun this script", file=sys.stderr)
                return 1
            print(f"{args.output.name}: {len(previous)} files, up to date")
            return 0
        files = build(digests, sizes, previous)
        text = render(files)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8", newline="\n")
        total = sum(f.size for f in files)
        print(f"wrote {args.output}: {len(files)} files, {total / 1e6:,.0f} MB")
        return 0
    except (OSError, FetchError, ManifestError, BuildError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
