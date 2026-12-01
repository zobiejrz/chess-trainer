# Third-party notices

Assets bundled with chess-trainer, with their sources and licences
(SPEC §9.3), and the engines and data it uses without shipping them (SPEC §8).

chess-trainer itself is Copyright © 2026 zobiejrz, free software under the GNU General Public
License, version 3 or (at your option) any later version (`GPL-3.0-or-later`; the text is
`LICENSE`), with ABSOLUTELY NO WARRANTY. The assets and libraries below keep their own licences;
the ones original to this project are CC0-1.0.

## Lichess puzzle database

- **Files**: `src/chess_trainer/resources/sets/default.wpset`,
  `src/chess_trainer/resources/sets/hard_endgames.wpset`,
  `src/chess_trainer/resources/puzzles/rated_pool.wpset`,
  `src/chess_trainer/resources/pure_endgames/positions.json` (with the game database below)
- **Author**: lichess.org
- **Source**: https://database.lichess.org/#puzzles
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: puzzles selected and re-encoded by `scripts/build_default_set.py`
  (default set, 1,128 puzzles, SPEC §10.4) and `scripts/build_hard_endgames_set.py`
  (Hard Endgames Set, 1,000 puzzles, SPEC §10.5) and `scripts/build_rated_puzzle_pool.py`
  (rated-puzzle pool, 77,397 puzzles with Lichess's ratings, SPEC §17.2). The SHA-256 of the input
  `lichess_db_puzzle.csv.zst` is recorded in each set's `source_sha256` metadata.
  `scripts/build_pure_endgames.py` (SPEC §12.17) takes the Pure Endgames positions (14 cards of
  12 positions) from the positions the puzzles' solution lines reach; the file records each
  position's puzzle URL and the input's SHA-256 in its `source`.

## Lichess game database

- **Files**: `src/chess_trainer/resources/endgames/pool.wpend` (the rated-endgames
  position pool), `scripts/endgame_pool/candidates.jsonl.zst` (its build intermediate), the
  test pool in `tests/data/endgame_pool/` (`small.wpend`, `candidates.jsonl.zst`, `games.pgn`)
  and `src/chess_trainer/resources/pure_endgames/positions.json` (with the puzzle database
  above)
- **Author**: lichess.org (games played on Lichess)
- **Source**: https://database.lichess.org/ (`lichess_db_standard_rated_YYYY-MM.pgn.zst`)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: endgame positions taken from the games by `scripts/build_endgame_pool.py`
  (SPEC §12.7); the pool records each position's Lichess game id and ply. The months used, with
  their SHA-256 (and that of the byte prefix read), are pinned in
  `scripts/endgame_pool/inputs.json` and recorded in the pool's `inputs` metadata, next to
  `license` and `source`. The positions' ratings come from the Maia-3 model and their labels
  from Stockfish, run at build time (see "Not included" below); neither ships with the app.
  `scripts/build_pure_endgames.py` (SPEC §12.17) tops up the Pure Endgames cards the puzzles
  leave short from the same pinned month, recording each position's game URL and ply; the
  Syzygy tables (see "Not included" below) verify every position at build time.

## Cburnett chess pieces

- **Files**: `src/chess_trainer/resources/pieces/cburnett/*.svg`
- **Author**: Cburnett (Wikimedia Commons), with edits by Antonsusi,
  TomFryers, Cyco130, Apathor, Edemaine and Smasongarrison
- **Source**: https://commons.wikimedia.org/wiki/Category:SVG_chess_pieces/Standard_transparent
  (`File:Chess_{p,n,b,r,q,k}{l,d}t45.svg`)
- **Licence**: BSD-3-Clause OR GPL-2.0-or-later OR
  GFDL-1.2-no-invariants-or-later OR CC-BY-SA-3.0, at the recipient's choice;
  redistributed here under BSD-3-Clause
- **Notes**: unmodified copies; the full licence text, per-file Commons links
  and SHA-1 checksums are in `resources/pieces/cburnett/LICENSE.md`.

## Piece sets from the Lichess repository

Five further piece sets are unmodified copies of the files in the Lichess
repository (`lichess-org/lila` commit `4a8530820c`, folder
`public/piece/<id>/`), which lists each under the licence below in its
`COPYING.md`. Each licence was also checked at the artist's own source. The
licence text and SHA-1 checksums of each set are in
`resources/pieces/<id>/LICENSE.md`.

| Files (`src/chess_trainer/resources/pieces/…`) | Author | Source | Licence |
|---|---|---|---|
| `chessnut/*.svg` | Alexis Luengas | https://github.com/LexLuengas/chessnut-pieces | Apache-2.0 |
| `rhosgfx/*.svg` | RhosGFX | https://rhosgfx.itch.io/vector-chess-pieces | CC0-1.0 |
| `celtic/*.svg` | Maurizio Monge | https://github.com/maurimo/chess-art | MIT |
| `spatial/*.svg` | Maurizio Monge | https://github.com/maurimo/chess-art | MIT |
| `kiwen-suwi/*.svg` | neverRare | https://github.com/neverRare/kiwen-suwi | CC-BY-4.0 |

## Kenney sound effects

- **Files**: `src/chess_trainer/resources/sounds/{move,capture,wrong,solved}.ogg`
- **Author**: Kenney (www.kenney.nl)
- **Source**: https://kenney.nl/assets/impact-sounds (`impactWood_light_000.ogg`,
  `impactWood_heavy_002.ogg`) and https://kenney.nl/assets/interface-sounds
  (`error_008.ogg`, `confirmation_001.ogg`)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: unmodified copies, renamed; original names, SHA-256 checksums and
  the packs' checksums are in `resources/sounds/LICENSE.md`.

