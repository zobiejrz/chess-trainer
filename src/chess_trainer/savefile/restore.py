"""Restore and undo: this device's data replaced by a save file's. See SPEC.md §16.10 (the
restore preview), §16.11 and §16.13.

`preview_restore` reads the file in full (§16.6) and plans the restore against a snapshot of
this device without changing anything; `restore_from` plans again and applies the plan in the
order of §16.11: the automatic backup, the files, one database transaction
(`EventStore.replace_history`), the settings. `preview_undo` and `undo` do the same with the
newest automatic backup (§16.13).
Stopping the solving view before, and rereading everything after, are the UI's (steps 1 and 6).
Every failure is a `Problem` in the result, never an exception; one after the backup is marked
`after_backup`: "Undo last restore or merge" brings back the state before it.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from chess_trainer import __version__
from chess_trainer.clock import Clock, Instant
from chess_trainer.openings.folders import openings_from_json
from chess_trainer.openings.library import read_bundled_openings
from chess_trainer.savefile import format as fmt
from chess_trainer.savefile.backups import Backup, BackupKind, undo_target, write_backup
from chess_trainer.savefile.export import folder_of, openings_path, write_atomically
from chess_trainer.savefile.format import (
    EventRecord,
    FileKind,
    Manifest,
    OpeningsDoc,
    SaveFile,
    SaveFileError,
    TombstoneRecord,
)
from chess_trainer.savefile.problems import Problem, ProblemKind, problem, read_problem
from chess_trainer.setfile import Puzzle, content_digest, decode_payload, decompress, lines_digest
from chess_trainer.settings import SETTINGS_ENCODING, AppPaths, with_device_local
from chess_trainer.storage import (
    EndgameAttempt,
    Event,
    EventStore,
    EventType,
    History,
    KnownSet,
    LogEntry,
    Mistake,
    PuzzleAttempt,
    Snapshot,
    Tombstone,
    TombstoneKind,
    tombstones,
)
from chess_trainer.storage.library import read_bundled_sets

_log = logging.getLogger(__name__)


# --- results -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tally:
    events: int = 0
    solved: int = 0
    """`puzzle_solved` events."""


@dataclass(frozen=True, slots=True)
class SetPreview:
    """One set with events in the file or here (§16.10)."""

    set_id: uuid.UUID
    name: str
    """From the file's known sets, else this computer's."""
    in_file: Tally
    here: Tally
    missing: int
    """This computer's events of the set that the file lacks: the restore removes them (they
    stay in the automatic backup)."""


class FileAction(StrEnum):
    ADD = "add"
    REPLACE = "replace"
    SAME = "same"
    """Here already with the same bytes: nothing is written."""


@dataclass(frozen=True, slots=True)
class FileChange:
    kind: FileKind
    path: Path
    """The local file written: the local spelling of the name when it replaces one (§16.4)."""
    action: FileAction


class OpeningsAction(StrEnum):
    """What happens to `openings/openings.json` (§16.11 step 3)."""

    NONE = "none"
    """The file has no `openings.json`: the local one is kept."""
    WRITE = "write"
    """Written from the file's document, with its modification time."""
    KEEP_INVALID = "keep_invalid"
    """The file's document is not valid (§14.7): the local one is kept (reported)."""
    KEEP_NOT_LOADED = "keep_not_loaded"
    """The local file is not loaded (§14.7), so it is never overwritten (reported)."""


@dataclass(frozen=True, slots=True)
class AttemptsPreview:
    """The endgame (or puzzle) attempts, or the mistake rows, in the file and on this computer
    (§16.10)."""

    in_file: int = 0
    here: int = 0
    missing: int = 0
    """This computer's attempts whose identity the file lacks: the restore removes them."""


