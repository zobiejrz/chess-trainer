"""Pinned Lichess month files: `inputs.json`, reading them locally or streamed, verified.

SPEC §12.7 step 1, DESIGN §4.4. A month is pinned by its name and SHA-256 (Lichess publishes
both, https://database.lichess.org/standard/sha256sums.txt), optionally cut to a byte prefix
with its own SHA-256: the whole compressed stream that is read is hashed as it is read, and a
mismatch fails the run after the fact (`HashingReader.verify`), so nothing built from an
unverified input is kept.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import zstandard

from endgame_pool.common import LICHESS_URL

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

_NAME = re.compile(r"lichess_db_standard_rated_(\d{4}-\d{2})\.pgn\.zst")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_USER_AGENT = "chess-trainer endgame pool builder (scripts/build_endgame_pool.py)"
_CHUNK = 1 << 20


class InputError(Exception):
    """A malformed inputs file, a missing input, or an input whose hash does not match."""


@dataclass(frozen=True, slots=True)
class MonthInput:
    name: str
    sha256: str
    prefix_bytes: int | None = None
    prefix_sha256: str | None = None

    @property
    def month(self) -> str:
        match = _NAME.fullmatch(self.name)
        assert match is not None  # checked by load_inputs
        return match[1]

    @property
    def read_sha256(self) -> str:
        """The digest of the bytes the pipeline reads: the prefix's, or the whole file's."""
        return self.prefix_sha256 if self.prefix_sha256 is not None else self.sha256

    def describe(self) -> dict[str, object]:
        """The input as recorded in the intermediate and the pool's `inputs` metadata."""
        out: dict[str, object] = {"name": self.name, "sha256": self.sha256}
        if self.prefix_bytes is not None:
            out["prefix_bytes"] = self.prefix_bytes
            out["prefix_sha256"] = self.prefix_sha256
        return out


def load_inputs(path: Path) -> tuple[MonthInput, ...]:
    """Parse `inputs.json`: `{"months": [{name, sha256[, prefix_bytes, prefix_sha256]}]}`."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        months = data["months"]
        result = []
        for item in months:
            name, sha = item["name"], item["sha256"]
            prefix, prefix_sha = item.get("prefix_bytes"), item.get("prefix_sha256")
            if not _NAME.fullmatch(name) or not _SHA256.fullmatch(sha):
                raise InputError(f"bad month entry: {item}")
            if (prefix is None) != (prefix_sha is None) or (
                prefix is not None
                and (not isinstance(prefix, int) or prefix < 1 or not _SHA256.fullmatch(prefix_sha))
            ):
                raise InputError(f"bad prefix in {name}: {item}")
            if set(item) - {"name", "sha256", "prefix_bytes", "prefix_sha256"}:
                raise InputError(f"unknown keys in {name}: {sorted(item)}")
            result.append(MonthInput(name, sha, prefix, prefix_sha))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise InputError(f"{path}: {exc}") from None
    if not result or len({m.month for m in result}) != len(result):
        raise InputError(f"{path}: needs at least one month, each at most once")
    return tuple(result)


class HashingReader(io.RawIOBase):
    """Reads at most `limit` bytes of `raw`, hashing them; `verify` checks the digest."""

    def __init__(self, raw: BinaryIO, limit: int | None, expected: str, label: str) -> None:
        self._raw = raw
        self._left = limit
        self._hash = hashlib.sha256()
        self._expected = expected
        self._label = label
        self.count = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: WriteableBuffer) -> int:
        view = memoryview(buffer).cast("B")
        size = len(view)
        if self._left is not None:
            size = min(size, self._left)
        if size == 0:
            return 0
        data = self._raw.read(size)
        n = len(data)
        view[:n] = data
        self._hash.update(data)
        self.count += n
        if self._left is not None:
            self._left -= n
        return n

    def drain(self) -> None:
        """Read (and hash) what is left, so `verify` covers the whole input."""
        while self.read(_CHUNK):
            pass

    def verify(self) -> None:
        digest = self._hash.hexdigest()
        if digest != self._expected:
            raise InputError(
                f"{self._label}: SHA-256 {digest} of {self.count:,} bytes, "
                f"expected {self._expected}"
            )


@contextmanager
def open_compressed(month: MonthInput, local_dir: Path | None) -> Iterator[HashingReader]:
    """The month's compressed bytes (its prefix, if pinned), from `local_dir` or streamed from
    database.lichess.org. The caller reads, then calls `drain()` and `verify()`."""
    if local_dir is not None:
        path = local_dir / month.name
        if not path.is_file():
            raise InputError(f"{path} not found")
        size = path.stat().st_size
        if month.prefix_bytes is not None and size < month.prefix_bytes:
            raise InputError(f"{path}: {size:,} bytes, shorter than the pinned prefix")
        with path.open("rb") as raw:
            yield HashingReader(raw, month.prefix_bytes, month.read_sha256, str(path))
        return
    request = urllib.request.Request(LICHESS_URL + month.name, headers={"User-Agent": _USER_AGENT})
    if month.prefix_bytes is not None:
        request.add_header("Range", f"bytes=0-{month.prefix_bytes - 1}")
    with urllib.request.urlopen(request, timeout=60) as response:
        yield HashingReader(response, month.prefix_bytes, month.read_sha256, request.full_url)


def decompressed_lines(compressed: BinaryIO) -> Iterator[str]:
    """Text lines of a (possibly truncated) zstd stream; a cut last line comes out as is."""
    reader = zstandard.ZstdDecompressor(max_window_size=1 << 31).stream_reader(
        compressed, read_across_frames=True, closefd=False
    )
    text = io.TextIOWrapper(reader, encoding="utf-8", errors="replace", newline="\n")
    yield from text