## Daily-goal chime

- **Files**: `src/chess_trainer/resources/sounds/goal.wav`
- **Author**: chess-trainer contributors (original to this project;
  synthesised by `scripts/build_goal_sound.py`)
- **Licence**: CC0-1.0 (public domain dedication)

## App icon

- **Files**: `src/chess_trainer/resources/icons/app.png`
- **Author**: chess-trainer contributors (original to this project;
  hand-drawn, `scripts/app_icon.png`, cut to a rounded square by `scripts/build_app_icon.py`)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: see `resources/icons/LICENSE.md`.

## Bundled openings

- **Files**: `src/chess_trainer/resources/openings/*.wpset`
- **Author**: chess-trainer contributors (original to this project; built from
  `scripts/openings/*.pgn` by `scripts/build_default_openings.py`, SPEC §14.2)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: each set's `license` metadata records it.

## Opening names

- **Files**: `src/chess_trainer/resources/eco/eco.tsv`
- **Author**: lichess.org contributors
- **Source**: https://github.com/lichess-org/chess-openings (`a.tsv` … `e.tsv` at commit
  `a6189a30dc273ccb21fc2536a9a2fefd5592a67a`, turned into positions by
  `scripts/build_eco.py`)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: see `resources/eco/LICENSE.md`.

## DejaVu Sans

- **Files**: `src/chess_trainer/resources/fonts/DejaVuSans.ttf`,
  `src/chess_trainer/resources/fonts/DejaVuSans-Bold.ttf`,
  `src/chess_trainer/resources/fonts/DejaVuSans-Oblique.ttf`,
  `src/chess_trainer/resources/fonts/DejaVuSans-BoldOblique.ttf`
- **Author**: the DejaVu fonts project, based on Bitstream Vera (Bitstream, Inc.), with glyphs
  from the Arev fonts (Tavmjong Bah)
- **Source**: https://dejavu-fonts.github.io/ (version 2.35, copied from Matplotlib 3.11.2's
  `mpl-data/fonts/ttf/`)
- **Licence**: Bitstream Vera licence (`Bitstream-Vera`) and the Arev fonts licence, both
  permissive (copies may be redistributed, also as part of a larger package; modified fonts
  must be renamed); DejaVu's own changes are in the public domain
