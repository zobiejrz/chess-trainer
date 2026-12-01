"""Desktop chess trainer: Woodpecker-method puzzles, endgames, openings, game reports."""

__version__ = "0.19.0"
"""The app's version: the only place it is set (pyproject.toml reads it via hatch)."""

RELEASES_URL = "https://github.com/zobiejrz/chess-trainer"
"""The GitHub repository the app's releases are published on, as
`https://github.com/<owner>/<repository>` (SPEC §18). Each release is tagged with the version it
ships (`v0.18.0`, `0.18.0`, or `v0.19.0-beta` for a pre-release). Empty: the app has no update
check (no setting, no prompt)."""

SOURCE_URL = "https://github.com/zobiejrz/chess-trainer"
"""Where the app's source code is published, as `https://…` (SPEC §8, §11): the About dialog
links to it, and each release's source is that repository at the release's tag. Empty: no
link, and `packaging/build.py` warns that a build made now has no published source."""

LICENSE = "GPL-3.0-or-later"
"""The app's own licence (SPDX), the `license` of pyproject.toml and rust/Cargo.toml; the text
is `LICENSE` at the repository root. Bundled assets and libraries keep their own (§9.3)."""

LICENSE_URL = "https://www.gnu.org/licenses/gpl-3.0.html"
"""The licence text the About dialog links to (GPL-3.0 §5(d), SPEC §8)."""

COPYRIGHT = "Copyright © 2026 zobiejrz"
"""The app's copyright notice, untranslated like the licences (SPEC §8): the About dialog, and
the Windows version information and macOS Info.plist of the builds (§11)."""

APP_NAME = "Chess Trainer"
"""Human-readable application name."""

APP_ID = "chess-trainer"
"""platformdirs appname; see SPEC.md §4.1."""

LEGACY_APP_IDS = ("chess-puzzle-trainer",)
"""Earlier appnames whose folders are moved to `APP_ID` on startup (SPEC §4.1)."""

WINDOWS_ICON_SCALE = 0.88
"""Share of the canvas the app icon fills on Windows, centred on a transparent margin: Windows
icons leave one, so the full-bleed `icons/app.png` would look too big there (SPEC §4.1, §11)."""
