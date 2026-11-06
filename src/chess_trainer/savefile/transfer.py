"""The transfer folder: one save file per device in a shared folder. See SPEC.md §16.14 and
docs/sync/DESIGN.md §12.

Every device writes only its own file there, `{slug}-{first 8 hex digits of its id}.wpsave`
(`own_file_name`), with `export_own` (atomic, through `export_to`), and reads the others'.
`scan` reads only the manifests (§16.6): which other devices' files have *something new* for
this device (an origin's `max_seq` above what this device holds of it, or a `created_ms` above
`merged:<device id>`), and which files cannot be read. `plan_offers` then plans the merge of each
of those (§16.10): a file whose plan changes nothing is remembered as merged and not offered, a
refused one is skipped like an unreadable one, the rest are the offers, oldest first. Merging an
offer is `merge_from`, as for any merge. Pure core, Qt-free: the UI runs these in its worker.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import unicodedata
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from chess_trainer import __version__
from chess_trainer.clock import Clock
from chess_trainer.savefile import format as fmt
from chess_trainer.savefile.export import ExportResult, export_to
from chess_trainer.savefile.format import Device, Manifest
from chess_trainer.savefile.merge import MergePreview, preview_merge
from chess_trainer.savefile.problems import Problem, ProblemKind, problem, read_problem
from chess_trainer.settings import AppPaths
from chess_trainer.storage import EventStore

_log = logging.getLogger(__name__)

SLUG_MAX = 32
"""Characters of a device name's slug in its file name (§16.14)."""
FALLBACK_SLUG = "device"
_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def slug(device_name: str) -> str:
    """The device name NFKD-normalised, combining marks removed, lower-cased, each run of
    characters other than `a`-`z` and `0`-`9` replaced by `-`, `-` trimmed at both ends, cut to
    32 characters and trimmed again; `device` if that is empty (§16.14)."""
    decomposed = unicodedata.normalize("NFKD", device_name)
    plain = "".join(c for c in decomposed if not unicodedata.category(c).startswith("M"))
    dashed = _NOT_SLUG.sub("-", plain.lower()).strip("-")
    return dashed[:SLUG_MAX].strip("-") or FALLBACK_SLUG


def own_file_name(device: Device) -> str:
    """This device's file in the transfer folder: `{slug}-{first 8 hex digits of its id}.wpsave`
    ("Ben\u2019s MacBook Pro" → `ben-s-macbook-pro-00112233.wpsave`)."""
    return f"{slug(device.name)}-{device.id.hex[:8]}{fmt.SUFFIX}"


def is_candidate(name: str) -> bool:
    """Whether a file of the folder may be a device's save file: `*.wpsave` (any case), not a
    dot file. Partial and temporary files (`.x.wpsave.tmp`, `x.wpsave.part`) are not."""
    return not name.startswith(".") and name.lower().endswith(fmt.SUFFIX)


def folder_missing(folder: Path) -> Problem:
    return problem(
        ProblemKind.FOLDER_MISSING,
        "the transfer folder does not exist or is not a folder",
        path=folder,
    )


@dataclass(frozen=True, slots=True)
class FolderFile:
    """Another device's save file in the folder, known from its manifest."""

    path: Path
    manifest: Manifest
    new: bool
    """It has something new for this device (§16.14), so it is planned."""


@dataclass(frozen=True, slots=True)
class FolderScan:
    folder: Path
    files: tuple[FolderFile, ...] = ()
    """The other devices' files, oldest `created_ms` first (then by name)."""
    problems: tuple[Problem, ...] = ()
    """The folder missing or not readable, and the files that cannot be read."""

    @property
    def new(self) -> tuple[FolderFile, ...]:
        return tuple(f for f in self.files if f.new)


def has_something_new(
    manifest: Manifest, held: Mapping[uuid.UUID, int], merged: int | None
) -> bool:
    """An origin whose `max_seq` exceeds the largest `origin_seq` this device holds of it (events
    and tombstones), or a `created_ms` above `merged:<its device id>` (absent: any) (§16.14)."""
    if any(seq > held.get(origin, 0) for origin, seq in manifest.max_seq.items()):
        return True
    return merged is None or manifest.created_ms > merged


