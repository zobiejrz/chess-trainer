"""Merge: another device's progress added to this one's. See SPEC.md §16.10 (the merge preview)
and §16.12, and docs/sync/DESIGN.md §5-§8 and §10-§11.

`preview_merge` reads the file in full (§16.6) and plans the merge without changing anything:
the refusals of a restore (§16.11), what each of the file's own files would do here, whether its
`openings.json` replaces the local one, and the database part as a dry run of
`EventStore.merge_history` (rolled back), so the preview is exactly what the merge does.
`merge_from` plans again and applies the plan in the order of §16.12: the automatic backup
`before-merge-{stamp}.wpsave`, the files, one database transaction, the settings (only when asked).
A plan that changes nothing is "Nothing new in this file." and writes nothing, no backup either.
Undo is card 4's `undo` of that backup (§16.13). Stopping the solving view before, and rereading
everything after, are the UI's. Every failure is a `Problem` in the result, never an exception.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import unicodedata
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from chess_trainer import __version__
from chess_trainer.clock import Clock
from chess_trainer.openings.folders import openings_from_json
from chess_trainer.openings.library import check_opening
from chess_trainer.savefile import format as fmt
from chess_trainer.savefile.backups import BackupKind, write_backup
from chess_trainer.savefile.export import folder_of, openings_path
from chess_trainer.savefile.format import FileEntry, FileKind, Manifest, OpeningsDoc, SaveFile
from chess_trainer.savefile.problems import Problem, ProblemKind, problem, read_problem
from chess_trainer.savefile.restore import (
    AttemptsPreview,
    Tally,
    _bundled_sets,
    _copied_data,
    _history,
    _newer_bundled_set,
    _write_file,
    _write_openings,
    _write_settings,
)
from chess_trainer.setfile import (
    Puzzle,
    SetFileError,
    content_digest,
    decode_payload,
    decompress,
    lines_digest,
)
from chess_trainer.settings import AppPaths
from chess_trainer.storage import (
    EventStore,
    EventType,
    History,
    MergeStats,
    Snapshot,
    TombstoneKind,
)
from chess_trainer.storage.library import SET_SUFFIX

_log = logging.getLogger(__name__)

FROM_DEVICE = "{stem} (from {device}).pgn"
"""The name of an analysis that differs from the local one of its name (§16.12)."""


# --- results -------------------------------------------------------------------------------


class MergeAction(StrEnum):
    """What a merge does with one of the file's own files (§16.10, §16.12)."""

    ADD = "add"
    """Missing here: added (a set or opening under its name, numbered if that is taken)."""
    ADD_RENAMED = "add_renamed"
    """An analysis whose name holds other bytes here: added as `{stem} (from {device}).pgn`."""
    REPLACE = "replace"
    """A newer compatible version of an opening (lines appended), or a folder icon of an
    `openings.json` that replaces the local one: written over the local file."""
    SAME = "same"
    """Here already with the same bytes (or, for an analysis, under one of its other names)."""
    KEEP = "keep"
    """Kept as it is here: another or an older version of a set or opening (reported when the
    lines differ), a report with that id, a folder icon."""
    SKIP = "skip"
    """A set or opening of the file that does not decode (reported)."""


@dataclass(frozen=True, slots=True)
class MergeFileChange:
    kind: FileKind
    name: str
    """The name in the save file."""
    path: Path
    """The local file written or kept."""
    action: MergeAction


class MergeOpeningsAction(StrEnum):
    """What happens to `openings/openings.json` (§16.12)."""

    NONE = "none"
    """The file has no `openings.json`."""
    REPLACE = "replace"
    """The local one is missing or older: written from the file's document, with its time."""
    KEEP_NEWER = "keep_newer"
    """The local one is as new or newer: kept."""
    KEEP_INVALID = "keep_invalid"
    """The file's document is not valid (§14.7): the local one is kept (reported)."""
    KEEP_NOT_LOADED = "keep_not_loaded"
    """The local file is not loaded (§14.7), so it is never overwritten (reported)."""


