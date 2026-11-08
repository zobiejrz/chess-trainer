"""The list of Syzygy files the optional download fetches: the full 3-4-5 piece set. See
SPEC.md §12.13.

The tables themselves are not bundled (about 1 GB); the app bundles only this manifest, written by
`scripts/build_tablebase_manifest.py`, which names every file with its size and SHA-256 so that
the download can be verified.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import resources

MANIFEST_VERSION = 1
FILE_NAME = re.compile(r"K[QRBNP]*vK[QRBNP]*\.rtb[wz]")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class ManifestError(ValueError):
    """The manifest is malformed (a packaging bug for the bundled one)."""


@dataclass(frozen=True, slots=True)
class TableFile:
    name: str
    size: int
    sha256: str


def parse_manifest(text: str) -> tuple[TableFile, ...]:
    try:
        data = json.loads(text)
        if data["schema_version"] != MANIFEST_VERSION:
            raise ManifestError(f"unsupported manifest version {data['schema_version']}")
        files = tuple(TableFile(e["file"], e["size"], e["sha256"]) for e in data["tables"])
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, ManifestError):
            raise
        raise ManifestError(f"malformed tablebase manifest: {exc}") from None
    for f in files:
        if not FILE_NAME.fullmatch(f.name) or not _DIGEST.fullmatch(f.sha256):
            raise ManifestError(f"bad manifest entry for {f.name!r}")
        if type(f.size) is not int or f.size <= 0:
            raise ManifestError(f"bad size for {f.name}")
    if len({f.name for f in files}) != len(files) or not files:
        raise ManifestError("the manifest is empty or lists a file twice")
    return files


def load_bundled_manifest() -> tuple[TableFile, ...]:
    root = resources.files("chess_trainer").joinpath("resources", "tablebases")
    return parse_manifest(root.joinpath("manifest.json").read_text(encoding="utf-8"))