@dataclass(frozen=True, slots=True)
class RestorePreview:
    """A restore (or undo) planned without changing anything (§16.10). With a `refusal` it
    cannot go ahead and the rest is empty."""

    path: Path
    refusal: Problem | None = None
    manifest: Manifest | None = None
    this_device: bool = False
    """The file was written by this device (its id is this device's)."""
    sets: tuple[SetPreview, ...] = ()
    """By name (case-folded), then set id."""
    files: tuple[FileChange, ...] = ()
    """By folder, then name."""
    openings: OpeningsAction = OpeningsAction.NONE
    missing: int = 0
    """"This computer has *n* events that are not in the file": this database's events (of any
    origin) whose `(origin, origin_seq)` the file lacks; the restore removes them."""
    left_out: int = 0
    """The file's events covered by its own tombstones, which are not restored (§16.3; a valid
    file has none)."""
    notes: tuple[Problem, ...] = ()
    """What the restore will report and go on: `openings.json` left as it is."""
    undo_of: Backup | None = None
    """For an undo: the automatic backup it restores."""
    attempts: AttemptsPreview = field(default_factory=AttemptsPreview)
    """The endgame attempts in the file, here and removed (none in a format-1 file)."""
    puzzle_attempts: AttemptsPreview = field(default_factory=AttemptsPreview)
    """The puzzle attempts in the file, here and removed (none before format 3)."""
    mistakes: AttemptsPreview = field(default_factory=AttemptsPreview)
    """The mistake rows in the file, here and removed (none before format 4)."""

    @property
    def ok(self) -> bool:
        return self.refusal is None


@dataclass(frozen=True, slots=True)
class RestoreResult:
    preview: RestorePreview
    restored: bool
    """Every step was done (`problems` may still list what was left as it was)."""
    backup: Path | None = None
    """The automatic backup written before anything changed."""
    problems: tuple[Problem, ...] = ()

    @property
    def failed_after_backup(self) -> bool:
        """It stopped part-way: Undo brings back the state before it (§16.11)."""
        return not self.restored and self.backup is not None


# --- refusals ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Bundled:
    digest: bytes
    puzzles: tuple[Puzzle, ...]
    append: bool
    """An opening: a version with lines appended is the same set (§3.7, §14.2)."""

    def keeps(self, known: fmt.KnownSetRecord) -> bool:
        """Does this app's copy keep that version's lines (§3.7), so the scan accepts it?"""
        if known.lines_digest is None:
            return False
        count = len(self.puzzles)
        if count != known.puzzle_count and not (self.append and count > known.puzzle_count):
            return False
        return lines_digest(self.puzzles[: known.puzzle_count]) == known.lines_digest


@functools.cache
def _bundled_sets() -> Mapping[uuid.UUID, _Bundled]:
    """This app's bundled sets and openings by set id (decoded once)."""
    found: dict[uuid.UUID, _Bundled] = {}
    for append, files in ((False, read_bundled_sets()), (True, read_bundled_openings())):
        for data in files:
            payload = decompress(data)
            pset = decode_payload(payload)
            found[pset.set_id] = _Bundled(content_digest(payload), pset.puzzles, append)
    return found


def _newer_bundled_set(save: SaveFile, snapshot: Snapshot) -> str | None:
    """Why the file records a bundled set or opening in a version this app's copy does not
    keep (§16.11 *newer bundled set*), or `None`."""
    here = {k.set_id: k.digest for k in snapshot.history.known_sets}
    for known in save.known_sets:
        if here.get(known.set_id) == known.digest:
            continue  # this app accepted that version already
        bundled = _bundled_sets().get(known.set_id)
        if bundled is not None and bundled.digest != known.digest and not bundled.keeps(known):
            return f"the file has a newer version of the bundled set {known.name!r}"
    return None


def _canonical(data: Mapping[str, object] | None) -> bytes | None:
    try:
        return None if data is None else fmt.canonical_json(data)
    except SaveFileError:
        return repr(data).encode()


def _file_event(r: EventRecord) -> tuple[object, ...]:
    return (
        "event",
        r.ord,
        r.type.value,
        r.ts_ms,
        r.utc_offset_s,
        r.set_id,
        r.cycle,
        r.puzzle_index,
        r.shown_seq,
        r.ply,
        r.move_uci,
        r.correct,
        _canonical(r.data),
    )