@dataclass(frozen=True, slots=True)
class SetMerge:
    """One set with events in the file or here (§16.10)."""

    set_id: uuid.UUID
    name: str
    """From the file's known sets, else this computer's."""
    in_file: Tally
    here: Tally
    adds: Tally
    """The events and solves the merge adds."""
    left_out: int
    """The file's events of the set left out: beyond this computer's version of it (§16.12)."""


@dataclass(frozen=True, slots=True)
class TombstoneMerge:
    """A deletion made on another device that the merge applies here (§16.3, §16.10)."""

    kind: TombstoneKind
    ord: int
    """When (its log-order clock: wall time with clocks in step, §16.1)."""
    set_id: uuid.UUID | None
    set_name: str | None
    """`delete_run`: its set's name (the file's known sets, else this computer's)."""
    events: int
    """This computer's events it deletes."""
    attempts: int = 0
    """This computer's endgame and puzzle attempts it deletes (an `erase_all` only)."""
    mistakes: int = 0
    """This computer's mistake rows it deletes (an `erase_all` only)."""

    @property
    def deletes(self) -> int:
        """Everything of this computer it deletes: a warning when not zero (§16.10)."""
        return self.events + self.attempts + self.mistakes


@dataclass(frozen=True, slots=True)
class MergePreview:
    """A merge planned without changing anything (§16.10). With a `refusal` it cannot go ahead
    and the rest is empty."""

    path: Path
    refusal: Problem | None = None
    manifest: Manifest | None = None
    this_device: bool = False
    """The file was written by this device (its id is this device's)."""
    sets: tuple[SetMerge, ...] = ()
    """By name (case-folded), then set id."""
    files: tuple[MergeFileChange, ...] = ()
    """By folder, then name."""
    tombstones: tuple[TombstoneMerge, ...] = ()
    """In log order."""
    attempts: AttemptsPreview = field(default_factory=AttemptsPreview)
    """The endgame attempts in the file and here; `missing` is unused."""
    openings: MergeOpeningsAction = MergeOpeningsAction.NONE
    left_out: int = 0
    """The file's events left out in all (`SetMerge.left_out`)."""
    covered: int = 0
    """The file's events a tombstone stored here (or in the file) deleted: not brought back."""
    notes: tuple[Problem, ...] = ()
    """What the merge will report and go on: sets kept or skipped, events left out,
    `openings.json` left as it is."""
    stats: MergeStats = field(default_factory=MergeStats)
    """The database part, from the dry run."""
    puzzle_attempts: AttemptsPreview = field(default_factory=AttemptsPreview)
    """The puzzle attempts in the file and here; `missing` is unused."""
    mistakes: AttemptsPreview = field(default_factory=AttemptsPreview)
    """The mistake rows in the file and here; `missing` is unused."""

    @property
    def ok(self) -> bool:
        return self.refusal is None

    @property
    def nothing_new(self) -> bool:
        """ "Nothing new in this file.": the merge would change nothing (§16.10)."""
        return (
            self.ok
            and not self.stats.changed
            and self.openings is not MergeOpeningsAction.REPLACE
            and not any(f.action in _WRITTEN for f in self.files)
        )


_WRITTEN = frozenset({MergeAction.ADD, MergeAction.ADD_RENAMED, MergeAction.REPLACE})


@dataclass(frozen=True, slots=True)
class MergeResult:
    preview: MergePreview
    merged: bool
    """Every step was done (`problems` may still list what was kept or left out)."""
    backup: Path | None = None
    """The automatic backup written before anything changed."""
    problems: tuple[Problem, ...] = ()
    stats: MergeStats | None = None
    """What the database merge changed; `None` if it did not run."""

    @property
    def failed_after_backup(self) -> bool:
        """It stopped part-way: Undo brings back the state before it (§16.12)."""
        return not self.merged and self.backup is not None

    @property
    def changed_sets(self) -> frozenset[uuid.UUID]:
        return frozenset() if self.stats is None else self.stats.changed_sets


# --- files ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Decoded:
    set_id: uuid.UUID
    puzzles: tuple[Puzzle, ...]
    digest: bytes


