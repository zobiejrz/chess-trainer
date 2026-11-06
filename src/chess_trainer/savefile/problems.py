"""Problems of save-file operations: values the UI shows, never exceptions. See SPEC.md §16.15.

Export, restore, undo, merge and the transfer folder return their failures as
`Problem`s, each logged where it arises. `detail` is the technical detail (English, for the log
and the details the UI may show, §8.1); the UI words the message from `kind` and the fields.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from chess_trainer.savefile.format import NewerVersionError, SaveFileError

_log = logging.getLogger(__name__)


class ProblemKind(StrEnum):
    """The kinds of §16.15."""

    DAMAGED = "damaged"
    """Not a save file, or a damaged one (§16.6): `rule` and `member` say where."""
    NEWER_VERSION = "newer_version"
    """Newer format or schema, or a newer bundled set (§16.11): `app_version` is the writer's."""
    COPIED_DATA = "copied_data"
    """The file comes from a copy of this device's database (§16.11)."""
    BACKUP_FAILED = "backup_failed"
    """The automatic backup could not be written: the operation did not happen (§16.8)."""
    CANNOT_ACCESS = "cannot_access"
    """A file or folder that cannot be read or written (an `OSError`): `path`."""
    NOT_WRITTEN = "not_written"
    """The data cannot be written as a save file (§16.9: it would need ZIP64, or the database
    holds a record the format rejects), or the file written does not read back."""
    FILE_LEFT_OUT = "file_left_out"
    """An export left out one of the user's files (§16.9): `path`."""
    OPENINGS_LEFT_OUT = "openings_left_out"
    """An export left out `openings.json`, which does not parse (§16.9): `path`."""
    OPENINGS_KEPT = "openings_kept"
    """A restore or merge left the local `openings.json` as it is (§16.11 step 3, §16.12):
    `path`."""
    SETTINGS_LEFT_OUT = "settings_left_out"
    """An export wrote `{}` for settings it could not represent (§16.5): `path`."""
    SET_SKIPPED = "set_skipped"
    """A merge skipped a set or opening of the file that does not decode (§16.12): `path` is
    the local file it would have been, `member` the save's."""
    SET_KEPT = "set_kept"
    """A merge kept this computer's set or opening, whose lines differ from the file's (another
    or an older version, §16.12): `path`."""
    EVENTS_LEFT_OUT = "events_left_out"
    """A merge left out events of a set beyond this computer's version of it (§16.12); `detail`
    names the set and how many."""
    FOLDER_MISSING = "folder_missing"
    """The transfer folder does not exist or is not a folder (an unmounted drive, a cloud
    folder not synced yet, §16.14): `path`. Never created silently."""
    NOTHING_TO_UNDO = "nothing_to_undo"
    """The newest automatic backup is not a `before-restore` or `before-merge` one (§16.13)."""
    FAILED = "failed"
    """Anything else that stopped the operation (the database could not be read or written);
    with `after_backup`, Undo brings back the state before it (§16.11)."""


@dataclass(frozen=True, slots=True)
class Problem:
    kind: ProblemKind
    detail: str
    path: Path | None = None
    member: str | None = None
    """The save file's member, for `DAMAGED`, or the member a left-out file would have been."""
    rule: int | None = None
    """The rule of §16.6 that failed, for `DAMAGED`."""
    app_version: str | None = None
    """The version of the app that wrote the file, for `NEWER_VERSION` when known."""
    after_backup: bool = False
    """It stopped a restore, merge or undo after its automatic backup: "Undo last restore or
    merge" brings back the state before it (§16.11, §16.12, §16.13)."""


def problem(
    kind: ProblemKind,
    detail: str,
    *,
    path: Path | None = None,
    member: str | None = None,
    app_version: str | None = None,
    after_backup: bool = False,
) -> Problem:
    """A `Problem`, logged."""
    where = f" ({path})" if path is not None else ""
    _log.warning("save file: %s%s: %s", kind.value, where, detail)
    return Problem(
        kind, detail, path=path, member=member, app_version=app_version, after_backup=after_backup
    )


def read_problem(path: Path, exc: SaveFileError | OSError) -> Problem:
    """What reading the save file at `path` failed with (§16.6, §16.15), logged."""
    if isinstance(exc, OSError):
        return problem(ProblemKind.CANNOT_ACCESS, str(exc), path=path)
    _log.warning("save file %s cannot be read: %s", path, exc)
    if isinstance(exc, NewerVersionError):
        return Problem(
            ProblemKind.NEWER_VERSION,
            str(exc),
            path=path,
            member=exc.member,
            rule=exc.rule,
            app_version=exc.app_version,
        )
    return Problem(ProblemKind.DAMAGED, str(exc), path=path, member=exc.member, rule=exc.rule)
