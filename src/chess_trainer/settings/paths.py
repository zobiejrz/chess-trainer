"""Application data locations. See SPEC.md §4.1."""

from __future__ import annotations

import logging
import re
import shutil
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from chess_trainer import APP_ID, LEGACY_APP_IDS

_log = logging.getLogger(__name__)

DATA_ROOT_VARIABLE = "CHESS_TRAINER_DATA_ROOT"
"""Dev only (SPEC §4.1): when set to a non-empty path, every location lies under it."""

OLD_SET_CACHE_FILE = re.compile(r"[0-9a-f]{64}\.json|\.[0-9a-z_]{8}\.tmp")
"""The names the decoded-set cache of earlier versions wrote in `cache_dir/sets` (SPEC §4.1):
`<payload digest>.json` and `tempfile.mkstemp`'s `.<8 characters>.tmp`."""


def data_root(environ: Mapping[str, str]) -> Path | None:
    """The dev-only data root from `environ` (SPEC §4.1), a relative path taken from the working
    directory; `None` when `CHESS_TRAINER_DATA_ROOT` is unset or empty."""
    value = environ.get(DATA_ROOT_VARIABLE, "")
    return Path(value).absolute() if value else None


@dataclass(frozen=True, slots=True)
class AppPaths:
    config_dir: Path
    data_dir: Path
    log_dir: Path
    cache_dir: Path
    """Disposable data: everything below it can be deleted at any time (SPEC §13.1)."""

    @classmethod
    def default(cls) -> AppPaths:
        """The per-user platform directories from `platformdirs`."""
        return cls.for_app(APP_ID)

    @classmethod
    def for_app(cls, app_id: str) -> AppPaths:
        """The per-user platform directories for the appname `app_id`."""
        dirs = platformdirs.PlatformDirs(app_id, appauthor=False, roaming=False)
        return cls(
            dirs.user_config_path, dirs.user_data_path, dirs.user_log_path, dirs.user_cache_path
        )

    @classmethod
    def legacy(cls) -> tuple[AppPaths, ...]:
        """The directories of earlier appnames (`LEGACY_APP_IDS`), newest first."""
        return tuple(cls.for_app(app_id) for app_id in LEGACY_APP_IDS)

    def adopt(self, old: AppPaths) -> list[tuple[Path, Path, OSError | None]]:
        """Move `old`'s directories here where this one has none yet (SPEC §4.1).

        Returns `(old, new, error)` for every directory it tried to move; `error` is None
        on success. Directories nested in another (Windows keeps logs and cache inside
        the data folder) move with their parent, so parents go first.
        """
        pairs = sorted(
            {
                (old.config_dir, self.config_dir),
                (old.data_dir, self.data_dir),
                (old.log_dir, self.log_dir),
                (old.cache_dir, self.cache_dir),
            },
            key=lambda pair: len(pair[0].parts),
        )
        moves: list[tuple[Path, Path, OSError | None]] = []
        for source, target in pairs:
            if not source.is_dir() or target.exists():
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(source, target)
            except OSError as exc:
                moves.append((source, target, exc))
            else:
                moves.append((source, target, None))
        return moves

    @classmethod
    def under(cls, base: Path) -> AppPaths:
        """Everything below `base` (tests, `CHESS_TRAINER_DATA_ROOT`)."""
        return cls(base / "config", base / "data", base / "log", base / "cache")

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def database(self) -> Path:
        return self.data_dir / "trainer.sqlite3"

    @property
    def sets_dir(self) -> Path:
        return self.data_dir / "sets"

    @property
    def openings_dir(self) -> Path:
        """The user's opening files (SPEC §14.2), next to the puzzle sets."""
        return self.data_dir / "openings"

    @property
    def tablebases_dir(self) -> Path:
        """The downloaded endgame tablebases (SPEC §12.10), next to the puzzle sets."""
        return self.data_dir / "tablebases"

    @property
    def pieces_dir(self) -> Path:
        return self.data_dir / "pieces"

    @property
    def player_eval_reports_dir(self) -> Path:
        """Saved player-evaluation reports (SPEC §13.1)."""
        return self.data_dir / "player_eval" / "reports"

    @property
    def analysis_dir(self) -> Path:
        """The analysis board's PGN files and autosave (SPEC §15.1)."""
        return self.data_dir / "analysis"

    @property
    def backups_dir(self) -> Path:
        """Copies before a migration and automatic backups (SPEC §16.8); made when first
        needed, not on startup."""
        return self.data_dir / "backups"

    @property
    def player_eval_cache_dir(self) -> Path:
        """Downloaded games, analysis and profiles for player evaluation (SPEC §13.1)."""
        return self.cache_dir / "player_eval"

    @property
    def log_file(self) -> Path:
        return self.log_dir / "trainer.log"

    def create(self) -> None:
        """Create every directory that is missing (done on startup)."""
        for directory in (
            self.config_dir,
            self.data_dir,
            self.log_dir,
            self.sets_dir,
            self.openings_dir,
            self.tablebases_dir,
            self.pieces_dir,
            self.analysis_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def remove_old_set_cache(self) -> None:
        """Delete what the decoded-set cache of earlier versions left (SPEC §4.1): its files in
        `cache_dir/sets` (`OLD_SET_CACHE_FILE`), then the folder if that leaves it empty. Done on
        startup, best effort: logged at INFO, every error ignored, nothing else touched."""
        folder = self.cache_dir / "sets"
        try:
            if not stat.S_ISDIR(folder.lstat().st_mode):
                return  # a file or a link of that name: not the cache's folder
        except OSError:
            return  # no folder: nothing left to remove (the usual case)
        removed = 0
        try:
            for path in folder.iterdir():
                try:
                    if OLD_SET_CACHE_FILE.fullmatch(path.name) and stat.S_ISREG(
                        path.lstat().st_mode
                    ):
                        path.unlink()
                        removed += 1
                except OSError as exc:
                    _log.info("cannot remove the old cached set %s: %s", path, exc)
        except Exception as exc:
            _log.info("cannot list the old decoded-set cache folder %s: %s", folder, exc)
        if removed:
            _log.info("removed %d old cached sets from %s", removed, folder)
        try:
            folder.rmdir()  # fails while anything else is in it, which then stays
        except OSError as exc:
            _log.info("old decoded-set cache folder %s kept: %s", folder, exc)
        else:
            _log.info("removed the old decoded-set cache folder %s", folder)