def _decode(data: bytes, opening: bool) -> _Decoded:
    """A set or opening file decoded (§3; an opening checked as §14.1); raises `SetFileError`."""
    try:
        payload = decompress(data)
        digest = content_digest(payload)
        pset = decode_payload(payload)
        if opening:
            check_opening(pset)
    except SetFileError:
        raise
    except Exception as exc:  # untrusted input: anything the decoder did not expect
        raise SetFileError(f"cannot be decoded ({type(exc).__name__}: {exc})") from exc
    return _Decoded(pset.set_id, pset.puzzles, digest)


def _listing(folder: Path) -> dict[str, str]:
    """The names in `folder` by `same_name_key` (the first by code point for each); raises
    `OSError` when it exists but cannot be listed."""
    try:
        names = sorted(path.name for path in folder.iterdir())
    except FileNotFoundError:
        return {}
    found: dict[str, str] = {}
    for name in names:
        found.setdefault(fmt.same_name_key(name), name)
    return found


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


@dataclass(frozen=True, slots=True)
class _Local:
    path: Path
    data: bytes
    decoded: _Decoded


def _loaded(folder: Path, names: Mapping[str, str], opening: bool) -> dict[uuid.UUID, _Local]:
    """The set files of `folder` that load, by set id: the first in name order of each id, as
    the library scan takes them (§4.2, §14.2)."""
    found: dict[uuid.UUID, _Local] = {}
    for name in sorted(names.values()):
        if name.startswith(".") or name[-len(SET_SUFFIX) :].lower() != SET_SUFFIX:
            continue
        data = _read(folder / name)
        if data is None:
            continue
        try:
            decoded = _decode(data, opening)
        except SetFileError:
            continue
        found.setdefault(decoded.set_id, _Local(folder / name, data, decoded))
    return found


def _numbered(names: Mapping[str, str], stem: str, suffix: str) -> str:
    """`{stem}{suffix}`, or `{stem} (n){suffix}` with the first n ≥ 2 whose name is free (§4.2
    *Add*), the stem cut to keep the name portable (§16.12)."""
    candidate, n = _fitted(stem, suffix), 1
    while fmt.same_name_key(candidate) in names:
        n += 1
        candidate = _fitted(stem, f" ({n}){suffix}")
    return candidate


def _fitted(stem: str, tail: str) -> str:
    """`stem + tail` in NFC, `stem` cut a character at a time until the name fits in 255 bytes
    of UTF-8 (§16.4 *Portable file names*); `tail` is kept whole, so names that differ in it stay
    different."""
    while True:
        name = unicodedata.normalize("NFC", stem + tail)
        if len(stem) <= 1 or len(name.encode("utf-8")) <= fmt.MAX_FILE_NAME_BYTES:
            return name
        stem = stem[:-1]


def _stem(name: str, suffix: str) -> str:
    return name[: -len(suffix)] if name[-len(suffix) :].lower() == suffix else name


@dataclass(slots=True)
class _FilePlan:
    changes: list[MergeFileChange] = field(default_factory=list)
    writes: list[tuple[Path, bytes]] = field(default_factory=list)
    notes: list[Problem] = field(default_factory=list)
    take_sets: set[uuid.UUID] = field(default_factory=set)
    """Openings whose file here becomes a newer compatible version: their known-set row takes
    the file's version (§16.12 *Known sets*)."""
    reported: set[uuid.UUID] = field(default_factory=set)
    """Sets whose file here is kept and reported (`SET_KEPT`)."""

    def add(self, entry: FileEntry, path: Path, action: MergeAction) -> None:
        self.changes.append(MergeFileChange(entry.kind, entry.name, path, action))
        if action in _WRITTEN:
            self.writes.append((path, entry.data))


def _extends(file: _Decoded, puzzle_count: int, digest: bytes | None) -> bool:
    """Do the file's lines keep `puzzle_count` lines of digest `digest` and add more (§3.7)?"""
    return (
        digest is not None
        and len(file.puzzles) > puzzle_count
        and lines_digest(file.puzzles[:puzzle_count]) == digest
    )


