"""Desktop chess trainer: Woodpecker-method puzzles, endgames, openings, game reports."""

__version__ = "0.17.0"
"""The app's version: the only place it is set (pyproject.toml reads it via hatch)."""

RELEASES_URL = ""
"""The GitHub repository the app's releases are published on, as
`https://github.com/<owner>/<repository>` (SPEC §18). Each release is tagged with the version it
ships (`v0.18.0` or `0.18.0`). Empty: the app has no update check (no setting, no prompt)."""

APP_NAME = "Chess Trainer"
"""Human-readable application name."""

APP_ID = "chess-trainer"
"""platformdirs appname; see SPEC.md §4.1."""

LEGACY_APP_IDS = ("chess-puzzle-trainer",)
"""Earlier appnames whose folders are moved to `APP_ID` on startup (SPEC §4.1)."""

WINDOWS_ICON_SCALE = 0.88
"""Share of the canvas the app icon fills on Windows, centred on a transparent margin: Windows
icons leave one, so the full-bleed `icons/app.png` would look too big there (SPEC §4.1, §11)."""
