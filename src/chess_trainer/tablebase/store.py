"""The user's copy of the tablebases, and its one-time download. See SPEC.md §12.10.

This is the only module of the app that touches the network, and only when the user asks for
the download. Files come from the Lichess tablebase server, one at a time, resuming `.part`
files; every file is checked against the manifest's size and SHA-256 before it appears under
its final name, so a directory whose files all have the right size is complete.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from chess_trainer import APP_ID, __version__
from chess_trainer.tablebase.manifest import TableFile, load_bundled_manifest
from chess_trainer.tablebase.service import TablebaseService

type Hasher = hashlib._Hash

HOST = "tablebase.lichess.ovh"
BASE_URL = f"https://{HOST}/tables/standard"
DIRECTORIES = {".rtbw": "3-4-5-wdl", ".rtbz": "3-4-5-dtz"}
_CHUNK = 1 << 20
_TIMEOUT_S = 30
_SPACE_MARGIN = 64 << 20


class DownloadError(Exception):
    """The download failed; the message names the file and the reason (not translated)."""


class NotEnoughSpace(DownloadError):
    def __init__(self, needed: int, free: int) -> None:
        super().__init__(f"{needed} bytes needed, {free} free")
        self.needed = needed
        self.free = free


class DownloadCancelled(Exception):
    """The user cancelled (a download, or a check); partial files are kept so that the next
    run resumes."""


@dataclass(frozen=True, slots=True)
class Progress:
    done: int
    """Bytes of the whole set that are in place."""
    total: int
    name: str
    """The file being fetched."""
    number: int
    """1-based position of that file among the files still to fetch."""
    count: int


class TablebaseStore:
    """The directory holding the tables, and what is missing from it."""

    def __init__(
        self,
        directory: Path,
        files: Sequence[TableFile] | None = None,
        *,
        base_url: str = BASE_URL,
    ) -> None:
        self.directory = directory
        self.files = tuple(files) if files is not None else load_bundled_manifest()
        self.base_url = base_url

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    def missing_files(self) -> list[TableFile]:
        """Files that are absent or of the wrong size (an interrupted copy)."""
        missing = []
        for f in self.files:
            try:
                ok = (self.directory / f.name).stat().st_size == f.size
            except OSError:
                ok = False
            if not ok:
                missing.append(f)
        return missing

    def is_complete(self) -> bool:
        return not self.missing_files()

    def damaged_files(
        self,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> list[TableFile]:
        """Files whose SHA-256 differs from the manifest, or that cannot be read; absent files
        and files of the wrong size are `missing_files`, not damaged. Reports (bytes hashed,
        bytes to hash); raises `DownloadCancelled` at the next chunk once `cancel` is set. Safe
        to run in a worker thread."""
        missing = set(self.missing_files())
        present = [f for f in self.files if f not in missing]
        total = sum(f.size for f in present)
        done = 0
        damaged = []
        for f in present:
            digest = hashlib.sha256()
            try:
                with (self.directory / f.name).open("rb") as handle:
                    while chunk := handle.read(_CHUNK):
                        if cancel is not None and cancel.is_set():
                            raise DownloadCancelled
                        digest.update(chunk)
                        if progress is not None:
                            progress(done + handle.tell(), total)
            except OSError:
                damaged.append(f)
            else:
                if digest.hexdigest() != f.sha256:
                    damaged.append(f)
            done += f.size
        return damaged

    def remove(self, files: Sequence[TableFile]) -> None:
        """Delete `files` (damaged ones) so that `download()` fetches them again."""
        for f in files:
            (self.directory / f.name).unlink(missing_ok=True)

    def open_service(self) -> TablebaseService:
        """A service on the downloaded tables, checked against this manifest; they must all be
        there."""
        if not self.is_complete():
            raise FileNotFoundError(f"the tablebases in {self.directory} are incomplete")
        return TablebaseService(self.directory, self.files)

    # --- download -------------------------------------------------------------------------

    def url_for(self, name: str) -> str:
        return f"{self.base_url}/{DIRECTORIES[Path(name).suffix]}/{name}"

    def download(
        self,
        progress: Callable[[Progress], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        """Fetch every missing file. Raises `DownloadError` (also `NotEnoughSpace`) or
        `DownloadCancelled`; call again to resume. Safe to run in a worker thread."""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DownloadError(f"cannot create {self.directory}: {exc}") from exc
        missing = self.missing_files()
        have = self.total_bytes - sum(f.size for f in missing)
        partial = sum(self._part(f).stat().st_size for f in missing if self._part(f).exists())
        needed = sum(f.size for f in missing) - partial
        free = shutil.disk_usage(self.directory).free
        if needed > 0 and free < needed + _SPACE_MARGIN:
            raise NotEnoughSpace(needed + _SPACE_MARGIN, free)
        done = have
        for number, f in enumerate(missing, 1):

            def report(
                fetched: int, f: TableFile = f, number: int = number, base: int = done
            ) -> None:
                if progress is not None:
                    progress(
                        Progress(base + fetched, self.total_bytes, f.name, number, len(missing))
                    )

            self._fetch(f, report, cancel)
            done += f.size

    def _part(self, f: TableFile) -> Path:
        return self.directory / f"{f.name}.part"

    def _fetch(
        self, f: TableFile, report: Callable[[int], None], cancel: threading.Event | None
    ) -> None:
        part, target = self._part(f), self.directory / f.name
        digest = hashlib.sha256()
        offset = 0
        if part.exists():
            if part.stat().st_size > f.size:
                part.unlink()
            else:
                with part.open("rb") as handle:
                    while chunk := handle.read(_CHUNK):
                        digest.update(chunk)
                offset = part.stat().st_size
        report(offset)
        if offset < f.size:
            offset, digest = self._stream(f, part, digest, offset, report, cancel)
        if offset != f.size:
            raise DownloadError(f"{f.name}: the download ended early; try again to resume")
        if digest.hexdigest() != f.sha256:
            part.unlink(missing_ok=True)
            raise DownloadError(f"{f.name}: the file is corrupt (checksum mismatch); try again")
        os.replace(part, target)

    def _stream(
        self,
        f: TableFile,
        part: Path,
        digest: Hasher,
        offset: int,
        report: Callable[[int], None],
        cancel: threading.Event | None,
    ) -> tuple[int, Hasher]:
        """Append the rest of the file to `part`; returns the new size and the running hash."""
        import http.client  # the network only when downloading (not when the app starts)
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            self.url_for(f.name), headers={"User-Agent": f"{APP_ID}/{__version__}"}
        )
        if offset:
            request.add_header("Range", f"bytes={offset}-")
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
                if offset and response.status != 206:  # the server ignored Range: start over
                    offset, digest = 0, hashlib.sha256()
                with part.open("ab" if offset else "wb") as handle:
                    while chunk := response.read(_CHUNK):
                        if cancel is not None and cancel.is_set():
                            raise DownloadCancelled
                        handle.write(chunk)
                        digest.update(chunk)
                        offset += len(chunk)
                        report(offset)
        except urllib.error.HTTPError as exc:
            raise DownloadError(f"{f.name}: the server answered {exc.code}") from exc
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            raise DownloadError(f"{f.name}: {getattr(exc, 'reason', exc)}") from exc
        return offset, digest