def _plan_set(
    entry: FileEntry,
    folder: Path,
    names: dict[str, str],
    loaded: Mapping[uuid.UUID, _Local],
    snapshot: Snapshot,
    plan: _FilePlan,
) -> None:
    """A set or opening, by set id (§16.12 *Sets and openings*)."""
    opening = entry.kind is FileKind.OPENING
    try:
        file = _decode(entry.data, opening)
    except SetFileError as exc:
        path = folder / entry.name
        detail = f"{entry.name} in the save file does not decode: {exc}"
        plan.notes.append(problem(ProblemKind.SET_SKIPPED, detail, path=path, member=entry.member))
        plan.add(entry, path, MergeAction.SKIP)
        return
    known = {k.set_id: k for k in snapshot.history.known_sets}.get(file.set_id)
    local = loaded.get(file.set_id)
    if local is None:
        if file.set_id in _bundled_sets():  # built in here: the app has it already
            plan.add(entry, folder / entry.name, MergeAction.KEEP)
            return
        name = _numbered(names, _stem(entry.name, SET_SUFFIX), SET_SUFFIX)
        names[fmt.same_name_key(name)] = name
        plan.add(entry, folder / name, MergeAction.ADD)
        if (
            opening
            and known is not None
            and known.digest != file.digest
            and _extends(file, known.puzzle_count, known.lines_digest)
        ):
            plan.take_sets.add(file.set_id)
        return
    here = local.decoded
    if local.data == entry.data or here.digest == file.digest:
        plan.add(entry, local.path, MergeAction.SAME)
        return
    here_lines = lines_digest(here.puzzles)
    if opening and _extends(file, len(here.puzzles), here_lines):
        plan.add(entry, local.path, MergeAction.REPLACE)
        plan.take_sets.add(file.set_id)
        return
    plan.add(entry, local.path, MergeAction.KEEP)
    if here_lines != lines_digest(file.puzzles):
        older = _extends(here, len(file.puzzles), lines_digest(file.puzzles))
        why = "an older version" if older else "other lines"
        detail = f"the save file's {entry.name} has {why} than this computer's, which is kept"
        kept = problem(ProblemKind.SET_KEPT, detail, path=local.path, member=entry.member)
        plan.notes.append(kept)
        plan.reported.add(file.set_id)


def _plan_analysis(
    entry: FileEntry, folder: Path, names: dict[str, str], device: str, plan: _FilePlan
) -> None:
    """An analysis, by name: a differing one is added "(from *device*)" (§16.12 *Analyses*)."""
    local = names.get(fmt.same_name_key(entry.name))
    if local is None:
        names[fmt.same_name_key(entry.name)] = entry.name
        plan.add(entry, folder / entry.name, MergeAction.ADD)
        return
    if _read(folder / local) == entry.data:
        plan.add(entry, folder / local, MergeAction.SAME)
        return
    stem = _stem(entry.name, ".pgn")
    tail = FROM_DEVICE.format(stem="", device=_portable(device))  # " (from …).pgn"
    n = 1
    while True:
        candidate = _fitted(stem, tail if n == 1 else f"{tail[: -len('.pgn')]} ({n}).pgn")
        existing = names.get(fmt.same_name_key(candidate))
        if existing is None:
            names[fmt.same_name_key(candidate)] = candidate
            plan.add(entry, folder / candidate, MergeAction.ADD_RENAMED)
            return
        if _read(folder / existing) == entry.data:
            plan.add(entry, folder / existing, MergeAction.SAME)
            return
        n += 1


DEVICE_LABEL_BYTES = 100
"""The most UTF-8 bytes of a device name in a renamed analysis, so the analysis's own name keeps
room (§16.12)."""


def _portable(device: str) -> str:
    """The device name with each character not allowed in a portable name replaced by `_`, cut
    to `DEVICE_LABEL_BYTES`."""
    label = "".join("_" if c in fmt.NOT_PORTABLE_CHARACTERS else c for c in device)
    while len(label.encode("utf-8")) > DEVICE_LABEL_BYTES:
        label = label[:-1]
    return label