def _local_event(entry: LogEntry) -> tuple[object, ...]:
    e = entry.event
    return (
        "event",
        e.ord,
        e.type.value,
        e.at.ts_ms,
        e.at.utc_offset_s,
        e.set_id,
        e.cycle,
        e.puzzle_index,
        entry.shown_seq,
        e.ply,
        e.move_uci,
        e.correct,
        _canonical(e.data),
    )


def _file_tombstone(t: TombstoneRecord) -> tuple[object, ...]:
    return ("tombstone", t.ord, t.kind.value, t.set_id, t.cycles)


def _local_tombstone(t: Tombstone) -> tuple[object, ...]:
    return ("tombstone", t.ord, t.kind.value, t.set_id, t.cycles)


def _file_attempt(r: fmt.EndgameAttemptRecord) -> tuple[object, ...]:
    return _attempt_content(r.attempt)


def _attempt_content(a: EndgameAttempt) -> tuple[object, ...]:
    """Every column of an endgame attempt but its identity (§16.11 *copied data*)."""
    return (
        "attempt",
        a.ord,
        a.ts_ms,
        a.utc_offset_s,
        a.position_id,
        a.target,
        a.orientation,
        a.seed,
        a.mode,
        a.rated,
        a.outcome,
        a.reason,
        a.position_rating,
        a.user_rating,
        a.user_moves,
        a.duration_ms,
        a.threshold,
    )


def _file_puzzle(r: fmt.PuzzleAttemptRecord) -> tuple[object, ...]:
    return _puzzle_content(r.attempt)


def _puzzle_content(a: PuzzleAttempt) -> tuple[object, ...]:
    """Every column of a puzzle attempt but its identity (§16.11 *copied data*)."""
    return (
        "puzzle",
        a.ord,
        a.ts_ms,
        a.utc_offset_s,
        a.pool_id,
        a.puzzle_index,
        a.mode,
        a.rated,
        a.outcome,
        a.reason,
        a.puzzle_rating,
        a.user_rating,
        a.duration_ms,
    )


def _file_mistake(r: fmt.MistakeRecord) -> tuple[object, ...]:
    return _mistake_content(r.mistake)


def _mistake_content(m: Mistake) -> tuple[object, ...]:
    """Every column of a mistake row but its identity (§16.11 *copied data*)."""
    return ("mistake", m.ord, m.ts_ms, m.utc_offset_s, m.kind, m.set_id, m.puzzle_index, m.mode)


def _copied_data(save: SaveFile, snapshot: Snapshot) -> str | None:
    """Why the file comes from a copy of this device's database (§16.11 *copied data*): an
    own-origin record (event, endgame or puzzle attempt, mistake row or tombstone) at or beyond
    `next_seq`, or a local identity with other content. Content is compared only for the
    identities held here. Identities are keyed by `UUID.int`, hashed in C."""
    own = snapshot.device_id.int
    identities = [(e.origin.int, e.origin_seq) for e in save.events]
    identities += [(t.origin.int, t.origin_seq) for t in save.tombstones]
    identities += [(a.origin.int, a.origin_seq) for a in save.endgame_attempts]
    identities += [(a.origin.int, a.origin_seq) for a in save.puzzle_attempts]
    identities += [(m.origin.int, m.origin_seq) for m in save.mistakes]
    for origin, seq in identities:
        if origin == own and seq >= snapshot.next_seq:
            return (
                f"the file has this device's record {seq}, but this device has numbered only "
                f"up to {snapshot.next_seq - 1}"
            )
    local: dict[tuple[int, int], Callable[[], tuple[object, ...]]] = {}
    for entry in snapshot.history.events:
        e = entry.event
        local[e.origin.int, e.origin_seq] = functools.partial(_local_event, entry)
    for t in snapshot.history.tombstones:
        local[t.origin.int, t.origin_seq] = functools.partial(_local_tombstone, t)
    for a in snapshot.history.endgame_attempts:
        local[a.origin.int, a.origin_seq] = functools.partial(_attempt_content, a)
    for p in snapshot.history.puzzle_attempts:
        local[p.origin.int, p.origin_seq] = functools.partial(_puzzle_content, p)
    for m in snapshot.history.mistakes:
        local[m.origin.int, m.origin_seq] = functools.partial(_mistake_content, m)
    if not local:
        return None
    return (
        _differing(save.events, _file_event, local)
        or _differing(save.tombstones, _file_tombstone, local)
        or _differing(save.endgame_attempts, _file_attempt, local)
        or _differing(save.puzzle_attempts, _file_puzzle, local)
        or _differing(save.mistakes, _file_mistake, local)
    )


