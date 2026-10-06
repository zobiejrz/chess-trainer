# Third-party notices

Assets bundled with chess-puzzle-trainer, with their sources and licences
(SPEC §9.3).

## Lichess puzzle database

- **Files**: `src/chess_puzzle_trainer/resources/sets/default.wpset`
- **Author**: lichess.org
- **Source**: https://database.lichess.org/#puzzles
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: 1,128 puzzles selected and re-encoded by
  `scripts/build_default_set.py` (SPEC §10.4). The SHA-256 of the input
  `lichess_db_puzzle.csv.zst` is recorded in the set's `source_sha256` metadata.

## Cburnett chess pieces

- **Files**: `src/chess_puzzle_trainer/resources/pieces/cburnett/*.svg`
- **Author**: Cburnett (Wikimedia Commons), with edits by Antonsusi,
  TomFryers, Cyco130, Apathor, Edemaine and Smasongarrison
- **Source**: https://commons.wikimedia.org/wiki/Category:SVG_chess_pieces/Standard_transparent
  (`File:Chess_{p,n,b,r,q,k}{l,d}t45.svg`)
- **Licence**: BSD-3-Clause OR GPL-2.0-or-later OR
  GFDL-1.2-no-invariants-or-later OR CC-BY-SA-3.0, at the recipient's choice;
  redistributed here under BSD-3-Clause
- **Notes**: unmodified copies; the full licence text, per-file Commons links
  and SHA-1 checksums are in `resources/pieces/cburnett/LICENSE.md`.

## Kenney sound effects

- **Files**: `src/chess_puzzle_trainer/resources/sounds/{move,capture,wrong,solved}.ogg`
- **Author**: Kenney (www.kenney.nl)
- **Source**: https://kenney.nl/assets/impact-sounds (`impactWood_light_000.ogg`,
  `impactWood_heavy_002.ogg`) and https://kenney.nl/assets/interface-sounds
  (`error_008.ogg`, `confirmation_001.ogg`)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: unmodified copies, renamed; original names, SHA-256 checksums and
  the packs' checksums are in `resources/sounds/LICENSE.md`.

## Daily-goal chime

- **Files**: `src/chess_puzzle_trainer/resources/sounds/goal.wav`
- **Author**: chess-puzzle-trainer contributors (original to this project;
  synthesised by `scripts/build_goal_sound.py`)
- **Licence**: CC0-1.0 (public domain dedication)

## App icon

- **Files**: `src/chess_puzzle_trainer/resources/icons/app.png`
- **Author**: chess-puzzle-trainer contributors (original to this project; a
  solid green placeholder written by `scripts/build_app_icon.py`)
- **Licence**: CC0-1.0 (public domain dedication)
- **Notes**: see `resources/icons/LICENSE.md`. Update this entry when the
  placeholder is replaced.

## Libraries in packaged builds

The PyInstaller builds (`packaging/`, SPEC §11) bundle these libraries; the
About dialog lists them with their versions.

| Library | Licence | Source |
|---|---|---|
| Python | PSF-2.0 | https://www.python.org |
| Qt for Python (PySide6-Essentials, shiboken6) and Qt | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | https://pyside.org |
| python-chess | GPL-3.0-or-later | https://github.com/niklasf/python-chess |
| pyminiaudio | MIT | https://github.com/irmen/pyminiaudio |
| cffi | MIT-0 | https://github.com/python-cffi/cffi |
| platformdirs | MIT | https://github.com/tox-dev/platformdirs |
| python-zstandard | BSD-3-Clause | https://github.com/indygreg/python-zstandard |

## Downloaded at run time

Endgame training downloads Syzygy endgame tablebases once, at the user's request (SPEC §12.10);
they are not part of the app or its packages.

| Data | Source | Licence |
|---|---|---|
| Syzygy WDL and DTZ tablebases (3-4-5 pieces), created by Ronald de Man | https://tablebase.lichess.ovh | not stated for the table data (the Syzygy generator is GPL-2.0, the probing code unrestricted); fetched from the server, never redistributed with the app |
