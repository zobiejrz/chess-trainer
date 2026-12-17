"""Export: this device's save file. See SPEC.md §16.9 (and §16.5 for what it holds).

`build_save` reads the database in one read transaction (`EventStore.snapshot`), then the
settings, `openings.json` and the user's files; `export_to` encodes it, writes a hidden temporary
file beside the destination, reads that back with every check of §16.6 and moves it over the
destination. Pure core, Qt-free: the UI runs it in a worker thread with its own `EventStore`.
Every failure is a `Problem` in the result; a file left out does not stop the export.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import tempfile
import unicodedata
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from chess_trainer import __version__
from chess_trainer.clock import Clock
from chess_trainer.fileio import temp_prefix
from chess_trainer.openings.folders import FolderStore
from chess_trainer.savefile import format as fmt
from chess_trainer.savefile.format import (
    Device,
    EndgameAttemptRecord,
    EventRecord,
    FileEntry,
    FileKind,
    KnownSetRecord,
    Manifest,
    MistakeRecord,
    OpeningsDoc,
    PuzzleAttemptRecord,
    SaveFile,
    SaveFileError,
    SettingsDoc,
    TombstoneRecord,
)
from chess_trainer.savefile.problems import Problem, ProblemKind, problem
from chess_trainer.settings import SETTINGS_ENCODING, AppPaths, synced_settings
from chess_trainer.storage import EventStore, EventType, Snapshot
from chess_trainer.storage.db import SCHEMA_VERSION

_log = logging.getLogger(__name__)

DEFAULT_NAME = "Chess Trainer {device} {day}.wpsave"
"""The default file name (§16.9): the device's name and today's local date."""


@dataclass(frozen=True, slots=True)
class ExportResult:
    path: Path | None
    """The file written; `None` when nothing was written (see `problems`)."""
    size: int | None
    manifest: Manifest | None
    problems: tuple[Problem, ...] = ()

    @property
    def ok(self) -> bool:
        return self.path is not None


def default_name(device_name: str, today: date) -> str:
    """`Chess Trainer {device name} {YYYY-MM-DD}.wpsave`, each character not allowed in a
    portable name replaced by `_` (§16.9). `today` is the local date, not shifted by the
    rollover hour."""
    device = "".join("_" if c in fmt.NOT_PORTABLE_CHARACTERS else c for c in device_name)
    return DEFAULT_NAME.format(device=device, day=today.isoformat())


def folder_of(paths: AppPaths, kind: FileKind) -> Path:
    """The local folder of a kind of file a save carries (§16.5, §4.1)."""
    match kind:
        case FileKind.ANALYSIS:
            return paths.analysis_dir
        case FileKind.OPENING_ICON:
            return FolderStore(paths.openings_dir).icons_dir
        case FileKind.OPENING:
            return paths.openings_dir
        case FileKind.REPORT:
            return paths.player_eval_reports_dir
        case FileKind.SET:
            return paths.sets_dir


def openings_path(paths: AppPaths) -> Path:
    """`openings/openings.json` (§14.7)."""
    return FolderStore(paths.openings_dir).path


def write_atomically(path: Path, data: bytes) -> None:
    """`data` into `path`: a hidden temporary file in the same folder, then `os.replace`.
    Raises `OSError`; the temporary file never stays behind."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=temp_prefix(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- the database part ---------------------------------------------------------------------


@functools.lru_cache(maxsize=1024)
def _id(raw: bytes) -> uuid.UUID:
    """An origin or set id of a row: few distinct values, parsed once each."""
    return uuid.UUID(bytes=raw)


def _event_record(row: tuple[Any, ...]) -> EventRecord:
    """A `Snapshot.rows` row (`SNAPSHOT_ROW_COLUMNS`) as its record."""
    origin, seq, ord_, type_, ts_ms, offset, set_id, cycle, index, shown, ply, uci, ok, data = row
    return EventRecord(
        origin=_id(origin),
        origin_seq=seq,
        ord=ord_,
        type=EventType(type_),
        ts_ms=ts_ms,
        utc_offset_s=offset,
        set_id=_id(set_id),
        cycle=cycle,
        puzzle_index=index,
        shown_seq=shown,
        ply=ply,
        move_uci=uci,
        correct=None if ok is None else bool(ok),
        data=None if data is None else json.loads(data),
    )