class _Identified(Protocol):
    @property
    def origin(self) -> uuid.UUID: ...
    @property
    def origin_seq(self) -> int: ...


def _differing[R: _Identified](
    records: Iterable[R],
    content: Callable[[R], tuple[object, ...]],
    local: Mapping[tuple[int, int], Callable[[], tuple[object, ...]]],
) -> str | None:
    """The first of the file's `records` whose identity is held here with other content."""
    for r in records:
        found = local.get((r.origin.int, r.origin_seq))
        if found is not None and found() != content(r):
            return f"record {r.origin.hex} {r.origin_seq} differs from this device's"
    return None


# --- the plan ------------------------------------------------------------------------------


def _event(r: EventRecord) -> Event:
    return Event(
        id=0,
        type=r.type,
        at=Instant(r.ts_ms, r.utc_offset_s),
        set_id=r.set_id,
        cycle=r.cycle,
        puzzle_index=r.puzzle_index,
        ply=r.ply,
        move_uci=r.move_uci,
        correct=r.correct,
        data=r.data,
        origin=r.origin,
        origin_seq=r.origin_seq,
        ord=r.ord,
    )


def _history(save: SaveFile, covered: set[tuple[uuid.UUID, int]]) -> History:
    """The file's database part as `replace_history` (and `merge_history`) take it, without
    covered events; its attempts and mistake rows as they are (§16.11 step 4)."""
    events = save.events
    if covered:
        events = tuple(e for e in events if (e.origin, e.origin_seq) not in covered)
    return History(
        events=tuple(LogEntry(_event(e), e.shown_seq) for e in events),
        known_sets=tuple(
            KnownSet(k.set_id, k.digest, k.name, k.puzzle_count, k.first_seen_ms, k.lines_digest)
            for k in save.known_sets
        ),
        tombstones=tuple(
            Tombstone(
                t.origin, t.origin_seq, t.ord, TombstoneKind(t.kind.value), t.set_id, t.cycles
            )
            for t in save.tombstones
        ),
        endgame_attempts=tuple(r.attempt for r in save.endgame_attempts),
        puzzle_attempts=tuple(r.attempt for r in save.puzzle_attempts),
        mistakes=tuple(r.mistake for r in save.mistakes),
    )


def _sets(save: SaveFile, snapshot: Snapshot) -> tuple[tuple[SetPreview, ...], int]:
    """Per set, the file's and this computer's events and solves and what the restore removes;
    and how many events it removes in all."""
    in_file = {s: Tally(c.events, c.solved) for s, c in save.manifest.sets.items()}
    local = snapshot.history.events
    # keyed by `UUID.int` (hashed in C); the file's identities only when there is a local event
    identities = {(e.origin.int, e.origin_seq) for e in save.events} if local else set()
    counted: dict[int, tuple[uuid.UUID, list[int]]] = {}
    for entry in local:
        e = entry.event
        found = counted.get(e.set_id.int)
        if found is None:
            found = counted[e.set_id.int] = (e.set_id, [0, 0, 0])
        counts = found[1]
        counts[0] += 1
        counts[1] += e.type is EventType.PUZZLE_SOLVED
        counts[2] += (e.origin.int, e.origin_seq) not in identities
    here = dict(counted.values())
    names = {k.set_id: k.name for k in snapshot.history.known_sets}
    names |= {k.set_id: k.name for k in save.known_sets}
    sets = [
        SetPreview(
            set_id,
            names.get(set_id, set_id.hex),
            in_file.get(set_id, Tally()),
            Tally(*here[set_id][:2]) if set_id in here else Tally(),
            here[set_id][2] if set_id in here else 0,
        )
        for set_id in in_file.keys() | here.keys()
    ]
    sets.sort(key=lambda s: (s.name.casefold(), s.set_id.hex))
    return tuple(sets), sum(s.missing for s in sets)


