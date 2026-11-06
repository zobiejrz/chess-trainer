"""Automatic backups in `user_data_dir/backups/`: names, retention, the one Undo restores. See
SPEC.md §16.8 and §16.13.

A restore, merge or undo first writes `before-{kind}-{stamp}.wpsave`, a full export (§16.9);
the newest `AUTOMATIC_BACKUPS_KEPT` of them are kept. Stamps are `storage.db`'s, shared with the
copies made before migrating; a number is taken past those of every kind in the same second.
Nothing else in the folder is written or deleted.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from chess_trainer import __version__
from chess_trainer.clock import Clock
from chess_trainer.savefile.export import ExportResult, export_to
from chess_trainer.savefile.format import SUFFIX
from chess_trainer.savefile.problems import ProblemKind, problem
from chess_trainer.settings import AppPaths
from chess_trainer.storage import EventStore
from chess_trainer.storage.db import backup_stamp

_log = logging.getLogger(__name__)

AUTOMATIC_BACKUPS_KEPT = 10
"""The newest `before-*.wpsave` kept once a new one is written (§16.8)."""
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"


class BackupKind(StrEnum):
    """The operation an automatic backup was made before."""

    RESTORE = "restore"
    MERGE = "merge"
    UNDO = "undo"


_AUTOMATIC = re.compile(
    rf"before-({'|'.join(k.value for k in BackupKind)})-(\d{{8}}T\d{{6}}Z)(?:-([1-9]\d*))?"
    + re.escape(SUFFIX)
)
"""`before-{kind}-{stamp}.wpsave`, with `-{n}` before the extension if the name was taken."""


@dataclass(frozen=True, slots=True)
class Backup:
    """An automatic backup found in the backups folder."""

    kind: BackupKind
    stamp: str
    number: int
    """1 for the plain name, n for `-{n}`."""
    path: Path

    @property
    def created_ms(self) -> int:
        """When it was written (the stamp's UTC time, to the second)."""
        moment = datetime.strptime(self.stamp, _STAMP_FORMAT).replace(tzinfo=UTC)
        return int(moment.timestamp()) * 1000

    @property
    def order(self) -> tuple[str, int]:
        """Newer sorts higher: by stamp, then number (§16.8)."""
        return (self.stamp, self.number)


def parse_name(path: Path) -> Backup | None:
    """The automatic backup at `path`, if its name is one."""
    match = _AUTOMATIC.fullmatch(path.name)
    if match is None:
        return None
    return Backup(BackupKind(match[1]), match[2], int(match[3] or 1), path)


def automatic_backups(folder: Path) -> list[Backup]:
    """The automatic backups in `folder`, newest first; none if it cannot be listed."""
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        _log.warning("cannot list the backups folder %s: %s", folder, exc)
        return []
    found = [backup for path in entries if (backup := parse_name(path)) is not None]
    return sorted(found, key=lambda b: b.order, reverse=True)


def undo_target(folder: Path) -> Backup | None:
    """The backup "Undo last restore or merge" restores (§16.13): the newest automatic backup
    while it is a `before-restore` or `before-merge` one."""
    backups = automatic_backups(folder)
    if backups and backups[0].kind in (BackupKind.RESTORE, BackupKind.MERGE):
        return backups[0]
    return None


def prune(folder: Path) -> None:
    """Delete all but the newest `AUTOMATIC_BACKUPS_KEPT` automatic backups; one that cannot be
    deleted is logged and left."""
    for backup in automatic_backups(folder)[AUTOMATIC_BACKUPS_KEPT:]:
        try:
            backup.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            _log.warning("cannot delete the old backup %s: %s", backup.path, exc)


def backup_path(folder: Path, kind: BackupKind, stamp: str) -> Path:
    """`before-{kind}-{stamp}.wpsave`, with `-{n}` past the number of every automatic backup of
    that stamp, whatever its kind (§16.8): two in one second, a merge and then its undo say,
    never tie for the newest."""
    taken = [b.number for b in automatic_backups(folder) if b.stamp == stamp]
    number = max(taken, default=0) + 1
    while True:
        path = folder / f"before-{kind}-{stamp}{'' if number == 1 else f'-{number}'}{SUFFIX}"
        if not path.exists():
            return path
        number += 1


def write_backup(
    kind: BackupKind,
    store: EventStore,
    paths: AppPaths,
    *,
    clock: Clock | None = None,
    app_version: str = __version__,
) -> ExportResult:
    """Export this device's state to `before-{kind}-{stamp}.wpsave` (§16.8), then prune. A
    result that is not `ok` has a `BACKUP_FAILED` problem last: the operation must not
    happen."""
    clock = store.clock if clock is None else clock
    folder = paths.backups_dir
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = backup_path(folder, kind, backup_stamp(clock.now().ts_ms))
    except OSError as exc:
        failed = problem(ProblemKind.BACKUP_FAILED, str(exc), path=folder)
        return ExportResult(None, None, None, (failed,))
    result = export_to(target, store, paths, clock=clock, app_version=app_version)
    if not result.ok:
        detail = "; ".join(p.detail for p in result.problems) or "not written"
        failed = problem(ProblemKind.BACKUP_FAILED, detail, path=target)
        return ExportResult(None, None, None, (*result.problems, failed))
    prune(folder)
    return result