def _records(
    snapshot: Snapshot,
) -> tuple[
    list[EventRecord],
    list[KnownSetRecord],
    list[TombstoneRecord],
    list[EndgameAttemptRecord],
    list[PuzzleAttemptRecord],
    list[MistakeRecord],
]:
    """The snapshot (taken with `rows`) as save-file records, in the file's orders (§16.5).
    Raises `RecordError` for a row the format rejects."""
    history = snapshot.history
    events = [_event_record(row) for row in snapshot.rows]
    known = [
        KnownSetRecord(k.set_id, k.digest, k.name, k.puzzle_count, k.first_seen_ms, k.lines_digest)
        for k in history.known_sets
    ]
    known.sort(key=lambda k: k.set_id.bytes)
    tombstones = [
        TombstoneRecord(
            t.origin, t.origin_seq, t.ord, fmt.TombstoneKind(t.kind.value), t.set_id, t.cycles
        )
        for t in history.tombstones
    ]
    attempts = [EndgameAttemptRecord(a) for a in history.endgame_attempts]
    puzzles = [PuzzleAttemptRecord(a) for a in history.puzzle_attempts]
    mistakes = [MistakeRecord(m) for m in history.mistakes]
    return events, known, tombstones, attempts, puzzles, mistakes


# --- settings, openings.json and files -----------------------------------------------------


def _settings(paths: AppPaths, problems: list[Problem]) -> SettingsDoc:
    """The synced settings (§16.5): `{}` for a missing file or one that is not an object."""
    path = paths.settings_file
    try:
        document = json.loads(path.read_text(encoding=SETTINGS_ENCODING))
    except FileNotFoundError:
        return SettingsDoc()
    except ValueError:  # not JSON (UnicodeDecodeError is a ValueError too): the defaults
        return SettingsDoc()
    except OSError as exc:
        problems.append(problem(ProblemKind.SETTINGS_LEFT_OUT, str(exc), path=path))
        return SettingsDoc()
    try:
        return SettingsDoc(synced_settings(document))
    except SaveFileError as exc:
        problems.append(problem(ProblemKind.SETTINGS_LEFT_OUT, exc.detail, path=path))
        return SettingsDoc()