def _attempts(save: SaveFile, snapshot: Snapshot) -> AttemptsPreview:
    """The endgame attempts in the file and here, and those here the restore removes."""
    in_file = {r.attempt.identity for r in save.endgame_attempts}
    here = snapshot.history.endgame_attempts
    return AttemptsPreview(len(in_file), len(here), sum(a.identity not in in_file for a in here))


def _puzzle_attempts(save: SaveFile, snapshot: Snapshot) -> AttemptsPreview:
    """The puzzle attempts in the file and here, and those here the restore removes."""
    in_file = {r.attempt.identity for r in save.puzzle_attempts}
    here = snapshot.history.puzzle_attempts
    return AttemptsPreview(len(in_file), len(here), sum(a.identity not in in_file for a in here))


def _mistakes(save: SaveFile, snapshot: Snapshot) -> AttemptsPreview:
    """The mistake rows in the file and here, and those here the restore removes."""
    in_file = {r.mistake.identity for r in save.mistakes}
    here = snapshot.history.mistakes
    return AttemptsPreview(len(in_file), len(here), sum(m.identity not in in_file for m in here))


def _listing(folder: Path) -> dict[str, str]:
    """The names in `folder` by `same_name_key`, the first by code point for each; raises
    `OSError` when it exists but cannot be listed."""
    try:
        names = sorted(path.name for path in folder.iterdir())
    except FileNotFoundError:
        return {}
    found: dict[str, str] = {}
    for name in names:
        found.setdefault(fmt.same_name_key(name), name)
    return found


def _same_bytes(path: Path, data: bytes) -> bool:
    try:
        return path.stat().st_size == len(data) and path.read_bytes() == data
    except OSError:
        return False


def _files(
    save: SaveFile, paths: AppPaths
) -> tuple[tuple[FileChange, ...], tuple[tuple[Path, bytes], ...]]:
    """Each `files/` member's local file: added, or replacing the local file of the same name
    (its spelling kept); and what to write. Raises `OSError` for a folder it cannot list."""
    listings: dict[FileKind, dict[str, str]] = {}
    changes: list[FileChange] = []
    writes: list[tuple[Path, bytes]] = []
    for entry in save.files:
        folder = folder_of(paths, entry.kind)
        if entry.kind not in listings:
            listings[entry.kind] = _listing(folder)
        local = listings[entry.kind].get(fmt.same_name_key(entry.name))
        if local is None:
            change = FileChange(entry.kind, folder / entry.name, FileAction.ADD)
        elif _same_bytes(folder / local, entry.data):
            change = FileChange(entry.kind, folder / local, FileAction.SAME)
        else:
            change = FileChange(entry.kind, folder / local, FileAction.REPLACE)
        changes.append(change)
        if change.action is not FileAction.SAME:
            writes.append((change.path, entry.data))
    return tuple(changes), tuple(writes)


def _openings(save: SaveFile, paths: AppPaths) -> tuple[OpeningsAction, Problem | None]:
    """Whether the file's `openings.json` is written (§16.11 step 3), and the note if not."""
    if save.openings is None:
        return OpeningsAction.NONE, None
    local = openings_path(paths)
    try:
        openings_from_json(save.openings.document)
    except ValueError as exc:
        detail = f"the save file's openings.json is not valid: {exc}"
        return OpeningsAction.KEEP_INVALID, Problem(ProblemKind.OPENINGS_KEPT, detail, path=local)
    try:
        openings_from_json(json.loads(local.read_bytes().decode("utf-8")))
    except FileNotFoundError:
        return OpeningsAction.WRITE, None
    except (OSError, ValueError) as exc:
        detail = f"this computer's openings.json is not loaded, so it is kept: {exc}"
        problem_ = Problem(ProblemKind.OPENINGS_KEPT, detail, path=local)
        return OpeningsAction.KEEP_NOT_LOADED, problem_
    return OpeningsAction.WRITE, None


