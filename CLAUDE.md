# CLAUDE.md

Desktop chess trainer (Woodpecker-method puzzles, rated endgames, openings, player
evaluation): Python 3.14, PySide6 (Qt Widgets), and our own chess core: a Rust extension module
(PyO3) behind the facade `chess_trainer.chesscore` ([docs/native/DESIGN.md](docs/native/DESIGN.md)).
Runs on macOS, Windows and Linux. UI should feel like
chess.com / lichess (board left, panel right, smooth animation).

**[SPEC.md](SPEC.md) is the source of truth** for the `.wpset`, `.wpend` and `.wpsave`
formats, data locations, event log, scheduling, solving rules, settings, language
files, piece-set folders and device merging. Read the relevant section before touching any of those areas. If a
change alters specified behaviour, update SPEC.md in the same change; never
let code and spec drift.

## Commands

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # setup (compiles rust/ too, see below)
.venv/bin/python -m chess_trainer                         # run the app
CHESS_TRAINER_DATA_ROOT=/tmp/device-b .venv/bin/python -m chess_trainer  # dev-only second "device" (SPEC §4.1)
.venv/bin/pytest                                                 # tests (Qt runs offscreen)
.venv/bin/pytest -m real_engines                                 # opt-in: tests that run the real Stockfish on PATH
.venv/bin/ruff check . && .venv/bin/ruff format .                # lint + format
.venv/bin/mypy                                                   # strict type check
.venv/bin/python -m mypy.stubtest chess_trainer._chesscore --mypy-config-file pyproject.toml  # native stub check
.venv/bin/maturin develop --skip-install --release               # rebuild the native module after editing rust/
cargo fmt --manifest-path rust/Cargo.toml --all --check          # Rust format (cargo fmt … --all formats)
cargo clippy --manifest-path rust/Cargo.toml --workspace --all-targets -- -D warnings  # Rust lint
cargo test --manifest-path rust/Cargo.toml --workspace           # Rust tests
cargo deny --manifest-path rust/Cargo.toml check licenses bans sources  # crate licences + sources
cargo test --manifest-path rust/Cargo.toml -p chesscore --release --test perft -- --ignored  # deep perft (native DESIGN §11.8)
cargo run --manifest-path rust/Cargo.toml -p chesscore --release --example bench  # chess core timings (native DESIGN §11.9)
.venv/bin/wpset --help                                           # set builder CLI (SPEC §10)
.venv/bin/python scripts/build_default_set.py                    # rebuild bundled default set (SPEC §10.4)
.venv/bin/python scripts/build_hard_endgames_set.py             # rebuild bundled Hard Endgames Set (SPEC §10.5)
.venv/bin/python scripts/build_default_openings.py [--check]     # rebuild bundled openings (SPEC §14.2)
.venv/bin/python scripts/build_rated_puzzle_pool.py [--check]   # rebuild rated-puzzle pool (SPEC §17.2)
.venv/bin/python scripts/build_pure_endgames.py [--check]       # rebuild Pure Endgames positions (SPEC §12.17)
.venv/bin/python scripts/fetch_tablebases.py                   # dev-only: Syzygy 3-4-5 into data/syzygy (SPEC §12.2)
.venv/bin/python scripts/build_endgame_pool.py [--profile small] [--check]  # rated-endgames pool (SPEC §12.7)
.venv/bin/python scripts/fit_endgame_offsets.py                 # pool rating offsets by simulation (SPEC §12.7)
.venv/bin/python scripts/build_tablebase_manifest.py [--check]  # Syzygy download manifest (SPEC §12.13)
.venv/bin/python scripts/rated_endgame_demo.py                  # rated session on real engines (SPEC §12.15)
.venv/bin/python scripts/board_demo.py                           # board widget demo (SPEC §7, §8)
.venv/bin/python scripts/build_app_icon.py                       # render app icon from scripts/app_icon.png
.venv/bin/python scripts/build_goal_sound.py                     # rewrite daily-goal chime (SPEC §8)
.venv/bin/python scripts/build_eco.py                            # rebuild opening-name table (SPEC §15.5)
.venv/bin/pip install -e ".[build]" -c packaging/requirements-build.txt  # Nuitka, patchelf, Pillow, pinned
.venv/bin/uv pip compile pyproject.toml --extra build --universal --python-version 3.14 -o packaging/requirements-build.txt  # re-pin build deps (SPEC §11)
.venv/bin/python packaging/build.py [app] [wpset]               # Nuitka builds into dist/ (SPEC §11; minutes)
```

All checks must pass before a change is done: pytest, ruff check, ruff format --check, mypy,
stubtest, and the four cargo commands (fmt --check, clippy, test, deny). `pytest` skips `slow`
tests; run `pytest -m slow` (minutes: save-file scale and merge runs) after changing save
files, merging or the event log. It also skips `real_engines` tests, the only ones allowed to
start a real engine (a test fixture hides engines on `PATH` from every other test); run
`pytest -m real_engines` by hand where Stockfish is installed. On Windows the venv binaries are in `.venv\Scripts\`.

**Native module.** `pip install -e` also compiles `chess_trainer._chesscore` from `rust/`: the
hook in `hatch_build.py` runs maturin (native DESIGN §8). Every build machine needs:

- **rustup** (https://rustup.rs), which installs the toolchain pinned in `rust-toolchain.toml`
  with rustfmt and clippy on first use (a distribution's Rust package can't follow the pin).
  rustup puts `cargo` in `~/.cargo/bin` (`%USERPROFILE%\.cargo\bin` on Windows). The build
  hook looks there when `cargo` is not on PATH; the `cargo` commands above need it on PATH
  (`. "$HOME/.cargo/env"`).
- **A C compiler and linker**: gcc or clang on Linux (`build-essential`); the Xcode Command
  Line Tools on macOS (`xcode-select --install`); on Windows, the Visual Studio Build Tools
  with "Desktop development with C++" (Rust's MSVC target links with it; 2022 17.5 or later,
  for the C11 atomics the vendored Fathom needs). The compiler also builds Fathom and, in
  `packaging/build.py`, the C code Nuitka makes of the app.
- **cargo-deny** for the licence check: `cargo install --locked cargo-deny`.

The `cargo` commands configure PyO3 from the `python3` on PATH (set `PYO3_PYTHON` to the
venv's Python where there is none). After editing `rust/`, rebuild with `maturin develop`
before running tests or the app: `tests/chesscore/test_native.py` fails on a stale module and
names the command. The toolchain pin is exact; bumping it is a deliberate change that reruns
clippy and fixes its new lints (native DESIGN §8.9). macOS and Windows builds are not verified
yet.

## Layout

```
src/chess_trainer/
  setfile/     .wpset encode/decode            (SPEC §3)
  setbuild/    wpset CLI: Lichess CSV/PGN → set (SPEC §10)
  storage/     SQLite event log, set library, derived metrics; device identity (sync_meta),
               log order, tombstones, the mistakes log (mistakes.py), migrations + the backup
               before them (SPEC §4.2, §5, §16.1-§16.3)
  savefile/    .wpsave save files, core, Qt-free: format (codec + validation), export, backups,
               restore + undo, merge, transfer folder (SPEC §16; docs/sync/DESIGN.md)
  scheduling/  cycles, runs, plans, strategies, quota (SPEC §6)
  audio/       sound effects: bundled files, mixer, miniaudio player (SPEC §8)
  clock.py     injectable Clock, Instant, local days (SPEC §5.2, §6.1)
  updates.py   update check: latest GitHub release vs __version__ (RELEASES_URL in
               __init__.py; the UI side is ui/updates.py) (SPEC §18)
  fileio.py    shared file helpers (temporary names for atomic writes)
  i18n/        tr(), language files, translator (SPEC §8.1)
  solving/     puzzle state machine            (SPEC §7)
  stats/       statistics report for the stats view; streaks (streak.py) (SPEC §5.5, §8)
  tablebase/   Syzygy tablebase service + optional download of the tables (SPEC §12.3, §12.13)
  engines/     Maia-3 + Stockfish processes, validation, Protocols (SPEC §12.5)
  endgames/    rated endgames: pool reader, judge, opponent, attempt, rating, selection, stats
               (SPEC §12; see "Rated endgames" below)
  openings/    opening files (.wpset + opening.* metadata), progress, stats, folders (SPEC §14)
  player_eval/ player evaluation (SPEC §13; see "Player evaluation" below)
  rated_puzzles/ rated puzzles: bundled pool, picker, RatedPlay (free play that records one
               puzzle_attempts row per decision); the rating reuses endgames/rating.py (SPEC §17)
  mistakes/    Correct mistakes: the puzzles to correct, derived from the mistakes log
               (outstanding.py), and CorrectionPlay, the session that corrects them (session.py)
               (SPEC §5.4, §5.5, §7.5)
  pure_endgames/ Pure Endgames: reader of the bundled positions (SPEC §12.17), play.py the
               attempt against the Syzygy tables (§12.18-§12.19); pages ui/pure_endgames_section.py, pure_endgame_view.py
  analysis/    analysis board: game tree + undo, PGN files + autosave, engine, opening names (SPEC §15)
  chesscore/   facade over the native module, the only importer of `_chesscore`; every native call
               goes through `_native`, which turns a Rust panic into `NativePanicError`
               (native DESIGN §8.2); engine.py is the pure-Python UCI client (native DESIGN §13)
  _chesscore.pyi  stub of the compiled module `_chesscore.<EXT_SUFFIX>` (built, gitignored)
  about.py     asset/library credits for the About dialog (SPEC §8, §9.3)
  settings/    settings.json + platformdirs    (SPEC §4.1, §9.1)
  pieceset/    piece-set folders + manifests   (SPEC §9.2)
  ui/          PySide6 widgets — the only Qt code (SPEC §8); the settings dialog's Data tab
               (settings_data.py) and the save-file preview/offer dialogs + workers (save_dialogs.py)
  resources/   bundled puzzle sets and openings, the rated-puzzle pool, the endgame pool, the tablebase manifest,
               piece sets, sounds, app icon,
               i18n/<code>.json language files (read via importlib.resources)
  app.py       QApplication bootstrap, logging, startup error dialog