def scan(folder: Path, store: EventStore) -> FolderScan:
    """The other devices' files in `folder`, from their manifests alone (§16.6, §16.14). This
    device's own files (by the manifest's device id, so also one written under an older name)
    are skipped; files that cannot be read are problems."""
    try:
        if not folder.is_dir():
            return FolderScan(folder, problems=(folder_missing(folder),))
        entries = sorted(folder.iterdir())
    except OSError as exc:
        return FolderScan(
            folder, problems=(problem(ProblemKind.CANNOT_ACCESS, str(exc), path=folder),)
        )
    own = store.device_id
    held = store.max_seqs()
    files: list[FolderFile] = []
    problems: list[Problem] = []
    for path in entries:
        if not is_candidate(path.name):
            continue
        try:
            if not path.is_file():
                continue
        except OSError:
            pass  # cannot tell: reading it below reports why
        try:
            manifest = fmt.read_manifest(path)
        except (fmt.SaveFileError, OSError) as exc:  # half-synced, damaged, a newer version
            problems.append(read_problem(path, exc))
            continue
        device = manifest.device.id
        if device == own:
            continue
        files.append(
            FolderFile(path, manifest, has_something_new(manifest, held, store.merged(device)))
        )
    files.sort(key=lambda f: (f.manifest.created_ms, f.path.name))
    return FolderScan(folder, tuple(files), tuple(problems))


@dataclass(frozen=True, slots=True)
class TransferPlan:
    """The transfer folder looked at and the files with something new planned (§16.14)."""

    folder: Path
    offers: tuple[MergePreview, ...] = ()
    """The merges to offer, one at a time, oldest `created_ms` first: each changes something."""
    problems: tuple[Problem, ...] = ()
    """The folder's problems, the files that cannot be read and those whose merge is refused
    (§16.11), all skipped."""
    remembered: tuple[Path, ...] = ()
    """Files found to hold nothing new, now remembered as merged."""


def plan_offers(
    folder: Path, store: EventStore, paths: AppPaths, *, skip: Collection[Path] = ()
) -> TransferPlan:
    """Scan `folder` and plan the merge of every file with something new but those in `skip`
    (the user said "Not now" to them in this round): each is read in full (§16.6) and planned
    (§16.10). A plan that changes nothing records `merged:<device id>` = its `created_ms` and is
    not offered; a refused one is a problem."""
    found = scan(folder, store)
    problems = list(found.problems)
    offers: list[MergePreview] = []
    remembered: list[Path] = []
    for candidate in found.new:
        if candidate.path in skip:
            continue
        preview = preview_merge(candidate.path, store, paths)
        manifest = preview.manifest
        if preview.refusal is not None:
            problems.append(preview.refusal)
        elif manifest is None or preview.this_device:
            continue  # replaced by one of this device's own since the scan
        elif preview.nothing_new:
            try:
                store.record_merged(manifest.device.id, manifest.created_ms)
            except sqlite3.Error as exc:  # it is planned again next time: nothing is lost
                _log.warning("cannot remember %s as merged: %s", candidate.path, exc)
            _log.info("nothing new in %s", candidate.path)
            remembered.append(candidate.path)
        else:
            offers.append(preview)
    offers.sort(key=_offer_order)
    return TransferPlan(folder, tuple(offers), tuple(problems), tuple(remembered))


def _offer_order(preview: MergePreview) -> tuple[int, str]:
    assert preview.manifest is not None
    return preview.manifest.created_ms, preview.path.name


def export_own(
    folder: Path,
    store: EventStore,
    paths: AppPaths,
    *,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> ExportResult:
    """Write this device's file into `folder` (§16.9, §16.14): atomically, replacing the one
    there. A missing folder (an unmounted drive) is a problem; it is never created."""
    try:
        missing = not folder.is_dir()
    except OSError:
        missing = True
    if missing:
        return ExportResult(None, None, None, (folder_missing(folder),))
    destination = folder / own_file_name(Device(store.device_id, store.device_name))
    return export_to(destination, store, paths, clock=clock, app_version=app_version)


def last_written(folder: Path, device: Device) -> int | None:
    """When this device last wrote its file in `folder`: its manifest's `created_ms` (the
    device's clock when that export began); `None` when it has none there that can be read."""
    try:
        manifest = fmt.read_manifest(folder / own_file_name(device))
    except (fmt.SaveFileError, OSError):
        return None
    return manifest.created_ms if manifest.device.id == device.id else None