@dataclass(frozen=True, slots=True)
class _Plan:
    preview: RestorePreview
    history: History
    writes: tuple[tuple[Path, bytes], ...]
    openings: OpeningsDoc | None
    """To write; `None` keeps the local `openings.json`."""
    settings: Mapping[str, object]
    """The file's synced settings."""


def _plan(path: Path, store: EventStore, paths: AppPaths, undo_of: Backup | None) -> _Plan:
    """Read the file and plan its restore; a refusal is a plan whose preview has one."""
    try:
        save = fmt.read(path)
    except (SaveFileError, OSError) as exc:
        return _refused(RestorePreview(path, read_problem(path, exc), undo_of=undo_of))
    snapshot = store.snapshot()
    manifest = save.manifest
    this_device = manifest.device.id == snapshot.device_id

    def refused(refusal: Problem) -> _Plan:
        return _refused(RestorePreview(path, refusal, manifest, this_device, undo_of=undo_of))

    if (detail := _newer_bundled_set(save, snapshot)) is not None:
        kind = ProblemKind.NEWER_VERSION
        return refused(problem(kind, detail, path=path, app_version=manifest.app_version))
    if (detail := _copied_data(save, snapshot)) is not None:
        return refused(problem(ProblemKind.COPIED_DATA, detail, path=path))
    try:
        files, writes = _files(save, paths)
    except OSError as exc:
        where = None if exc.filename is None else Path(os.fsdecode(exc.filename))
        return refused(problem(ProblemKind.CANNOT_ACCESS, str(exc), path=where))
    covered = tombstones.covered(save.events, save.tombstones)
    sets, missing = _sets(save, snapshot)
    openings, note = _openings(save, paths)
    preview = RestorePreview(
        path,
        None,
        manifest,
        this_device,
        sets,
        tuple(sorted(files, key=lambda f: (f.kind.folder, f.path.name))),
        openings,
        missing,
        len(covered),
        () if note is None else (note,),
        undo_of,
        _attempts(save, snapshot),
        _puzzle_attempts(save, snapshot),
        _mistakes(save, snapshot),
    )
    return _Plan(
        preview,
        _history(save, covered),
        writes,
        save.openings if openings is OpeningsAction.WRITE else None,
        save.settings.values,
    )


def _refused(preview: RestorePreview) -> _Plan:
    return _Plan(preview, History(), (), None, {})


# --- applying ------------------------------------------------------------------------------


def _write_openings(paths: AppPaths, doc: OpeningsDoc) -> None:
    """`openings.json` from the document (as `FolderStore` writes it), then given the save's
    modification time (§16.11 step 3)."""
    path = openings_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc.document, indent=2, ensure_ascii=False) + "\n"
    write_atomically(path, text.encode("utf-8"))
    ns = doc.modified_ms * 1_000_000
    os.utime(path, ns=(ns, ns))


def _write_settings(paths: AppPaths, synced: Mapping[str, object]) -> None:
    """The file's synced settings with this device's device-local ones, written atomically
    (§16.11 step 5). Raises `OSError`, or `ValueError` for a local file it cannot keep."""
    path = paths.settings_file
    try:
        local: object = json.loads(path.read_text(encoding=SETTINGS_ENCODING))
    except FileNotFoundError:
        local = {}
    except ValueError:  # not JSON: it has no device-local settings to keep
        local = {}
    text = json.dumps(with_device_local(synced, local), indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, text.encode("utf-8"))


