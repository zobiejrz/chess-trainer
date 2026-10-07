"""Application data locations. See SPEC.md §4.1."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import platformdirs

from chess_puzzle_trainer import APP_ID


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
        dirs = platformdirs.PlatformDirs(APP_ID, appauthor=False, roaming=False)
        return cls(
            dirs.user_config_path, dirs.user_data_path, dirs.user_log_path, dirs.user_cache_path
        )

    @classmethod
    def under(cls, base: Path) -> AppPaths:
        """Everything below `base` (tests, portable installs)."""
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
        ):
            directory.mkdir(parents=True, exist_ok=True)