def _openings(paths: AppPaths, problems: list[Problem]) -> OpeningsDoc | None:
    """`openings.json` with its modification time, when it exists and parses (§16.5)."""
    path = openings_path(paths)
    try:
        stat = path.stat()
        if stat.st_size > fmt.MAX_DOCUMENT_BYTES:
            raise ValueError(f"above {fmt.MAX_DOCUMENT_BYTES} bytes")
        document = json.loads(path.read_bytes().decode("utf-8"))
        return OpeningsDoc(max(0, stat.st_mtime_ns // 1_000_000), document)
    except FileNotFoundError:
        return None
    except SaveFileError as exc:
        problems.append(problem(ProblemKind.OPENINGS_LEFT_OUT, exc.detail, path=path))
    except (OSError, ValueError) as exc:
        problems.append(problem(ProblemKind.OPENINGS_LEFT_OUT, str(exc), path=path))
    return None


def _candidates(folder: Path, kind: FileKind) -> Iterator[tuple[str, Path]]:
    """`(NFC name, path)` of the regular files of `kind`'s form in `folder`, not dot files.
    Raises `OSError` when the folder exists but cannot be listed."""
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return
    for path in entries:
        name = unicodedata.normalize("NFC", path.name)
        if name.startswith(".") or not kind.matches(name):
            continue
        try:
            if not path.is_file():
                continue
        except OSError:
            pass  # cannot tell: reading it below reports why
        yield name, path


def user_files(paths: AppPaths) -> tuple[list[FileEntry], list[Problem]]:
    """The user's files of §16.5, each taken whether it loads or not, under its NFC name. Left
    out, each a problem: a file that cannot be read, is above 256 MiB, has a name that is not
    portable or the same name as another (the first by code point is kept) (§16.9)."""
    files: list[FileEntry] = []
    problems: list[Problem] = []

    def left_out(path: Path, detail: str) -> None:
        problems.append(problem(ProblemKind.FILE_LEFT_OUT, detail, path=path))

    for kind in FileKind:
        folder = folder_of(paths, kind)
        try:
            candidates = sorted(_candidates(folder, kind))
        except OSError as exc:
            problems.append(problem(ProblemKind.CANNOT_ACCESS, str(exc), path=folder))
            continue
        taken: dict[str, str] = {}
        for name, path in candidates:
            if reason := fmt.portable_name_problem(name):
                left_out(path, f"the name {reason}")
                continue
            key = fmt.same_name_key(name)
            if key in taken:
                left_out(path, f"the same name as {taken[key]!r}")
                continue
            taken[key] = name
            try:
                if path.stat().st_size > fmt.MAX_CONTENT_BYTES:
                    left_out(path, f"above {fmt.MAX_CONTENT_BYTES} bytes")
                    continue
                data = path.read_bytes()
            except OSError as exc:
                left_out(path, str(exc))
                continue
            try:
                files.append(FileEntry(kind, name, data))
            except SaveFileError as exc:  # grew above the limit since the stat
                left_out(path, exc.detail)
    return files, problems


# --- export --------------------------------------------------------------------------------


def build_save(
    store: EventStore,
    paths: AppPaths,
    *,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> tuple[SaveFile | None, list[Problem]]:
    """This device's save (§16.9): the database read consistently, then the settings,
    `openings.json` and the files. `None` (with a `NOT_WRITTEN` problem) when the database holds
    something a save file cannot represent."""
    now = (store.clock if clock is None else clock).now()
    snapshot = store.snapshot(rows=True)
    problems: list[Problem] = []
    try:
        events, known, tombstones, attempts, puzzles, mistakes = _records(snapshot)
    except SaveFileError as exc:
        return None, [problem(ProblemKind.NOT_WRITTEN, f"the database holds {exc}")]
    settings = _settings(paths, problems)
    openings = _openings(paths, problems)
    files, file_problems = user_files(paths)
    problems += file_problems
    try:
        save = SaveFile.build(
            app_version=app_version,
            created_ms=now.ts_ms,
            utc_offset_s=now.utc_offset_s,
            device=Device(snapshot.device_id, snapshot.device_name),
            schema_version=SCHEMA_VERSION,
            events=events,
            known_sets=known,
            tombstones=tombstones,
            endgame_attempts=attempts,
            puzzle_attempts=puzzles,
            mistakes=mistakes,
            settings=settings,
            openings=openings,
            files=files,
        )
    except SaveFileError as exc:
        return None, [*problems, problem(ProblemKind.NOT_WRITTEN, str(exc))]
    return save, problems


def export_to(
    destination: Path,
    store: EventStore,
    paths: AppPaths,
    *,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> ExportResult:
    """Write this device's save file to `destination` (§16.9): a hidden temporary file in its
    folder, read back by §16.6, then moved over it. On failure the destination is left as it
    was and the temporary file deleted."""
    save, problems = build_save(store, paths, clock=clock, app_version=app_version)
    if save is None:
        return ExportResult(None, None, None, tuple(problems))
    try:
        data = fmt.encode(save)
    except SaveFileError as exc:  # it would need ZIP64, or records out of order
        problems.append(problem(ProblemKind.NOT_WRITTEN, str(exc), path=destination))
        return ExportResult(None, None, None, tuple(problems))
    manifest, events = save.manifest, len(save.events)
    del save  # its records and their encoded contents are not needed while the file reads back
    try:
        fd, name = tempfile.mkstemp(
            dir=destination.parent, prefix=temp_prefix(destination), suffix=".tmp"
        )
    except OSError as exc:
        problems.append(problem(ProblemKind.CANNOT_ACCESS, str(exc), path=destination))
        return ExportResult(None, None, None, tuple(problems))
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        fmt.verify(tmp)
        os.replace(tmp, destination)
    except SaveFileError as exc:
        detail = f"the file written does not read back: {exc}"
        problems.append(problem(ProblemKind.NOT_WRITTEN, detail, path=destination))
        return ExportResult(None, None, None, tuple(problems))
    except OSError as exc:
        problems.append(problem(ProblemKind.CANNOT_ACCESS, str(exc), path=destination))
        return ExportResult(None, None, None, tuple(problems))
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)  # gone once moved
    _log.info("exported %s (%d bytes, %d events)", destination, len(data), events)
    return ExportResult(destination, len(data), manifest, tuple(problems))