def _apply(
    plan: _Plan,
    kind: BackupKind,
    store: EventStore,
    paths: AppPaths,
    clock: Clock | None,
    app_version: str,
) -> RestoreResult:
    """Steps 2 to 5 of §16.11, stopping at the first failure."""
    preview = plan.preview
    backup = write_backup(kind, store, paths, clock=clock, app_version=app_version)
    if backup.path is None:
        return RestoreResult(preview, False, None, backup.problems)
    problems = list(backup.problems)
    for note in preview.notes:
        _log.warning("restore of %s: %s", preview.path, note.detail)
        problems.append(note)

    steps: list[tuple[Path | None, functools.partial[None]]] = [
        (path, functools.partial(_write_file, path, data)) for path, data in plan.writes
    ]
    if plan.openings is not None:
        steps.append(
            (openings_path(paths), functools.partial(_write_openings, paths, plan.openings))
        )
    steps.append((None, functools.partial(store.replace_history, plan.history)))
    steps.append((paths.settings_file, functools.partial(_write_settings, paths, plan.settings)))
    for where, step in steps:
        try:
            step()
        except Exception as exc:
            if isinstance(exc, OSError):
                kind_, detail = ProblemKind.CANNOT_ACCESS, str(exc)
            else:
                _log.exception("restore of %s failed", preview.path)
                kind_, detail = ProblemKind.FAILED, f"{type(exc).__name__}: {exc}"
            problems.append(problem(kind_, detail, path=where, after_backup=True))
            return RestoreResult(preview, False, backup.path, tuple(problems))
    _log.info("restored %s (backup %s)", preview.path, backup.path)
    return RestoreResult(preview, True, backup.path, tuple(problems))


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, data)


def _failed(path: Path, exc: Exception, undo_of: Backup | None = None) -> RestorePreview:
    _log.exception("cannot plan the restore of %s", path)
    detail = f"{type(exc).__name__}: {exc}"
    return RestorePreview(path, Problem(ProblemKind.FAILED, detail, path=path), undo_of=undo_of)


# --- the operations ------------------------------------------------------------------------


def preview_restore(path: Path, store: EventStore, paths: AppPaths) -> RestorePreview:
    """What restoring the save file at `path` would do, or why it is refused (§16.10, §16.11).
    Changes nothing."""
    try:
        return _plan(path, store, paths, None).preview
    except Exception as exc:
        return _failed(path, exc)


def restore_from(
    path: Path,
    store: EventStore,
    paths: AppPaths,
    *,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> RestoreResult:
    """Replace this device's data with the save file at `path` (§16.11), after the automatic
    backup `before-restore-{stamp}.wpsave`. The file is read and planned again, so a refusal
    holds whatever the preview said."""
    return _run(path, None, BackupKind.RESTORE, store, paths, clock, app_version)


def preview_undo(store: EventStore, paths: AppPaths) -> RestorePreview:
    """What "Undo last restore or merge" would do (§16.13): the restore of the newest automatic
    backup, while that is a `before-restore` or `before-merge` one."""
    target = undo_target(paths.backups_dir)
    if target is None:
        return _nothing_to_undo(paths)
    try:
        return _plan(target.path, store, paths, target).preview
    except Exception as exc:
        return _failed(target.path, exc, target)


def undo(
    store: EventStore,
    paths: AppPaths,
    *,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> RestoreResult:
    """Restore the newest automatic backup (§16.13) after the backup
    `before-undo-{stamp}.wpsave`, which then disables Undo until the next restore or merge."""
    target = undo_target(paths.backups_dir)
    if target is None:
        refused = _nothing_to_undo(paths)
        return RestoreResult(refused, False, None, (refused.refusal,) if refused.refusal else ())
    return _run(target.path, target, BackupKind.UNDO, store, paths, clock, app_version)


def _nothing_to_undo(paths: AppPaths) -> RestorePreview:
    detail = "the newest automatic backup is not one made before a restore or merge"
    return RestorePreview(
        paths.backups_dir, Problem(ProblemKind.NOTHING_TO_UNDO, detail, path=paths.backups_dir)
    )


def _run(
    path: Path,
    undo_of: Backup | None,
    kind: BackupKind,
    store: EventStore,
    paths: AppPaths,
    clock: Clock | None,
    app_version: str,
) -> RestoreResult:
    try:
        plan = _plan(path, store, paths, undo_of)
    except Exception as exc:
        failed = _failed(path, exc, undo_of)
        return RestoreResult(failed, False, None, (failed.refusal,) if failed.refusal else ())
    if plan.preview.refusal is not None:
        return RestoreResult(plan.preview, False, None, (plan.preview.refusal,))
    return _apply(plan, kind, store, paths, clock, app_version)
