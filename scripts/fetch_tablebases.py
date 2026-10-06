"""Download Syzygy tablebases into the dev cache. See SPEC.md §12.2.

    .venv/bin/python scripts/fetch_tablebases.py              # the full 3-4-5 piece WDL + DTZ set
    .venv/bin/python scripts/fetch_tablebases.py KRPvKR KQvK.rtbw   # named tables or files

Files come from https://tablebase.lichess.ovh/tables/standard/ (`3-4-5-wdl/` and `3-4-5-dtz/`)
into `data/syzygy/` (gitignored). Interrupted downloads resume from their `.part` file. Every
file is checked against `scripts/tablebases.sha256` (`sha256sum` format); the first full fetch
creates the manifest, later full fetches only add entries for files it does not list yet, and a
mismatch is an error.

This is the only code that touches the network, and the app never imports it.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = ROOT / "data" / "syzygy"
DEFAULT_MANIFEST = ROOT / "scripts" / "tablebases.sha256"
BASE_URL = "https://tablebase.lichess.ovh/tables/standard"
DIRECTORIES = {".rtbw": "3-4-5-wdl", ".rtbz": "3-4-5-dtz"}
FILE_NAME = re.compile(r"K[QRBNP]*vK[QRBNP]*\.rtb[wz]")
_LISTING_LINK = re.compile(r'href="(K[QRBNP]*vK[QRBNP]*\.rtb[wz])"')
_CHUNK = 1 << 20
_TIMEOUT_S = 60


class FetchError(Exception):
    """A download or verification failed; the message is shown to the user."""


def parse_manifest(text: str) -> dict[str, str]:
    """Read `sha256sum` lines (`<hex>  <name>`) into `{name: digest}`."""
    entries: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        if len(digest) != 64 or not FILE_NAME.fullmatch(name):
            raise FetchError(f"malformed manifest line: {line!r}")
        entries[name] = digest
    return entries


def format_manifest(entries: dict[str, str]) -> str:
    return "".join(f"{digest}  {name}\n" for name, digest in sorted(entries.items()))


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def url_for(name: str) -> str:
    return f"{BASE_URL}/{DIRECTORIES[Path(name).suffix]}/{name}"


def list_remote() -> list[str]:
    """Every table file the server offers (both directories), sorted."""
    names: list[str] = []
    for directory in DIRECTORIES.values():
        with urllib.request.urlopen(f"{BASE_URL}/{directory}/", timeout=_TIMEOUT_S) as response:
            names += _LISTING_LINK.findall(response.read().decode("utf-8"))
    return sorted(names)


def expand_names(requested: Sequence[str]) -> list[str]:
    """`KQvK` means both of its files; `KQvK.rtbw` just that one."""
    names: list[str] = []
    for item in requested:
        candidates = [item] if "." in item else [item + suffix for suffix in DIRECTORIES]
        for name in candidates:
            if not FILE_NAME.fullmatch(name):
                raise FetchError(f"not a Syzygy table name: {name!r}")
            names.append(name)
    return names


def download(name: str, dest: Path) -> None:
    """Fetch one file into `dest/name`, resuming `name.part`; the result is not yet verified."""
    part = dest / f"{name}.part"
    offset = part.stat().st_size if part.exists() else 0
    request = urllib.request.Request(url_for(name))
    if offset:
        request.add_header("Range", f"bytes={offset}-")
    try:
        response = urllib.request.urlopen(request, timeout=_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and offset:  # the .part file already holds everything
            part.replace(dest / name)
            return
        raise FetchError(f"{name}: HTTP {exc.code}") from exc
    with response:
        resumed = response.status == 206
        if offset and not resumed:  # the server ignored Range: start over
            offset = 0
        with part.open("ab" if resumed else "wb") as handle:
            while chunk := response.read(_CHUNK):
                handle.write(chunk)
        expected = response.headers.get("Content-Length")
    if expected is not None and part.stat().st_size != offset + int(expected):
        raise FetchError(f"{name}: truncated download; run again to resume")
    part.replace(dest / name)


def fetch(
    names: Sequence[str], dest: Path, manifest: Path, *, full: bool, log: bool = True
) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    known = parse_manifest(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    added: dict[str, str] = {}
    for number, name in enumerate(names, 1):
        target = dest / name
        if log:
            print(f"[{number}/{len(names)}] {name}", file=sys.stderr, flush=True)
        if not target.exists():
            download(name, dest)
        digest = sha256_of(target)
        if name in known:
            if digest != known[name]:
                target.unlink()
                raise FetchError(f"{name}: sha256 mismatch (deleted; run again to re-download)")
        elif full:
            added[name] = digest
        elif log:
            print(f"  {name} is not in the manifest; unverified", file=sys.stderr)
    if added:
        manifest.write_text(format_manifest({**known, **added}), encoding="utf-8")
        if log:
            print(f"manifest: {len(added)} entries added to {manifest}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("names", nargs="*", help="tables (KQvK) or files (KQvK.rtbw); default: all")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="cache directory")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="sha256 manifest")
    args = parser.parse_args(argv)
    try:
        full = not args.names
        names = list_remote() if full else expand_names(args.names)
        fetch(names, args.dest, args.manifest, full=full)
    except (FetchError, urllib.error.URLError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