- **Notes**: unmodified copies; the report charts measure and draw their text with the
  regular and bold fonts (SPEC §13.14), and report PDFs embed all four (SPEC §13.15). The full
  licence text and SHA-256 checksums are in `resources/fonts/LICENSE.md`.

## Libraries in packaged builds

The stand-alone builds (`packaging/build.py`, SPEC §11) bundle these libraries; the
About dialog lists them with their versions. Each build carries this file and the libraries'
own licence files (`licenses/`).

| Library | Licence | Source |
|---|---|---|
| Python | PSF-2.0 | https://www.python.org |
| Qt for Python (PySide6-Essentials, shiboken6) and Qt | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | https://pyside.org |
| pyminiaudio | MIT | https://github.com/irmen/pyminiaudio |
| cffi | MIT-0 | https://github.com/python-cffi/cffi |
| platformdirs | MIT | https://github.com/tox-dev/platformdirs |
| python-zstandard | BSD-3-Clause | https://github.com/indygreg/python-zstandard |
| Pillow (with fpdf2) | MIT-CMU | https://python-pillow.org |
| fontTools (chart text; also with fpdf2) | MIT | https://github.com/fonttools/fonttools |
| fpdf2 (report PDFs) | LGPL-3.0-only | https://github.com/py-pdf/fpdf2 |

Report PDFs embed the bundled DejaVu Sans fonts (see "DejaVu Sans" above; the Bitstream Vera
licence lets them be embedded and redistributed); the app bundles no other font.

## Licence texts in packaged builds

Qt, Qt for Python (PySide6, shiboken6) and fpdf2 are under the GNU Lesser General Public License
version 3 (Qt for Python is also offered under the GPL; the app uses it under the LGPL), which
adds permissions to the GNU General Public License version 3. LGPL-3.0 §4 asks for both texts to
accompany the app. They are in `packaging/licenses/` (the Free Software Foundation's texts,
unmodified, as Debian's `base-files` package ships them in `/usr/share/common-licenses/`), and
every build copies them into its `licenses/` folder. The app folder holds Qt and PySide6 as
separate shared libraries and fpdf2 as its Python source files, which users may replace (SPEC
§11 says how). The GPL-3.0 text is also the app's own licence, which every
build ships again as `LICENSE` next to the executable.

| File | SHA-256 |
|---|---|
| `GPL-3.0.txt` | `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986` |
| `LGPL-3.0.txt` | `e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118` |

## Source code

GPL-3.0 §6 and LGPL-3.0 §4 ask that whoever receives a build can get its source (SPEC §11).

- **chess-trainer**: every release is built from a clean checkout of the release's tag
  (`v<version>`) of the repository the About dialog links to (`chess_trainer.SOURCE_URL`); the release page
  carries that tag's source archives. The source includes the build script
  (`packaging/build.py`) and the pinned versions it installs (`packaging/requirements-build.txt`).
- **fpdf2**: shipped as its source, the `.py` files in the app folder's `fpdf/`.
- **Qt and Qt for Python**: the builds bundle the binaries of the PySide6-Essentials wheels
  pinned in `packaging/requirements-build.txt`, unmodified. Their source is the Qt Project's
  archives of the same version:

| Code | Version | Source archive |
|---|---|---|
| Qt for Python (PySide6, shiboken6) | 6.12.0 | https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.0-src/pyside-setup-everywhere-src-6.12.0.tar.xz |
| Qt Base (Core, Gui, Widgets, DBus, Network, OpenGL, platform plugins) | 6.12.0 | https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtbase-everywhere-src-6.12.0.tar.xz |
| Qt SVG | 6.12.0 | https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtsvg-everywhere-src-6.12.0.tar.xz |
| Qt Wayland (Linux) | 6.12.0 | https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtwayland-everywhere-src-6.12.0.tar.xz |
| Qt Image Formats | 6.12.0 | https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtimageformats-everywhere-src-6.12.0.tar.xz |

## Nuitka runtime library

The packaged executables are compiled with Nuitka, which links its runtime library (static C code
and headers) into them; the compiler itself is not part of them. Nuitka is under the AGPL-3.0;
its runtime library carries the Nuitka Runtime Library Exception, version 1.0, which lets a
program compiled with it be conveyed under terms of its author's choice. Every build ships the
exception's text as `licenses/nuitka/LICENSE-RUNTIME.txt`, copied from the Nuitka that built it.

| Code | Version | Licence | Source |
|---|---|---|---|
| Nuitka runtime library | 4.3.5 | AGPL-3.0-or-later WITH Nuitka-Runtime-Library-Exception-1.0 | https://nuitka.net |

## Rust code in the native module

The compiled module `chess_trainer._chesscore`, built from `rust/` (SPEC §11), contains Rust's
standard library and these crates; the About dialog lists them with the versions built. The
list is every crate in the module's normal dependency graph on the shipped targets (Linux,
macOS, Windows). Proc-macro and build-only crates, such as PyO3's macros, `syn` and
`target-lexicon`, run only while compiling and are not part of the module; `cargo deny`
(`rust/deny.toml`) checks their licences too.