def _plan_files(
    save: SaveFile, paths: AppPaths, snapshot: Snapshot, replace_icons: bool
) -> _FilePlan:
    """What each `files/` member does here (§16.12 *Files*). Raises `OSError` for a folder it
    cannot list."""
    plan = _FilePlan()
    listings: dict[FileKind, dict[str, str]] = {}
    loaded: dict[FileKind, dict[uuid.UUID, _Local]] = {}
    for entry in save.files:
        kind = entry.kind
        folder = folder_of(paths, kind)
        if kind not in listings:
            listings[kind] = _listing(folder)
        names = listings[kind]
        if kind in (FileKind.SET, FileKind.OPENING):
            if kind not in loaded:
                loaded[kind] = _loaded(folder, names, kind is FileKind.OPENING)
            _plan_set(entry, folder, names, loaded[kind], snapshot, plan)
        elif kind is FileKind.ANALYSIS:
            _plan_analysis(entry, folder, names, save.manifest.device.name, plan)
        else:  # reports and folder icons, by id (their names)
            local = names.get(fmt.same_name_key(entry.name))
            if local is None:
                names[fmt.same_name_key(entry.name)] = entry.name
                plan.add(entry, folder / entry.name, MergeAction.ADD)
            elif _read(folder / local) == entry.data:
                plan.add(entry, folder / local, MergeAction.SAME)
            elif kind is FileKind.OPENING_ICON and replace_icons:
                plan.add(entry, folder / local, MergeAction.REPLACE)
            else:
                plan.add(entry, folder / local, MergeAction.KEEP)
    return plan


def _plan_openings(save: SaveFile, paths: AppPaths) -> tuple[MergeOpeningsAction, Problem | None]:
    """Whether the file's `openings.json` replaces the local one (§16.12), and the note if it
    cannot."""
    doc = save.openings
    if doc is None:
        return MergeOpeningsAction.NONE, None
    local = openings_path(paths)
    try:
        modified_ms = local.stat().st_mtime_ns // 1_000_000
    except FileNotFoundError:
        modified_ms = None
    except OSError as exc:
        detail = f"this computer's openings.json cannot be read, so it is kept: {exc}"
        return MergeOpeningsAction.KEEP_NOT_LOADED, problem(
            ProblemKind.OPENINGS_KEPT, detail, path=local
        )
    if modified_ms is not None and doc.modified_ms <= modified_ms:
        return MergeOpeningsAction.KEEP_NEWER, None
    try:
        openings_from_json(doc.document)
    except ValueError as exc:
        detail = f"the save file's openings.json is not valid: {exc}"
        return MergeOpeningsAction.KEEP_INVALID, problem(
            ProblemKind.OPENINGS_KEPT, detail, path=local
        )
    if modified_ms is None:
        return MergeOpeningsAction.REPLACE, None
    try:
        openings_from_json(json.loads(local.read_bytes().decode("utf-8")))
    except (OSError, ValueError) as exc:
        detail = f"this computer's openings.json is not loaded, so it is kept: {exc}"
        return MergeOpeningsAction.KEEP_NOT_LOADED, problem(
            ProblemKind.OPENINGS_KEPT, detail, path=local
        )
    return MergeOpeningsAction.REPLACE, None


# --- the plan ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Plan:
    preview: MergePreview
    save: SaveFile | None = None
    history: History = field(default_factory=History)
    """The file's database part, as `merge_history` takes it."""
    take_sets: frozenset[uuid.UUID] = frozenset()
    writes: tuple[tuple[Path, bytes], ...] = ()
    openings: OpeningsDoc | None = None
    """To write; `None` keeps the local `openings.json`."""


def _set_names(save: SaveFile, snapshot: Snapshot) -> dict[uuid.UUID, str]:
    names = {k.set_id: k.name for k in snapshot.history.known_sets}
    return names | {k.set_id: k.name for k in save.known_sets}


