# chess-trainer

A cross-platform desktop chess trainer. At its core is the **Woodpecker
method**: solve the same ordered set of tactics puzzles again and again in
*cycles*, each cycle faster than the last (28 days, then 14, 7, 4, 2, 1).
It also trains openings, endgames (rated endgames: real positions from Lichess
games, played against the Maia-3 engine and judged by Stockfish; pure endgames: the basic
endings against perfect play from the Syzygy tablebases; Maia-3, Stockfish and the tables are
downloads you install yourself), and builds reports on your own chess.com / lichess games. It runs on
macOS, Windows and Linux (Python 3.14, PySide6 and its own chess core in Rust) and ships with
1,128 puzzles from the Lichess puzzle database.

- [SPEC.md](SPEC.md) is the design and file-format specification.
- [CLAUDE.md](CLAUDE.md) has the development commands and code conventions.
- The code is free software under the GNU GPL, version 3 or later: see
  [Licence](#licence).
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists every bundled asset
  and library with its licence, and the engines the app runs without shipping
  them; the app's **About** dialog shows the same.

## Running from source

Part of the app is a compiled module written in Rust, which the install step
builds. Before the first install you need:

- Rust, installed with [rustup](https://rustup.rs) (not your distribution's
  `cargo` or `rustup` package). It downloads the Rust version the project pins
  (in `rust-toolchain.toml`) the first time it's needed. Open a new terminal
  afterwards, or run `. "$HOME/.cargo/env"`, so `cargo` is on your `PATH`.
- A C compiler and linker, which also builds the bundled Syzygy prober:
  `gcc` or `clang` on Linux (on Debian/Ubuntu, `sudo apt install
  build-essential`), the Xcode Command Line Tools on macOS
  (`xcode-select --install`), or on Windows the Visual Studio 2022 Build Tools
  (17.5 or later) with the "Desktop development with C++" workload.

Then:

```bash
python3.14 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m chess_trainer
```

On Windows, use `py -3.14 -m venv .venv`, then `.venv\Scripts\pip` and
`.venv\Scripts\python` instead.

The first install takes a little longer while Rust compiles the module.
After changing anything in `rust/`, or pulling commits that do, rebuild it
with `.venv/bin/maturin develop --skip-install --release` (or rerun the
install step); until then a test reports the module as out of date.
[CLAUDE.md](CLAUDE.md) has the Rust checks.

## Using the board

Move by dragging a piece or by clicking it and then its target. While the
opponent is to move you can queue a *premove* the same way; right-click or
Escape cancels it (it can be turned off in Settings → Moves).

Right-drag draws an arrow, a right-click on a square highlights it; doing the
same again removes it, and a left-click on the board clears them all. Hold a
key while pressing the right button to pick the colour:

| Colour | Windows / Linux | macOS |
| ------ | --------------- | ----- |
| Green  | —               | —     |
| Red    | Shift           | Shift |
| Blue   | Alt             | Option |
| Yellow | Ctrl            | Command (or Control) |

## Where your data lives

| | Puzzle sets, piece sets, history | Settings | Log |
|---|---|---|---|
| **Linux** | `~/.local/share/chess-trainer/` | `~/.config/chess-trainer/` | `~/.local/state/chess-trainer/log/` |
| **macOS** | `~/Library/Application Support/chess-trainer/` | same folder | `~/Library/Logs/chess-trainer/` |
| **Windows** | `%LOCALAPPDATA%\chess-trainer\` | same folder | `%LOCALAPPDATA%\chess-trainer\Logs\` |

The app used to be called *chess-puzzle-trainer*. The first time it starts
under the new name, it moves your existing `chess-puzzle-trainer` folders to
the locations above.

Your own puzzle sets go in the `sets` subfolder and piece sets in `pieces`.
**About** on the home screen links to both folders. Your history
(`trainer.sqlite3`) is stored by set id, not by file. If you remove a set and
add it back later, your progress comes back with it.

## Adding puzzle sets

The app reads puzzle sets as `.wpset` files (SPEC §3). You can add one in two
ways:

- **Import set…** on the home screen checks the file and copies it into the
  `sets` folder. A file that fails the check is refused with the reason.
- **Drop the file into the `sets` folder** by hand. The home screen picks it
  up while the app is running. A file that doesn't load appears under
  "Not loaded" with its error; it never stops the app.

To create a `.wpset` file, use the `wpset` tool that comes with the app (see
[Building](#building) for a stand-alone `wpset` executable). Run
`.venv/bin/wpset --help` for every option. The options you'll use most:

| Option | Effect |
|---|---|
| `--name` | Set name shown in the app (default: the study name or the file name) |
| `--section-size N` | Split the set into sections of N puzzles |
| `--set-id UUID` | Keep the same set id when you rebuild (see below) |
| `--license`, `--author`, `--source` | Record where the puzzles came from |
| `--strict` | Stop at the first entry that can't be converted (by default it is skipped and reported) |

To check a file, or list every puzzle in it, run:

```bash
.venv/bin/wpset info mine.wpset --list
```

### From the Lichess puzzle database

Download `lichess_db_puzzle.csv.zst` from
<https://database.lichess.org/#puzzles> (CC0). You can feed it in as it is
(compressed) or filter it down to the rows you want first. The command below
makes up to 500 puzzles in three tiers by rating:

```bash
.venv/bin/wpset from-lichess lichess_db_puzzle.csv.zst -o lichess-500.wpset \
    --name "My Lichess set" --limit 500 \
    --rating-tiers "Easy:1500,Intermediate:2000,Advanced" --section-size 50 \
    --license CC0-1.0 --source https://database.lichess.org/#puzzles
```

### From a Lichess study (PGN)

Each chapter of the study becomes one puzzle:

1. **Set up each chapter as a puzzle.** Start it from the puzzle position
   (create the chapter "From position" or with a FEN), so the export has a
   `FEN` header. Chapters that start from the normal starting position are
   skipped. Then:
   - Enter the solution as the **mainline**: your moves and the opponent's
     replies, ending with your move. The trainer only accepts this exact line
     (an alternative mate counts as wrong), so put alternatives in variations;
     variations, comments and arrows are ignored.
   - Set the chapter's **orientation** to the side that solves. You can also
     start the mainline with the opponent's last move (the "setup move"),
     which the trainer animates before you play. If the mainline starts with
     your move, `wpset` invents a quiet opponent move that leads to the
     position.
2. **Export the study.** Open it and go to *Share & export* → *Study PGN*
   (or download `https://lichess.org/api/study/<study id>.pgn`).
3. **Convert it:**

   ```bash
   .venv/bin/wpset from-pgn my-study.pgn -o my-study.wpset --section-size 25
   ```

   The set is named after the study (`--name` changes that). `wpset` prints
   every chapter it skipped, with the reason, and how many setup moves it
   invented. You can pass several PGN files at once. Without `--section-size`, each
   study becomes its own section.
4. Import `my-study.wpset` in the app.

A chapter's export looks like this:

```
[Event "Endgames: Back rank"]
[FEN "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"]
[SetUp "1"]
[StudyName "Endgames"]
[ChapterName "Back rank"]
[Orientation "white"]

1. Rd8# *
```

`--setup-move first-move` or `--setup-move synthesize` overrides the
automatic choice, which is needed for PGN files without an `Orientation`
header (SPEC §10.2). Any PGN with `FEN` headers works, not only Lichess
exports.

### Rebuilding a set you already train with

Your progress is keyed by the set's id and each puzzle's position in it, and
a published set must never change (SPEC §3.7):

- **Same puzzles**, for example after changing the name or metadata only:
  rebuild with `--set-id <old id>`, which `wpset info` shows. This keeps the
  id and your progress.
- **Added, removed or reordered puzzles**: build with a new id (leave out
  `--set-id`). The app refuses a file that reuses an old id with different
  puzzles.

## Adding piece sets

A piece set is a folder in the `pieces` data folder. Its name is the set's id
(lowercase letters, digits, `-` and `_`). It holds a `manifest.json` and 12
images: `wP wN wB wR wQ wK bP bN bB bR bQ bK`, as `.svg` (preferred) or
square `.png` of at least 128 px, each 1 MiB at most.

```
pieces/
  my-pieces/
    manifest.json
    wP.svg wN.svg wB.svg wR.svg wQ.svg wK.svg
    bP.svg bN.svg bB.svg bR.svg bQ.svg bK.svg
```

```json
{
  "format": 1,
  "name": "My Pieces",
  "author": "Your Name",
  "license": "CC0-1.0",
  "source": "https://example.org/where-you-got-them",
  "files": {"wP": "white-pawn.svg"}
}
```

- `format`, `name` and `license` (an SPDX id) are required. `author` and
  `source` are recommended and appear in Settings and in About.
- `files` is optional. Use it only when the image names differ from
  `<key>.svg`.
- SVGs must render with Qt's SVG Tiny 1.2 renderer. Most piece sets do, but
  SVGs that rely on CSS or filters may not.

Open **Settings** (the gear button at the bottom of the sidebar) → *Board*.
**Open folder** goes to the `pieces` folder, and new sets appear in the
piece-set list as soon as they are saved. A folder with a problem (a missing
image, a bad manifest, an SVG Qt can't draw) is listed with its error. Only
use pieces whose licence allows the use you have in mind. The full rules are
in SPEC §9.2.

## Building

[Nuitka](https://nuitka.net) compiles the app into a stand-alone program that
runs without Python installed. It can't cross-compile, so build on each OS you
want to ship for. The build script is [`packaging/build.py`](packaging/build.py):

- `packaging/build.py app` builds the app as a folder (an app bundle on macOS).
- `packaging/build.py wpset` builds the `wpset` command-line tool as one executable.
- `packaging/build.py` with neither builds both.

Use a 64-bit Python 3.14 from <https://www.python.org/downloads/>, or your
Linux distribution's package. Build from a clean virtual environment with
the `build` extra, which installs Nuitka, Pillow (it converts the PNG icon to
`.icns` and `.ico`) and, on Linux, patchelf. Nuitka translates the app's
Python code to C, so the build machine needs a C compiler. The install step
also compiles the app's Rust module, so it needs Rust as well (see
[Running from source](#running-from-source)). A build takes a few minutes and
all CPU cores; Nuitka keeps its work in `build/nuitka/` and writes the result
to `dist/`, replacing an earlier `dist/chess-trainer` or `dist/wpset` (from
an older build too) and leaving anything else there alone. If
[ccache](https://ccache.dev) is installed, Nuitka uses it and rebuilds faster.

Use a fresh virtual environment for builds, not your development one: the
script warns when it finds packages the pins don't name. It never bundles
them, only the standard library and the app's own dependencies, and stops if
a build would contain anything else.

The `-c packaging/requirements-build.txt` in the install step pins every
package, including the ones other packages pull in, to the versions the
build was tested with. Every build of the same commit then ships the same
libraries on every OS. Leave it out and pip installs the newest releases,
which may not build. To update the pinned versions, see
[Updating the pinned versions](#updating-the-pinned-versions).

Each output carries `LICENSE` (the app's own, GPL-3.0),
`THIRD_PARTY_NOTICES.md` and a `licenses/` folder next to
the executable; keep them with it when you share it. `licenses/` has the GPL
and LGPL texts (version 3, from [`packaging/licenses/`](packaging/licenses)),
the licence exception for the Nuitka runtime code compiled into the
executables, and the bundled libraries' own licence files. The app's report
PDFs use fpdf2, which is LGPL-licensed, like Qt: the app folder has fpdf2 as
plain Python files in `fpdf/` and Qt as separate libraries, so users can
replace them with their own versions (SPEC.md §11 says how).

The macOS and Windows steps below are written but haven't been tried yet;
only the Linux build has been checked.

### macOS

Not yet tried. You need the Xcode Command Line Tools (`xcode-select
--install`), which bring the C compiler and the `codesign` tool the build
uses.

```bash
python3.14 -m venv .venv
.venv/bin/pip install -e ".[build]" -c packaging/requirements-build.txt
.venv/bin/python packaging/build.py
```

This produces `dist/Chess Trainer.app` and `dist/wpset/wpset`.

- To share the app, zip it with `ditto -c -k --keepParent "dist/Chess Trainer.app" ChessTrainer-mac.zip`,
  which keeps the bundle's symlinks intact.
- The build matches the Python's architecture: an Apple Silicon Mac builds
  `arm64`, and an Intel Mac builds `x86_64`.
- The app is signed ad hoc only, so on another Mac the first launch needs
  right-click → *Open*. To distribute it widely, sign it with your own
  identity and have Apple notarize it. Before that, change `BUNDLE_ID` in
  `packaging/build.py` to your own reverse-DNS id.

### Windows

Not yet tried. You need the Visual Studio 2022 Build Tools, 17.5 or later,
with the "Desktop development with C++" workload: they compile the Rust
module's C code and Nuitka's output. Run these in PowerShell or `cmd`:

```bat
py -3.14 -m venv .venv
.venv\Scripts\pip install -e ".[build]" -c packaging\requirements-build.txt
.venv\Scripts\python packaging\build.py
```

This produces `dist\chess-trainer\chess-trainer.exe` and
`dist\wpset\wpset.exe`.

- Ship the whole `dist\chess-trainer` folder, zipped, not just the
  `.exe`.
- The app needs Windows 10 version 1903 or later for Syzygy folders whose
  path has non-English characters (it asks Windows for UTF-8 file names).
- An unsigned executable triggers a SmartScreen warning ("More info" → "Run
  anyway"). Signing it with a code-signing certificate avoids that.

### Linux

```bash
python3.14 -m venv .venv
.venv/bin/pip install -e ".[build]" -c packaging/requirements-build.txt
.venv/bin/python packaging/build.py
```

This produces `dist/chess-trainer/` and `dist/wpset/` (the `wpset`
executable). Next to the `chess-trainer` executable, the folder has
`install.sh`, `uninstall.sh` and the app icon. Ship the whole folder as a
tarball:

```bash
tar czf chess-trainer-linux.tar.gz -C dist chess-trainer
```

- A build only runs on Linux systems at least as new as the one it was built
  on (glibc). Build on the oldest distribution you want to support.
- The build uses the system's own X11, Wayland, GTK and OpenGL libraries
  rather than bundling them, as Linux programs normally do.

#### Installing on Linux

These are the steps for the people you send the tarball to:

1. Extract it, either with your file manager's "Extract here" or with:

   ```bash
   tar xzf chess-trainer-linux.tar.gz
   ```

2. Run the install script once:

   ```bash
   ./chess-trainer/install.sh
   ```

   It copies the app to `~/.local/opt/chess-trainer/` and adds
   **Chess Trainer** to your app launcher. It doesn't need `sudo`.
   Some desktops only show the new entry after you log out and back in.
3. Start the app from the launcher. You can delete the tarball and the
   extracted folder.

To update, extract the new tarball and run its `install.sh`. It replaces the
old version, and your puzzle history and settings stay as they are.

To uninstall, run `~/.local/opt/chess-trainer/uninstall.sh`. It
removes the app and its launcher entry. Your history and settings are kept
(see [Where your data lives](#where-your-data-lives)); delete those folders
too to remove everything.

You can also run the app without installing it: start
`chess-trainer/chess-trainer` from the extracted folder.

Qt needs a few X11/Wayland system libraries that aren't bundled. If the app
won't start with a "could not load the Qt platform plugin xcb" error,
install them. On Debian/Ubuntu:

```bash
sudo apt install libxcb-cursor0 libxkbcommon-x11-0
```

### Updating the pinned versions

`pyproject.toml` says which versions of each dependency the app supports;
`packaging/requirements-build.txt` pins the exact versions builds use. Change
the pins on purpose, in their own commit:

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/uv pip compile pyproject.toml --extra build --universal --python-version 3.14 -o packaging/requirements-build.txt
.venv/bin/pytest tests/test_about.py
```

If a package was added or dropped, the test names it. Add it to (or remove it
from) `LIBRARIES` in `src/chess_trainer/about.py` and the library table in
`THIRD_PARTY_NOTICES.md`, or, if builds don't bundle it (a build tool, say),
to the test's list of packages left out. Write the distribution's name in
`LIBRARIES` the way its own metadata spells it (`PySide6_Essentials`, not
`PySide6-Essentials`): the built app looks versions up by that exact name,
ignoring only case, and the test checks it. Then build in a fresh virtual
environment and check the About dialog.

Nuitka is pinned exactly in `pyproject.toml` (the `build` extra) as well. To
move to a newer Nuitka, change that pin, regenerate the pins as above, build,
and check the app as SPEC.md §11 describes: the About dialog's versions, a
report's PDF, and the endgame page with real engines.

The Rust crates are pinned in `rust/Cargo.lock`, and the build hook builds
exactly those versions. To update them:

```bash
cargo update --manifest-path rust/Cargo.toml
cargo deny --manifest-path rust/Cargo.toml check licenses bans sources
.venv/bin/maturin develop --skip-install --release
.venv/bin/pytest tests/test_about.py tests/chesscore/test_native.py
```

`cargo deny` fails on a crate whose licence isn't on the list in
`rust/deny.toml`; don't add one without deciding to. The About test names
every crate built into the module whose version changed or that was added or
dropped: update `CRATES` in `src/chess_trainer/about.py` and the crate table
in `THIRD_PARTY_NOTICES.md`, or, for a crate that only runs while compiling,
the test's `NOT_LINKED` list. The Rust toolchain itself is pinned in
`rust-toolchain.toml`; a new version there also changes the "Rust standard
library" row.

### Making a release build

The GPL asks that everyone who gets a build can get its exact source. A build
is a release build when it comes from a clean checkout of the version's tag
(`v<version>`, the version in `src/chess_trainer/__init__.py`) and
`SOURCE_URL` there names the public repository; the build script warns about
each of these it finds missing, and still builds (fine for a build you only
try yourself). Publish the release on that tag: GitHub attaches the tag's
source archives to it. Qt and PySide6 ship as binaries, so
`THIRD_PARTY_NOTICES.md` links their source archives ("Source code"); when
you change the pinned PySide6 version, update those links (the About test
checks they match the pin).

### Changing the icon

The app icon is `src/chess_trainer/resources/icons/app.png`, rendered from the
drawing `scripts/app_icon.png` by `.venv/bin/python scripts/build_app_icon.py`,
which cuts it to the rounded square of `scripts/app_icon_shape.svg`. Replace the
drawing (a square image, 1024 px recommended) and rerun the script (or replace
`app.png` with any square PNG), then rebuild. The app window, the About dialog and the macOS
and Windows executables all use it: `packaging/build.py` converts it to
`.icns` and `.ico` with Pillow, and copies it next to the Linux executable for
`install.sh`. Record the new icon's licence in
`resources/icons/LICENSE.md` and `THIRD_PARTY_NOTICES.md`.

## Licence

Copyright © 2026 zobiejrz.

chess-trainer is free software: you can redistribute it and/or modify it
under the terms of the GNU General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. It is distributed in the hope that it will be useful, but
WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
FITNESS FOR A PARTICULAR PURPOSE. See [`LICENSE`](LICENSE) for the full text.

The bundled assets (puzzles, pieces, sounds, fonts) and the libraries in the
builds keep their own licences, listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); the assets original to this
project are CC0-1.0. Stockfish and Maia-3 are separate programs you install
yourself, under their own licences.