| Crate | Licence | Source |
|---|---|---|
| Rust standard library | MIT OR Apache-2.0 | https://github.com/rust-lang/rust |
| PyO3 | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| pyo3-ffi | MIT OR Apache-2.0 | https://github.com/pyo3/pyo3 |
| libc | MIT OR Apache-2.0 | https://github.com/rust-lang/libc |
| once_cell | MIT OR Apache-2.0 | https://github.com/matklad/once_cell |

## C code in the native module

The native module also contains C code, copied unchanged at a pinned commit into
`rust/core/vendor/` with its licence (each folder's `VENDORED.md` names the commit and the files)
and compiled by `rust/core/build.rs` with the build-only crate `cc`. The About dialog lists it
with the commit.

| Code | Licence | Source |
|---|---|---|
| Fathom (Syzygy tablebase probing) | MIT | https://github.com/jdart1/Fathom |

Fathom, commit `c9c6fef0dddc05d2e242c183acf5833149ab676d` (`rust/core/vendor/fathom/LICENSE`):

> Copyright (c) 2013-2018 Ronald de Man<br>
> Copyright (c) 2015 basil00<br>
> Copyright (c) 2016-2025 by Jon Dart
>
> Permission is hereby granted, free of charge, to any person obtaining a copy of this software
> and associated documentation files (the "Software"), to deal in the Software without
> restriction, including without limitation the rights to use, copy, modify, merge, publish,
> distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
> Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or
> substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
> BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
> NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
> DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

The byte-order header Fathom includes (`stdendian.h`) is not Fathom's own copy, which is marked
public domain rather than MIT: `rust/core/fathom/stdendian.h` was written for this project.

## Not included: engines the app runs

Rated endgames (SPEC §12) run two chess engines that the user installs and chooses in
Settings > Engines (SPEC §12.5). Neither is part of the app or its packages; the app starts the
user's executables as separate processes and talks UCI to them. Player evaluation and the
analysis board use the same Stockfish.

| Engine | Licence | Source |
|---|---|---|
| Stockfish, by the Stockfish developers | GPL-3.0-or-later | https://stockfishchess.org |
| Maia-3 (`maia3-uci`), by UofT CSSLab | AGPL-3.0-only | https://github.com/CSSLab/maia3 |

Maia-3's model checkpoint (`UofTCSSLab/Maia3-5M`, pinned by revision and SHA-256) is fetched by
the user's own `maia3-cache` from Hugging Face into their cache; the app never downloads or
redistributes it.

## Downloaded at run time

The Engines tab downloads the Syzygy endgame tablebases once, at the user's request
(SPEC §12.13); they are not part of the app or its packages. The bundled
`resources/tablebases/manifest.json` lists only their names, sizes and SHA-256.

| Data | Source | Licence |
|---|---|---|
| Syzygy WDL and DTZ tablebases, the full 3-4-5-piece set (290 files, about 1 GB), created by Ronald de Man | https://tablebase.lichess.ovh | not stated for the table data (the Syzygy generator is GPL-2.0, the probing code unrestricted); fetched from the server, never redistributed with the app |
