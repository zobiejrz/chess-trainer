"""Saved reports and the players list. See SPEC.md §13.1-§13.3.

Reports are `<uuid>.json` files in `AppPaths.player_eval_reports_dir`, written atomically.
Report files are untrusted: a file that cannot be read becomes a `ReportProblem` in the list,
never an exception. The players list lives in settings.json under `player_eval.players`.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from chess_trainer.fileio import temp_prefix
from chess_trainer.player_eval.models import Account, Platform
from chess_trainer.player_eval.report_schema import (
    ReportError,
    ReportJson,
    UnsupportedReportVersion,
    load_report,
    validate_report,
)
from chess_trainer.settings import AppPaths, Settings

_log = logging.getLogger(__name__)

SETTINGS_KEY = "player_eval"
PLAYERS_KEY = "players"


# --- reports -------------------------------------------------------------------------------


class ReportProblemKind(StrEnum):
    INVALID = "invalid"
    """Unreadable, not JSON, or fails validation."""
    UNSUPPORTED = "unsupported"
    """A `schema_version` this app cannot read (newer, or too old to migrate)."""


@dataclass(frozen=True, slots=True)
class ReportProblem:
    report_id: uuid.UUID
    path: Path
    kind: ReportProblemKind
    message: str


@dataclass(frozen=True, slots=True)
class ReportEntry:
    report_id: uuid.UUID
    path: Path
    report: ReportJson


@dataclass(frozen=True, slots=True)
class ReportListing:
    reports: tuple[ReportEntry, ...]
    """Newest `generated_at_ms` first."""
    problems: tuple[ReportProblem, ...]
    """In file-name order; each can be deleted."""


def report_path(paths: AppPaths, report_id: uuid.UUID) -> Path:
    return paths.player_eval_reports_dir / f"{report_id}.json"


def save_report(
    paths: AppPaths, report: ReportJson, report_id: uuid.UUID | None = None
) -> uuid.UUID:
    """Validate and write `report` atomically; returns its id (a new one unless given)."""
    validate_report(report)
    report_id = report_id or uuid.uuid4()
    text = json.dumps(report, indent=1, ensure_ascii=False, allow_nan=False, sort_keys=True)
    write_text_atomic(report_path(paths, report_id), text + "\n")
    return report_id


def load_report_file(path: Path) -> ReportJson:
    """Read one report file; `ReportError` (or `UnsupportedReportVersion`) if unusable."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReportError(f"cannot read: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ReportError(f"not valid JSON: {exc}") from exc
    return load_report(data)


def load_saved_report(paths: AppPaths, report_id: uuid.UUID) -> ReportJson:
    return load_report_file(report_path(paths, report_id))


def list_reports(paths: AppPaths) -> ReportListing:
    """Every `<uuid>.json` in the reports folder, loaded or reported as a problem."""
    directory = paths.player_eval_reports_dir
    try:
        files = sorted(p for p in directory.iterdir() if p.suffix.lower() == ".json")
    except FileNotFoundError:
        return ReportListing((), ())
    except OSError as exc:
        _log.warning("cannot list %s (%s)", directory, exc)
        return ReportListing((), ())
    reports: list[ReportEntry] = []
    problems: list[ReportProblem] = []
    for path in files:
        report_id = _report_id(path)
        if report_id is None:
            continue  # not one of ours (temp file, stray download)
        try:
            reports.append(ReportEntry(report_id, path, load_report_file(path)))
        except UnsupportedReportVersion as exc:
            problems.append(ReportProblem(report_id, path, ReportProblemKind.UNSUPPORTED, str(exc)))
        except ReportError as exc:
            problems.append(ReportProblem(report_id, path, ReportProblemKind.INVALID, str(exc)))
    reports.sort(key=lambda e: (-e.report["meta"]["generated_at_ms"], str(e.report_id)))
    return ReportListing(tuple(reports), tuple(problems))


def delete_report(paths: AppPaths, report_id: uuid.UUID) -> bool:
    """Remove a report file (valid or not); `False` if there was none."""
    try:
        report_path(paths, report_id).unlink()
    except FileNotFoundError:
        return False
    return True


def _report_id(path: Path) -> uuid.UUID | None:
    try:
        parsed = uuid.UUID(path.stem)
    except ValueError:
        return None
    return parsed if str(parsed) == path.stem.lower() else None


def write_text_atomic(path: Path, text: str) -> None:
    """Write `path` as UTF-8 with `\\n` line ends, atomically (`write_bytes_atomic`)."""
    write_bytes_atomic(path, text.encode("utf-8"))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """Write `path`: a temp file in the same directory, then `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=temp_prefix(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- players -------------------------------------------------------------------------------


def players_from_settings(settings: Settings) -> tuple[Account, ...]:
    """The configured accounts, first = default. Invalid and duplicate entries are dropped
    with a warning (§9.1 rules)."""
    section = settings.extra.get(SETTINGS_KEY)
    if section is None:
        return ()
    if not isinstance(section, Mapping):
        _log.warning("invalid setting %s=%r; ignoring it", SETTINGS_KEY, section)
        return ()
    entries = section.get(PLAYERS_KEY, [])
    if not isinstance(entries, list):
        _log.warning("invalid setting %s.%s=%r; no players", SETTINGS_KEY, PLAYERS_KEY, entries)
        return ()
    players: list[Account] = []
    for entry in entries:
        account = _account(entry)
        if account is None:
            _log.warning("invalid player entry %r; dropping it", entry)
        elif any(p.key == account.key for p in players):
            _log.warning("duplicate player entry %r; dropping it", entry)
        else:
            players.append(account)
    return tuple(players)


def settings_with_players(settings: Settings, players: Sequence[Account]) -> Settings:
    """`settings` with the players list replaced; other `player_eval` keys are kept.

    Save it through `SettingsStore.update(extra=...)` so the store stays the one writer.
    """
    _check_unique(players)
    section = settings.extra.get(SETTINGS_KEY)
    kept = dict(section) if isinstance(section, Mapping) else {}
    kept[PLAYERS_KEY] = [
        {"platform": p.platform.value, "username": p.username, "platform_id": p.platform_id}
        for p in players
    ]
    return settings.replace(extra={**settings.extra, SETTINGS_KEY: kept})


def _check_unique(players: Iterable[Account]) -> None:
    seen: set[tuple[Platform, str]] = set()
    for player in players:
        if player.key in seen:
            raise ValueError(f"duplicate player {player.platform} {player.platform_id}")
        seen.add(player.key)


def _account(entry: object) -> Account | None:
    if not isinstance(entry, Mapping):
        return None
    try:
        return Account(Platform(entry["platform"]), entry["username"], entry["platform_id"])
    except KeyError, ValueError, TypeError:
        return None