rust/          Cargo workspace of the native module (native DESIGN §8.1): core/ (crate `chesscore`,
               the chess logic, no PyO3; vendor/fathom/ = the Syzygy prober, MIT C copied
               unchanged and compiled by core/build.rs, the only `unsafe` in core/src/fathom.rs;
               fathom/stdendian.h is ours), py/ (crate `chesscore-py`: the PyO3 bindings, built as
               chess_trainer._chesscore; build.rs embeds the source hash), Cargo.lock,
               deny.toml (crate licence allowlist)
rust-toolchain.toml  the pinned Rust toolchain (at the root: rustup reads it from the cwd up)
hatch_build.py build hook: compiles the native module with maturin (native DESIGN §8.3)
packaging/     build.py: the Nuitka builds of the app (one folder) and the wpset CLI (one file);
               linux/ install scripts; licenses/ the GPL-3.0 and LGPL-3.0 texts the builds
               ship; requirements-build.txt, the pins (SPEC §11)
scripts/       default-set and default-openings builders (openings/*.pgn), icon and
               goal-chime writers, board demo,
               endgame_pool/ + build_endgame_pool.py (build-time pool pipeline),
               build_tablebase_manifest.py (the Syzygy download manifest),
               pure_endgames/ + build_pure_endgames.py (Pure Endgames positions)
tests/         pytest; mirrors the package layout
```

## Rated endgames

Real endgame positions from the Lichess game database, rated with Maia-3, judged with Stockfish,
served by the user's Glicko-2 endgame rating. Architecture, decisions and the work packages
(WP 2a … 5, with the files each owns): [docs/endgames/DESIGN.md](docs/endgames/DESIGN.md)
(cite "DESIGN §n" in endgame code); measurements: `docs/endgames/spike.md`. The behaviour is
SPEC §12, which wins when they differ. The pages are `ui/endgame_view.py` (the card),
`ui/endgame_session_view.py` (a worker thread owns the engines) and `ui/endgame_stats_view.py`.

- Maia-3 (AGPL-3.0) and Stockfish are never bundled; the app launches the user's executables
  with pinned flags (SPEC §12.5). Engine calls run off the UI thread; worker results reach
  widgets only through QObject slots.
- **Tests never run real engines**: use the fakes in `tests/engines/fakes.py` and the small test
  pool in `tests/data/endgame_pool/`.
- Building the pool and fitting its offsets need the user's Stockfish (`--stockfish`) and Maia-3's
  own Python (`--maia-python` or `$MAIA3_PYTHON`; DESIGN §4.4); `--check` needs neither.
  The main build takes days of CPU and resumes where it stopped.
- Endgame attempts are their own append-only table, in the event log's order (SPEC §5.3, §5.4);
  the rating is derived, never stored.

## Player evaluation

Reports on the user's own chess.com / lichess games. Architecture and decisions:
[docs/player_eval/DESIGN.md](docs/player_eval/DESIGN.md) (cite "DESIGN §n"); the behaviour
it fixes is in SPEC §13 (§13.1–§13.16), which wins when they differ.

```
player_eval/            core, Qt-free
  models.py             Game, Account, ReportCriteria (+ bounds)        §13.2–13.3
  report_schema.py      report JSON: types, versions, validate/migrate  §13.2
  storage.py            reports on disk, players in settings.json       §13.1–13.3
  http.py               the ONLY network code: User-Agent, lock, retry  §13.7
  adapters/             chess.com + lichess → Game / profile            §13.8
  cache/                .wpgames month files + coverage, analysis DB    §13.4–13.6
  stats/                report statistics (no numpy/scipy) + section builders §13.9–13.10
  engine_pass.py        Stockfish pool over games, results cached       §13.10
  live_eval.py          analysis board's evaluation: warm engines, position cache  §13.12
  move_review.py        analysis board's move classes (brilliant … blunder, miss)  §13.12
  book.py               analysis board's book: how far a game follows one of the user's openings  §13.12
  jobs/report_job.py    check → consent → download → analyse → build → save §13.11
  svg_charts/           the report charts as SVG (view and PDF): charts, plot (axes, ticks,
                        legends, layout), canvas (SVG writer), fonts (bundled DejaVu Sans
                        via fontTools); no Qt, not imported at startup      §13.14
  pdf.py                fpdf2 PDF from report JSON, the SVG charts as vectors §13.15
  missed_tactics/       puzzle set from a report: candidates (caches), engine lines,
                        set build + save, default name                     §13.16
  report_text.py        the report as text: shared by the view and the PDF
  players.py, profiles.py, services.py   player helpers, profile cache, wiring
ui/player_eval/         Qt: page (summary, games list, reports, new report), analysis
                        board (game_view, eval_widgets), settings widgets, Generate
                        Puzzles dialog (puzzles_dialog), workers
                        (FetchTask, ReportJobTask)
```

- Network: only through `HttpClient`, which builds the User-Agent
  `chess-trainer/{version} (user: …; contact: …)` from the username and email the user enters
  in Settings > General (never logged; missing or invalid is a `UserAgentError`, shown as its
  own message). Tests use fake transports/adapters,
  never the network.
- Worker results reach widgets only through slots of QObjects (bound methods): a lambda
  connected to a worker signal runs in the worker thread.
- Tests: `.venv/bin/pytest tests/player_eval tests/ui/test_player_eval_*.py`. The report
  view's golden structure is in
  `tests/ui/golden/`; rewrite it after an intended change with
  `UPDATE_GOLDEN=1 .venv/bin/pytest tests/ui/test_player_eval_report_view_golden.py`.

## Architecture rules

- **Core is Qt-free.** Only `ui/` and `app.py` may import PySide6.
  `tests/test_package.py` enforces this for every core package; add new core
  packages to its list. Core logic must be testable without a display.
- **The event log is append-only.** Never UPDATE/DELETE `events`,
  `endgame_attempts`, `puzzle_attempts` or `mistakes` (triggers forbid it). Rows are deleted only by the user actions of SPEC §5.1, each
  removing whole groups of events at once: `EventStore.erase_history()` (the
  user's "Erase data"), `EventStore.delete_run()` (one ended run, from the
  History), applying a tombstone received in a merge (one of those two actions
  replayed from another device, SPEC §16.3), and Restore / Undo (the whole log
  replaced by a save file's after an automatic backup, SPEC §16.11). Every local
  deletion writes its tombstone in the same transaction (from M2). Log order is
  `(ord, origin, origin_seq)`, never `id` or `ts_ms` (SPEC §5.2, §16.1); readers
  use the effective log of SPEC §5.4. Never store a derived metric as a source
  of truth; compute it from events. Cache tables must be rebuildable from events.
- **Never edit a database migration that may already have run on a real
  database; append a new one** (SPEC §5.2). The database is backed up before
  migrating.
- **Puzzle identity is `(set_id, puzzle_index)`.** Never key anything by file
  path or name. Puzzle order within a set is meaningful; never reorder.
- **The `.wpset` format is canonical and versioned.** Encoding must be
  deterministic (same board → same bytes). Any format change needs a version
  bump per SPEC §3.8, updated test vectors, and round-trip tests.
- **The `.wpsave` format is deterministic and versioned** (SPEC §16.4–§16.7):
  same data → same bytes (canonical JSON, fixed member order and ZIP metadata).
  A change to its members or record layouts bumps `format`; letting the event
  log hold something new bumps the schema version (SPEC §16.16). Either needs
  updated test vectors and round-trip and rejection tests. Save files are
  untrusted input: every failure is a reported problem (SPEC §16.6, §16.15).
- **Time**: store UTC epoch ms + local UTC offset; derive local days via the
  rollover hour. Inject a clock into core code — never call `time.time()` /
  `datetime.now()` deep inside logic, so tests can control time.
- **Strict solving**: only the encoded line is accepted. Don't add
  "alternative mate" acceptance or hints without a spec change.
- UI widgets stay thin: they render state and forward input to core objects.
- **The native module is reached only through its facade** `chess_trainer.chesscore`
  (`tests/test_package.py` enforces it). Every native entry point is wrapped by the facade's
  `_native`; release builds keep `panic = "unwind"`. Rust code never panics on input data (no
  `unwrap`, `expect` or unchecked indexing in parsers) and long loops release the GIL (native
  DESIGN §3, invariants 5 and 6).
- **All UI text goes through `tr()`** (SPEC §8.1). Never write a user-facing
  string literal in `ui/` or `app.py`: add a namespaced key to
  `resources/i18n/en.json` and call `tr("ns.key", **params)` (`{placeholder}`
  fields, `count` for plural forms). A key kept in a table or passed along
  before lookup is wrapped in `tr_key("ns.key")`; static widget texts are
  bound with `Texts.bind(setter, key)` and re-applied in the widget's
  `retranslate()`, connected with `on_language_changed(self, ...)`. Dates go
  through `i18n.format_day_month*`, never `strftime`.
  `tests/ui/test_i18n_strings.py` fails on prose literals in UI modules and on
  keys missing from (or unused in) `en.json`. A new language is a new
  `resources/i18n/<code>.json`; no code change.

## Cross-platform rules

- Use `pathlib` and `platformdirs` (appname `chess-trainer`,
  `appauthor=False`); never hard-code paths or separators.
- Read bundled files with `importlib.resources`, not `__file__`.
- Open text files with explicit `encoding="utf-8"`; write settings atomically
  (temp file + `os.replace`).
- Don't rely on case-sensitive file names or shell features in code or tests.
- Keep Qt usage to what PySide6-Essentials ships (QtCore/Gui/Widgets/Svg).
  Audio goes through `miniaudio` (wheels for every platform, no system
  packages), not QtMultimedia. Tests never open a real audio device: they
  use the silent backend, a fake device, or miniaudio's NULL backend.

## Assets and licensing

- The project's own code is GPL-3.0-or-later, Copyright © 2026 zobiejrz (`LICENSE`; SPEC §9.3).
  The About dialog shows the GPL notice and the source link (`SOURCE_URL`, empty until the public
  repository exists); a release is built from a clean checkout of its tag (SPEC §11). The rules
  below are about third-party code and assets, which keep their own licences.
- Only commit assets (pieces, sounds, fonts, puzzle data) with a verified open
  licence that allows redistribution. Record it in the asset's manifest /
  set metadata **and** in `THIRD_PARTY_NOTICES.md`.
- Never include puzzles from copyrighted books (including *The Woodpecker
  Method* itself). The default set comes from the Lichess puzzle DB (CC0).
- Bundled `.wpset` files are built by a deterministic script that is checked
  in alongside them; don't hand-edit or commit unexplained binaries.
- A new bundled asset also gets a credit in the About dialog (`about.py`,
  from its metadata where it has some). A new runtime dependency gets a row
  in `about.LIBRARIES` (the build includes its metadata from there) and
  `THIRD_PARTY_NOTICES.md`, and a regenerated `packaging/requirements-build.txt`;
  `tests/test_about.py` checks all three agree (SPEC §11). A crate linked into the native module
  (and the Rust standard library) is a row in `about.CRATES` and the notices' crate table
  instead, with its version as locked: the test walks `rust/Cargo.lock` and names every crate
  that is neither listed nor in its `NOT_LINKED` set (proc-macro and build-only crates).
  `rust/deny.toml` allows only the permissive licences of native DESIGN invariant 4; any other
  licence is the user's decision.
- User-supplied files (sets, piece sets, save files) are untrusted: any failure to read
  or decode one must become a reported problem, never an exception that
  reaches the UI (SPEC §4.2, §9.2, §16.6).

## Code style

- Full type hints; `mypy --strict` clean. Prefer frozen dataclasses and
  `enum`s for domain types.
- Follow ruff (line length 100). Short docstrings that cite the SPEC section
  a module implements.
- `chess_trainer.chesscore` conventions everywhere: squares a1 = 0 … h8 = 63;
  `chesscore.Board` / `chesscore.Move` as the in-memory types; app code imports the
  facade, never `_chesscore`. python-chess (GPL) is not a dependency: `tests/test_package.py`
  fails on any import of module `chess` (one exempt dev-only script, native DESIGN §2).

## Testing

- Every core feature lands with unit tests; format code also with the SPEC
  §3.9 test vectors and round-trip/rejection tests for malformed input.
- UI tests use `pytest-qt` (`qtbot`); `tests/conftest.py` sets
  `QT_QPA_PLATFORM=offscreen`.
- Database tests use a temporary file or `:memory:`; never touch the real
  user data dir. Settings/paths code must accept an injected base directory.
  Multi-device tests use one `AppPaths.under(tmp / name)` root per device
  (docs/sync/DESIGN.md §15).
- The chess golden fixtures (`tests/chesscore/golden/`), the engine transcripts
  (`tests/engines/transcripts/`) and `tests/engines/data/python_chess_engine_1_11_2.json`
  are frozen recordings of python-chess's behaviour; nothing regenerates them. Change one only
  by hand, for an intended behaviour change, with the reason (native DESIGN §5.6).