def _sets(save: SaveFile, snapshot: Snapshot, stats: MergeStats) -> tuple[SetMerge, ...]:
    in_file = {s: Tally(c.events, c.solved) for s, c in save.manifest.sets.items()}
    here: dict[uuid.UUID, list[int]] = {}
    for entry in snapshot.history.events:
        counts = here.setdefault(entry.event.set_id, [0, 0])
        counts[0] += 1
        counts[1] += entry.event.type is EventType.PUZZLE_SOLVED
    names = _set_names(save, snapshot)
    sets = [
        SetMerge(
            set_id,
            names.get(set_id, set_id.hex),
            in_file.get(set_id, Tally()),
            Tally(*here[set_id]) if set_id in here else Tally(),
            Tally(*stats.added.get(set_id, (0, 0))),
            stats.left_out.get(set_id, 0),
        )
        for set_id in in_file.keys() | here.keys()
    ]
    sets.sort(key=lambda s: (s.name.casefold(), s.set_id.hex))
    return tuple(sets)


def _plan(path: Path, store: EventStore, paths: AppPaths) -> _Plan:
    """Read the file and plan its merge; a refusal is a plan whose preview has one."""
    try:
        save = fmt.read(path)
    except (fmt.SaveFileError, OSError) as exc:
        return _Plan(MergePreview(path, read_problem(path, exc)))
    snapshot = store.snapshot()
    manifest = save.manifest
    this_device = manifest.device.id == snapshot.device_id

    def refused(refusal: Problem) -> _Plan:
        return _Plan(MergePreview(path, refusal, manifest, this_device))

    if (detail := _newer_bundled_set(save, snapshot)) is not None:
        kind = ProblemKind.NEWER_VERSION
        return refused(problem(kind, detail, path=path, app_version=manifest.app_version))
    if (detail := _copied_data(save, snapshot)) is not None:
        return refused(problem(ProblemKind.COPIED_DATA, detail, path=path))
    openings, openings_note = _plan_openings(save, paths)
    try:
        files = _plan_files(save, paths, snapshot, openings is MergeOpeningsAction.REPLACE)
    except OSError as exc:
        where = None if exc.filename is None else Path(os.fsdecode(exc.filename))
        return refused(problem(ProblemKind.CANNOT_ACCESS, str(exc), path=where))
    take_sets = frozenset(files.take_sets)
    history = _history(save, set())
    stats = store.merge_history(history, take_sets=take_sets, dry_run=True)
    names = _set_names(save, snapshot)
    notes = list(files.notes)
    for set_id, count in sorted(stats.left_out.items(), key=lambda item: item[0].bytes):
        name = names.get(set_id, set_id.hex)
        detail = (
            f"{count} events of {name!r} are beyond this computer's version of the set; "
            "merging again once it has the newer version brings them"
        )
        notes.append(problem(ProblemKind.EVENTS_LEFT_OUT, detail))
    bundled = _bundled_sets()
    for set_id in stats.other_versions:
        if set_id in bundled or set_id in files.reported:
            continue  # this app's own version, or reported with its file already
        detail = f"the save file knows another version of {names.get(set_id, set_id.hex)!r}"
        notes.append(problem(ProblemKind.SET_KEPT, detail))
    if openings_note is not None:
        notes.append(openings_note)
    preview = MergePreview(
        path,
        None,
        manifest,
        this_device,
        _sets(save, snapshot, stats),
        tuple(sorted(files.changes, key=lambda f: (f.kind.folder, f.name))),
        tuple(
            TombstoneMerge(
                a.tombstone.kind,
                a.tombstone.ord,
                a.tombstone.set_id,
                None if a.tombstone.set_id is None else names.get(a.tombstone.set_id),
                a.events,
                a.endgame_attempts + a.puzzle_attempts,
                a.mistakes,
            )
            for a in stats.tombstones
        ),
        AttemptsPreview(len(save.endgame_attempts), len(snapshot.history.endgame_attempts)),
        openings,
        sum(stats.left_out.values()),
        stats.covered,
        tuple(notes),
        stats,
        AttemptsPreview(len(save.puzzle_attempts), len(snapshot.history.puzzle_attempts)),
        AttemptsPreview(len(save.mistakes), len(snapshot.history.mistakes)),
    )
    return _Plan(
        preview,
        save,
        history,
        take_sets,
        tuple(files.writes),
        save.openings if openings is MergeOpeningsAction.REPLACE else None,
    )


def _failed(path: Path, exc: Exception) -> MergePreview:
    _log.exception("cannot plan the merge of %s", path)
    detail = f"{type(exc).__name__}: {exc}"
    return MergePreview(path, Problem(ProblemKind.FAILED, detail, path=path))


# --- the operations ------------------------------------------------------------------------


def preview_merge(path: Path, store: EventStore, paths: AppPaths) -> MergePreview:
    """What merging the save file at `path` would do, or why it is refused (§16.10, §16.12).
    Changes nothing."""
    try:
        return _plan(path, store, paths).preview
    except Exception as exc:
        return _failed(path, exc)


def merge_from(
    path: Path,
    store: EventStore,
    paths: AppPaths,
    *,
    use_settings: bool = False,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> MergeResult:
    """Merge the save file at `path` into this device (§16.12), after the automatic backup
    `before-merge-{stamp}.wpsave`; its synced settings replace this device's only with
    `use_settings` ("Also use this file's settings"). The file is read and planned again, so a
    refusal holds whatever the preview said; a file with nothing new writes nothing."""
    try:
        plan = _plan(path, store, paths)
    except Exception as exc:
        failed = _failed(path, exc)
        return MergeResult(failed, False, None, (failed.refusal,) if failed.refusal else ())
    preview = plan.preview
    if preview.refusal is not None:
        return MergeResult(preview, False, None, (preview.refusal,))
    if preview.nothing_new:
        _log.info("nothing new to merge in %s", path)
        return MergeResult(preview, False, None, ())
    return _apply(plan, store, paths, use_settings, clock, app_version)


def _apply(
    plan: _Plan,
    store: EventStore,
    paths: AppPaths,
    use_settings: bool,
    clock: Clock | None,
    app_version: str,
) -> MergeResult:
    """The backup, the files, the database, the settings (§16.12), stopping at the first
    failure."""
    preview, save = plan.preview, plan.save
    assert save is not None
    backup = write_backup(BackupKind.MERGE, store, paths, clock=clock, app_version=app_version)
    if backup.path is None:
        return MergeResult(preview, False, None, backup.problems)
    problems = list(backup.problems)
    for note in preview.notes:
        _log.warning("merge of %s: %s", preview.path, note.detail)
        problems.append(note)
    merged: list[MergeStats] = []

    def database() -> None:
        created = (save.manifest.device.id, save.manifest.created_ms)
        merged.append(
            store.merge_history(plan.history, take_sets=plan.take_sets, merged_from=created)
        )

    steps: list[tuple[Path | None, Callable[[], None]]] = [
        (path, functools.partial(_write_file, path, data)) for path, data in plan.writes
    ]
    if plan.openings is not None:
        steps.append(
            (openings_path(paths), functools.partial(_write_openings, paths, plan.openings))
        )
    steps.append((None, database))
    if use_settings:
        settings = save.settings.values
        steps.append((paths.settings_file, functools.partial(_write_settings, paths, settings)))
    for where, step in steps:
        try:
            step()
        except Exception as exc:
            if isinstance(exc, OSError):
                kind, detail = ProblemKind.CANNOT_ACCESS, str(exc)
            else:
                _log.exception("merge of %s failed", preview.path)
                kind, detail = ProblemKind.FAILED, f"{type(exc).__name__}: {exc}"
            problems.append(problem(kind, detail, path=where, after_backup=True))
            stats = merged[0] if merged else None
            return MergeResult(preview, False, backup.path, tuple(problems), stats)
    _log.info("merged %s (backup %s)", preview.path, backup.path)
    return MergeResult(preview, True, backup.path, tuple(problems), merged[0])
