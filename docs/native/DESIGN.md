# Native core and closed-source build — plan of record

The app is turning into largely closed-source software through a sequence of numbered cards
(§4). This file is the plan of record that every card reads first: the inventory of what has to
change (§5–§7), the layout of the Rust module (§8), the migration order with every temporary
adapter (§9), the baselines later cards compare against (§10), the chess core as built (§11), the
PGN layer as built (§12), the UCI client as built (§13), the save-file profile and card 13b's
native boundary (§14), the SVG charts as built (§15), and the **Status** of every card (§4.2). It records *why* and *in which order*; the behaviour stays fixed in SPEC.md, which wins
when the two differ. Cite as "native DESIGN §n". Below, a bare number (§5) is a section of this
file and "SPEC §3.5" a section of SPEC.md.

**A fresh coordinator** learns which card is next from §4.2 plus `git log --oneline` (each card's
commit subject is its title). Every card updates its own row in §4.2 in its staged change (§4.3).

## 1. Goal

Nothing users see may change. The refactor serves four goals:

1. **Licensing.** Remove python-chess (GPL-3.0) from the app, the tests and the scripts. Replace it
   with our own permissively licensed chess core: a Rust extension module (PyO3 + maturin) behind
   a Python facade.
2. **Speed.** Move replay (decoding sets, importing/replaying PGN) runs in Rust. `.wpsave`
   validation and encoding run in Rust where profiling shows the time goes.
3. **Size.** Replace matplotlib (and with it numpy, kiwisolver, contourpy …; ≈ 64 MiB of the
   263 MiB Linux build, §10.7) with our own SVG charts.
4. **Distribution.** Drop the GPL mpchess piece set, and build with Nuitka instead of PyInstaller.

## 2. Decisions (do not reopen)

- **Native code**: Rust with PyO3 + maturin. Python stays the app. Rust holds only hot loops,
  parsers and Syzygy probing. App code imports a Python facade, `chess_trainer.chesscore`, never
  the compiled module directly (§8.2).
- **python-chess is removed everywhere**: src (71 files), tests (81 files) and scripts (24 files;
  counts verified in §5.1). At the end no GPL, LGPL or AGPL code is left in the repo. The one
  exception is fpdf2 (LGPL), which stays, together with Pillow and fontTools, and must ship as
  replaceable files.
  This is about third-party code: the project's own code has been GPL-3.0-or-later since
  2026-11-28 (SPEC §9.3), which changes neither this nor the clean-room rule (invariant 4).
- **No Qt PDF writer**: fpdf2 keeps producing the PDF.
- **mpchess piece set**: removed. A setting that names it falls back to the default set.
- **Packaging**: Nuitka replaces PyInstaller for both the app and the wpset CLI.
- **Out of scope**: choosing a licence or EULA, a Qt/LGPL source-offer page, app-store work, any
  new feature.
- **User-approved exception to invariant 2 (2026-11-19): kings marked promoted.** A `~` after a
  king in a FEN (`K~`, `k~`) is accepted and ignored: the piece is an ordinary king for every
  query (status, check, pins, castling rights, en passant, SAN, game end), where python-chess
  treats it as "not the king" in some places and as the king in others. Why: a promoted king is
  impossible in any chess game; the mark arises only from hand-typed FEN; and python-chess is
  inconsistent about it (its `legal_moves` and `is_legal` disagree, so do its two en passant
  paths), so there is no single behaviour to match. Entry points and details: §11.4; pinned by
  `rust/core/tests/decided.rs`, deliberately not by the golden fixtures (those record
  python-chess).
- **User-approved exception to invariant 2 (2026-11-19): FEN move counters above 2⁶⁴ − 1 are
  refused.** A FEN whose halfmove clock or fullmove number is above 18,446,744,073,709,551,615
  fails with `invalid half-move clock in fen` (or the fullmove message), where python-chess
  accepts any integer. Why: the same reasoning as promoted kings: no chess game reaches such a
  counter, and it arises only from hand-typed FEN. Found in 05a (§11.6). Card 06b showed it in the wpset CLI: such a
  FEN is reported as a bad FEN (`skipped … game 1: bad FEN or variant: bad clock`, B1, §9.3),
  never a crash; the analysis board resets the clocks before converting (B8). Since 09b the
  PGN reader refuses such a `FEN` header like any other that does not parse (§12.4, point 4):
  wpset says `PGN error: invalid fullmove number in fen: …` (or the halfmove message), and the
  analysis board refuses the game (`invalid FEN (…)`) instead of opening it.
- **User-approved exception to invariant 2 (2026-11-19, class 1; 2026-11-20, class 2): broken PGN
  that python-chess's reader or tree crashed on, or wrote invalid SAN for, is read up to the
  damage.** Why: only broken input is affected, and the result is better (no Python exception
  escapes; the game reads up to the damage like any other error). Card 09b showed where:
  - *Class 1 of §12.4*: after an illegal move inside a variation, a `)` too many
    (`1. e4 (1. d4 Qxd2) e5 ) Nc6 *`) made python-chess's `read_game` raise `IndexError` from its
    node stack; `chesscore.pgn` records `unbalanced variation: no current move` after the earlier
    error and skips the rest of the game. The analysis board opens such a file or paste with the
    moves before the damage and its usual "moves left out" note, where it showed the "couldn't
    open" dialog with Python's own text, `list index out of range`; `wpset from-pgn` skips the
    game with its first error (`PGN error: illegal san: 'Qxd2' in …`) and converts the rest of
    the file, where it stopped with a traceback; chess.com excludes such a game as `BAD_MOVES`,
    where `parse_game` raised (3 of 3,006 mutated archive games in 09b's comparison; 5 of 1,500
    fuzzed texts on the analysis board, all of this kind).
  - *Class 2 of §12.4*, reachable in the analysis board only (wpset, chess.com and
    `build_eco.py` refuse games with errors): after an illegal move inside a variation, the next
    moves of the parent line are parsed in the variation's position (python-chess's recovery,
    reproduced) and may be illegal where the tree puts them. On such a file or paste (opened with
    the "moves left out" note, as before) python-chess raised `AssertionError` once the move
    list, the board or the PGN was built (`1. e4 (1. Nf3 Qxd2) Nc6 2. Ne5 Nf6 *`: the game
    opened, then every refresh and every autosave raised) or wrote other SAN (`1. c4 Nc6 2. g3 a5
    3. g4 Nb4 ( 3... Rb8 4. d4 Qxa1 ) g5 *` wrote `4. gxg5` for Black's g7–g5 put where White
    moves); now the game opens and the board shows and writes the core's text (`2. f3e5`,
    `4. g5`). On 20,000 synthetic texts of that shape python-chess crashed on 775 and wrote other
    SAN for 272. Reading such a text back (Save then open, an undo or redo snapshot, the
    autosave) never raises or loops: of the 1,054 such trees among those texts, 242 read back as
    the same tree, and 812 change once (the move is dropped as illegal with what follows it,
    `2. f3e5`, or read as the side to move's move, `4. g5` as g4–g5) and are fixed from then on.
    So an undo on such a tree restores it without those moves (python-chess crashed before).
    Pinned by `tests/analysis/test_files.py::test_broken_variations_open_up_to_the_damage`.
  - Class 3 of §12.4 (other variants) reaches no visible path: every user refuses a non-standard
    `Variant` before using the moves (the analysis board's `is_standard`, wpset's variant check,
    chess.com's `rules`; `build_eco.py`'s tables have none).
- **User-approved exception to invariant 2 (2026-11-20): wpset skips every non-standard `Variant`
  with `only standard chess is supported`.** The CLI's stderr text only: the same games are
  skipped as before. python-chess played Chess960 and its other variants on boards of their own
  and did not know other names, so wpset said `PGN error: unsupported variant: X` for a name
  python-chess did not know (e.g. `[Variant " Standard "]`), and `no FEN header` or a `PGN error`
  judged by the variant's own rules for Chess960 and the variants it played. The core plays
  standard chess only, so `setbuild/pgn.py` refuses those games before looking at their errors
  (§12.9). SPEC §10.2 names the reasons, not their texts ("is not standard chess"): unchanged.
- **User decision (2026-11-20): `scripts/endgame_pool/maia_worker.py` is the one exemption from
  the rule that nothing imports python-chess.** It is a dev-only worker of the endgame-pool build
  that runs only inside the user's own Maia-3 Python environment (AGPL, which already includes
  python-chess as Maia-3's dependency; it runs with `-I`, so nothing of the repo is importable
  there), is never shipped and never imported by the app or the tests. Maia-3's API cannot
  replace its `import chess` without changing the last bit of about half the move probabilities
  (§13.8). Card 11's guard (`tests/test_package.py::test_nothing_imports_python_chess`) lists the
  file by path with this reason and fails if any other file imports python-chess or if this one
  stops doing so; mypy treats the missing module as untyped (a `chess`/`chess.*` override in
  `pyproject.toml`), since the project's environments no longer have it.
- **User decision (2026-11-20): card 13 is split into 13a and 13b.** 13a is §14.6's five
  Python-level fixes, landed and measured on their own (§14.9); 13b is the native events codec of
  §14.7. **For 13b only**, the plan's "leave one implementation" (a card that moves work to Rust
  leaves one implementation of it behind) becomes: a native fast path for the ordinary event lines,
  plus the existing Python line reader as the fallback for lines with free-form data (`d`, or
  anything else the fast path does not take) and for the wording of every error, the two proven
  equal by equivalence tests (§14.7's plan, §14.8 risk 1). Every other card keeps the rule.
- **Decision (2026-11-21, card 16; the user's, relayed to card 16 by the coordinator session):
  Nuitka 4.3.5 is accepted under its licence**, the AGPL-3.0-or-later with the Nuitka Runtime
  Library Exception, version 1.0 (this file had planned Apache-2.0, §6.3). The compiler never
  ships; only its runtime library is compiled into the executables, and the exception lets that
  output (the "Target Code") be conveyed under any terms. Builds ship the exception's text
  (`licenses/nuitka/LICENSE-RUNTIME.txt`, copied from the installed Nuitka), and
  THIRD_PARTY_NOTICES.md names the runtime library with its version (a test checks it against
  the pin).
- **Decision (2026-11-21, card 16; the user's, relayed likewise): builds ship the GPL-3.0 and
  LGPL-3.0 texts** that LGPL-3.0 §4(b) asks to accompany Qt, PySide6 and fpdf2: the FSF texts,
  unmodified, copied from Debian's `/usr/share/common-licenses/` into `packaging/licenses/`
  (SHA-256 in THIRD_PARTY_NOTICES.md, checked by a test), so a build never depends on the build
  machine's copies; `build.py` puts them in each output's `licenses/`.

Decisions this file adds (§8, §9): the crate lives in `rust/`; the compiled module is
`chess_trainer._chesscore`; hatchling stays the build backend and a build hook runs maturin, so
`__version__` stays the only version; cards 05, 06 and 07 are each split in two (05a/05b,
06a/06b, 07a/07b), 07b again into 07b and 07c (endgames, player evaluation) while 07a landed,
09 into 09a and 09b (the PGN layer, then the app on it), 10 into 10a and 10b (the UCI client
and the engine transcripts, then the app on the client), and 13 into 13a and 13b (the save-file
Python fixes, then the native events codec; the user's decision above);
the temporary adapters are one module of conversion functions, `chess_trainer._chess_bridge`,
called from a listed set of sites, each with the card that removes it (§9.3; card 11 deleted the
module once no site was left).

## 3. Invariants 1–10 (word for word)

1. **Done means green and launching.** After the card, all of these pass:
   - `pytest`, `ruff check`, `ruff format --check` and `mypy` (strict).
   - Once Rust exists: `cargo fmt --check`, `cargo clippy -- -D warnings`, `cargo test`, and a stub check (`python -m mypy.stubtest` on the native module).
   - `pytest -m slow` if the card touches save files, merging, the event log or set caching.

   The app must also launch. Smoke check: start it with `QT_QPA_PLATFORM=offscreen` and `CHESS_TRAINER_DATA_ROOT` pointing at a fresh scratch directory (never the real data dir). Let it run about 10 s under a timeout and confirm there's no traceback.
2. **No externally visible change.** Behaviour, UI text, translations, file formats and their bytes all stay the same: `.wpset`, `.wpsave`, `.wpend`, `.wpgames`, `settings.json`, and the PGN the analysis board writes. Existing user databases and files load unchanged. Only these exceptions are approved:
   - the mpchess piece set is removed;
   - charts are redrawn (same design, colours and labels; small rendering differences are fine);
   - the packaging tool changes.

   A rebuildable cache (e.g. the decoded-set cache) may bump its format, with SPEC.md updated.
3. **Test changes are mechanical only:** imports, building positions with the new core, matplotlib-introspection assertions ported to SVG. Never weaken or delete an assertion. If a test only exercised python-chess itself, say so in the report.
4. **Clean-room.** Write the chess core from the rules of chess and the FEN, SAN, PGN and UCI specs.
   - Never copy, translate or reconstruct code from python-chess, shakmaty, shakmaty-syzygy, pgn-reader, chessops or any other GPL chess code. Matching the names and signatures our code calls is fine.
   - Rust dependencies must be permissively licensed only: MIT, Apache-2.0, BSD, ISC, Zlib, Unicode or CC0. Fathom (MIT) is the Syzygy prober. cozy-chess (MIT) is allowed if it helps.
5. **Untrusted input never crashes the process.** This covers PGN, `.wpset`, `.wpsave`, piece sets and chess.com/lichess data.
   - No panics on input-derived data: no `unwrap`, `expect` or unchecked indexing in parsers.
   - No recursion depth driven by the input (e.g. nested PGN variations).
   - Errors surface as our existing Python exception classes.
   - PyO3's `PanicException` derives from `BaseException`, so the boundary code catches it and turns it into a reported problem (SPEC §4.2, §16.6, §16.15).
6. **Boundary design.** Long native loops release the GIL. Bulk work crosses the Python/Rust boundary once per file or batch, carrying compact data (ints, tuples, bytes), never once per move.
7. **CLAUDE.md rules apply in full:**
   - Core code stays Qt-free; add every new core package to `tests/test_package.py`.
   - Formats stay deterministic; time comes from the injected clock; all UI text goes through `tr()`.
   - SPEC.md is updated in the same card as any specified behaviour or detail it changes.
   - Every new runtime dependency gets a row in `about.LIBRARIES` and `THIRD_PARTY_NOTICES.md`, and a regenerated `packaging/requirements-build.txt` where it applies. That includes Rust crates compiled into the module, and PyO3. `tests/test_about.py` stays green; extend it to cover crates.
8. **Tests never run real engines or touch the network.** Use `tests/engines/fakes.py` and the test data.
9. **Staging and reporting.**
   - Work in the main checkout (no worktrees). Stage with `git add`; never commit or push.
   - Report back: what changed, the checks you ran and their results, before/after measurements where relevant, deviations from the plan, anything later cards need to know, and a suggested commit message whose subject is the card title.
10. **If the plan turns out wrong for this card, stop and report** instead of improvising a large deviation.

## 4. Cards and status

### 4.1 Card plan

Cards land one at a time, in this order. 06 and 07 are split, 07 in three (§9.2 gives the
reasons and the exact file lists, §A.2 the card of every file); 05 is split into the Rust core
(05a, proven by `cargo test` alone) and its Python facade (05b), 09 likewise into the PGN
layer (09a, proven by the golden tests, not wired in) and the app on it (09b), and 10 into the UCI
client with the engine transcripts (10a, not wired in) and the engine users on it (10b). Where an
older section or table says "card 10" for a migration (§5, §9.2, §A), it is 10b's. 13 is split
into §14.6's Python fixes (13a, measured on their own) and the native events codec (13b), the
user's decision of 2026-11-20 (§2); where §14 says "card 13" for the native codec, it is 13b's.

| # | Title | Scope |
|---|---|---|
| 01 | Plan of record: design doc and baselines (docs only) | This file. |
| 02 | Golden tests pin current chess behaviour (tests only) | While python-chess is still installed, generate golden fixtures (positions from the bundled sets and test data, CC0) with tests for every behaviour the app relies on: the checklist of §5.5. Published perft counts. Syzygy results from the local tables in `data/syzygy` (present on the reference machine, §10.1). The generator script is temporary (card 11 deletes it); fixtures stay. |
| 03 | GPL mpchess piece set removed, falls back to default | Delete `resources/pieces/mpchess`, its notices row and the `BUNDLED` entry in `tests/pieceset/test_pieceset.py`; the About credit comes from its manifest, so it goes with the folder; SPEC.md names no piece set (nothing to change there). Test that a setting naming it falls back to the default set without error. |
| 04 | Rust native module builds, unused by the app | **Stop and ask if `cargo` is missing** (it is missing on the reference machine, §10.1). Crate + build hook + maturin per §8; compiled module with only a smoke function; `.pyi`, `py.typed`, stubtest; cargo fmt/clippy/test; crate-licence allowlist; About/notices rows for PyO3; CLAUDE.md setup, check and layout sections (each build machine needs rustup + a C compiler); README "Running from source". Confirm the PyInstaller build still bundles and loads the module on Linux. |
| 05a | Rust chess core: board, moves, FEN, SAN, perft (Rust only) | The chess core in `rust/core` (crate `chesscore`) only, from the rules of chess and the FEN, SAN and UCI specs: types, bitboards and attack tables, the 14-integer board (§5.4 row 2) with its move stack, legal moves in the order card 02 pinned (in and out of check), FEN/SAN/UCI in and out, status, game end, transforms, equality, error enums detailed enough for every pinned message. Proven by `cargo test`: unit tests, published perft counts, fixture-driven tests reading card 02's fixtures in place, seeded garbage input. No Python change, `rust/py` untouched. §11 describes the result. |
| 05b | Chess core facade passes the golden tests, bridge added | The PyO3 bindings in `rust/py` (with its `chesscore` dependency) and the facade `chess_trainer.chesscore` mirroring §9.4 plus §5.6's extras (`Board(None)`, `fen(en_passant="fen")`, `ply()`, `promoted`, `BB_*_ATTACKS[sq][0]` or its own ray API); `Status` as an `enum.IntFlag`; `InvalidMoveError`/`IllegalMoveError`/`AmbiguousMoveError` and every pinned message exact (§11.5); `Implementation("chesscore", "chess_trainer.chesscore")` in `tests/chesscore/conftest.py` with all library-level golden tests passing for it (pgn/svg/syzygy skip until 09/08); stub and stubtest; the unused `_chess_bridge.py` of §9.3. App code doesn't import the facade yet. |
| 06a | Native `.wpset` codec behind the current set API | Native batch decode/encode of a `.wpset` payload in Rust (one call per payload, GIL released); `setfile` keeps returning python-chess objects, built from the native output with the decoded-set cache's own converters (§9.3, adapter A0). Existing tests unchanged and green; SPEC §3.9 vectors byte-identical; bundled sets and openings rebuild byte-identical (`--check` modes); before/after decode timings (§10.2). |
| 06b | Sets, solving and openings on the new core | `setfile`, `storage.set_cache` (format bump only if needed), `storage.events`, `setbuild` + wpset CLI (PGN reading still through python-chess, bridged until 09), `solving`, `openings`, `analysis.eco`; the set build scripts and the pool scripts that only use `setfile`; their tests; bridges at the not-yet-migrated consumers (§9.3). |
| 07a | Board widget and the puzzle/opening UI on the new core | `ui/board.py` and the UI around puzzles and openings (`annotations`, `pieces`, `mini_board`, `sound`, `solving_view`, `opening_library`, `opening_view`, `set_info_dialog`, `settings_dialog`), `pieceset`, `app.py`, `scripts/board_demo.py`; their tests; removes the 06b bridges in those modules; bridges where the endgame, evaluation and analysis pages meet the widget. |
| 07b | Endgames on the new core | `endgames` (`attempt`, `judge`, `opponent`, `pool`, `turn`), `engines/types.py` (the Protocols and value types carry native boards and moves), `ui/endgame_session_view.py`; the public types of `tablebase/service.py` (B11, until 08), `engines/maia.py` and `engines/stockfish.py` (B12, until 10) become native with python-chess kept inside; `analysis.sources.from_endgame` takes native input (B9, until 09); `tests/engines/fakes.py`; the endgame scripts (`scripts/endgame_pool/sim.py`, `scripts/rated_endgame_demo.py`, and B16's `selection.py` and `fit_endgame_offsets.py`); their tests; removes B2, B10 and B16. |
| 07c | Player evaluation on the new core | `player_eval` code that neither parses PGN nor calls engines, `ui/player_eval/*`; the public types of `player_eval/engine_pass.py`, `live_eval.py`, `missed_tactics/lines.py` become native with python-chess kept inside until 10 (B13); the adapters build `Game` with native moves (chess.com still parsed by `chess.pgn` until 09, B14); `analysis/engine.py` hands native boards to the `player_eval` functions (B15); `analysis.sources.from_eval_game` takes native input (B9); their tests; removes B3, B4, B5 and B7. Touches the engines package only through `engines.process` (card 10's). |
| 08 | Syzygy probing via Fathom, replacing chess.syzygy | Vendor Fathom (MIT), build with `cc` on all three platforms; facade API for `tablebase/service.py`; WDL/DTZ identical (card 02 fixtures); Fathom global init + thread safety vs our worker threads; missing/corrupt tables become existing problems. |
| 09a | Native PGN reader, writer and game tree (not wired in) | The streaming PGN reader in `rust/core` (from the PGN standard and the fixtures' observed behaviour: tokens, tag pairs, movetext, comments, NAGs, variations on explicit stacks, results, null moves, the same recovery and error texts), its bindings (one call per game with the GIL released; a bulk path for many games), and the facade `chesscore.pgn` mirroring §5.2's `chess.pgn` subset (`read_game`, `read_headers` with the stream offsets, `Game`, `GameNode`, `ChildNode`, `Headers`, `StringExporter` byte for byte, the comment commands) plus `Arrow`; iterative tree and writer; the `Variant` hook for 09b; card 02's PGN golden tests passing for both implementations; garbage, truncation and 100,000-deep nesting tests; before/after timings (§10.3). No app module imports it. §12 describes the result. |
| 09b | Analysis board and PGN imports on the new core | `analysis/files.py`, `tree.py`, `sources.py` and `engine.py`'s tree side, `ui/analysis/*`, `setbuild/pgn.py`, `player_eval/adapters/chesscom.py`, `scripts/build_eco.py` and `scripts/endgame_pool/pgn.py`'s splitter onto `chesscore.pgn` (§12.9); removes B1, B8, B9, B14 and B15 and the three python-chess additions in `analysis/tree.py`; re-implements the app's `Variant` rule on the facade's hook (§12.7); PGN output byte-identical, leniency and errors identical incl. the impossible-FEN refusal; SPEC §15.2; import timings (§10.3). |
| 10a | Own UCI client and engine transcripts (not wired in) | Fix invariant 8 first: the tests that started the real Stockfish or Maia-3 (one test on `PATH` directly, three app tests through the analysis board and the Engines tab) gated behind the opt-in `real_engines` marker and a `conftest.py` fixture that hides engines on `PATH`. Record the H22 transcripts card 02 left (§5.5, §5.6): `tests/engines/fake_uci.py` extended additively (full transcripts, `go infinite` held until `stop`), an executable launcher for path-only launches, the app's own call paths driven through python-chess as today, stored as fixtures by a temporary generator with `--check`, and app-level transcript tests. Build `chess_trainer.chesscore.engine` (pure Python, Qt-free) from the UCI protocol description and observed behaviour, with library, misbehaving-engine and differential tests (§13); no app module imports it. |
| 10b | Engines, player evaluation and analysis on the own UCI client | `engines/process.py`, `maia.py`, `stockfish.py`; `player_eval/engine_pass.py`, `live_eval.py` (if needed), `missed_tactics/lines.py`, `generate.py`; `analysis/engine.py`, `ui/analysis/engine_box.py` if needed; `scripts/endgame_pool/label.py`, `maia_worker.py` (§13.8); `tests/conftest.py`'s engine fixtures and the tests' engine stubs; B12, B13 and B17 removed (§9.3); the transcript tests pass unchanged; real-engine runs outside the tests (rated-endgame demo, a report, the analysis board); the doc mentions of §7. |
| 11 | python-chess removed from the repo | Last references (`tests/test_about.py`, leftover constants), `scripts/spikes/` (delete, §9.2), delete the bridge module and card 02's generator; remove `chess` from pyproject, notices, `about.LIBRARIES`, `requirements-build.txt`; guard test that no file in src/tests/scripts imports module `chess` (exact module name); rewrite CLAUDE.md's python-chess conventions rule; SPEC/docs mentions (§7); full suite incl. slow in a venv without python-chess. |
| 12 | Save-file profiling at year scale (docs only) | Profile export, restore, merge preview, merge on ~300k events (the scripts of §10.5); split time into validation, JSON parsing, canonical encoding, database, zstd, backups, read-back; recommend a native boundary in this doc. |
| 13a | Save-file Python fixes (no format change) | §14.6's five fixes, no Rust: `SaveFile.build` keeps the contents, tallies and digests it made and `encode` reuses them while the save holds the same record objects (every line encoded once); one prebuilt `json.JSONEncoder` for `canonical_json` (same options and errors; not the private `c_make_encoder`); a verify-only read for the export's read-back (every check, no `EventRecord`s kept); keys hashed in C instead of `uuid.UUID` objects in the cross-checks, tallies, *copied data*, the restore preview's per-set counts and tombstone coverage; plans that skip what cannot apply (content compared only for identities held here, coverage not walked when no tombstone covers anything). No change to `.wpsave` bytes, members, records or SPEC §16's behaviour, proven by byte, result and problem comparisons against `5d98a22`; each fix measured alone and together with `bench_save.py` and `quit_app.py` (§B.2, §B.4), peak memory before and after. |
| 13b | Native events codec for save files | §14.7's boundary, after 13a, for the **events member only**: a native fast-path decoder of event lines (`decode_events`: framing, then plain lines; a line with `d` or anything unusual goes through the existing Python line reader, which also words every per-line error), the cross-record checks and manifest tallies (`EventsTable.check`), and an encoder of the typed fields (`encode_events`; `d` encoded by Python's `json` and spliced in); one call per member or file, GIL released; `encode` checks its own output with the reader. Canonical JSON byte-identical: no float or free-form string formatted natively (§14.5); same exception classes with member, line and message; a `NativePanicError` becomes a `SaveFileError`. The Python line reader stays for lines with free-form data and for every error's wording, old against new proven equal by equivalence tests (the user's decision of 2026-11-20, §2; §14.7's plan); vectors, round-trip, rejection and slow tests. Before/after with `bench_save.py` and `quit_app.py` (§B.2, §B.4): an export of the year should finish within the 5 s export-on-quit wait (SPEC §16.14). |
| 14 | SVG charts in the report view, PDF unchanged | Qt-free SVG drawing of the 8 report charts (§6.1: same design, colours, hatching, whiskers, log axis, empty states, `tr()` labels, `ChartStyle` light/dark); text measured with fontTools against bundled DejaVu Sans (LICENSE.md, notices, About); report view renders via QtSvg; port chart tests; golden structure only if needed; before/after images of every chart shown to the user before staging. |
| 15 | SVG charts in the PDF; matplotlib and numpy removed | PDF embeds SVG charts as vectors via fpdf2 (check SVG support for text, hatching, clipping, dashes; else fpdf2 drawing calls); PDF font = bundled DejaVu Sans; remove matplotlib and confirm numpy/kiwisolver/contourpy go (and `cycler`, `pyparsing`, `python-dateutil`, `tzdata`, `packaging` with them, §6.1); About/notices/requirements-build/test_about; SPEC §13.14/§13.15; before/after page renders, installed and packaged size (§10.7). |
| 16 | Nuitka builds replace PyInstaller | Nuitka builds of app and wpset CLI with PySide6 plugin, resources, Rust module, miniaudio's cffi module, zstandard, distribution metadata the About dialog reads; Qt/PySide6 stay shared libraries and fpdf2 ships as plain replaceable `.py` files (verify); icons and macOS bundle; the frozen-build engine environment of `engines/process.py` (§6.2); build + launch-check on Linux, compare size and startup vs PyInstaller (§10.6, §10.7); document macOS/Windows steps as unverified; remove PyInstaller specs and dependency, re-pin, update SPEC §11, CLAUDE.md, README. |

### 4.2 Status

| Card | Status | Commit | Notes for later cards |
|---|---|---|---|
| 01 | done | 462b4de | No Rust toolchain on the reference machine (`cargo`, `rustc`, `rustup` absent; gcc 15.2 present): card 04 stops and asks. No python-chess object is pickled anywhere; the decoded-set cache is JSON of python-chess's *internal* board fields (§5.4). python-chess's own error messages reach the UI (§5.4 row 13): card 02 must pin them. `legal_moves` order is specified (SPEC §12.3) and must be pinned too. |
| 02 | done | 7dad0c5 | Golden fixtures and tests in `tests/chesscore/` (§5.6), generator `scripts/generate_chess_golden.py` (card 11 deletes it): every later card runs `--check` (≈ 30 s) and the tests. Card 05 adds `Implementation("chesscore", "chess_trainer.chesscore")` to `tests/chesscore/conftest.py` (pgn/svg/syzygy tests skip until 09/08) and reproduces the observed `legal_moves` order, in check and out (§5.6); the tests also use `Board(None)`, `fen(en_passant="fen")`, `ply()`, `promoted` and `BB_*_ATTACKS[sq][0]` (§5.6). `test_golden_app.py` must pass unchanged on every card. H22 left to card 10 (§5.6). Found and pinned: `[Variant " Standard "]` let a `ValueError` reach the analysis page, fixed after this card with its pin changed (§5.6), landed separately as `3c243c0` (not a card); not fixed: python-chess's raw `probe_dtz` on a mate is −1 where SPEC §12.3 says DTZ 0 (the service's own value, which is right). +1,038 default tests (12.2 s), +12 slow (52 s). |
| 03 | done | 151f896 | Removed `resources/pieces/mpchess/` (12 SVGs, `manifest.json`, `LICENSE.md`; 14 files, 50.7 KB), its THIRD_PARTY_NOTICES.md row (and "Six further piece sets" there is now "Five") and its `BUNDLED` entry in `tests/pieceset/test_pieceset.py`. No app code: `PieceSetScan.resolve` already falls back to `cburnett`, the settings model accepts any valid id, the settings dialog selects the default without writing, and nothing rewrites `settings.json` (SPEC §8, §9.1 already say so); the About credit went with the manifest. SPEC names no piece set but cburnett (examples): unchanged. New tests: `tests/pieceset/test_pieceset.py` (a setting naming mpchess loads with no warning or problem and resolves to cburnett; a user folder `mpchess` loads as a user set) and `tests/test_app.py` (boards, settings dialog and preview show cburnett, About lists no MPChess, `settings.json` bytes unchanged; a user `mpchess` folder is used). **The one behavioural consequence besides the removal**: a user folder named `mpchess` was reported as a collision ("already used by a bundled piece set") and is now a user set the setting resolves to, which is how users get the set back. `git grep -i mpchess`: this file and those fallback tests only. +4 tests, −1 parametrized case (mpchess's licence file): 4,264 default tests pass. |
| 04 | done | 053656d | Rust workspace `rust/` (`core` = crate `chesscore`, placeholder + 1 unit test; `py` = crate `chesscore-py`, cdylib `_chesscore` with `build_id()`, test-only `_panic_for_tests`, re-exported `PanicException`), `Cargo.lock` committed; facade `chess_trainer.chesscore` (`_native`, `NativePanicError`, `build_id`), imported by no app module; stub `_chesscore.pyi`; `hatch_build.py` (§8.3). Pins: Rust **1.100.0** (`rust-toolchain.toml`, exact, user's decision), **PyO3 0.30.1**, **maturin 1.16.0**, **hatchling 1.33.0** (`[build-system] requires`, exact); maturin and hatchling also in `dev`. **Deviations from §8 (all recorded there):** `rust-toolchain.toml` at the repo root, not in `rust/` (rustup reads it from the cwd up); crate rows are constants in `about.CRATES`, checked against `Cargo.lock`, not a list the module embeds; `py` doesn't depend on `core` yet (05 adds it); `py` has `test = false`; one crate-scoped cargo-deny exception the user approved, `target-lexicon` (Apache-2.0 WITH LLVM-exception, build-only, no About row, no precedent, §8.6). The maturin-in-hook design worked, no fallback. About/notices: Rust standard library, PyO3, pyo3-ffi, libc, once_cell. PyInstaller: both specs have `chess_trainer._chesscore` in `hiddenimports`; dist +5.72 MB (the 5.7 MB `.so` has line tables; 395 KB stripped, §10.7); frozen app launches; a probe loads the module. First `pip install -e ".[dev]"` in a fresh venv 20 s (Rust 6 s cold); incremental `maturin develop` 0.4 s. Windows/macOS hook paths unverified. **For 05–08**: add a function = Rust in `core`, binding in `py/src/lib.rs`, stub signature **and** `__all__` entry, facade wrapper via `_native`, rebuild (`maturin develop --skip-install --release`; `tests/chesscore/test_native.py` fails on a stale build); a new linked crate → `about.CRATES` + notices crate table, a build-only one → `NOT_LINKED` in `tests/test_about.py`; `cc` (08) is build-only. +10 default tests. |
| 05a | done | 426cf4d | The chess core in `rust/core` only (§11): `types`, `bitboard`, `attacks` (compile-time tables), `position` (the 14 integers; `from_raw`/`to_raw` exact), `movegen`, `fen`, `uci`, `san`, `status`, `board` (move stack), `error`. **Legal-move order** implemented as the rule of §11.3; it matches **every** fixture position (164 valid edge positions, all 24,410 sweep records, in and out of check) with no special case. `cargo test` (≈ 8 s): 27 unit tests; `tests/golden.rs` reads card 02's fixtures in place (`fen`, `edge`, the whole sweep via ruzstd, `queries`, `moves`, `names`) and rebuilds every pinned message from the error enums; published perft (deep depths `#[ignore]`d: `--release -- --ignored`, 5.4 s); seeded garbage input. Crate-wide (not only parsers) `deny(unwrap_used, expect_used, panic, indexing_slicing)` outside tests, `forbid(unsafe_code)`. Dev-dependencies ruzstd 0.9.1 (MIT) and serde_json 1.0.154 (MIT OR Apache-2.0): **05b adds their nine locked crates to `NOT_LINKED`** in `tests/test_about.py` once `py` depends on `core` (§11.7). **FEN clocks:** `from_fen_with(fen, clock)`, 05b passes Python's `int()` (§11.6); the one deviation: clocks above `u64::MAX` are refused. Unpinned choices are marked in §11.4 (castling-field corner cases, orphan `~`, two kings of one colour, `push` of odd moves, `Board::set_piece_at` clears the stack, the `no matching legal move` text). Speed (release): perft(6) 0.93 s, 249 ns per `legal_moves()` over the sweep (§11.9). No Python change; `rust/py` untouched; CLAUDE.md gains the deep-perft and bench commands. pytest unchanged at 4,274. |
| 05b | done | 7546871 | Bindings in `rust/py` (`board.rs`: one `#[pyclass]` `Board` over `chesscore::Board`, every field a getter/setter *method*; `convert.rs`: packed moves `from \| to << 6 \| promotion << 12 \| drop << 15`, piece codes type + 8 for white; `errors.rs`: FEN errors raised as `ValueError` with the final text, move errors as `MoveError(kind, message)`, messages quoting the original Python string with Python's `repr`); facade split into `chesscore/_guard.py` (`_native`, the error classes), `_types.py` (constants, interned immutable `Move`/`Piece`, `SquareSet`, `Status`, tables) and `_board.py` (`Board`, `LegalMoveGenerator`), public names on `chesscore` (§11.10). Golden tests: 751 default and 12 slow per implementation, all passing for `chesscore` except the 165 pgn (card 09) and syzygy (card 08) skips; `test_golden_app.py` unchanged; **no test edited** (the empty-board rays are partial tables `BB_*_ATTACKS[sq][0]`). **Core changes found by a differential fuzz against python-chess** (cases no fixture covers, now pinned by `rust/core/tests/observed.rs` from python-chess's observed outputs, §11.4): castling letters `K`/`Q` depend on the king's square; every push cleans the castling rights; an aligned double check counts through any king of the side to move; en passant is generated (and written by `fen()`) on any empty sixth-rank square a pawn attacks; the `no matching legal move` text shows `q` for a pawn reaching the last rank and castling for a king's corner move from e1/e8. Kings marked promoted (`K~` in a FEN): **user-approved exception to invariant 2** (§2, §11.4), decided in the follow-up below. Bridge `src/chess_trainer/_chess_bridge.py` added unused (§9.3; root by the 14 integers, not FEN). `tests/test_about.py` `NOT_LINKED` += chesscore's 9 dev crates (`cargo tree` confirms none linked). Facade vs python-chess (§11.9): 6–50× faster on every board operation, the sweep pass 34×; plain field reads are slower (`turn` 0.12 vs 0.01 µs). API gaps for 06b–07b in §11.11. Rust: +`tests/observed.rs` (6 tests), `tests/golden.rs` adapted mechanically to the reshaped `SanError::NoMatchingLegalMove`. pytest 5,108 passed (+834: 586 native golden, 247 bridge, 1 package check), 165 skipped; `-m slow` +12. **Follow-up** (`05b follow-up: fuzz-found cases pinned, promoted kings decided`, commit `866296c`): the six fuzz-found behaviours added to card 02's fixtures as new hand-written inputs, additions only (§5.6; `tests/golden.rs` counts updated mechanically); promoted kings decided and pinned by `rust/core/tests/decided.rs`; one more divergence noted, invalid positions only (castling with several kings, §11.4). |
| 06a | done | 106835b | Native record codec (§11.12): `rust/core/src/wpset.rs` (positions, sorted move indices, extensions, the old checks in the old order with the old messages), bindings `decode_set_records` / `encode_set_lines` / `RecordError` (`rust/py/src/wpset.rs`, GIL released, one call per payload or batch), facade `chesscore/_wpset.py` (`SetRecordError`). The header, the extension writer and zstd stay in Python (NFC checks and `repr` in messages). `setfile`'s API and types unchanged; A0 at four marked sites of `setfile/codec.py`, the cache converters moved to `setfile/_convert.py` and re-exported by `storage/set_cache.py` (§9.3). The Python replay and encode path for payloads is gone; `setfile.position` and `setfile.moves` (single positions) stay on python-chess until 06b. A panic is `NativePanicError`, reported by the library as `cannot be decoded (NativePanicError: …)`. **Old vs new compared** on every codec call of the default and slow suites and a corpus (every `.wpset` in the checkout, 6,500 truncated or mutated payloads, 3,400 encoder inputs): no difference except boards with a king marked promoted (the §2 exception, encoder only: §11.12). Bundled sets, openings and the pool rebuild byte-identically; SPEC §3.9 vectors unchanged; decoded-set cache unchanged (format 3, no SPEC change). **Decode of all bundled sets 539.5 → 26.9 ms** (20×; A0 is 48 % of what is left), `encode_payload` 556 → 21 ms, `lines_digest` 536 → 18 ms (§10.2); the cache is now barely faster than decoding. No existing test edited; new `tests/setfile/test_native_codec.py` (6) and `rust/core/tests/wpset.rs` (11). No new crate. |
| 06b | done | e568c05 | Native types in `setfile` (A0 removed: `Board.from_raw` and the new `Move.from_packed` build the decoded puzzles, the encoder reads `board.to_raw()` and the new `move.packed`, the illegal-move text comes from the facade; `setfile.position` and `setfile.moves` on the facade in Python with their exact `SetFileError` texts, `to_raw()` read once per position), `storage.set_cache` (format 3, bytes unchanged: entries written by `106835b` load and are not rewritten, new entries byte-identical for every bundled set and opening; no SPEC change), `storage.events` (`_uci` as pinned), `setbuild` (PGN still read by python-chess, B1), `solving`, `openings`, `analysis.eco`, `tests/conftest.py`'s puzzle builders, the five 06b scripts. **Bridges** (§9.3): B1–B8 as planned, except that B6 needed no site in `opening_view`, `opening_library` or `set_info_dialog` (`MiniBoards.pixmap` now takes the native board); two sites the plan missed: `scripts/board_demo.py` (in B6) and **B16** (`scripts/endgame_pool/selection.py`, `scripts/fit_endgame_offsets.py`: `Candidate.board()` → python-chess, removed by 07b). B1 turns a `FEN` clock above 2^64 − 1 into a `ConversionError` and B8 resets the clocks before converting (the core's narrower clock range, §11.6), so no exception reaches the user. `openings.training.line_start` looks the pre-setup position up in a cached table of the 20 first moves (same move, `legal_moves` order). **Numbers** (before = `106835b`, back to back): openings loading (scan + conflicts) 160.3 → 4.7 ms, `line_groups` 138 → 3.4 ms, `eco_info` 200 → 2.9 ms, repertoire pools 199 → 4.3 ms (§10.9); decoding all bundled sets 27.5 → 18.6 ms; **the decoded-set cache (19.8 ms) is now slower than decoding (18.3 ms)**: recommendation to remove it, a SPEC §4.2 change left to the user (§10.2); `.wpgames` dumps/loads 766/646 → 245/135 ms (§10.4); `build_endgame_pool.py --check` 17.6 → 10.4 s. Bundled sets, openings and both pools rebuild byte-identically; `generate_chess_golden.py --check` up to date, `test_golden_app.py` unchanged. **Tests** (mechanical): imports and positions built with the core; `tests/setfile/test_position.py`'s `chess.Board(chess960=True)` case only exercised python-chess's variant board (the core has none) and now checks that a `Board` subclass is still refused; tests of modules not migrated yet keep python-chess except where they build a `Puzzle` or call `setfile` (`test_pool`, `test_pool_pipeline`, `test_player_eval_book`, `test_player_eval_missed_tactics`, `test_player_eval_puzzles_dialog`, `test_player_eval_page`, `test_opening_view`, `test_about`, `test_app`) or compare a native move with a python-chess one (`test_solving_view`, `test_player_eval_missed_tactics`). AST scan of §A.2's 06b files: only `setbuild/pgn.py` (B1) and, by their second card, `tests/conftest.py` (10), `tests/setbuild/test_pgn.py` and `tests/analysis/test_eco_and_sources.py` (09) still import a chess module. No Rust change, no new crate. pytest 5,234 passed, 165 skipped (as on `106835b`: one test renamed, none added or removed); `pytest -m slow` 325 passed. |
| after 06b (not a card) | done | ff88dbd | **Decoded-set cache removed (native decoding is faster)**, the user's decision on 06b's recommendation; no visible change, the next card is still 07a. Measured first (§10.2): a cache hit was slower than decoding, 9 % for the bundled sets and 35 % for a 50,000-puzzle set. Removed `storage/set_cache.py` (`DecodedSetCache`, `prune`), `setfile/_convert.py` (nothing else used it; `Board.from_raw`/`to_raw` and `Move.packed`/`from_packed` stay), the `cache` parameters of `SetLibrary`, `OpeningLibrary` and `savefile.merge`'s decoding, and `AppPaths.decoded_sets_dir` (`cache_dir` stays: player evaluation uses it). New: `AppPaths.remove_old_set_cache()`, run on startup (`create_main_window`, where `prune` ran), deletes the cache's own files in `user_cache_dir/sets/` (`<64 hex>.json`, `.<8 chars>.tmp`, regular files only), then the folder if empty; INFO log, errors ignored, a link or non-folder `sets` left alone (SPEC §4.1). SPEC §4.1/§4.2/§16.12 updated. **Tests removed** with the feature: all of `tests/storage/test_set_cache.py` (11 tests, 56 cases: round trips, damaged entries as misses, the entry layout, pruning, the touch rule, old formats, unwritable cache, the library's use of it) and the cache part of `test_merge.py`'s `test_set_files_decoded_once_come_from_the_decoded_set_cache` (kept as `test_set_files_of_both_sides_are_decoded` with its merge actions). **Switched to plain decoding / `to_raw()` and `packed`** (same values): `test_golden_app.py`'s two set-codec tests (renamed `…_raw_form`), `test_native_codec.py`. `generate_chess_golden.py` calls `to_raw()`/`packed` instead of the removed converters; `--check` up to date, fixture bytes unchanged (their `format` texts still name the cache). Doc comments that called the 14 integers the cache's (SPEC §4.2) now cite §11.2 or `from_raw` (facade, stub, bridge, tests, Rust; module rebuilt, no code change). §2 records the FEN-counter exception. |
| 07a | done | 086c662 | Native types in every 07a file of §A.2 (AST scan: none of the 22 imports `chess` or the bridge): `ui/board.py` (`ChessBoardWidget` takes native `Board`s, emits native `Move`s, paints native `Piece`s), `ui/annotations.py`, `ui/pieces.py`, `ui/mini_board.py`, `ui/sound.py` (`move_sound` native), `ui/solving_view.py`, `ui/opening_library.py`, `ui/opening_view.py`, `ui/set_info_dialog.py`, `ui/settings_dialog.py` (preview), `pieceset/folder.py` (`piece_key`), `app.py`, `scripts/board_demo.py`, and their tests. **B6 removed**: the solving view, the widget's premoves (`premove_targets(self._board, square)`, no copy), `MiniBoards` and the demo are back to their pre-06b form with the core's names; `solving_view._move_sound` went. **Bridges added** (§9.3, as built): B9 `analysis.sources.from_line` takes the native line (until 09); B10 `ui/endgame_session_view.py` (until 07b); B8 `ui/analysis/page.py` `_native_board(path)`, the tree's start with its clocks reset (the widget never reads them) plus the path's moves (until 09); B7 shrank to `show_game`'s `Game.moves` conversion (the widget and `move_sound` take the history's native objects). No site in `move_text.py`/`engine_box.py` (they hand nothing to the widget). **Hot paths**: painting reads `piece_map()` once per paint as before; the last-move highlight no longer builds `move_stack` per frame (its length is read once per move and kept with the shown board and each transition); `MiniBoards` reads `piece_map()` once per miss instead of 64 `piece_at`; pixmap caches key on `piece_key` strings and `board_fen()`, so `Piece`'s hash does not matter (§11.11). Timings (480 px widget, `render`, median, before = `ff88dbd` scratch copy with the same `.so`): paint 839 → 816 µs (Qt-bound), selecting 13 pieces 305 → 34 µs, premove selection ×15 144 → 67 µs, play + undo on a 200-move stack 943 → 61 µs, animation frame 718 → 708 µs, 9 mini-board misses 1.90 → 1.65 ms. **Renders**: a throw-away script (outside the repo) rendered 53 states offscreen on `ff88dbd` and after (start position both orientations and two sizes, check and last move, selections with dots, rings, en passant and castling, premove targets and queued premoves incl. a promotion, arrows, highlights, fixed arrows and an arrow being drawn, four promotion pickers, marks, a drag, the paused board, mid-animation frames of castling, a capture, an undo and a promotion, two other piece sets, 13 mini boards, the settings preview): **all pixel-identical**. **Tests** (mechanical): the nine 07a test files build positions with the core; `test_solving_view`'s check of the opened analysis game compares UCI strings (the `chess.pgn` game stays python-chess until 09, the history is native); two 09 test files build `from_line` inputs and the widget's moves and boards with the core (`tests/ui/test_analysis_page.py`, `tests/analysis/test_eco_and_sources.py`). `ui/board.py`'s private `_transition` and `_last_move` keep their signatures (`test_board.py` calls them; the stack length is an optional argument of `_last_move`). `generate_chess_golden.py --check` up to date, `test_golden_app.py` unchanged. No Rust change, no facade change, no new crate. pytest 5,184 passed, 165 skipped (as on `ff88dbd`); `-m slow` not needed (no save-file, merge, event-log or set-loading change). |
| 07b | done | fec58f7 | **Endgames only**: the coordinator split the planned 07b into 07b (endgames) and 07c (player evaluation, §4.1, §9.2) while 07a landed. Native types in every 07b file (AST scan of the card's 37 files: `endgames/*`, `engines/{__init__,types,maia,stockfish}.py`, `tablebase/service.py`, `ui/endgame_session_view.py`, the four scripts, `tests/endgame/*`, `tests/engines/{fakes,test_fakes,test_maia,test_stockfish}.py`, `tests/tablebase/*`, `tests/ui/test_endgame_session_view.py`: only the B11/B12 sites import `chess` or the bridge). `endgames.pool` (B2 removed): ids, the writer and `Pool.position` on native boards, `orient` with `transform(chesscore.flip_horizontal)` (the native path) and `mirror()`. `endgames.attempt`/`judge`/`opponent`/`turn`, `engines.types` (Protocols, `Candidate`, `MaiaReply`, `Evaluation`) and `tests/engines/fakes.py` native (types only; `Attempt.take_back` reads the stack once, not once per pop). `ui/endgame_session_view.py` back to its pre-06b form with the core's names (B10's 7 lines removed). `analysis.sources.from_endgame` takes native input (B9, until 09). `scripts/endgame_pool/sim.py`, `scripts/rated_endgame_demo.py` on the facade; `selection.py`, `fit_endgame_offsets.py` take `Candidate.board()` as is (B16 removed). **Bridges added** (§9.3, as built): **B11** `tablebase/service.py` (each public method converts the native board once, stackless; `MoveEval.move` native; until 08), **B12** `engines/maia.py`, `engines/stockfish.py` (the board with its move stack, so the engines get the same `position … moves …`; moves back native; until 10). B3/B4/B5/B7 left for 07c (their markers still say 07b). **Unchanged, shown by** (throw-away scripts outside the repo, before = `086c662` with the same compiled module): (1) a dump of every record of both pools (99,599 + 500): stored fields, the reader's and the recomputed position ids, FEN, the 14 integers and `fen(en_passant="fen")` of the stored board and of all four orientations, the user's colour, plus the tablebase service's result, WDL, DTZ, classified and result-preserving moves for every orientation of the ≤ 5-piece records among the first 3,000: byte-identical; (2) 400 attempts over both pools with the test fakes (judge scores and Maia candidates hashed from the EPD) and the real tablebase service, through `SessionEngines`, `Attempt` and an `EventStore` (all modes, retries, hints, 334 take-backs, mates, held draws, stalls, a repetition, vetoes with candidate and best-move fallbacks): every turn's moves, checks, chances, vetoes and sources, the attempt states, the `endgame_attempts` rows as stored and the derived Glicko history and current rating byte-identical; (3) the `position` commands the Maia and Stockfish wrappers send (the tests' fake UCI engine logging its stdin: pool roots after six plies with repetitions, `startpos` with a repetition, a root with an en passant square) and the replies mapped back: identical; (4) `build_endgame_pool.py --check` (both profiles), `test_content_sync`, `generate_chess_golden.py --check` up to date and `test_golden_app.py` unchanged (its tablebase board is native now). Endgame attempts store no move or position, only the position id (SHA-256 over the §3.5 encoding, the same bytes); `pytest -m slow` run anyway. **Threading**: the worker thread owns the engines; results still reach the view only through `_EngineWorker.done` → the slot `_on_turn_done`; boards cross threads only as copies made by the sender (`Attempt` puts `self._board.copy()` in every `TurnRequest`; `run_turn` hands Maia's thread `board.copy()`), results carry only `Check`s and interned immutable `Move`s; the native `Board` pyclass is not `unsendable` and no board method releases the GIL, so even a shared board could not be borrowed by two threads at once (the interning table's `__missing__` may race to build one `Move` twice: harmless, equality is by value). **Numbers** (§10.10): serving a position 57.5 → 29.0 µs, `Pool.position` 27.6 → 11.3 µs, orientations 5–8× faster, `validate()` 2.62 → 1.09 s, `encode_pool` 1.82 → 1.24 s, `build_endgame_pool.py --check` 10.2 → 8.1 s; loading unchanged (0.59 s, it builds no board); the tablebase calls +3 % (B11's conversion; card 08). **Real engines**: `rated_endgame_demo.py --auto --count 6 --seed 7` with Stockfish 17.1, the user's Maia-3 and `data/syzygy`, before and after: six attempts, the same positions and rating path (1000 → 1594?), exit 0, no traceback (move counts differ: two-thread Stockfish is not deterministic). **Tests** (mechanical renames only, no assertion changed): the 13 test files above plus the fakes; `engines/test_maia.py` and `test_stockfish.py` (card 10's in §A.2) hand native boards to `go`/`evaluate`, whose types changed here. Docs: `docs/endgames/DESIGN.md` §5.4's Protocols (§7). No Rust change, no facade change, no new crate. pytest 5,184 passed, 165 skipped (as on `086c662`: no test added or removed); `-m slow` 325 passed; the four cargo checks, stubtest, ruff, mypy clean; smoke launch clean. |
| 07c | done | 385ff13 | Native types in every 07c file (AST scan of `player_eval/*`, `ui/player_eval/*`, `analysis/engine.py`, `analysis/sources.py`, `ui/analysis/page.py`: only the B8, B9, B13, B14 and B15 sites import `chess` or the bridge, and `missed_tactics/generate.py` keeps `chess.engine` for its exception classes, card 10's): `player_eval.models` (`Game.moves` native, hub 4), `adapters/lichess.py` (the core's `push_san`; a `NativePanicError` on the untrusted SAN is a bad move list, `BAD_MOVES`, like any `ValueError`), `cache/game_store.py`, `book.py`, `positions.py`, `move_review.py`, `stats/{stats,tactics,forks,skewers,engine_sections}.py`, `missed_tactics/candidates.py`, `live_eval.py` (no python-chess left), `ui/player_eval/{eval_widgets,game_view}.py`; docs/player_eval/DESIGN.md's `Game.moves` type (§7). **Bridges** (§9.3): **B3, B4, B5, B7 removed** (back to their pre-06b form with the core's names); **added** B13 (`engine_pass.search_position`, `missed_tactics.lines.Searcher.search`: the board with its stack to the engine, the line's first move back; the engine Protocols and `chess.engine` stay inside; none needed in `live_eval.py`, which searches through `search_eval`; until 10), B14 (`adapters/chesscom.py`: `chess.pgn` mainline moves → native; until 09), B15 (`analysis/engine.py`: each quick-pass tree board converted once with its stack, counters above 2^64 − 1 reset, the only change there; `LiveSearch`, `SearchResult`/`Line` stay python-chess; until 09); extended B9 (`from_eval_game` takes native moves) and B8 (`page.py`: `position_key`/`terminal_eval` on `_native_board(path)` in four places). **New native batch call**: `.wpgames` crossed the boundary once per move, so `chesscore.encode_game_moves`/`decode_game_moves` encode and decode a game's moves in one call with the GIL released, over `wpset::encode_game`/`decode_game` (the set codec's indices; messages and end-of-data offsets as before; Rust tests in `rust/core/tests/wpset.rs`, facade tests in `tests/setfile/test_native_codec.py`, §11.12); `stats/forks.py` and `stats/skewers.py` read masks instead of a `piece_at` per square (§11.11). No new crate. **Unchanged, shown by** (throw-away scripts outside the repo, before = `fec58f7` with the same compiled module): a corpus of 1,500 real games from the local Lichess dump as lichess export and chess.com archive objects, plus the fixtures, read through both adapters (every `Game` field, `termination` included), `.wpgames` written per month by `dumps` and by `GameStore.record_fetch` and read back, the report job end to end on both platforms with stub engines and a fake adapter (1,000 games each: the saved report JSON files, every row of `analysis.sqlite3`, `position` = EPD, `best`, `top_uci`, `engine_id`), the same report again from the cache before and after (an analysis DB written before the change hits: the report is built from it with no search), the missed-tactic sets built from both reports (23 puzzles each: `.wpset` bytes and the default name), live evaluation, move review (all ten classes occur), `apply_book`/`book_length`/`missed_book_moves` against the three bundled openings for 120 games, the quick pass over 40 trees from `from_eval_game` (keys, evals, the trees' PGN), and the 3,439 `position …` commands a fake UCI engine (`tests/engines/fake_uci.py` behind a logging tee) received from the engine pass, the quick pass and missed tactics: **all byte-identical** (only a field naming the moves' module differs, `chess` vs the facade, by design). **Real engine**: Stockfish 17.1 (`/usr/games/stockfish`), one engine on one thread at depth 10, 20 corpus games (1,451 plies): the report JSON, all 1,434 analysis rows and the 6 missed-tactic puzzles with their `.wpset` byte-identical before and after (one thread and a fixed depth make the search deterministic); 20.08 → 20.28 s, 6 puzzles from 53 candidates. **Renders**: the game view offscreen (1200×760) in 36 states over four corpus games (unevaluated, evaluated at the start, at errors with the better-move and reply arrows, at brilliant/great moves, at the end, each bundled opening of the player's side as the book, before and after it is left), the eval bar's slide let finish: **pixel-identical**. **Threading**: `FetchTask` and `ReportJobTask` workers' signals are connected only to bound methods (`page.py`, `add_player.py`, `new_report.py`, `puzzles_dialog.py`, `report_view.py`), the evaluator's updates go through `_EvalSignals.updated` to the slot `_on_eval_update`, the quick pass's through the page's signals; boards crossing threads are fresh objects nobody else holds (`game_positions` copies, `quick_pass_boards`' converted boards, each candidate's `copy(stack=False)`), read-only in the workers (B13 converts a copy), and results carry ints, strings, interned immutable `Move`s and the finished puzzles; checked by reading every `connect` of a worker signal and each worker's inputs (the native `Board` is not `unsendable` and no method releases the GIL, 07b). **Numbers** (§10.11): report from cached analysis 2.29 → 0.92 s (1,000 games), `.wpgames` dumps/loads 1,272/1,153 → 325/335 ms, engine sections 3.23 → 1.03 s, move review 7.0 → 1.56 s, lichess parsing 17×, position walks 25–45×; a fresh stub-engine pass +25 % (B13's conversion, < 0.1 % with Stockfish; card 10). **Tests** (mechanical): `Game`s, boards and moves handed to the migrated code are built with the core (`test_player_eval_{models,stats,network,game_store,book,move_review,engine,live_eval,missed_tactics,report_job}.py`, `ui/test_player_eval_{reports,page,new_report}.py`, `analysis/test_engine.py`, `analysis/test_eco_and_sources.py`, `ui/test_analysis_page.py`); the engine stubs (`HashEngine`, `StubEngine`, `TableEngine`, `PassEngine`) keep python-chess boards, as the engine Protocols do until 10 (one helper, `_white` in `test_player_eval_live_eval.py`, hands its stub `chess.Board(board.fen())`); no assertion changed. +3 tests (`test_native_codec.py`), +3 Rust tests. pytest 5,187 passed, 165 skipped (`fec58f7`'s 5,184 + 3); `-m slow` 325 passed; the four cargo checks, stubtest, ruff, mypy clean; `generate_chess_golden.py --check` up to date, `test_golden_app.py` and the report view's golden structure unchanged; smoke launch clean. **For later cards**: 09 removes B9/B14/B15 and B8's new sites (the tree turns native, `chess.pgn` goes from the chess.com adapter); 10 removes B13 (`search_position`, `Searcher.search`, the engine Protocols' python-chess boards, `chess.engine` in `engine_pass.py`, `lines.py`, `generate.py`) and must keep sending `position fen <root> moves …` with the stack (the fake-UCI log of this card's scripts checks it). |
| 08 | done | 05c7a2f | **Fathom vendored and probing; B11 removed** (§8.8 has the design as built, §9.3, §10.12). Fathom `c9c6fef` (https://github.com/jdart1/Fathom) copied unchanged into `rust/core/vendor/fathom/` (`LICENSE`, `src/tbprobe.c`, `tbchess.c`, `tbprobe.h`, `tbconfig.h`; `VENDORED.md` with URL, commit and SHA-256 of each file, checked by `tests/test_about.py`); licence check: all MIT, no GPL. **User decisions (2026-11-19)**: (1) Fathom's `stdendian.h` is marked public domain, not MIT: not vendored, `rust/core/fathom/stdendian.h` written instead (byte order and swaps; big-endian refused); (2) damaged tables: **hash on first use**, i.e. before any probe the service checks every table it may read (the dependency closure) against the bundled manifest, size and SHA-256, each file hashed once per run; a mismatch or a table not in the manifest is `MISSING_TABLES` and Fathom never opens it (SPEC §12.3/§12.13 updated: "tables found otherwise are not hashed" is gone). Build: `rust/core/build.rs` with `cc` 1.11.2 (build-only; `find-msvc-tools`, `shlex`; `NOT_LINKED`; `cargo deny` passes), `-std=gnu11 -w` / MSVC `/std:c11 /experimental:c11atomics /w`, asserts on, `TB_NO_HELPER_API`; Linux verified, macOS/Windows written only (card 16). Rust: `src/fathom.rs` the only `unsafe` (crate `forbid` → `deny`, one module `allow`, a SAFETY comment per call), one process-wide mutex around every Fathom call, index rebuilt per directory/generation and freed at the last close; `src/syzygy.rs` names (python-chess's `calc_key`, `all_dependencies`, `is_tablename`, matched by observation on every material ≤ 7 pieces and every string ≤ 7 characters), probes and the DTZ derivation from `tb_probe_root`; bindings `rust/py/src/syzygy.rs` (`Tablebase`, GIL released, `TableError`); facade `chesscore.syzygy` (python-chess's names plus `probe_root`). **A Fathom quirk found and avoided**: `tb_init("")` frees the tables but leaves dangling hash entries; a probe after it segfaulted (a facade test caught it), so a `Tables` without a usable directory never calls Fathom (it answers bare kings itself) and every probe after a free first rebuilds the index. **Service** (`tablebase/service.py`, no `chess` import): one `probe_root` per `classify_moves` (invariant 6), `MoveEval` from Fathom's per-move DTZ (identical by construction, §8.8), a panic → `MISSING_TABLES`; `supports()`/`tables` stay name-based; `TablebaseStore.open_service` passes its manifest. **Unchanged, shown by**: `test_golden_syzygy.py` now runs for chesscore (74 tests, the skips gone) and passes; `test_golden_app.py` unchanged and passing; a 56,084-position raw differential (20,000 random valid ≤ 5-piece positions incl. 382 with en passant and 23 cursed/blessed, the fixtures, pool positions and their children) byte-identical to python-chess; a 38,387-record service dump (every ≤ 5-piece pool position in four orientations, clocks 0/37/63/90/99, children) byte-identical; `rated_endgame_demo.py --auto --count 6 --seed 7` with Stockfish 17.1, Maia-3 and `data/syzygy`: the same six positions and rating path (1000 → 1594?) before and after. **Raw-value differences**: none on valid positions; invalid positions now raise `MissingTableError` where python-chess returned arbitrary values (examples in §8.8; the service never probes them, the golden tests skip them). **Visible changes**: the About dialog lists Fathom (licence credit, required); a Syzygy folder whose path contains `:` (`;` on Windows) gives `MISSING_TABLES` (Fathom splits on it; Stockfish cannot use such a folder either); a damaged table is now `MISSING_TABLES` with Stockfish judging, where it used to end the attempt as `CRASHED` (what SPEC §12.13 already promised). **Numbers** (§10.12): `classify_moves` 10.8 ms → 121 µs, the judge's exact check 11.0 ms → 203 µs, raw WDL 49 → 0.6 µs, `result`/raw DTZ 1.4–1.7×; first-use hashing 0.89 s for every ≤ 5-piece pool position. Tests: new `tests/chesscore/test_syzygy.py` (8), `tests/tablebase/test_tablebase_files.py` (5), `rust/core/tests/syzygy.rs` (5) and 7 unit tests; `tests/test_about.py` + 1 test, `NOT_LINKED` += 3, the credits list extended by the Fathom row (mechanical). pytest 5,275 passed, 91 skipped (pgn, 09). **For card 16**: build Fathom on macOS and Windows (MSVC 2022 17.5+ for C11 atomics); Windows opens tables with `CreateFileA`, so a non-ASCII folder needs a UTF-8 process code page (the packaged app's manifest); ship `THIRD_PARTY_NOTICES.md` (Fathom's MIT notice) with the binaries, which the PyInstaller build does not do today. **For card 10**: nothing; the tablebase no longer touches python-chess. |
| 09a | done | 06833ed | **The PGN layer, not wired in** (§12 has the design as built, the deviations and what 09b needs; §10.3 the timings). The coordinator split card 09 like card 05: 09a builds and proves, 09b moves the app (§4.1). **Rust** `rust/core/src/pgn.rs`: a line-based streaming reader (`read_game`, `read_games` for many games, `mainline`, `comment_clock`, `tree_sans_numbered`) written from the PGN standard plus behaviour observed from python-chess 1.11.2 by black-box probes and differential fuzzing (never its code): the layout of lines and phases, the tokens (move-number digits are no token; a greedy SAN pattern), the recovery (a position stack and a node stack that part after an error in a variation, which is what the pinned `invalid san: '*'` comes from), comments and starting comments, NAGs, results, the `FEN` header (a clock only Python's `int()` reads is decided by Python, §12.3). No recursion on the input (explicit stacks, an arena of positions), no panic, `unsafe` none. **Bindings** `rust/py/src/pgn.rs`: `pgn_read_game` (one game per call, GIL released, a flat record: headers, root as the 14 integers, parent indices, packed moves, comments, starting comments, NAGs, errors), `pgn_read_mainlines` (every complete game of a text per call: headers, root, main line, clocks, errors), `pgn_tree_sans` (SAN, fullmove number and side to move of a whole tree, for the writer); `Board.push_many`. **Facade** `chesscore/pgn.py`: `read_game` / `read_headers` read their stream line by line (any stream, the offsets exact, the first line's byte-order marks dropped) and build the tree from the record without further native calls; `Game`, `GameNode`, `ChildNode`, `Headers` (roster first), `StringExporter` (python-chess's text byte for byte: wrapping, numbers, comments, NAGs, variations, the right-stripped end), the comment commands (`clock`, `set_clock`, `arrows`, `set_arrows`), `Arrow`, the bulk `read_mainlines` / `MainlineGame`; every walk iterative. **Variant hook** for 09b: `Headers.is_supported_variant()` (python-chess's names for standard chess and Chess960, ignoring case; Chess960 read as standard chess, as python-chess's standard board read it) and `read_game(stream, Game=…)` (§12.7). **Golden tests**: the 91 PGN/`Arrow` tests that skipped for chesscore now run and pass (182 with python-chess's); one mechanical edit in `tests/chesscore/conftest.py`: `Implementation(…, arrows="pgn")`, the `chess_svg` fixture takes `Arrow` from the facade's `pgn` module, `ADDED_BY` names 09a. **Evidence**: `rust/core/tests/pgn.rs` (every `pgn.json` text read natively: headers, errors with their messages, root, every node in preorder with SAN, comment, NAGs, clock; `read_headers` offsets; a prefix ending at a line gives the whole text's game; seeded garbage; truncation; 100,000-deep nesting both ways; the FEN refusals), `tests/chesscore/test_pgn.py` (20); throw-away differential fuzzers outside the repo: comment commands 18,000 random cases equal; 9,000 fuzzed texts (mutated fixture, opening and Lichess PGN, and token soup) equal in headers, errors, root, every node, exporter text, `str(game)` and `read_headers` offsets except the deviation classes of §12.4; 30,000 real games of the 2026-10 Lichess month byte-identical (headers, errors, `str`, exporter, offsets); the bulk path equal to python-chess on 10,000 of them. **Deviations** (§12.4, library level, none pinned): (1) unbalanced variations, where python-chess raised `IndexError` from `read_game` (667 of the 9,000 fuzzed texts), are a recorded `ValueError` and the rest of the game is skipped; (2) a move illegal at its node (only after an error in a variation) gets the core's SAN and push, where python-chess recoloured the piece, wrote other SAN or raised `AssertionError` (25 of 9,000; none in the real games); (3) variants python-chess played on variant boards are `unsupported variant` (the app refuses them first everywhere); (4) §2's FEN counters above 2^64 − 1 are the core's refusal, recorded. **Numbers** (§10.3): reading the 142 opening games 49.7 → 3.2 ms, the analysis board's load pattern 52.1 → 4.6 ms, one write 2.29 → 0.23 ms, 10,000 Lichess games 816 → 9,665 games/s as trees and 19,400 games/s on the bulk path. No new crate. pytest +20 facade tests and +91 golden tests run (no skip left); the four cargo checks (+6 Rust tests), stubtest, ruff, mypy clean; `generate_chess_golden.py --check` up to date, `test_golden_app.py` unchanged; smoke launch clean. **For 09b**: §12.9. |
| 09b | done | 3828017 | **The analysis board, setbuild, chess.com and `build_eco.py` on `chesscore.pgn`; B1, B8, B9, B14, B15 removed** (§9.3, §12.9, §10.3). `analysis/tree.py` (python-chess's `_Headers`, `AnalysisGame`'s python-chess base and `read_game`'s visitor gone: `AnalysisHeaders.is_supported_variant` = `is_standard(…)` or the reader's own names, `read_game(stream, Game=AnalysisGame)`, §12.7), `files.py`, `sources.py` (`line_game` and the three `from_*` on native input, no conversion), `engine.py` (`quick_pass_boards` takes `node.board()`; `SearchResult`/`Line` native), `ui/analysis/page.py` (`_native_board` gone: `tree.board(path)` everywhere, its real clocks, which nothing reads), `move_text.py`, `engine_box.py`, `setbuild/pgn.py` (`read_mainlines`; the variant check before the errors, as the brief asked), `player_eval/adapters/chesscom.py` (`read_mainlines`: errors, headers, moves, clocks), `scripts/build_eco.py`. **Kept as is: `scripts/endgame_pool/pgn.py`** (it never imported python-chess): its splitter must drop the cut last game of a byte prefix (the pinned months are prefixes) and its clock rule differs, both allowed to stay (§12.9); its workers parse each game's movetext in parallel, which the main process's `read_mainlines` would serialise; mining is 5,300 games/s (card 01: 1,340), its per-move cost is the entry-point replay. **Card-10 sites added (B17):** `analysis/engine.py` `LiveSearch._search` (native board → `chess.Board` with its stack for `chess.engine`'s `analysis`) and `_follow` (the PV back native); the `AnalysisEngine` Protocol and the tests' stub engines keep python-chess boards. **Found and fixed in 09a's reader:** a header value holding a carriage return (`[Foo "a\rb"]`) was a tag pair; python-chess drops such a line (§12.2; Rust unit test, `tests/chesscore/test_pgn.py`; header fuzz 60,000 lines and 9,000 whole texts with `\r` sprinkled in, all equal after the fix, 960 of 3,000 differed before). **New facade call:** `pgn.tree_sans(game)` (every move's SAN, number and side in one native call; `StringExporter` uses the same walk), so the move list costs one call, not a replay per node. **Move list without recursion**: `_Builder._line` is a generator, driven from an explicit stack; links name a move by its number in the text (`n:17`), `MoveText` keeps the nodes and computes the path on a click, so the HTML no longer grows with depth × nodes (a 10,000-deep nest has 100 M path indices). **Deep nesting** (`deep_nest(2500)`: 10,011 plies deep, 20,022 nodes, Python's default recursion limit) opened through the page in 0.5 s, every step, edit, undo/redo, copy and autosave ≤ 1.2 s, 247 MiB peak; on `06833ed` it raised `RecursionError`. **Unchanged, shown by** (throw-away scripts outside the repo, before = `06833ed` from a scratch copy with the same compiled module): 606 texts (the golden app texts, every opening game and file, `games.pgn`, the Lichess sample, the chess.com fixture and 300 corpus games) through `list_games`/`load_game`, `AnalysisTree.pgn()` after 17 edits, undos and redos each, "Copy PGN from here", every node's FEN, the move list's HTML (links normalised), the engine box's SAN, `quick_pass_boards`, `fen_game`, `looks_like_pgn`: byte-identical; the three `from_*` sources (461 games: 120 puzzle lines, 40 endgames, 300 downloaded games), `.autosave.pgn`/`.json` round trips, the chess.com adapter on 4,513 archive games (fixture, 1,500 corpus games, mutated ones) and its `.wpgames`, `build_eco.table` on 757 source rows in the tables' format (716 keys) and its refusal of a bad row; `wpset from-pgn scripts/openings/*.pgn` with a kept set id: the same `.wpset` bytes and stderr; `build_default_openings.py --check`, `build_endgame_pool.py --check`, `generate_chess_golden.py --check` up to date, `test_golden_app.py` unchanged and passing. **Differences found:** class 1 of §12.4 only (the §2 exception: 5 of 1,500 fuzzed analysis texts, 3 chess.com games, the wpset traceback); class 2 in the analysis board (approved 2026-11-20, §2; its texts read back without crash or loop); wpset's reason for skipping a non-standard `Variant` is now always `only standard chess is supported` (approved 2026-11-20, §2) (before: `PGN error: unsupported variant: X` for a name python-chess did not know, e.g. `[Variant " Standard "]`, and `no FEN header` or a `PGN error` judged by the variant's own rules for Chess960 and the variants python-chess played), skipped either way; python-chess's log line per PGN error (with an object address) no longer reaches stderr or `trainer.log` (§12.4, point 6). **Renders**: 63 states of the analysis page (move list with inline and row variations, comments, NAGs, clocks, arrows and highlights, set-up positions, the dropped-moves note, an opening name, a long game scrolled, the engine box with a stub engine, the bar, the best-move arrow, a mate message, flipped): pixel-identical. **Numbers** (§10.3): `setbuild.read_pgn` 76.6 → 6.2 ms, the analysis board's load 70.6 → 7.2 ms, `AnalysisTree.pgn()` 2.58 → 0.26 ms, the move list of a 109-ply game 44 → 0.4 ms, an edit + undo + redo 5.5 → 0.84 ms, chess.com parsing 1,500 games 2,376 → 143 ms. **Tests** (mechanical): python-chess trees, boards and moves handed to the migrated code built with the facade (`tests/analysis/test_{tree,files,engine,eco_and_sources}.py`, `tests/ui/test_analysis_page.py`, `tests/setbuild/test_pgn.py`: `read_mainlines` for `puzzle_from_game`'s new input type); the live-search stubs keep python-chess boards (card 10); `tree_of`'s parameter renamed (it shadowed the module). New: 6 facade tests (`\r` in a header value, `tree_sans`), 1 analysis test pinning the two broken-PGN classes, Rust unit asserts. pytest 5,393 passed, 0 skipped (`06833ed`: 5,386; +7 tests); `-m slow` 325 passed; the four cargo checks, stubtest, ruff, mypy clean; smoke launch clean. **For card 10**: B17 and the B13 sites; the live search's stubs. **For card 11**: python-chess is left in `src/` only in `_chess_bridge.py`, the card-10 engine modules and B17 (AST scan). |
| 10a | done | bb9d091 | **The UCI client and the engine transcripts, not wired in** (§13; the coordinator split card 10 like 05 and 09). **Invariant 8 fixed**: `tests/player_eval/test_player_eval_engine.py::test_real_stockfish_smoke` ran the real Stockfish whenever it was on `PATH`; a run with tripwire executables named `stockfish` and `maia3-uci` first on `PATH` (logging `PYTEST_CURRENT_TEST`) found three more tests reaching real engines through the app: `tests/test_app.py::test_the_endgame_page_names_a_missing_engine_and_opens_the_engines_tab` (the Engines tab's checks, Stockfish and Maia-3), `test_a_page_built_after_a_rescan_gets_the_new_piece_sets` and `test_a_setting_naming_the_removed_mpchess_set_starts_with_the_default` (the analysis page's engine), timing-dependent. Fixed by an opt-in marker `real_engines` (deselected in `addopts` like `slow`; `pytest -m real_engines`, CLAUDE.md) on the smoke test (assertions unchanged) and an autouse fixture in `tests/conftest.py` that makes `shutil.which` find no `stockfish`/`maia3-uci` outside pytest's temporary folder unless the test is marked (the app tests keep running, as on a computer without engines; `tests/engines/test_no_real_engines.py`); rerun with the tripwire: no hit. **Transcripts** (§13.6): `fake_uci.py` gains `FAKE_UCI_TRANSCRIPT`/`--transcript` and the mode words `hold`, `lines`, `varied` (default behaviour unchanged); `tests/engines/uci_transcripts.py` (11 scenarios through the app's wrappers, a POSIX launcher and an unverified Windows `.cmd`), fixtures `tests/engines/transcripts/*.txt` (753 lines), generator `scripts/generate_engine_transcripts.py [--check]` (temporary, card 11 deletes it), `tests/engines/test_engine_transcripts.py`; deterministic (three `--check` runs). **Client** `src/chess_trainer/chesscore/engine.py` (§13.2–§13.5) with `tests/chesscore/test_engine.py`, `test_engine_misbehaving.py` (scripted fake `tests/engines/scripted_uci.py`) and `test_engine_differential.py` (real Stockfish 17.1 output recorded once by hand, `tests/engines/data/stockfish_17_1.json`, plus synthetic edge cases: python-chess's and our parsed values and commands equal); `tests/test_package.py`: the client is a core module and no app module imports it yet. No Rust change, no new dependency, no SPEC change (SPEC names no engine module; the doc mentions for 10b are in §7 and §13.8). **Cost**: building the `position` command from a native board, 24.7 µs for 80 plies, against 231 µs for B13's conversion of the same board (§13.8). **Checks**: pytest 5,503 passed, 327 deselected (325 `slow`, 2 `real_engines`; `3828017`: 5,393 + 111 new − the gated smoke test: library 60, misbehaving 19, differential 14, transcripts 13, gating 3, package rules 2); the same suite with the tripwire on `PATH`: no hit; ruff check and format, mypy (422 files), stubtest, the four cargo checks clean; `generate_chess_golden.py --check` and `generate_engine_transcripts.py --check` up to date; smoke launch clean. `pytest -m slow` not run (no save file, merge or event-log change); `pytest -m real_engines` not run (it starts the real Stockfish: the user's manual run). |
| 10b | done | 7c9d6ce | **Every engine user on the core's UCI client; B12, B13, B17 removed** (§9.3, §13.8 as built). `engines/process.py` (`start`, `popen_uci` on `chesscore.engine.popen_uci` inside `spawning()`, `on_spawned=restore`, the frozen-build `child_environment` unchanged; `EngineProcess.call` and the asyncio plumbing gone, `close` = `quit(timeout=CLOSE_TIMEOUT_S)`), `maia.py`, `stockfish.py`, `player_eval/engine_pass.py`, `missed_tactics/lines.py`, `generate.py`, `analysis/engine.py` (Protocols on `chesscore.Board`, boards to the engine as they are, moves back native), `scripts/endgame_pool/label.py`; `live_eval.py` and `ui/analysis/engine_box.py` needed nothing. An AST scan finds `import chess` in `src/` only in `_chess_bridge.py`, which no file calls any more (its own test aside). **Client changes** (§13.3, each with a test proven to fail without it): an exit reaches waiters only after the stderr reader has ended (bounded), so Maia-3's `not_cached` check and a crash's last stderr line no longer race the exit; a write that fails on a dead process waits briefly so the error names the exit code; `configure` on an ended engine raises even with nothing to send (as chess.engine, observed); a command's `timeout` is one deadline for the whole command and `analysis` takes one for what precedes the search (the bounds `EngineProcess.call` gave: Maia's `go` within `GO_TIMEOUT_S`, the judge's check within `CHECK_TIMEOUT_S`). **Transcripts**: `tests/engines/test_engine_transcripts.py` passes unchanged and `generate_engine_transcripts.py --check` is up to date with no fixture rewritten. **Errors** (§13.5, as mapped): same `EngineProblem` kinds and texts; the tests for crashes, timeouts, a missing executable, the options check and Maia's checkpoint line pass unchanged. **Cleanup**: `tests/conftest.py`'s `no_engine_left_running` wraps `UciEngine.popen`, keeps each engine's connection only (so an engine nobody holds can still be collected) and fails a test that leaves a process or a reader thread; new `tests/engines/test_engine_cleanup.py` (live search closed mid-search, engine pass cancelled, Python quitting mid-search with an engine deaf to its input); by hand with `ps` and the real engines: analysis board closed, endgame session closed during a spare's start, report cancelled with four Stockfish processes, process exit mid-search: nothing left (§10.13). **`scripts/endgame_pool/maia_worker.py`: option (a) impossible, file unchanged; the user decides for card 11** (§13.8: exempt it in the guard with its reason, move it out of the repo, or one of two variants that drop the import but either still call python-chess's API on Maia-3's board or change ~half the policy probabilities in the last bit). **Stockfish sample**: provenance note in `tests/engines/data/stockfish_17_1.json` (`provenance`) and §13.7, §6.3. **Numbers** (§10.13): fresh stub-engine report 36.1 → 6.95 s (07c: 28.5 s before B13); with fixed-answer stubs the app's own cost: engine pass over 1,000 games 10.32 → 0.91 s, quick pass 1.81 → 0.034 s, live evaluation 2.18 → 0.22 s, live search 0.73 → 0.23 s; against an engine process (the fake) 10.52 → 6.42 s for 100 games. Outputs byte-identical with stubs (reports, analysis rows, puzzles, live evaluation, quick pass, live search, 13,198 engine commands) and with the real Stockfish (07c's 20-game depth-10 report: report, 1,434 rows, 6 puzzles and `.wpset`; 20.31 → 18.86 s); the rated-endgame demo: same six positions and rating path (33 → 39 moves, two-thread Stockfish). **Docs**: `docs/endgames/DESIGN.md` §5.1/§5.4 and `docs/player_eval/DESIGN.md` (§7 rows done), module docstrings; no SPEC change (SPEC names no engine module). **Tests** (mechanical): the stubs in `tests/player_eval/test_player_eval_{engine,live_eval,report_job,missed_tactics}.py`, `tests/ui/test_player_eval_{new_report,page}.py`, `tests/ui/test_analysis_page.py`, `tests/analysis/test_engine.py` take native boards and return core moves and `chesscore.engine` scores (every python-chess name in those files became the core's); `tests/engines/test_process_environment.py` patches `UciEngine.popen` and checks `restore` is handed over as `on_spawned` (for `start` and `popen_uci`); `test_package.py::test_no_app_module_uses_the_uci_client_yet` removed; no assertion weakened. **Checks**: pytest 5,511 passed, 327 deselected (5,503 + 8 new + 1 parametrised case − 1 removed); `pytest -m real_engines` 2 passed (by hand); ruff check and format, mypy (423 files), stubtest, the four cargo checks clean (no Rust change); `generate_chess_golden.py --check` and `generate_engine_transcripts.py --check` up to date; smoke launch clean. `pytest -m slow` not run (no save-file, merge, event-log or set-cache change). **For card 11**: python-chess left in `src/_chess_bridge.py`; `scripts/generate_chess_golden.py`, `scripts/spikes/` (delete), `scripts/endgame_pool/maia_worker.py` (the user's decision); `tests/chesscore/test_bridge.py`, `test_engine_differential.py` (delete), `tests/engines/fake_uci.py` (legal moves, EPD, FEN replay for the fake's answers: the facade can replace it, the transcripts then prove it), `tests/test_about.py`; `about.py`'s python-chess row; mentions in `chesscore/*` docstrings (what the facade mirrors) and the §7 rows marked 11. |
| 11 | done | 75c61a7 | **python-chess is gone from the repo** except the one exemption the user decided (`scripts/endgame_pool/maia_worker.py`, §2); §5.1's AST count is src 0, tests 0, scripts 1. **Deleted:** `src/chess_trainer/_chess_bridge.py` with `tests/chesscore/test_bridge.py` (267 cases that only exercised the bridge's interop with python-chess; `chess_trainer._chess_bridge` left `CORE_PACKAGES`), `scripts/generate_chess_golden.py`, `scripts/generate_engine_transcripts.py`, `scripts/spikes/` (17 files, 13 of them importing python-chess; results stay in `docs/endgames/spike.md`, which now says so) and the ruff/mypy excludes for it. **Kept, rewritten:** `tests/chesscore/test_engine_differential.py` compares `chesscore.engine` with a recording of `chess.engine`'s values (`tests/engines/data/python_chess_engine_1_11_2.json`, made once on `7c9d6ce` by a throw-away script; same comparisons, plus a check that the recording matches the test's inputs; the off-by-one-node parser still fails three tests; §13.7); `tests/engines/fake_uci.py` answers from `chesscore.Board` (the 11 transcript tests pass unchanged, and they hold the fake's own output; §13.6); `tests/chesscore/conftest.py` lost the python-chess `Implementation` (792 default and 12 slow parametrized cases gone; every library-level golden test runs for `chesscore`; **no fixture byte changed**, they are frozen, §5.6); `tests/test_about.py` and `tests/test_app.py` check platformdirs' credit where they checked python-chess's (version from the package itself, licence, the dialog's text). No leftover python-chess constants were found (§4.1). **Dependencies:** `chess>=1.11` out of `pyproject.toml`, the row out of `about.LIBRARIES` and `THIRD_PARTY_NOTICES.md`; `requirements-build.txt` re-pinned: only `chess==1.11.2` left it. mypy: a `chess`/`chess.*` override (`ignore_missing_imports`) for the exempt worker, since no project environment has python-chess. **Guard** (`tests/test_package.py`): `test_nothing_imports_python_chess` (AST, exact module name, `import_module`/`__import__` with a literal name too; src, tests, scripts, root `*.py`, `packaging/*.spec`; fails on any other importer and when the exempt file stops importing it; proven both ways) and `test_the_python_chess_import_check` (§5.1). **Docs**, wording only: SPEC §1, §3.5 (squares, piece types, clean castling, when the en passant square is stored, the 17 validity flags with their values as `status()` implements them), §3.6, §12.6, §15.1 (the §3.9 vectors and every format unchanged); CLAUDE.md (intro, the code-style rule, a Testing rule on the frozen recordings, the generator command and the bridge's layout line gone); README; `docs/endgames/DESIGN.md` §4.3; here §2 (the exemption), §5.1, §5.6, §6.3, §7 (every card-11 row done), §8.1, §9.3 (the table closed), §13.6, §13.7. **Proof** in a fresh venv without python-chess (`import chess` fails; `pip install -e ".[dev]"` 15 s): pytest 4,454 passed, 315 deselected (5,511 − 792 − 267 − 1 bridge Qt check + 3 new); `-m slow` 313 passed (325 − 12); cargo fmt, clippy, test, deny clean; stubtest, ruff, ruff format, mypy (419 files) clean; `wpset --help`; `wpset from-pgn` on `scripts/openings/*.pgn` (each file and all three) byte-identical, stderr too, to `7c9d6ce`'s; `build_default_openings.py`, `build_endgame_pool.py` (both profiles) and `build_tablebase_manifest.py` `--check` up to date; smoke launch clean; by hand, `pytest -m real_engines` 2 passed and `rated_endgame_demo.py --auto --count 6 --seed 7` (Stockfish 17.1, the user's Maia-3, `data/syzygy`) gave 10b's six positions and rating path (1000 → 1594?). In `.venv`: `pip uninstall -y chess` (reversible: `pip install chess==1.11.2`, which nothing needs now), then pytest 4,454 passed, 315 deselected there too. **Licence sweep:** the fresh venv's packages hold no GPL-family code but fpdf2 (LGPL-3.0, stays), PySide6/shiboken6 (LGPL option) and pathspec (MPL-2.0, mypy's, never shipped); `cargo deny` licences ok; bundled assets unchanged (§6.3); the Stockfish sample is engine output with its provenance; Stockfish and Maia-3 are never bundled. **Found, not fixed** (fails on `7c9d6ce` too: 12 of 60 runs with the old fake, 6 of 60 with the new one): `tests/engines/test_status.py::test_a_valid_maia` is flaky, because `MaiaProcessLauncher.start` reads `started.stderr` as soon as `ping` returns, racing the stderr reader thread for the `loading Maia3 checkpoint` line (real Maia-3 writes it seconds before `readyok`); a follow-up. **For 12–16:** nothing imports python-chess, and the guard keeps it so; the golden fixtures, the engine transcripts and the `chess.engine` recording are frozen, changed only by hand with a reason (§5.6); the PyInstaller spec named no python-chess module (its `copy_metadata` loop over `about.LIBRARIES` no longer copies it), build not run (16). |
| 12 | done | 5d98a22 | **Docs only** (§14; nothing in `src/`, `tests/` or `scripts/` changed; scripts kept outside the repo with card 12's notes, commands in §14.1, the in-app quit timer in §B.4). **Baseline re-measured** on `75c61a7`, idle machine (§10.5, §14.2): within 1 % of card 01's (export 7.96 s, restore 6.57, merge lap 13.92); in the app the export on quit fills the 5 s wait and finishes 8.0 s after quitting began. **Where the time goes** (§14.3): reading a file is 2.8 s in every operation that reads one (JSON per line 0.86, field checks 1.02, `EventRecord`s 0.38, cross-checks and tallies 0.35; zstd, SHA-256 and ZIP 0.08); an export is build 2.87 + encode 2.17 + read-back 2.83, and encodes every line **twice** (1.28 s each); a backup is a whole export (7.93 s in the lap merge); SQLite (C) is 0.44 s of an export and 2.1–3.8 s of a restore or an all-new merge. About 60–65 % of each operation is Python bytecode or per-line calls into C (§14.4). Peak Python heap 219–491 MB. **Canonical JSON** (§14.5): every number in a field SPEC §16.5 defines is an integer; floats occur only inside `d`, settings and the openings document; serde_json/zmij differ from Python's `repr` on negative exponents and in [1e-5, 1e-4), turn big integers into floats, accept repeated keys. **Recommendation** (§14.7): the native events codec above plus §14.6's Python fixes: export ≈ 2.8 s (under the quit wait), restore ≈ 4.2, merge lap ≈ 6.8; §14.6 alone takes ≈ 27 % off an export (≈ 5.8 s, still over the wait) and 2–17 % off the rest. **For the user** (§14.8): the fast-path design leaves two acceptors of an event line (deliberately, against "leave one"); at the user's real scale (25k events) everything is already under 1 s, so card 13 matters for a year of heavy use. Native estimate measured with a throw-away Cargo project (typed parse of the year's 58 MB 0.18 s, encode 0.05 s, byte-identical). Also: §10.9's bare openings references now say "SPEC §14.x" (this file has a §14 now). Checks on the unchanged code: pytest 4,454 passed, 315 deselected; ruff, ruff format, mypy, the four cargo checks, the launch smoke check clean. |
| 13a | done | 8d23f7b | (`0ee95c2`, the user's README update, landed between 12 and 13a.) **§14.6's five Python fixes; no format, behaviour or SPEC change** (§14.9 has the shapes, the proof and every number). (1) `SaveFile.build` keeps the contents, tallies and digests it made in `SaveFile._encoded` (outside `__init__`, equality, `repr`); `encode` reuses them while the save holds the same objects (`_Encoded.made_from`); `export_to` releases the save before the read-back (else the export's heap peak grew 23 MB). (2) `canonical_json` uses one prebuilt `json.JSONEncoder` (not `c_make_encoder`). (3) `format.verify(path) -> Manifest` (new, exported from `savefile`) is the export's read-back: every check, the events kept only as `_EventView`s; `EventRecord`'s checks are now `_check_event(…)`, the event getters `_event_fields(…)`, shared by both read paths. (4) The cross-checks, tallies, *copied data*, the restore preview's `_sets` and `tombstones.Coverage` key ids by `UUID.int` (a slot: orders like `.bytes`, hashed in C), not `UUID` objects; deviation from §14.6's "bytes or hex keys", which are Python properties per access. `_check_records`, `_tallies` and `_compare_manifest` take event views; `tombstones.covered` still returns `(UUID, int)` identities. (5) `_copied_data` builds content tuples only for identities held here; `Coverage.empty` lets `covered` and `_merge` skip coverage; `restore._history` and `_sets` skip what cannot apply. **Tests**: two tests that faked a failed read-back by patching `fmt.read` patch `fmt.verify` (mechanical); nothing else changed. **Proof** against `5d98a22` (throw-away scripts with card 13a's notes): all 23,894 encodes of the default and slow suites byte-identical, so are the year's export and 22 backups; 43 restore, merge, undo and preview steps in both §10.5 directions plus tombstone and *copied data* scenarios: every table in log order, preview, result and tombstone identical; 1,569 corrupted and fuzzed files: the same outcome (class, rule, member, line, text) from `read`, `decode`, `read_manifest` and `verify`; no SQL changed. **Measured** (§10.5, §14.9; idle but for desktop apps, load 1.0–2.0): export 8.04 → 5.55 s (§14.6 ≈ 5.8), preview restore 4.05 → 3.29 (≈ 3.5), restore 6.60 → 5.77 (≈ 6.0), merge new 10.06 → 8.69 (≈ 9.1), merge lap 13.97 → 11.10 (≈ 11.6), each fix alone in §14.9; the export on quit ends at 5.64 s (8.36), **still after the 5 s wait**: that is 13b's. Heap peak: export 321 → 308 MB, lap preview 414 → 370, merge lap 491 → 478; the export's peak is now in `build_save` (the snapshot's rows live while the contents are encoded). **For 13b**: the plug points are in §14.9 (`_contents`' events entry; `_records(archive, EVENTS, …)` in `_read_save`; `_check_records`/`_compare_manifest` over any `_EventView` iterable; `_check_event` as the reference checks). **Checks**: pytest 4,454 passed, 315 deselected; `pytest -m slow` 313 passed; ruff, ruff format, mypy, stubtest, the four cargo checks (Rust unchanged) and the launch smoke check clean. `tests/engines/test_status.py::test_a_valid_maia` failed once while another pytest ran beside it (a fake engine's checkpoint line missed under load; passes alone 10 of 10 and in every other run): not save-file code, left as is. |
| 13b | done | 5239a2a | **The native events codec of §14.7; no format, behaviour or SPEC change** (§14.10 has the design as built, the proof and every number). `rust/core/src/wpsave.rs` (std only, no new crate): rule 3's framing over the member, a hand-written fast path for plain event lines (no white space, no `\`, `i64` integers without `-0`, the event keys once with `_event_fields`' and `_check_event`'s checks, at most 16 scalar unknown keys; a line with `d` or anything else is *pending*), `_check_records`' cross-checks and messages, the tallies, and canonical lines from typed fields (`d` spliced in as Python's `canonical_json({"d": d})[5:-2]`). Bindings `rust/py/src/wpsave.rs` (`decode_events`, `EventsTable` with `next_pending`/`add`/`check`/`ids`/`rows`, `encode_events`, `EventsError`, `EVENT_TYPES`), facade `chesscore/_wpsave.py`, wiring in `savefile/format.py`: `_read_events` (the pending lines read by `_parse` + `_event_from_json`, which word every per-line error), `_check_table`, `_event_records` (records built by `_prechecked_event`, without re-running `_check_event`), `_events_content` (parts of 8,192 events: memory at parity, the GIL never held long), and `encode` reading its own events member back instead of `_check_records`. **Removed**: `_check_records`, `_identity`, `_event_json`, the events' `_records` loop. **Kept by the user's decision**: the Python line reader for pending lines and messages, `EventRecord`'s checks for writers, `_tallies` for `SaveFile.build` (checked against the native tallies on every encode). **Deviations**: (1) §14.7 item 1's one call per member became framing in one call plus one resumption per pending line (101 for the year), so a member of broken lines costs nothing per line before the first fails; (2) `rows` takes the id and type objects to place, and parts (`start`, `stop`); (3) a panic in `encode_events` reads "cannot be written (NativePanicError: …)" ("cannot be read" everywhere else); (4) two unreachable edges differ: a hand-built `EventRecord` whose `correct` is not a bool or `None` is refused by `encode` (it used to write a line the read-back rejected), and `json`'s stack-overflow message names a stack size that depends on the call path. **Proof** against `8d23f7b`: every encode/decode/read/verify/read_manifest of the default suite (5,557 calls) and of `pytest -m slow` (57,776) identical but the 11 calls of the forced-panic test; 117.8 M corpus lines (every year line truncated at each byte and mutated about 45 ways, 1 M random events, 200 k random JSON), of which the fast path took 5.40 M, each the record Python reads; 20,000 cross-check cases and 20,000 encoder cases identical; 1,724 corrupted files identical; the year's and the laptop's exports and the vector saves byte-identical. The year: 299,980 of 300,080 lines on the fast path. **Measured** (paired with `8d23f7b`, same conditions, §10.5): export 5.79 → 2.95 s, preview restore 3.58 → 1.38, restore 6.13 → 4.07, merge new 9.31 → 7.53, merge lap 11.82 → 6.63; **export on quit done in 2.97 s, within the 5 s wait** (6.06 s and "left to finish" in 5 of 5 runs before); `format.read` of the year 2.57 → 0.61 s, `verify` 2.12 → 0.26 s. Memory: RSS growth and Python heap at parity or lower (export 320 → 321 MB / 308 → 303; preview restore 223 → 169 / 219 → 169; merge lap 504 → 493 / 478 → 470). UI (offscreen probe): the status bar repaints throughout the export on quit (widest gap 51 ms, 70–77 before); the Data tab during a merge 59 times a second, widest gap 103 ms (98–100 before), a Python GC pass in both trees. **Tests**: `rust/core/tests/wpsave.rs` (17: vectors, rules, messages, truncations, bit flips, 200 k random lines, 5 k random members, round trips), `tests/chesscore/test_wpsave.py` (10), `tests/savefile/test_native_events.py` (8: fast path against the Python reader on a 4,455-line corpus, encoder against `canonical_json`, parts, error order, the forced panic). **Checks**: pytest 4,472 passed, 315 deselected; `pytest -m slow` 313 passed; ruff, ruff format, mypy, stubtest, the four cargo checks and the launch smoke check clean. |
| 14 | done | 2d98504 | **The report view's 8 charts are SVG from our own Qt-free code, rendered with QtSvg; the PDF is unchanged** (§15 has the design as built, §10.14 the numbers). New package `player_eval/svg_charts/` (`fonts`, `canvas`, `plot`, `charts`; `CHARTS`/`iter_charts`/`render_charts` with the matplotlib module's signatures, returning SVG bytes), reproducing Matplotlib 3.11.2's defaults, tick locators and formatters (identical ticks and labels on 5,000 random linear and date ranges), `loc="best"`, tight layout and the 0.1 in crop. **Text** is the bundled DejaVu Sans 2.35 (Book, Bold; `resources/fonts/` with `LICENSE.md`, copied unmodified from Matplotlib 3.11.2's `mpl-data`, SHA-256 recorded), measured with fontTools and drawn as glyph outlines (`<use>` of one `<path>` per glyph), so measured and drawn text agree by construction and nothing registers a font (§15.2: the deviation from the brief's `QFontDatabase` suggestion, justified there). **View** (`report_view.py`): the worker draws each SVG and renders it to a `QImage` (`render_svg`, 860 px wide) off the GUI thread; the cache keeps SVG bytes; no matplotlib import. **Unchanged**: `charts.py` and `pdf.py` (the PDF still embeds matplotlib's PNGs; `charts.py`'s `_recolor`/`ChartStyle` path is now used only by its tests), the golden structure (`tests/ui/golden/` passes untouched). **Tests**: `test_player_eval_charts.py` ported to SVG assertions (hatch patterns and colour, whisker caps, background, dotted draws, log ticks, date labels, peak line dashes, labels, empty states) plus determinism (bytes equal across processes with another hash seed), light/dark styles, PAPER's two greys, font measurement and glyph placement, and Matplotlib's ticks recorded as fixed expectations; the old matplotlib tests kept unchanged as `test_player_eval_charts_matplotlib.py` until card 15 deletes `charts.py`; `test_player_eval_report_view_golden.py`: `_png` → `_svg`, the corner check through `render_svg`, `CHARTS` from `svg_charts`; `test_about.py`: the font credit and a check of the font files against `LICENSE.md`; `test_package.py`: `svg_charts` in `CORE_PACKAGES`, new `STARTUP_FREE_MODULES = ("chess_trainer.player_eval.svg_charts",)` (the list of top-level names cannot name an app module; fontTools stays in `STARTUP_FREE`). **Licences**: About credit "Font: DejaVu Sans" (`about.FONT_*`, `Bitstream-Vera AND LicenseRef-Arev-Fonts`), notices section "DejaVu Sans", fontTools row "(chart text; also with fpdf2 and Matplotlib)", Matplotlib row "(the PDF's report charts)"; `fonttools>=4.50` in `pyproject.toml` (imported directly; mypy override `fontTools.*`); `requirements-build.txt` not re-pinned (fontTools 4.68.0 already pinned, the resolved set unchanged; only uv's "via" comment would change). **Measured** (§10.14): all 8 charts 1.30 s → 0.047 s warm (1.68 → 0.28 s cold); the view's first chart 0.21 → 0.13 s, all charts 1.55 → 0.13 s (warm; cold 0.56 → 0.20 and 2.0 → 0.21); cache 466 → 252 KB per report; RSS after four reports 408 → 246 MB. **Checks**: see §15.7. **The user approved the before/after sheet** (§15.5). |
| 15 | done | 8f1fce0 | **The PDF embeds the report view's SVG charts as vectors; matplotlib, NumPy and their stack are gone** (§15.8 has the design as built, §10.7 the sizes, §10.15 the PDF timings, §6.1 the removal). **fpdf2 2.9.0's SVG support verified first** on all 16 chart cases of card 14's sheet on `PAPER` (`pdf.image(BytesIO(svg), w=190 mm)`, rasterised with `pdftoppm`, compared with QtSvg): user-space pattern tiles (the hatching), `<use>` + `matrix` per glyph, a `viewBox` not at 0, `pt` sizes and the scale, dashes, opacity and arcs all render, drawn inline in the page (no XObject, no image), no warnings; **no fallback needed**. **`pdf.py`**: `FONT_FILES` + `_font_files` on `resources/fonts` through `importlib.resources` (`Path(str(…))`: fpdf2 needs a path); `_svg_size` (root `viewBox`) replaces `_png_size` for the same keep-together arithmetic; `render_charts` from `svg_charts` on `PAPER`. **Fonts**: `DejaVuSans-Oblique.ttf`, `DejaVuSans-BoldOblique.ttf` from Matplotlib 3.11.2's `mpl-data` like card 14's two (DejaVu 2.35, unmodified), SHA-256 in `LICENSE.md`, notices list four files, `tests/test_about.py` checks four; the About credit's detail now "Regular, bold and italic, for the report charts and PDFs" (`about.font_detail`, a deviation: the old text named only the charts). **Layout unchanged**: same page counts (fixture 9, no-engine 4) and identical extracted text on every page; chart heights within 0.3 mm of the PNGs'. **The user approved the before/after page sheet** (every page of both PDFs, `card-15-pages/comparison.html` with card 15's notes). **Removed**: `player_eval/charts.py`, `tests/player_eval/test_player_eval_charts_matplotlib.py` (14 tests that introspected matplotlib artists, ported by card 14), `chess_trainer.player_eval.charts` in `CORE_PACKAGES` (one parametrised case fewer), `matplotlib` from `pyproject.toml`, and from `about.LIBRARIES` and the notices Matplotlib, NumPy, contourpy, Cycler, kiwisolver, packaging, pyparsing and python-dateutil (Pillow now "with fpdf2", fontTools "chart text; also with fpdf2", the DejaVu note rewritten). **Re-pin** (the CLAUDE.md command): exactly contourpy, cycler, kiwisolver, matplotlib, numpy, pyparsing, python-dateutil and tzdata leave, no version moves; `packaging` stays pinned only through PyInstaller and pyinstaller-hooks-contrib (no bundled library imports it at run time), so it moved to `LEFT_OUT` with the build tools and `tzdata` left `LEFT_OUT`. **Guard**: `tests/test_package.py` generalises the python-chess check (`_imports_module`, `_importers`) and forbids `matplotlib` and `numpy` everywhere in src, tests, scripts and the build files (`REMOVED_LIBRARIES`, no exemption) with its own check test; `STARTUP_FREE` = `("fpdf", "fontTools", "miniaudio")` (the two removed names dropped), `STARTUP_FREE_MODULES` unchanged. **Tests** (mechanical): `test_player_eval_pdf.py` imports `render_charts` from `svg_charts`; `test_given_charts_are_used` keeps its size check and adds: no raster image, tiling patterns with charts, neither without (HEAD's PDF has 8 images); the PDF-button tests unchanged. **Measured**: PDF 458 → 213 KB (fixture), 292 → 132 KB (no-engine); build 1.60 → 0.83 s warm (fixture); installed (fresh `.[dev]` venv) 544.3 → 431.3 MB (−113.0 MB); PyInstaller Linux build 283.4 → 216.8 MB (−66.6 MB; card 01 had 273.2 MB); the frozen app launches cleanly and a probe built from the same spec writes the fixture's PDF identical to a run from source but for `/CreationDate` and `/ID`. **Checks**: §15.9. **For card 16**: `packaging` leaves with PyInstaller unless Nuitka needs it; the PDF finds its fonts as real files (`resources/fonts` must ship as files); the PYZ held fontTools 1.7 MB, fpdf2 0.7 MB, PIL 0.6 MB. |
| 16 | done | 1785d63 | **Nuitka 4.3.5 builds the app and the wpset CLI; PyInstaller is gone** (§6.2 has the mapping from the specs, §10.6 and §10.7 the numbers, §6.3 Nuitka's licence). **Build**: `packaging/build.py` (`app`, `wpset`, both by default; Nuitka's work in `build/nuitka/`, the outputs in `dist/`; checked by mypy, scanned by the import guard). App: `--mode=app-dist`, the PySide6 plugin with its default Qt plugins plus `platforminputcontexts` (Linux) and without `printsupport`, `tls`, the plugins that cannot load from PySide6-Essentials (`qpdf`, `qtvirtualkeyboard`) and the Qt QML/Quick libraries only the latter pulled in (17 MB); no Qt translations; the package data as plain files (no stubs); `chess_trainer._chesscore`, `_cffi_backend`; zstandard's C backend only; the metadata of every `about.LIBRARIES` entry inside the executable; fpdf2 not compiled (`--nofollow-import-to=fpdf`, its files and `dist-info` copied, the modules its sources import found by an `ast` scan and built in); fontTools and Pillow as bytecode (measured: compiled they added 30 MB and doubled the build for a PDF no faster); `THIRD_PARTY_NOTICES.md` and `licenses/` (the GPL-3.0 and LGPL-3.0 texts from `packaging/licenses/`, Nuitka's runtime exception, Fathom's licence and the bundled libraries' licence files, chosen from Nuitka's compilation report: Nuitka keeps metadata inside the executable, so the `dist-info` licence files PyInstaller shipped are copied instead); Linux `install.sh`, `uninstall.sh` and the icon; Windows `.ico` (Pillow), version information and a manifest with a UTF-8 active code page (rewritten with `UpdateResourceW` after Nuitka; Nuitka has no option for it); macOS bundle id, version, category and `--macos-app-icon`, plus `NSRequiresAquaSystemAppearance` added and the bundle signed again ad hoc. wpset: `--mode=onefile` without PySide6, shiboken6 and miniaudio, in `dist/wpset/` with the notices next to it (it bundles no resources). **Nuitka's version and licence**: 4.3.5 supports Python 3.14 (2.8.10, the last Apache-2.0 release, only partially) and checks no upper PySide6 version (6.12.0 builds and runs); since 4.0 Nuitka is **AGPL-3.0-or-later with the Nuitka Runtime Library Exception**, not Apache-2.0 as this file planned: the compiled output may be conveyed under any terms (§6.3); accepted by the user (§2, 2026-11-21): the exception's text ships as `licenses/nuitka/LICENSE-RUNTIME.txt` and THIRD_PARTY_NOTICES.md names the runtime library at the pinned version (tested). **LGPL, verified in the Linux output**: the executable needs only libm, libpython and libc and defines no Qt symbol; Qt, PySide6 and shiboken6 are `.so` files in the folder, and a running app maps them from there (`/proc/PID/maps`); fpdf2 is 37 plain `.py` files in `fpdf/`, imported by `SourceFileLoader`; replacing `fpdf/output.py` in a built folder with a copy whose PDF header comment is changed changed the next PDF. How a user replaces either: SPEC §11. **Engines**: `engines/process.py` recognises a build by Nuitka's `__compiled__` (`standalone`, `python_runtime_dir`; `build_folder()`) and removes the folder from `PATH`, `LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH` and **`QML2_IMPORT_PATH`**, which Nuitka's Qt support sets on every OS (it also puts the folder first on `PATH` on Windows); Nuitka restores `PATH` and `PYTHONHOME` itself before the app runs and sets no `LD_LIBRARY_PATH` (rpaths), so the `LD_LIBRARY_PATH_ORIG` restore is gone; on Windows the DLL directory a Nuitka executable sets (`SetDllDirectoryW("")`) is still reset while an engine starts and set back to empty (`GetDllDirectoryW` cannot tell empty from unset). Checked by hand with Stockfish 17.1 (`/usr/games/stockfish`) and Maia-3 (as configured) from a probe built with the app's options: their `/proc/PID/environ` equals the launch environment (a user `LD_LIBRARY_PATH` kept) but for Maia-3's `OMP_NUM_THREADS` (SPEC §12.5) and shiboken6's `PYSIDE6_OPTION_PYTHON_ENUM` (set from source too); a plain `subprocess` in the same process gets `QML2_IMPORT_PATH`; the endgame page finds and validates both engines. **Found**: Nuitka finds included metadata by the distribution's name ignoring case only (`PySide6-Essentials` ≠ `PySide6_Essentials`), so the About dialog showed "version unknown" for Qt for Python: `about.LIBRARIES` now spells `PySide6_Essentials` as its metadata does (no visible change), with a test. **Native module**: `strip = "debuginfo"` replaces `debug = "line-tables-only"` in the release profile, 9.17 → 1.46 MB; panic messages keep file and line, backtraces the function names (§8.4, with the override for debugging). **Removed**: both specs, the `.gitignore` exception for them, and from the `build` extra `pyinstaller` (with `pyinstaller-hooks-contrib`, `altgraph`, `macholib`, `pefile`, `pywin32-ctypes`, `setuptools`, `packaging`); added `nuitka==4.3.5` (exact) and `patchelf` (Linux); the re-pin moved no other version. **Measured** (§10.6, §10.7): app folder 216.8 → 210.5 MB (tar.gz 86.3 → 76.4 MB), wpset 17.6 → 11.2 MB; start-up equal (0.41 s cold, 0.39 s warm, both builds); build 17 s → 154 s (app) and 10 → 29 s (wpset) on 12 cores without ccache; the PDF byte-identical to a source run but for date and id; wpset's output byte-identical. **Tests** (mechanical, the packaging tool's change): `test_process_environment.py` fakes `__compiled__` instead of `sys.frozen`/`sys._MEIPASS`; its three `LD_LIBRARY_PATH_ORIG` cases become the same cases without the PyInstaller variable (the build's entries removed, a variable of only the build's removed, a user's empty one kept), the Windows paths lose `_internal`, the DLL-directory case expects Nuitka's empty directory set back (was `None`), plus `QML2_IMPORT_PATH` and `build_folder()` tests; `test_about.py` `LEFT_OUT` = the build tools `nuitka`, `patchelf` (+ shiboken6, pycparser), and a test of the metadata spelling; `test_package.py` scans `packaging/*.py`; `test_linux_install.py`'s stand-in folder has no `_internal`; new: `tests/test_build.py` (`build.py`'s steps without Nuitka: replacing an earlier output, the licences shipped, fpdf2's imports limited to the standard library and dependencies, foreign packages never bundled, unpinned packages found) and in `test_about.py` the licence texts' checksums and the Nuitka notices row. **macOS and Windows are written, not verified** (SPEC §11, README, §8.9): neither Fathom's flags nor Nuitka has run there. **Licence texts** (the user's decision, §2): the GPL-3.0 and LGPL-3.0 texts LGPL-3.0 §4(b) asks for now ship in both outputs (PySide6's wheels carry no licence file, fpdf2's only the LGPL; the PyInstaller builds had neither). **Fixed after the user's first run** (`.venv/bin/python packaging/build.py` in their dev `.venv`): (a) `dist/wpset` was the PyInstaller build's one-file executable and making the folder there failed (`FileExistsError`): an earlier output of either kind (file, link or folder) is now removed at exactly that path (`_clear`), nothing else in `dist/` (their `dist/chess-puzzle-trainer` stayed untouched); (b) NumPy (145 modules) and defusedxml, stale in that venv, were bundled, because the `ast` scan of fpdf2's sources took every installed module fpdf2 can import (NumPy is an optional import of fpdf2). Now the computed includes are only the standard library's and the app's runtime dependencies' (the closure of its requirements, extras left out; an installed outsider is named in a note), every installed top-level package that only a non-dependency provides is passed to `--nofollow-import-to` (in a fresh venv: `nuitka` and `pip`), the build fails if Nuitka's report still holds a module of an installed distribution that is neither the app nor a dependency, and `build.py` warns when the environment has packages the pins do not name. `unittest.mock` stays included: `fpdf/sign.py` imports it at module level, so `import fpdf` loads it. **For later**: the GTK3 theme no longer needs a decision (Nuitka bundles no system libraries, §6.2); zstandard's C backend stays at 11 MB. **Closing summary of the refactor against card 01's baselines (§10)**. *Licensing*: python-chess (GPL-3.0) is gone from the app, the tests and the scripts (one dev-only worker inside Maia-3's own environment excepted, §2) and the chess logic is our own Rust core (MIT/Apache crates only, Fathom MIT, cargo-deny gated, clean-room); the GPL mpchess piece set and the matplotlib/NumPy stack are gone; the shipped copyleft code is LGPL only (Qt and PySide6 as shared libraries, fpdf2 as replaceable sources, the GPL-3.0 and LGPL-3.0 texts with them), Nuitka's runtime goes in under its exception, and the app's own Python code ships compiled to C. *Speed*: decoding all bundled sets 537 → 18.7 ms; `wpset from-pgn`'s reading of the 142 opening games 174 → 6.2 ms and the analysis board's load 60 → 7.2 ms; writing a game's PGN 2.3 → 0.26 ms; `.wpgames` 754/642 → 245/135 ms (dump/load, 06b); chess.com parsing 17× (1,500 games); a Syzygy move classification 10.8 ms → 121 µs; save files at year scale: export 7.99 → 2.95 s, restore 6.52 → 4.07 s, merge laptop → year 13.91 → 6.63 s, so the export on quit finishes within its 5 s wait; the report's charts 1.30 s → 47 ms, the PDF 458 → 213 KB; cold start 1.28 → 0.41 s (frozen; 0.38 s from source), warm 0.42 → 0.39 s. *Size*: the Linux build 273.2 MB (card 01) → 210.5 MB; the installed venv 544.3 → 431.3 MB (card 15). *Checks*: pytest 3,211 → 4,507 passed (card 16, §10.8), slow 301 → 313, plus 119 Rust tests, stubtest and the cargo checks; ruff, format and mypy strict clean throughout. |

### 4.3 How the status is kept

- Every card updates **its own row** in its staged change: status `done` (or `blocked` with the
  reason), commit `(this change)`, and notes later cards need (deviations, new adapters, numbers).
- The commit hash is unknown while the change is staged, so the **next** card replaces the
  previous row's `(this change)` with the short hash from `git log` in its own staged change.
- A card that adds or removes a temporary adapter also updates the adapter table (§9.3); a card
  that measures something updates the matching baseline (§10) with a before/after line.
- A fresh coordinator: the last `done` row, checked against `git log --oneline` (subjects are the
  card titles), names the next card; its brief comes from §4.1, the notes column and §9.
- A change outside the numbered cards gets its own row, named "after NN (not a card)", kept the
  same way; it never changes which card is next.

## 5. Inventory of python-chess use (a)

### 5.1 How it was taken, and the file counts

**Counts (verified): src 71, tests 81, scripts 24** — as planned. scripts' 24 are 11 maintained
scripts plus 13 throwaway measurement scripts in `scripts/spikes/endgames/` (excluded from ruff
and mypy, `docs/endgames/spike.md`). A plain `grep` finds 83 test files: `tests/test_package.py`
and `tests/ui/test_i18n_strings.py` hold `import chess` inside string literals; the AST count
below is the real one.

```bash
.venv/bin/python - <<'EOF'
import ast, pathlib
for tree in ("src", "tests", "scripts"):
    hits = [p for p in sorted(pathlib.Path(tree).rglob("*.py"))
            if any((isinstance(n, ast.Import) and any(a.name == "chess" or a.name.startswith("chess.") for a in n.names))
                   or (isinstance(n, ast.ImportFrom) and n.module and (n.module == "chess" or n.module.startswith("chess.")))
                   for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))))]
    print(tree, len(hits))
EOF
```

**After card 11** the same command prints `src 0`, `tests 0`, `scripts 1`: only
`scripts/endgame_pool/maia_worker.py`, the user's exemption of §2. From card 11 on,
`tests/test_package.py::test_nothing_imports_python_chess` enforces it on every run: the same AST
test by exact module name (`chess` or `chess.…`, so `chess_trainer` and `chesscore` never match;
relative imports name the importing package's own modules and are not counted) over `src`,
`tests`, `scripts`, the root's `*.py` and `packaging/*.spec`, plus `importlib.import_module(…)` /
`__import__(…)` calls whose name is a literal `chess…` string (or a relative name in such a
package). It fails on any other importer and on the exempt file once it stops importing
python-chess; `test_the_python_chess_import_check` pins what the detector counts.

The API inventory combines three sources:

1. **AST**: every `chess.X…` chain reachable from an import of `chess` (module-level names,
   constants, classes, `chess.pgn.read_game` …).
2. **Runtime trace**: the whole test suite (3,211 tests) run with a `sys.monitoring` plugin that
   records every python-chess function entered directly from repo code, with the calling file.
   This catches methods called on objects (`board.push`, `node.san()` …). It cannot see plain
   attributes, dataclass dunders (`Move.__eq__`/`__hash__`), or scripts no test runs; those come
   from (3).
3. **grep** of the scripts for the traced method names, and of every file for plain attributes
   (§5.3).

```python
# chess_trace.py — run: TRACE_REPO=$PWD/ TRACE_OUT=/tmp/trace.json PYTHONPATH=<dir of this file> \
#     .venv/bin/pytest -p chess_trace -q -p no:cacheprovider
import json, os, sys
from collections import defaultdict
import chess
CHESS_DIR, REPO, OUT = os.path.dirname(chess.__file__), os.environ["TRACE_REPO"], os.environ["TRACE_OUT"]
calls = defaultdict(set)
mon = sys.monitoring
mon.use_tool_id(3, "chesstrace")
def on_start(code, offset):
    if not code.co_filename.startswith(CHESS_DIR):
        return mon.DISABLE
    caller = sys._getframe(1).f_back          # frame 1 is the python-chess function itself
    if caller is not None and caller.f_code.co_filename.startswith(REPO) and "/.venv/" not in caller.f_code.co_filename:
        calls[f"{os.path.relpath(code.co_filename, CHESS_DIR)}:{code.co_qualname}"].add(
            os.path.relpath(caller.f_code.co_filename, REPO))
mon.register_callback(3, mon.events.PY_START, on_start)
mon.set_events(3, mon.events.PY_START)
def pytest_unconfigure(config):
    mon.set_events(3, 0)
    json.dump({k: sorted(v) for k, v in sorted(calls.items())}, open(OUT, "w", encoding="utf-8"), indent=1)
```

**Not used anywhere**: `chess.polyglot`, `chess.gaviota`, `chess.variant`, Chess960 (code
checks `board.chess960` is false and refuses otherwise), `chess.svg` drawing (only
`chess.svg.Arrow` as a data type, §5.2), `Board.lan`, `Board.outcome`, `Board.root`,
python-chess's PGN visitors other than `StringExporter`.

### 5.2 APIs by family, and the card that migrates them

Full tables in §A.1 (every API with its files split by src/tests/scripts and its cards) and §A.2
(every one of the 176 files with its card and the APIs it uses). In short:

| Family | What the app uses | Files (src/tests/scripts) | Cards |
|---|---|---|---|
| Core types and constants | `Board`, `Move` (`from_uci`, `null`, `uci`, `==`, hash, falsy null move), `Piece` (`from_symbol`, `symbol`, `piece_type`, `color`), `Color` (bool), `Square`/`PieceType`/`Bitboard` (int), `WHITE`/`BLACK`/`COLORS`, `PAWN`…`KING`/`PIECE_TYPES`, `A1`…`H8`, `SQUARES`, `FILE_NAMES`, `RANK_NAMES`, `STARTING_FEN`, `STATUS_VALID` and the `Status` flags, `InvalidMoveError`, `square`, `square_file`, `square_rank`, `square_name`, `parse_square`, `square_distance`, `piece_name`, `piece_symbol`, `flip_horizontal`, `__version__` (About test) | 70 / 81 / 23 | 06b, 07a, 07b, 09, 10, 11 |
| Board methods | construction (`Board()`, `Board(fen)`, `Board.empty()`, `copy(stack=False)`), moves (`push`, `pop`, `peek`, `push_uci`, `push_san`, `parse_uci`, `parse_san`, `is_legal`, `legal_moves` + `.count()`, `generate_legal_moves`, `generate_legal_captures(to_mask=…)`, `generate_legal_ep`), text (`fen`, `epd`, `board_fen`, `san`, `san_and_push`, `variation_san`), queries (`is_check`, `gives_check`, `is_capture`, `is_en_passant`, `is_castling`, `is_kingside_castling`, `has_kingside_castling_rights`, `has_queenside_castling_rights`, `piece_at`, `piece_type_at`, `color_at`, `king`, `pieces`, `piece_map`), end (`is_checkmate`, `is_stalemate`, `is_insufficient_material`, `is_repetition`, `is_game_over`), validity (`status`, `is_valid`, `clean_castling_rights`, `has_pseudo_legal_en_passant`, `has_legal_en_passant`), transforms (`mirror`, `transform`), editing (`set_piece_at`, `remove_piece_at`), `==`; scripts also `ply` (`build_eco.py`) and `unicode` (`rated_endgame_demo.py`) | 50 / 67 / 13 | 06b, 07a, 07b, 09, 10, 11 |
| Bitboards, `SquareSet` | `SquareSet(mask)` (ascending iteration, `len`), `BB_SQUARES`, `BB_EMPTY`, `BB_RANK_1`, `BB_RANK_8`, `BB_A1`, `BB_H1`, `popcount`, `scan_forward`, the board's bitboard fields (§5.3), `pieces_mask`, `attacks_mask`, `attacks` | 8 / 2 / 3 | 06b, 07a, 07b |
| Attack tables | `BB_KNIGHT_ATTACKS`, `BB_KING_ATTACKS`, `BB_PAWN_ATTACKS[color]`, and `BB_DIAG_ATTACKS` / `BB_RANK_ATTACKS` / `BB_FILE_ATTACKS` **only as `[square][0]`** (empty-board rays, `solving/premove.py`) | 2 / 0 / 0 | 06b, 07a |
| `chess.pgn` | `read_game`, `read_headers`, `Game()` / `Game.setup` / `Game.board` / `Game.accept`, `GameNode` (`add_variation`, `mainline`, `mainline_moves`, `is_mainline`, `promote_to_main`, `remove_variation`, `clock`, `set_clock`, `arrows`, `set_arrows`, `variations`, `comment`, `nags`, `parent`, `move`), `ChildNode.board`/`.san`, `Headers` mapping, `game.errors`, `StringExporter`, `str(game)` | 8 / 8 / 1 | 09 |
| `chess.engine` | `SimpleEngine.popen` (with our own `UciProtocol` subclass for the environment and stderr, `engines/process.py`) / `popen_uci` (scripts), `configure`, `options`, `id`, `analyse`, `analysis` (+ `stop`, iteration, `wait`), `quit`, `close`, `Limit`, `InfoDict`, `INFO_SCORE`, `INFO_PV`, `PovScore` (`pov`, `white`), `Cp`, `Mate` (`score`, `mate`), `Option`, `BestMove`, `EngineError`, `EngineTerminatedError`; our code also runs coroutines on `UciProtocol` directly (`engines/maia.py`, `stockfish.py`) | 7 / 10 / 5 | 10 |
| `chess.syzygy` | `Tablebase()`, `add_directory`, `probe_wdl`, `probe_dtz`, `close`, `calc_key`, `all_dependencies`, `is_tablename`, `MissingTableError` (caught as `KeyError`) | 1 / 0 / 0 | 08 |
| `chess.svg` | `Arrow(tail, head, color=…)` as the value type of `[%cal]`/`[%csl]` comment commands (`analysis/tree.py`) | 1 / 0 / 0 | 09 (not 11: it goes with the game tree) |
| Loggers | python-chess logs skipped PGN errors on `chess.pgn` and engine chatter on `chess.engine`; the app's log takes INFO and above from every logger (SPEC §4.1), so `trainer.log` holds those lines; `scripts/rated_endgame_demo.py` silences `chess.engine` | — | 09, 10 (log text is not a format; it may change) |

### 5.3 Plain attributes and dunders (not visible to the trace)

- `Board`: `turn`, `ep_square`, `castling_rights` (a bitboard of the rooks' squares),
  `halfmove_clock`, `fullmove_number`, `move_stack`, `occupied`, `occupied_co[color]`, `pawns`,
  `knights`, `bishops`, `rooks`, `queens`, `kings`, `promoted`, `chess960`; `==` (tests compare
  boards); exact type checks `type(board) is not chess.Board` (`setfile/position.py`,
  `setbuild/pgn.py`).
- `Move`: `from_square`, `to_square`, `promotion`, `drop`; `==` and `hash` (moves in sets, dict
  keys, `Counter`s: `openings/repertoire_practice.py`, `player_eval/book.py`,
  `openings/folders.py`); `bool` (the null move is falsy: `storage/events.py`).
- `Piece`: `piece_type`, `color`; `==` and `hash` (pixmap cache keys in `ui/pieces.py`).
- `chess.pgn`: `game.headers` (ordered; Seven Tag Roster first), `node.variations`, `comment`,
  `nags` (a set), `parent`, `move`, `game.errors`.
- `Color` is `bool` and `Square`, `PieceType`, `Bitboard` are plain `int`s; 7 src modules use
  nothing but `Color`/`WHITE`/`BLACK`. The native core keeps exactly these representations
  (§9.4), so colours, squares, piece types and masks cross every module boundary unchanged and
  never need an adapter.

### 5.4 Where python-chess output is stored or compared

**Nothing is pickled.** There is no `pickle`, `marshal`, `shelve`, `copyreg` or `__reduce__` in
src, tests or scripts; the scripts' `multiprocessing` pools (`scripts/endgame_pool/label.py`,
`sim.py`, and the spike `mine.py`) pass FEN strings, colours and paths, never boards; Qt
`Signal(object)` carries objects within one process only. The one persisted python-chess-shaped
data was the decoded-set cache (row 2), which is JSON of python-chess's *internal* board fields —
it does not break when the class disappears, but the native board must accept and produce those
14 integers or the cache format must bump. (06b kept the format; the cache was removed after 06b,
§4.2, so nothing python-chess-shaped is persisted now.)

| # | Where | What is stored or compared | python-chess behaviour it depends on | Card |
|---|---|---|---|---|
| 1 | `.wpset` payload (SPEC §3.5, §3.6) | position bytes; each move as an index into the sorted legal moves | complete legal-move generation (castling as the king's two-square move, all four promotions), sort key `(from, to, promotion or 0)`, `clean_castling_rights()`, `has_pseudo_legal_en_passant()` (the encoder stores an ep square only then), `Board.is_valid()` on decode and encode (standard chess), decoders set clocks 0 / 1 | 06a, 06b |
| 2 | *Historical: removed after 06b (§4.2).* Decoded-set cache `user_cache_dir/sets/<digest>.json`, format 3 (SPEC §4.2 until then) | per puzzle 14 ints: the six piece bitboards, `occupied_co[WHITE]`, `occupied_co[BLACK]`, `promoted`, `turn`, `castling_rights` **as python-chess's bitboard of rook squares**, `ep_square` or -1, halfmove clock, fullmove number; moves as `from \| to << 6 \| promotion << 12` | python-chess's internal board layout (`storage/set_cache.py` sets the fields of `Board.empty()` directly); `promoted` is always 0 for a decoded set | 06a (reuses the converters), 06b (native board reads/writes the same 14 ints, or bumps the format, SPEC §4.2) |
| 3 | `.wpend` pool (SPEC §12.6) | §3.5 positions; position id = SHA-256 over the encoding; served positions oriented | as row 1, plus `Board.is_game_over()` on served positions, `Board.mirror()` (vertical flip, colours and side to move swapped, castling and ep mirrored) and `transform(flip_horizontal)` | 07b |
| 4 | Pool build intermediates | committed `scripts/endgame_pool/candidates.jsonl.zst` holds §3.5 hex (no FEN); the uncommitted entry points (`data/endgame_pool/`) hold `normalize_board(board).fen()`, read back with `chess.Board(fen)`; `build_endgame_pool.py --check` rebuilds the pool and compares bytes (`tests/test_content_sync.py`) | FEN write/read round trip incl. the ep field; SAN parsing of Lichess movetext (`parse_san`, `push`) | 06b, 09 |
| 5 | `.wpgames` (SPEC §13.4) | moves as §3.6 indices from the initial position; `termination` classified with `is_insufficient_material()` and `is_repetition()` (lichess adapter) | as row 1 for the moves; the exact draw definitions | 07b, 09 |
| 6 | `analysis.sqlite3` (SPEC §13.6) | `positions.position` = `board.epd()`; `best` and `top_uci` = `Move.uci()`; `engine_id` = the engine's `id name` as read by `chess.engine` | `epd()`: FEN without the move counters, ep square written **only when a legal en-passant capture exists** (`en_passant="legal"`, the default of both `fen()` and `epd()`); UCI move text | 07b (keys), 10 (`id name`) |
| 7 | In-memory EPD keys (not persisted) | opening book graph (`player_eval/book.py`), repertoire practice (`openings/repertoire_practice.py`), opening-folder transpositions (`openings/folders.py`, `line_groups.py`), missed-tactic de-duplication (`missed_tactics/candidates.py`), the analysis board's known results (SPEC §15.4) | same EPD form as row 6 on every side, or transpositions stop meeting | 06b, 07b, 09 |
| 8 | ECO table `resources/eco/eco.tsv` (SPEC §15.5), committed | keys = `board.epd()` after `scripts/build_eco.py` replays each source row's movetext with `chess.pgn.read_game`; looked up by `analysis/eco.py` with `board.epd()` | EPD form; movetext parsing of the lichess-org tables | 06b (lookup), 09 (builder) |
| 9 | Report JSON (SPEC §13.2) | tactic tables keyed by `chess.piece_name()` (`"pawn"` … `"king"`, in `PIECE_TYPES` order, `stats/engine_sections.py`); `top_uci` strings | piece-name strings and order; UCI move text | 07b |
| 10 | Event log `move_uci` (SPEC §5.4) | `storage/events._uci` normalises with `Move.from_uci(s).uci()` and refuses the null move | what `from_uci` accepts: lowercase squares, promotion letter `q r b n` **and also `k`, `p`**, drops (`P@e4`), `0000` (null, refused by the app), not `a1a1`, not uppercase; save files validate `m` with their own regex `[a-h][1-8][a-h][1-8][qrbn]?` (`savefile/format.py`), independent of python-chess | 06b |
| 11 | PGN the analysis board writes (SPEC §15.1) | `AnalysisTree.pgn()` = `game.accept(StringExporter(headers=True, variations=True, comments=True)) + "\n"` for Save, `.autosave.pgn`, Copy PGN **and every undo/redo snapshot** (re-read with `read_game`); "Copy PGN from here" = `str(line_game(…)) + "\n"`, i.e. `StringExporter(columns=None)` | the exporter byte for byte: default 80-column wrapping (tokens never split), header order, escaping, comment and NAG layout, move numbers after comments/variations, result token; `columns=None` gives one movetext line | 09 |
| 12 | PGN read | analysis files and pastes (`read_game`, `read_headers` + stream offsets, `game.errors`), wpset from-pgn (mainline only), chess.com archives (`read_game`, `errors` → excluded, `node.clock()`), lichess move lists (`push_san`), pool mining (own splitter + `parse_san`) | leniency, error recovery (illegal move: the rest of that line dropped), `[%clk]` parsing, header parsing | 09 (07b: lichess and pool SAN) |
| 13 | **Error text shown to the user** | (a) the analysis "couldn't open" dialog shows `PgnError`, which embeds python-chess's `ValueError` text for a bad `FEN` header (e.g. `expected 8 rows in position part of fen: 'xx'`) or `not a legal position: no white king, …` built from the `Status` member names (`analysis/files.py`); (b) the set manager lists `SetFileError` texts that embed `board.fen()` and `repr(board.status())` (e.g. `<Status.NO_WHITE_KING\|NO_BLACK_KING\|EMPTY: 2051>`, `setfile/position.py`), and for an unexpected decoder exception `cannot be decoded (TypeName: message)` (`storage/library.py`); (c) wpset's stderr embeds python-chess messages (`invalid uci: …`, `illegal uci: … in <fen>`) | FEN-parser messages, `Status` names and values and the `IntFlag` repr, move-parser messages | 02 pins; 05b/06b/09 reproduce (§5.5 A4, B11, B13; 05a's error enums, §11.5) |
| 14 | SAN and FEN shown (UI text) | move lists (`ui/analysis/move_text.py` `node.san()`, game view, review "Your move: Nf3", line selector `variation_san`, engine lines `san_line`), Copy FEN, the opening About dialog's FEN with its copy button, `opening.fen` metadata (`chess.Board(fen)`) | SAN writer, `variation_san` numbering, FEN writer | 06b, 07a, 07b, 09 |
| 15 | Engine I/O (SPEC §12.5, §13.10, §15.4) | what is sent (`position … moves …` with the move stack, so engines see repetitions), options, `go nodes/depth`, MultiPV; what is parsed (score cp/mate, pv, `id name`, `bestmove`), Maia's options check | chess.engine's command forms and parsing | 10 |
| 16 | Syzygy (SPEC §12.3, §12.13) | table names `KRPvKR.rtbw`/`.rtbz` in the download manifest; needed tables (`calc_key`, `all_dependencies`); WDL/DTZ values | python-chess's naming and dependency closure, WDL/DTZ conventions (mate −2/0, stalemate and dead positions 0/0, en passant, DTZ possibly off by one ply) | 08 |

### 5.5 Behaviour checklist for card 02

Card 02 pins each item with golden fixtures (positions from the bundled sets, the endgame pool,
`eco.tsv`, `tests/data`, all CC0) generated from python-chess 1.11.2 while it is installed, and
tests that read the fixtures. Every later chess card runs them.

**A. Positions and FEN**
1. FEN parsing: 4-, 5- and 6-field FENs (missing clocks default to 0 / 1), whitespace, castling
   field forms python-chess accepts, ep field; each rejected form with its exact `ValueError`
   message.
2. FEN writing: placement, side, castling from the cleaned rights, **ep square only when a legal
   en-passant capture exists** (`fen()` and `epd()` both default to `en_passant="legal"`), clocks;
   `board_fen()`; `epd()` = the first four fields.
3. Round trip of every `eco.tsv` key and every bundled-set and pool position through parse and
   write.
4. `status()` and `is_valid()` on valid and invalid positions (each flag at least once: kings,
   pawn counts, pawns on the back rank, piece counts, bad castling rights, invalid ep, opposite
   check, empty, too many checkers, impossible check …); the flag names, values and `repr` (row 13
   of §5.4).
5. `clean_castling_rights()`, `has_pseudo_legal_en_passant()`, `has_legal_en_passant()`, the
   §3.5 en-passant candidates.
6. `mirror()` and `transform(flip_horizontal)` (pool orientations).
7. `Board.__eq__` and `copy(stack=False)` vs `copy()` (what history is kept).

**B. Moves**
8. Legal moves of every fixture position as a set **and in `legal_moves` iteration order** (SPEC
   §12.3 specifies `classify_moves` in that order); `generate_legal_captures(to_mask=…)` and
   `generate_legal_ep`.
9. Published perft counts: the initial position (depth 5+), "Kiwipete", and positions 3–6 of
   the Chess Programming Wiki perft page, to the depth that stays cheap.
10. Queries: `is_legal`, `is_capture`, `is_en_passant`, `is_castling`, `is_kingside_castling`,
    `gives_check`, `is_check`, `attacks`, `attacks_mask`, `pieces`, `piece_map` (order),
    `piece_at`, `king`, `color_at`, `piece_type_at`, castling-rights queries; the attack tables the
    app reads (§5.2), `SquareSet` iteration order, `scan_forward`, `popcount`.
11. UCI: `Move.uci()` (castling `e1g1`, lowercase promotion, null `0000`, drops); `from_uci`
    acceptance and rejection with messages (§5.4 row 10); `parse_uci` / `push_uci` illegal-move
    errors and messages.
12. SAN writing: piece letters, disambiguation by file, rank and both, `x`, `=Q`, `O-O`/`O-O-O`,
    `+`, `#`; `variation_san` numbering (`1. e4 e5 2. Nf3`, a black start `1... e5`);
    `san_and_push`.
13. SAN parsing (`parse_san`, `push_san`): what is accepted (`0-0`, missing `x`, superfluous
    `+`/`#`, promotion without `=`, over-disambiguation …) and each rejection (illegal, ambiguous,
    invalid) with its exception class and message.

**C. Game end**
14. `is_checkmate`, `is_stalemate`, `is_insufficient_material` (the exact material cases, incl.
    same-coloured bishops), `is_repetition(count)` (what counts as the same position: placement,
    side, castling, *legal* ep), `is_game_over()` (mate, stalemate, insufficient material,
    75-move rule, fivefold repetition) and the 50-move and threefold claims if any code path uses
    them.

**D. PGN reading**
15. Headers (escapes, missing roster, unknown tags kept in order), several games per text,
    `read_headers` and the stream offsets `analysis/files.list_games` relies on, BOM and Latin-1
    text as the app decodes it.
16. Movetext: move numbers and `...`, `{}` and `;` comments, `$n` NAGs and the `!`/`?` suffixes,
    nested variations, results, `%` lines, null moves.
17. Errors: an illegal or ambiguous move (exactly which moves survive and what `game.errors`
    holds), an unparsable or impossible `FEN` header (the app's refusal, commit 5c36d4b), a
    `Variant` header, header-only games, garbage text (`looks_like_pgn`), very deep variation
    nesting.
18. Comment commands: `[%clk h:mm:ss(.f)]` → seconds, `[%cal …]`/`[%csl …]` → arrows, unknown
    commands (`[%eval]`) kept verbatim; how `set_clock` and `set_arrows` rewrite a comment.

**E. PGN writing** (the analysis board's files, byte for byte)
19. `StringExporter` output for the fixture games and for trees built by the analysis tests:
    header order and escaping, blank line, 80-column wrapping, move numbers after comments and
    variations (`3...`), comment and NAG (`$n`) layout, variations, root comment, result token,
    trailing newline (+ the app's own `"\n"`); `str(game)` (`columns=None`).

**F. Syzygy** (with the local 3-4-5 tables in `data/syzygy`; skipped when absent)
20. `probe_wdl`/`probe_dtz` and `TablebaseService.classify_moves` on fixture positions incl. en
    passant, mate, stalemate, cursed wins/blessed losses and the 50-move boundary; `calc_key`,
    `all_dependencies`, `is_tablename`.

**G. Names and constants**
21. `piece_name`, `piece_symbol`, `PIECE_TYPES` order, `FILE_NAMES`, `RANK_NAMES`,
    `square_name`, `parse_square`, `square_distance`, `STARTING_FEN`.

**H. Engine transcripts** (no real engine; optional, else card 10 does it; done by 10a, §13.6)
22. The exact UCI lines chess.engine sends for the app's calls (Maia's `go`, the judge's
    `go nodes`, the engine pass's `analyse`, the live `analysis` with MultiPV and `stop`),
    captured against `tests/engines/fake_uci.py`, so card 10 can compare command for command.
    **Card 02 left this to card 10** (§5.6).

### 5.6 Golden fixtures (card 02)

Card 02 pinned every item of §5.5 except H22, from python-chess 1.11.2 as it behaves today, on
CC0 and project-authored inputs only (none of python-chess's own tests or data).

**Where**

- Tests: `tests/chesscore/test_golden_*.py`. The folder mirrors the facade package and is the
  only package under `tests/`: it has an `__init__.py`, so its `conftest.py` is
  `chesscore.conftest` and does not clash with `tests/conftest.py` under mypy (two top-level
  `conftest` modules are a mypy error). `tests/chesscore/golden.py` reads the fixtures and holds
  the shared position checks.
- Fixtures: `tests/chesscore/golden/`, about 3.9 MB. JSON has sorted keys, UTF-8 and LF; rows
  of scalars stay on one line. Each file's `meta` records the python-chess version and where its
  inputs came from; its `format` explains the layout.
- Generator: `scripts/generate_chess_golden.py`. It was temporary: card 11 deleted it, and the
  fixtures stay, frozen (below). It was the only new file that imported python-chess, so §5.1's
  scripts count was 25 until card 11. The tests import no chess module at all: the conftest
  named `"chess"` as a string until card 11 removed that line.

| Fixture | Size | Holds | Inputs |
|---|---|---|---|
| `names.json` | 20 KB | constants, square functions, piece names and symbols, `Status` members and `repr`, `BB_*` tables, empty-board rays, `popcount` / `scan_forward` / `SquareSet` / `flip_horizontal` | python-chess's constants over every input |
| `fen.json` | 19 KB | `Board(text)`: what each accepted FEN sets, each rejection's exact message; `Board.empty()` | 60 hand-written strings (and `None`) |
| `edge.json` | 214 KB | 76 scenarios (start FEN + moves); every position's FEN forms, status, castling/ep state, `ply`, `mirror`, `transform`, and for valid ones the legal moves in order with SAN and per-move flags, `not_legal`, captures, ep, game end, `is_repetition(1..5)` | hand-written: castling, en passant, checks, promotions, every reachable `Status` flag, game end, repetition, SAN disambiguation |
| `sweep.jsonl.zst` | 1.2 MB (10.5 MB raw) | 24,410 positions (compact records, same queries without the move stack) | every bundled set and opening position along its line, every 25th endgame-pool position, every `eco.tsv` key, `tests/data/endgame_pool/games.pgn`, the player_eval fixtures, the Lichess sample |
| `pool_fens.txt.zst` | 1.4 MB | all 99,599 endgame-pool positions' FEN | `resources/endgames/pool.wpend` |
| `queries.json` | 169 KB | the 14 board fields (the decoded-set cache's form), `piece_map` order, `pieces`, `king`, `attacks_mask` of every square, castling-rights queries, `mirror` / `transform` | valid edge starts, the first 5 puzzles of every set and opening, every 1000th pool position |
| `moves.json` | 35 KB | `Move.from_uci`, `Move(…)`, `parse_uci` / `push_uci`, `parse_san` / `push_san` (accepted forms and exact errors), `variation_san`, `san_and_push`, `is_legal`, `==`, `copy()` vs `copy(stack=False)` | hand-written |
| `pgn.json` | 727 KB | `read_game` until `None` (headers, `errors`, root board, the tree in preorder with SAN, comment, NAGs, `clock()`, `arrows()`, `is_mainline()`), `read_headers` offsets, the exporter's text and `str(game)`; games built op by op (`set_clock`/`set_arrows` rewriting comments, promote, remove) | 31 hand-written texts, a 300-deep variation nest, `scripts/openings/*.pgn`, `games.pgn`, the chess.com fixture, the Lichess sample |
| `syzygy.json` | 43 KB | `calc_key`, `all_dependencies`, `probe_wdl`/`probe_dtz` (and `MissingTableError`), `is_tablename`; the app's `TablebaseService` on the same positions | hand-written positions (en passant that wins vs loses, mate, stalemate, bare kings, cursed wins, blessed losses, wins near the 50-move rule, found once by a seeded search and written into the generator), pool positions with ≤ 5 pieces among the first 20,000, a cursed-win child of each blessed loss, and every position with 30 ≤ \|DTZ\| ≤ 100 again at halfmove clocks 100 − \|DTZ\| and 101 − \|DTZ\| |
| `app.json` | 140 KB | app-level pins (below) | the app's own code on hand-written inputs and the files above |
| `inputs/lichess_2026-10_sample.pgn` | 41 KB | input only: the first 15 games with `[%eval]` of the dev-only 2026-10 Lichess month (CC0), with a `%` provenance line | |

**Which test covers which item.** Library-level tests are parametrized over implementations;
the last column's app-level tests are not.

| Item | Library-level test (`tests/chesscore/…`) | Fixture | App-level (`test_golden_app.py`) |
|---|---|---|---|
| A1 | `test_golden_positions.py::test_fen_parsing`, `test_empty_board` | `fen.json` | `test_loading_games` (FEN messages inside `PgnError`), `test_pasted_fen` |
| A2 | `test_edge_scenarios`, `test_sweep` | `edge.json`, `sweep.jsonl.zst` | |
| A3 | `test_sweep`, `test_eco_keys_round_trip`, `test_every_pool_position_round_trips` (slow) | `sweep.jsonl.zst`, `pool_fens.txt.zst` | |
| A4 | `test_edge_scenarios` (`status: …`), `test_golden_names.py::test_status_names_values_and_repr` | `edge.json`, `names.json` | `test_loading_games`, `test_decoding_positions`, `test_encoding_positions` |
| A5 | `test_edge_scenarios` | `edge.json` | `test_decoding_positions` (§3.5 ep candidates) |
| A6 | `test_edge_scenarios`, `test_golden_moves.py::test_queries` | `edge.json`, `queries.json` | |
| A7 | `test_board_equality`, `test_copies_and_the_move_stack` | `moves.json` | |
| B8 | `test_edge_scenarios`, `test_sweep`, `test_sweep_in_full` (slow) | `edge.json`, `sweep.jsonl.zst` | `test_tablebase_service` (`classify_moves` order) |
| B9 | `test_golden_perft.py` (published counts written in the test) | — | |
| B10 | `test_queries`, `test_is_legal`, `test_golden_names.py`, per-move flags in `test_edge_scenarios` | `queries.json`, `moves.json`, `names.json`, `edge.json` | |
| B11 | `test_move_from_uci`, `test_constructed_moves`, `test_the_null_move`, `test_parse_and_push_uci` | `moves.json` | `test_event_log_uci`, `test_wpset_messages` |
| B12 | SAN of every legal move in `test_edge_scenarios` / `test_sweep`; `test_variation_san_and_san_and_push` | `edge.json`, `sweep.jsonl.zst`, `moves.json` | |
| B13 | `test_parse_and_push_san` | `moves.json` | `test_wpset_messages` (PGN errors) |
| C14 | `test_edge_scenarios`, `test_sweep` | `edge.json`, `sweep.jsonl.zst` | |
| D15–D18 | `test_golden_pgn.py::test_reading`, `test_read_headers_and_offsets`, `test_writing_built_games` | `pgn.json` | `test_loading_games`, `test_decoded_files`, `test_looks_like_pgn` |
| E19 | `test_reading`, `test_writing_built_games` (exporter text and `str(game)`) | `pgn.json` | `test_analysis_pgn` |
| F20 | `test_golden_syzygy.py` | `syzygy.json` | `test_tablebase_service` |
| G21 | `test_golden_names.py` | `names.json` | |
| H22 | card 10a: `tests/engines/test_engine_transcripts.py` (§13.6) | `tests/engines/transcripts/*.txt` | |

The 50-move and threefold *claims* are not pinned: no code path uses them (only
`is_repetition(3)`, `is_game_over()` and the lichess adapter's `halfmove_clock >= 100`).

**App-level pins** (`test_golden_app.py`). These call app code, take no implementation fixture
and must keep passing unchanged through every card. They never build chess objects themselves.
Boards come from the app, or from the type of a board the app returns: `setfile`'s for set files
(native from 06b), the endgame pool's for the tablebase (native since 07b). Moves come from those
boards (`parse_uci`). They cover:
- `AnalysisTree.pgn()` (also after every edit, undo and redo) and "Copy PGN from here", byte for
  byte;
- `analysis.files`: `PgnError` texts for every FEN error and every `Status` reason, plus
  `fen_game`, `looks_like_pgn`, and `decode` + `list_games` on BOM and Latin-1 bytes;
- `setfile`'s `SetFileError` texts, which embed `board.fen()` and `repr(status)`: positions,
  moves and payloads;
- `storage.library`'s "cannot be decoded (…)" text;
- wpset's stderr;
- `storage.events._uci`;
- `.wpset` move indices and the decoded-set cache's 14 ints and move ints (since the cache's
  removal after 06b, through `Board.to_raw()` and `Move.packed`);
- `TablebaseService` (needs the tables).

**Existing tests that already pin an item** (not duplicated):
- SPEC §3.9 vectors (position bytes and move indices): `tests/setfile/test_position.py`,
  `tests/setfile/test_moves.py`, `test_codec.py::test_record_extension_test_vector`.
- The bundled sets' lines: `tests/test_default_set.py`, `tests/test_hard_endgames_set.py`.
- The endgame pool rebuild: `tests/test_content_sync.py`.
- Castling given as king takes rook (`e1h1`): `tests/setbuild/test_lichess.py`.
- The set cache's move ints: `tests/storage/test_set_cache.py` (removed with the cache after
  06b; `test_golden_app.py` pins the same ints through `Move.packed`).
- The H22 starting point for card 10: `tests/engines/test_stockfish.py` (options, `go nodes
  50000`) and `test_maia.py` (Maia's command line).

**Adding an implementation.** It is one line in `IMPLEMENTATIONS` in `tests/chesscore/conftest.py`:
card 05b added `Implementation("chesscore", "chess_trainer.chesscore")` (the native core, then
run by every library-level test next to python-chess), and card 11 removed the python-chess
line, so every library-level test now runs for `chesscore` alone.
- Tests reach the library only through the fixtures `chess`, `chess_pgn`, `chess_svg` (the
  module with `Arrow`) and `chess_syzygy`.
- A submodule the implementation lacks makes its tests skip, naming the card that adds it: `pgn`
  and `svg` 09a, `syzygy` 08. A facade that puts `Arrow` elsewhere changes `chess_svg` there
  (09a: `Implementation(…, arrows="pgn")`, the facade's `Arrow` is `chesscore.pgn.Arrow`).
- Exception classes are looked up by name in the implementation's module, then in builtins.
- Messages are compared exactly, except where the fixture records `null`: Python's own text
  (`parse_square`, `Piece.from_symbol`, `MissingTableError`) that no user sees.

**API the tests use beyond §9.4's list.** The facade needs these too, or the test changes
mechanically:
- `Board(None)` (`setfile/position.py` uses it too) and `fen(en_passant="fen")` (existing tests
  use it);
- `ply()` and the `promoted` field;
- `BB_DIAG/RANK/FILE_ATTACKS[sq][0]` in `test_empty_board_rays`: card 05b may offer its own ray
  API (§9.4) and point that one test at it. (05b kept the name: the facade's tables hold only
  the key 0, §11.10, so the test runs unchanged.)

**Frozen since card 11.** Card 11 deleted the generator together with python-chess; its last
`--check` (on `7c9d6ce`) was up to date, and no fixture byte has changed since. Nothing can
regenerate them: they record what python-chess 1.11.2 did. Each file's `meta` still names the
generator and python-chess's version, as provenance. `test_golden_app.py` keeps checking the
app's own outputs unchanged; `syzygy.json`'s tests still need `data/syzygy` and skip without it.

**Changing a fixture from card 11 on.** Only by hand, and only for an intended behaviour change
(a user-approved exception to invariant 2, §2, or a SPEC change that says so):
- edit the entry in place and leave every other byte as it is (JSON with sorted keys, UTF-8, LF,
  rows of scalars on one line; a `.zst` file decompressed, edited and recompressed, then read
  back through `golden.py`);
- record here the entry, the reason and the card, as card 05b's follow-up and the
  `[Variant " Standard "]` fix did (below);
- never change an entry only to make a failing test pass: a failing golden test means the core's
  behaviour changed, which is a bug unless someone decided it.

The same rule holds for the engine transcripts (§13.6) and for the recorded `chess.engine` values
of the differential test (`tests/engines/data/python_chess_engine_1_11_2.json`, §13.7).

**Running the generator** (until card 11; kept for the history of the fixtures).
- `.venv/bin/python scripts/generate_chess_golden.py` rewrote all fixtures (about 30 s).
- `--check` regenerated in memory and compared, writing nothing. `.zst` files were compared
  decompressed, so a zstd upgrade did not matter. Two runs gave identical bytes.
- Cards 03–10b ran `--check` while python-chess was installed. It stayed meaningful as app types
  turned native:
  - library-level inputs were turned into python-chess objects through FEN/UCI;
  - app-level fixtures were produced with boards of the app's own type, like the tests.
- `syzygy.json` needed `data/syzygy` (`scripts/fetch_tablebases.py`); without it the generator
  and `--check` skipped that file with a note. `test_golden_syzygy.py` and the service tests
  still skip with the reason when the tables are missing.

**Runtime on the reference machine.** The default suite gains 1,038 tests, 12.2 s. `-m slow`
gains 12 tests, 52 s: perft to depth 5 or 6, SAN and flags of every sweep record, and all pool
FENs.

**Added by card 05b's follow-up** (inputs appended before each list's last entry, so every
fixture diff was additions only; python-chess 1.11.2 wrote them like the rest): the six
behaviours 05b's differential fuzz found (§11.4, §11.5, *observed*). `fen.json` +15 strings
(castling letters by the king's square, castling written with the king on the a-file, en
passant onto an empty sixth-rank square), `edge.json` +7 scenarios (a push and a null move
cleaning the castling rights, en passant with no pushed pawn in front, taking an own pawn,
exposing the king, the aligned double check through another king and without it),
`moves.json` +13 `parse_san` cases (the `no matching legal move` text) and +5 `is_legal` cases;
`queries.json` (+1) and `app.json` (+94 lines: the app's `PgnError`/`SetFileError` texts for the
new FENs, e.g. `invalid FEN (not a legal position: bad castling rights)` for
`4k3/8/8/8/8/8/8/R3K3 w K`) grew with them, as they derive from these lists. Nothing involving a
king marked promoted (§2: the core decides those, not python-chess).

**Surprises pinned** (cards 05a/05b and later reproduce them from these outputs, never from
python-chess's code; 05a's core reproduces every one, §11.4):

`legal_moves` order, as observed:
- Out of check: pieces by from-square descending (pawns aside), each piece's targets descending,
  king moves among them; then castling, kingside first. Then pawn captures by from-square
  descending, promotions in `q r b n` order; then single pushes and double pushes, each
  descending; en passant last.
- In check: king moves first, then the other evasions in the same piece and target order, en
  passant last.
- `generate_legal_captures()` keeps that order; masked by a target square it is the filtered
  list.

FEN:
- 1 to 6 fields are accepted; missing ones default to `w - - 0 1`.
- The clocks go through Python's `int()`: `+3`, `1_0` (= 10) and full-width digits are
  accepted. A fullmove of 0 becomes 1; negatives are refused.
- `~` promoted markers are accepted.
- Shredder/X-FEN castling letters are accepted (`HAha`, written back as `KQkq`); `qkQK` is
  refused.
- An ep square on the wrong rank parses: status `INVALID_EP_SQUARE`, and `fen()` drops it.
- Messages quote either the field or the whole string with `repr`. Which check fires first
  matters: `"not a fen"` gets the turn message.
- `fen()` writes cleaned castling rights, so `SetFileError("castling rights are not clean: …")`
  shows the cleaned FEN.

`Status`:
- Two pawns giving check is valid.
- Aligned double checks (`r3K2r`) and a check the last double push cannot explain are
  `IMPOSSIBLE_CHECK`. `TOO_MANY_CHECKERS` comes with `IMPOSSIBLE_CHECK`.
- `RACE_*` never appear on standard boards.

Moves and SAN:
- `parse_san` accepts UCI (`e2e4`, and `e1h1` as castling), `e2-e4`, `Ng1xf3`, `xe4` (as `e4`),
  and `--` / `Z0` / `0000` / `@@@@` as the null move. It refuses `e4!` and lowercase pieces.
- Its errors:
  - `invalid san: …` (`InvalidMoveError`);
  - `illegal san: … in <fen>` (`IllegalMoveError`);
  - `ambiguous san: … in <fen>` (`AmbiguousMoveError`);
  - `no matching legal move for e3e4 (e3 -> e4) in <fen>`;
  - `missing promotion piece type: …`.
- SAN writing disambiguates among legal moves only, so a pinned knight is `Ne4`. File first,
  then rank, then both (`Qb5c4`).
- `Move.from_uci` accepts `k`/`p` promotions and lowercase drops (`p@e4`, written `P@e4`).
- `Move(0, 0)` is the null move (falsy, `0000`); `parse_uci("0000")` gives it.
- `variation_san` refuses a null move (`IllegalMoveError`), while `san_and_push` writes `--`.
- Board `==` ignores the move stack, unclean castling rights, an ep square nobody can take and
  promoted markers; the clocks count.

PGN:
- Header values are kept as written: escapes are not undone, so `\"` round-trips raw.
- `;` comments are dropped and `%` lines skipped.
- Several comments on a move are joined with a space; NAGs are written before the comment;
  `!`/`?` suffixes become NAGs.
- `hello world` reads as a game with no moves and no errors.
- An illegal or ambiguous move drops the rest of its line, with the error in `game.errors`.
- An unparsable `FEN` header puts a `ValueError` in `game.errors`, and `game.board()` raises.
- Variations of a variation's first move become siblings.
- `set_arrows` drops the old `[%cal]`/`[%csl]` and writes the new ones first, `[%csl …][%cal …]`
  with no space between them.
- `set_clock` replaces an existing `[%clk]` in place, or appends ` [%clk h:mm:ss]` at the end.

Syzygy:
- python-chess's raw `probe_dtz` on a checkmated position is **−1**. The service returns 0 there
  because it handles positions without legal moves itself. SPEC §12.3 says the service's raw
  values follow python-chess conventions with mate as DTZ 0: the service's value is right, the
  "python-chess conventions" wording is loose there (reported; neither changed).
- KvK probes as 0/0 with no table; `all_dependencies(["KQvK"])` includes `KQvK` itself.
- Card 08's Fathom path gives all of these unchanged (mate DTZ −1 is Fathom's `probe_dtz` value
  too; KvK needs no table in Fathom either), §8.8.

**App bug found, then fixed: the one pin changed on purpose** (between cards 02 and 03):
- Card 02 found that `[Variant " Standard "]` passed `analysis/files.load_game`'s variant check,
  which strips and casefolds the name. python-chess ignores only case in the name, so it refused
  the header when it built the board. `load_game` returned `dropped=True`, then `game.board()`
  and `AnalysisTree.pgn()` raised `ValueError: unsupported variant:  Standard `: an exception from
  untrusted input reached the page. `[Variant ""]` and casefold-only spellings (`ſtandard`) did
  the same.
- The fix: every spelling the check accepts (`analysis.tree.is_standard`) opens as standard chess,
  not dropped, and is written back as read. `app.json` now pins `[Variant " Standard "]`,
  `[Variant ""]` and `[Variant "ſtandard"]` that way, in place of the old `pgn_error` entry.
- It adds python-chess use that card 01's inventory (§A) predates, all in `analysis/tree.py`:
  `AnalysisGame` subclasses `pgn.Game` with a `pgn.Headers` subclass overriding `variant()`, and
  `read_game` passes `Visitor=lambda: pgn.GameBuilder(Game=AnalysisGame)`. `analysis/files.py`
  and `analysis/sources.py` use them. Card 09b removes all three.
- Card 09b reproduces this on the facade's hook (09a, §12.7). Keep the `Variant` value as
  written; build every accepted spelling as standard chess; record no error for it. *Done
  (09b):* `analysis.tree.AnalysisHeaders`; the three `app.json` pins pass unchanged.

**H22 is left to card 10**, because `tests/engines/fake_uci.py` does not make it
straightforward, and changing that existing helper was out of scope:
- it logs only its argv, `setoption` and `go`, not `uci`, `isready`, `ucinewgame` or `position`;
- it answers `go infinite` at once, so the live analysis's `stop` never goes out;
- the engine pass and the analysis board open engines by path only (no `prefix`), so a `.py`
  fake needs an executable wrapper.

Card 10 records the transcripts against chess.engine before replacing it, for example with a
logging wrapper around `fake_uci.py`. *Done (10a, §13.6):* `fake_uci.py` writes full transcripts
and can hold `go infinite` until `stop`; a launcher script covers the path-only launches.

## 6. Matplotlib, PyInstaller and licences (a, continued)

### 6.1 Matplotlib (cards 14–15)

- **Importers**: only `player_eval/charts.py` (`Figure`, `FigureCanvasAgg`, `Axes`,
  `Collection`, `colors.same_color`/`to_rgba`, `Line2D`, `Patch`, `Text`; object API and the Agg
  canvas, no `pyplot`, no Qt) and `player_eval/pdf.py` (`matplotlib.get_data_path()/fonts/ttf`:
  the DejaVu Sans files fpdf2 embeds). `player_eval/chart_data.py` holds what needs no matplotlib:
  `ChartStyle(background, text, muted)`, `PAPER` (black on white, the PDF's), `CHART_SECTIONS`,
  `peak_rating`, `all_time_peak`.
- **The 8 charts** (`CHART_SECTIONS` order = report order): `termination`
  (`termination_chart`, 11 × 4.6 in), `rating_history` (`rating_trend_chart`, 10 × 4.6, dates as
  matplotlib day numbers), `time_by_phase` (`time_management_chart`, 9 × 5), `schedule`
  (`schedule_chart` from `day_of_week` + `time_of_day`, 12 × 5.4), `forks` and `skewers` (both
  `tactic_chart`, 9 × 4.4), `advantage` (`advantage_chart`, 12 × 5.2), `mistakes_by_phase`
  (`mistakes_chart`, 9 × 5). Entry points: `CHARTS`, `iter_charts(sections, style)` (yields
  `(name, PNG bytes)` as each is drawn), `render_charts`; `_recolor` applies a `ChartStyle`.
- **Callers**: `ui/player_eval/report_view.py` (`chart_style(palette)` builds a `ChartStyle`
  from the `QPalette`; imports `iter_charts` lazily in a worker, "matplotlib: not at startup";
  PNG → `QPixmap`; cache keyed by `(task, ChartStyle, name)`), `player_eval/pdf.py`
  (`render_charts` on `PAPER`, `pdf.image(PNG)` at full content width, size read from the PNG
  header).
- **Tests**: `tests/player_eval/test_player_eval_charts.py` (introspects matplotlib artists:
  hatch colour, whisker caps, background — card 14 ports these to SVG assertions),
  `tests/ui/test_player_eval_report_view_golden.py` + `tests/ui/golden/` (structure, "charts
  drawn"), `tests/player_eval/test_player_eval_pdf.py`,
  `tests/ui/test_player_eval_report_pdf_button.py`, and `tests/test_package.py`
  `STARTUP_FREE = ("matplotlib", "fpdf", "fontTools", "miniaudio", "numpy")` (none imported at
  startup; the SVG chart module must stay out of startup too, or the list changes on purpose).
  `tests/ui/test_charts.py` tests the stats view's own Qt charts (`ui/charts.py`), not
  matplotlib.
- **Card 14 (done, §15)**: the report view draws `player_eval/svg_charts/` (SVG, rendered with
  QtSvg) and imports no matplotlib; its cache holds SVG bytes. `charts.py` and `pdf.py` are
  unchanged: the PDF still embeds `render_charts`' PNGs on `PAPER` with matplotlib's DejaVu
  files, and `charts.py`'s `_recolor`/`ChartStyle` path is now exercised only by its tests,
  kept unchanged as `tests/player_eval/test_player_eval_charts_matplotlib.py`;
  `tests/player_eval/test_player_eval_charts.py` tests the SVG charts. `STARTUP_FREE` is
  unchanged; `STARTUP_FREE_MODULES` keeps `chess_trainer.player_eval.svg_charts` out of
  startup. DejaVu Sans (Book, Bold) is bundled in `resources/fonts/`; the PDF's italics need
  the two oblique files too (card 15, §15.6).
- **What leaves with matplotlib** (card 15): `matplotlib`, `numpy`, `kiwisolver`, `contourpy`,
  `cycler`, `pyparsing`, `python-dateutil`, `tzdata` (pulled by python-dateutil, pinned in
  `requirements-build.txt`, listed as left out in `tests/test_about.py`), and `packaging` unless
  something else needs it at run time. **Stays**: Pillow and fontTools (fpdf2's dependencies).
  `about.LIBRARIES`, `THIRD_PARTY_NOTICES.md` (rows "with Matplotlib", and the DejaVu note) and
  `requirements-build.txt` change together (`tests/test_about.py`).
- **Card 15 (done, §15.8)**: the PDF embeds `svg_charts`' SVG on `PAPER` as vectors
  (`pdf.image(BytesIO(svg), w=190 mm)`, no fallback needed) and sets its text in the bundled
  DejaVu Sans, now four files (Book, Bold, Oblique, Bold Oblique). Deleted: `charts.py`,
  `tests/player_eval/test_player_eval_charts_matplotlib.py`, `chess_trainer.player_eval.charts`
  in `CORE_PACKAGES`, `matplotlib` and `numpy` in `STARTUP_FREE` (now
  `("fpdf", "fontTools", "miniaudio")`; `STARTUP_FREE_MODULES` unchanged). The re-pin dropped
  exactly the eight packages above but `packaging`, which nothing bundled imports at run time:
  it stays pinned as PyInstaller's (and pyinstaller-hooks-contrib's) dependency, moved to
  `LEFT_OUT` with the build tools; `tzdata` left `LEFT_OUT`. `tests/test_package.py` forbids
  any import of `matplotlib` or `numpy` in src, tests, scripts and the build files, by the
  python-chess guard's rules (`REMOVED_LIBRARIES`, no exemption).

### 6.2 PyInstaller (card 16; done)

**Done by card 16**: Nuitka 4.3.5 replaced it; the specs below are deleted and
`packaging/build.py` does the same (SPEC §11 describes the builds). Item by item:
`collect_data_files` → `--include-package-data=chess_trainer` (stubs and `py.typed` left out);
`copy_metadata` → `--include-distribution-metadata` per `about.LIBRARIES` entry (kept inside
the executable; Nuitka matches names ignoring case only, so `LIBRARIES` now spells
`PySide6_Essentials` as its metadata does, guarded by a test), fpdf2's `dist-info` copied next
to its sources, and the libraries' licence files copied to `licenses/` (PyInstaller had them
in the copied `dist-info` folders); `hiddenimports` → `--include-module` (`_cffi_backend`,
`chess_trainer._chesscore`); `excludes` → `--nofollow-import-to` (`tkinter`,
`zstandard.backend_cffi`, `zstandard._cffi`, `PySide6.QtQml`, `PySide6.QtQuick`); dropping
`translations/` → `--noinclude-qt-translations`; the Qt plugins → Nuitka's PySide6 plugin
with its default families plus `platforminputcontexts` (Linux), without `printsupport`, `tls`,
the plugins that cannot load from PySide6-Essentials (`qpdf`, `qtvirtualkeyboard`) and the
Qt QML/Quick libraries only the latter needs (PyInstaller's set also had `generic` and
`networkinformation`, unused); one folder, no console → `--mode=app-dist`,
`--windows-console-mode=disable`; `upx=False` → Nuitka's default (no UPX);
icons → Pillow in `build.py`, `--windows-icon-from-ico` / `--macos-app-icon`; the Linux
scripts and icon → copied by `build.py`; `BUNDLE` → `--macos-app-name`,
`--macos-signed-app-name` (the bundle id), `--macos-app-version`,
`--macos-app-category-type` (Nuitka writes `CFBundleDisplayName`, both version keys and
`NSHighResolutionCapable` itself; `build.py` adds `NSRequiresAquaSystemAppearance` and signs
again ad hoc); `wpset.spec` → `--mode=onefile` without PySide6, shiboken6, miniaudio. New:
fpdf2 as plain sources (`--nofollow-import-to=fpdf`, its files copied, the modules its
sources import found by an `ast` scan and built in, the standard library's and the app's
dependencies' only), fontTools and Pillow as bytecode (`--noinclude-custom-mode=…:bytecode`,
§10.7), nothing an installed non-dependency provides (`--nofollow-import-to` for each such
package, and the build fails if Nuitka's report holds one), `THIRD_PARTY_NOTICES.md` and
`licenses/` in both outputs (with the GPL-3.0 and LGPL-3.0 texts of `packaging/licenses/` and
Nuitka's runtime exception), the Windows manifest with a UTF-8 active code page. The run-time code:
`engines/process.py` recognises a build by Nuitka's `__compiled__` (`standalone`,
`python_runtime_dir`) instead of `sys._MEIPASS`, and removes the build's folder from `PATH`,
`LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH` and `QML2_IMPORT_PATH` (what Nuitka's Qt support sets;
Nuitka sets no `LD_LIBRARY_PATH`, so the `LD_LIBRARY_PATH_ORIG` restore is gone); on Windows
the DLL directory Nuitka's executable sets (`SetDllDirectoryW("")`) is still reset while an
engine starts, and set back to that empty directory. What PyInstaller did, for the record:

- `packaging/chess-trainer.spec`: entry `src/chess_trainer/__main__.py`, `pathex` `src`;
  `datas` = `collect_data_files("chess_trainer")` (every resource, no `__pycache__`) plus
  `copy_metadata()` of every `about.LIBRARIES` distribution (the About dialog reads versions; a
  missing one fails the build); `hiddenimports=["_cffi_backend", "chess_trainer._chesscore"]`
  (miniaudio's compiled cffi module; the native module, which no app module imports until card
  06a, enters the build as an `EXTENSION`, card 04); `excludes` `tkinter`, `zstandard._cffi`
  (12 MB duplicate backend), `PySide6.QtQml`, `PySide6.QtQuick`; drops
  `PySide6/Qt/translations/` (~7 MB; the app has its own language files); one-folder
  `COLLECT`, `console=False`, `upx=False`, `target_arch=None`; icon from
  `resources/icons/app.png` (converted to `.ico`/`.icns` by Pillow on Windows/macOS, set at run
  time on Linux); Linux: copies `packaging/linux/install.sh`, `uninstall.sh` and the icon as
  `chess-trainer.png` next to the executable; macOS: `BUNDLE` → `Chess Trainer.app`, bundle id
  `org.chesstrainer.ChessTrainer`, version parsed from `__version__`, `Info.plist`
  (`CFBundleDisplayName`, `CFBundleShortVersionString`, `CFBundleVersion`,
  `NSHighResolutionCapable`, `NSRequiresAquaSystemAppearance: False`,
  `LSApplicationCategoryType: public.app-category.board-games`).
- `packaging/wpset.spec`: `setbuild/__main__.py`, one-file console executable,
  `hiddenimports=["chess_trainer._chesscore"]` (card 04, for 06a's codec), excludes
  `tkinter`, `PySide6`, `shiboken6`, `miniaudio`.
- **Run-time code tied to PyInstaller**: `engines/process.py` restores the engines' environment
  in a frozen build (`sys.frozen`, `sys._MEIPASS`; `LD_LIBRARY_PATH` from `LD_LIBRARY_PATH_ORIG`;
  bundle entries removed from `PATH`/`DYLD_LIBRARY_PATH`; Windows `SetDllDirectoryW` reset while
  the process starts; SPEC §11; `tests/engines/test_process_environment.py`). Nuitka sets none
  of these, so card 16 replaces the detection and keeps the behaviour (engines get the user's
  environment). Also `tests/test_linux_install.py` (install.sh), `tests/test_about.py`'s list of
  build-only packages (`altgraph`, `pyinstaller`, `pyinstaller-hooks-contrib`, `setuptools`, …).
- **Pinned build-only packages** (`requirements-build.txt`): `pyinstaller`,
  `pyinstaller-hooks-contrib`, `altgraph`, `setuptools`, `macholib` (macOS), `pefile` and
  `pywin32-ctypes` (Windows); `pillow` is both build (icons) and run time.
- Observed in the measured build (§10.7), for card 16 to decide on: Qt's GTK3 platform-theme
  plugin (`libqgtk3.so`) pulls in ≈ 33 MB of system libraries (GTK 3, glycin, cairo, X11, GLib,
  OpenSSL, systemd); zstandard's C backend is 11.0 MB.
  **Card 16**: Nuitka bundles no such system libraries (X11, GTK, GLib, cairo, fontconfig,
  OpenGL, krb5, systemd; it keeps only what the standard library's own modules need: OpenSSL,
  SQLite, libffi, liblzma, libbz2, expat, uuid, zstd), so the GTK3 theme plugin stays and uses
  the system's GTK, and those ≈ 33 MB are gone without a decision. zstandard's C backend stays
  (11.0 MB; the options are in card 16's report).

### 6.3 Licence audit

Runtime libraries (pinned in `packaging/requirements-build.txt`, metadata as installed):

| Package | Licence | Ships in the build | Note |
|---|---|---|---|
| python-chess 1.11.2 | GPL-3.0-or-later | no longer (card 11) | **known**; removed by card 11: gone from `pyproject.toml`, `requirements-build.txt`, `about.LIBRARIES` and the notices; imported only by the exempt dev-only `scripts/endgame_pool/maia_worker.py` inside the user's Maia-3 environment (§2) |
| PySide6-Essentials, shiboken6 6.12.0 (+ Qt) | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | yes, shared libraries | **known**; stays, used under LGPL |
| fpdf2 2.9.0 | LGPL-3.0-only | yes | **known**; stays as replaceable `.py` files (card 16 verifies) |
| matplotlib 3.11.2 | Matplotlib licence (PSF-based) | no longer (card 15) | removed by card 15 |
| numpy 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | no longer (card 15) | removed by card 15 |
| contourpy 1.4.0, cycler 0.12.1, kiwisolver 1.5.1 | BSD-3-Clause | no longer (card 15) | removed by card 15 |
| pyparsing 3.3.3 | MIT | no longer (card 15) | removed by card 15 |
| python-dateutil 4.0.0 | BSD-3-Clause (metadata; notices say Apache-2.0 AND BSD-3-Clause) | no longer (card 15) | removed by card 15 |
| tzdata 2026.6 | Apache-2.0 | no longer pinned (card 15) | removed by card 15 |
| packaging 26.3 | Apache-2.0 OR BSD-2-Clause | no longer (card 15) | card 15: no bundled library imports it at run time; still pinned as PyInstaller's dependency (build-only, `LEFT_OUT`) until card 16 |
| pillow 13.0.0 | MIT-CMU | yes | stays (fpdf2) |
| fonttools 4.68.0 | MIT | yes | stays (fpdf2; card 14 measures text with it; a direct dependency) |
| miniaudio 1.73, cffi 2.1.1, pycparser 3.12 | MIT, MIT-0, BSD-3-Clause | yes | stay |
| platformdirs 4.14.7 | MIT | yes | stays |
| zstandard 0.25.0 | BSD-3-Clause | yes | stays |
| Python 3.14 | PSF-2.0 | yes | stays |

Build and dev tools (never shipped): **Nuitka 4.3.5** (card 16; see the note below),
**patchelf 0.19.3.0** (GPL-3.0-or-later, a build tool that rewrites the Linux libraries' search
paths, Linux only; nothing of it enters the build); until card 16 pyinstaller 6.22.3
(GPL-2.0-or-later **with the bootloader exception**) and pyinstaller-hooks-contrib (GPL-2.0 /
Apache-2.0), altgraph, setuptools, macholib, pefile, pywin32-ctypes (MIT/BSD-style), all gone with
it; mypy (MIT) with **pathspec (MPL-2.0)**, librt,
ast_serialize (MIT); pytest, pytest-qt, ruff, uv, pypdf, Pygments, pluggy, iniconfig,
typing_extensions (MIT/BSD/PSF). Leftovers in the reference venv that nothing requires at run
time: defusedxml (PSF), six (MIT). Added by card 04: maturin 1.16.0 (MIT OR Apache-2.0) and
hatchling 1.33.0 (MIT), build-only; compiled into the native module: the Rust standard library
1.100.0, PyO3 0.30.1, pyo3-ffi 0.30.1, libc 0.2.191, once_cell 1.21.4 (all MIT OR Apache-2.0;
`about.CRATES`, §8.3); build-only crates, vetted by cargo-deny: pyo3-build-config,
pyo3-macros, pyo3-macros-backend, proc-macro2, quote, syn, heck (MIT OR Apache-2.0),
unicode-ident ((MIT OR Apache-2.0) AND Unicode-3.0), portable-atomic (Apache-2.0 OR MIT; only
on targets without 64-bit atomics) and target-lexicon (**Apache-2.0 WITH LLVM-exception**,
build-only, allowed by a crate-scoped cargo-deny exception the user approved, no About row,
§8.6). Added by card 08: Fathom (MIT, compiled in) and the `cc` crate (MIT OR Apache-2.0,
build-only).

**Nuitka's licence (card 16; this file planned Apache-2.0).** Nuitka 2.x was Apache-2.0; since
4.0 Nuitka is **AGPL-3.0-or-later** (dist-info `LICENSE.txt`; `NOTICE.txt`: contributions were
relicensed "under AGPLv3 and proprietary licenses") **with the "Nuitka Runtime Library Exception,
Version 1.0"** (`LICENSE-RUNTIME.txt`, an additional permission under AGPLv3 §7). The exception
covers the "Runtime Library" (the static C code, headers and helper functions linked or included
into the generated code; every such file carries the notice) and lets the "Target Code" (the
compiled executables) be conveyed "under terms of your choice", its stated intent being "to
allow the creation of closed-source Python applications"; it gives nothing for the compiler
itself (modifying and distributing Nuitka stays AGPL). Two bundled headers carry other notices:
`incbin.h` (Unlicense) and `hedley.h` (CC0). This is the same arrangement as PyInstaller's
GPL-2.0 with its bootloader exception. 4.x is needed: Nuitka 2.8.10, the last Apache-2.0 release,
supports Python 3.14 only partially (`PythonVersions.py`); 4.3.5 lists it as supported.
Accepted (§2, 2026-11-21): the builds ship the exception's text and the notices name the runtime
library; the GPL-3.0 and LGPL-3.0 texts the LGPL asks for ship too (`packaging/licenses/`).

Not shipped, run as the user's own executables: **Stockfish (GPL-3.0-or-later)** and **Maia-3
(AGPL-3.0-only)**, both never bundled (SPEC §12.5). Test data only, never shipped:
`tests/engines/data/stockfish_17_1.json`, Stockfish 17.1's protocol output recorded once (card 10a),
kept by the user's decision (2026-11-20); its provenance is in the file and in §13.7. Syzygy tables: no licence stated, downloaded
by the user's app, never redistributed.

Bundled assets: the bundled sets, openings, endgame pool, ECO table, sounds, goal chime and app
icon are CC0-1.0; piece sets: cburnett (BSD-3-Clause OR GPL-2.0-or-later OR GFDL OR CC-BY-SA-3.0,
redistributed under BSD-3-Clause), celtic and spatial (MIT), chessnut (Apache-2.0), kiwen-suwi
(CC-BY-4.0), rhosgfx (CC0-1.0); mpchess (GPL-3.0-or-later) was bundled too until card 03
removed it (a setting naming it falls back to cburnett). The DejaVu Sans fonts of the charts
and the report PDF (`resources/fonts/`, bundled by cards 14 and 15) are under the Bitstream
Vera / DejaVu licence (permissive).

**Result: nothing GPL, LGPL or AGPL beyond the known ones.** Informational only, none of them
shipped or copyleft of the GPL family: pathspec's MPL-2.0 (a mypy dependency), Nuitka's
AGPL-with-runtime-exception (build tool; its runtime is compiled in under the exception, above),
patchelf's GPL (build tool), cburnett's GPL alternative (we use its BSD-3-Clause option).
Stockfish is GPL like Maia-3 is AGPL, and in the same position: launched, never bundled.

## 7. Doc mentions to update (b)

Every mention of python-chess, matplotlib and PyInstaller (and the APIs/terms that stand for
them) in SPEC.md, CLAUDE.md, README.md and `docs/`. THIRD_PARTY_NOTICES.md is listed too because
the same cards edit it.

| File | Where | Quote | Card |
|---|---|---|---|
| SPEC.md | §1.1, l. 18 | "Python 3.14, PySide6 (Qt Widgets), python-chess." | 11 (done: "the app's own chess core: a Rust extension module behind the Python package `chess_trainer.chesscore`") |
| SPEC.md | §3.5, l. 194 | "**Squares** use python-chess numbering" | 11 (done: `square = 8 × rank + file`, a1 = 0 … h8 = 63) |
| SPEC.md | §3.5, l. 210 | "with python-chess piece types" | 11 (done: pawn 1, knight 2, bishop 3, rook 4, queen 5, king 6) |
| SPEC.md | §3.5, l. 225 | "(python-chess `clean_castling_rights()`)" | 11 (done: the king on e1/e8 and a rook of that side on the right's corner) |
| SPEC.md | §3.5, l. 240 | "stores the en passant square only when python-chess `has_pseudo_legal_en_passant()` is true" | 11 (done: "when a pawn of the side to move attacks it, whether or not taking would leave that side's own king in check") |
| SPEC.md | §3.5, l. 248 | "the decoded board MUST satisfy python-chess `Board.is_valid()`" | 11 (done: a table of the 17 flags with their values, as `status()` implements them, §11.4) |
| SPEC.md | §3.6, l. 258–259 | "using python-chess numbering. Castling is the king's two-square move … as python-chess generates it" | 11 (done: "the square numbering and piece types of §3.5"; castling `e1g1`, `e1c1`, `e8g8`, `e8c8`, never `e1h1`) |
| SPEC.md | §4.2, l. 456–461 | decoded-set cache: "promoted pieces … castling rights as a bitboard" (python-chess's internal fields, not named) | gone: the paragraph went with the cache after 06b (§4.2) |
| SPEC.md | §11, l. 1914–1960 | "Stand-alone builds are made with PyInstaller from the checked-in specs"; `chess-trainer.spec`, `wpset.spec`; the engine environment "from before PyInstaller pointed the library search path at the bundle" (`LD_LIBRARY_PATH_ORIG` …); "Build-only dependencies are the `build` extra (`pyinstaller`, `pillow`)"; "such as PyInstaller's own dependencies" | 16 (04 added the Rust build: done; "Both specs bundle the native module … as a hidden import" goes with the specs) |
| SPEC.md | §12.3, l. 2024 | "(`chess.syzygy.all_dependencies`)" | 08 (done: the dependency rule and the table naming in words) |
| SPEC.md | §12.3, l. 2028 | "the raw Syzygy values (clock-blind, python-chess conventions)" | 08 (done: the WDL and DTZ conventions in words) |
| SPEC.md | §12.3, l. 2041 | "python-chess documents DTZ as possibly off by one ply" | 08 (done) |
| SPEC.md | §12.3, l. 2044 | "en passant (probed by python-chess, including its effect on DTZ)" | 08 (done) |
| SPEC.md | §12.3, l. 2050 | "Thread safety: python-chess probes are thread-safe on distinct board objects but `probe_dtz` pushes and pops moves" | 08 (done: Fathom's process-wide lock and index; the table check before probing added) |
| SPEC.md | §12.6, l. 2162 | "colour swap (python-chess `Board.mirror()`: …)" | 11 (done: the colour swap in words) |
| SPEC.md | §12.13, l. 2358 | "standard Syzygy tables named as in python-chess (`KRPvKR.rtbw`, `.rtbz`)" | 08 (done; "tables found otherwise are not hashed" replaced by the check on first use) |
| SPEC.md | §13.14, l. 3215 | "drawn from the sections with matplotlib's Agg canvas (no `pyplot`, no Qt) as PNG" | 14 (done: "drawn from the sections by the app's own chart code as SVG … rendered in the view with QtSvg"; the PDF's "still drawn with Matplotlib") |
| SPEC.md | §13.14, l. 3225–3226 | "Matplotlib (with NumPy, Pillow and its other dependencies) is a runtime dependency (`about.LIBRARIES`, `THIRD_PARTY_NOTICES.md`, the PyInstaller spec)." | 15 (done: "The PDF embeds the same charts, drawn again on white (§13.15). fontTools is a runtime dependency (…, the PyInstaller spec)"; 16: "PyInstaller spec") |
| SPEC.md | §13.15, l. 3243–3244 | "in DejaVu Sans (from Matplotlib; fpdf2's built-in fonts are Latin-1 only)" | 15 (done: the four DejaVu Sans styles bundled in `resources/fonts`; the charts "the view's SVG charts (§13.14), drawn again on white … embedded as vectors at the full text width") |
| SPEC.md | §15.1, l. 3919 | "(python-chess `Board.is_valid()`: e.g. a king missing, …)" | 11 (done: "the validity rules of §3.5") |
| SPEC.md | §15.2, l. 3964 | "The tree is a `chess.pgn.Game`" | 09b (done: "a game tree as read from PGN") |
| CLAUDE.md | intro, l. 4 | "Python 3.14, PySide6 (Qt Widgets), python-chess." | 11 (done: "our own chess core: a Rust extension module (PyO3) behind the facade `chess_trainer.chesscore`") |
| CLAUDE.md | Commands, l. 35 | "# PyInstaller + Pillow, pinned" | 16 |
| CLAUDE.md | Commands, l. 37–38 | "`.venv/bin/pyinstaller --noconfirm --clean packaging/chess-trainer.spec`", "… `wpset.spec`" | 16 |
| CLAUDE.md | Layout, l. 79 | "packaging/     PyInstaller specs: app and wpset CLI (SPEC §11)" | 16 |
| CLAUDE.md | Player evaluation, l. 121 | "stats/  report statistics (no numpy/scipy)" | 15 (done: kept, still true) |
| CLAUDE.md | Player evaluation, l. 127 | "charts.py, pdf.py     matplotlib (Agg) charts, fpdf2 PDF" | 14 (done: a `svg_charts/` line; "the PDF's matplotlib (Agg) charts"), 15 (done: "pdf.py  fpdf2 PDF from report JSON, the SVG charts as vectors"; `svg_charts/` "(view and PDF)") |
| CLAUDE.md | Assets and licensing, l. 222 | "(the build copies its metadata from there)" (PyInstaller's `copy_metadata`) | 16 (keep true for Nuitka) |
| CLAUDE.md | Code style, l. 235–236 | "python-chess conventions everywhere: square numbering a1 = 0 … h8 = 63, `chess.Move` / `chess.Board` as the in-memory types." | 11 (done: `chess_trainer.chesscore` conventions, the facade only, the guard; also the generator command and the bridge's layout line removed, a Testing rule on the frozen recordings added) |
| README.md | intro, l. 10 | "(Python 3.14, PySide6, python-chess)" | 11 (done: "PySide6 and its own chess core in Rust") |
| README.md | Running from source, l. 19–29 | setup commands (no Rust yet) | 04 (rustup + C compiler: done) |
| README.md | Building, l. 208–227 | "PyInstaller turns the app into a stand-alone program"; the `.spec` list; "installs PyInstaller and Pillow" | 16 |
| README.md | macOS / Windows / Linux, l. 234–235, 255–256, 272–273 | `pyinstaller --noconfirm --clean packaging/…spec` | 16 |
| README.md | Installing on Linux, l. 287– | install.sh next to the PyInstaller output | 16 (check paths) |
| README.md | Updating the pinned versions, l. 328– | re-pin and `tests/test_about.py` | 04 (Rust crates and toolchain: done), 15 (done: nothing to change, the steps name no package), 16 (as their dependencies change) |
| docs/endgames/DESIGN.md | §4.3, l. 152 | "(`chess.flip_horizontal`), bit 1 = colour swap (python-chess `Board.mirror()` …" | 11 (done: `chesscore.flip_horizontal`, `chesscore.Board.mirror()`, SPEC §12.6) |
| docs/endgames/DESIGN.md | §5.1, l. 254 | "python-chess `analysis(…, multipv=10)` gives the …" | 10b (done: "the UCI client's (`chesscore.engine`) `analysis(…, multipv=10)`") |
| docs/endgames/DESIGN.md | §5.4, l. 291–302 | Protocols typed `chess.Move` / `chess.Board` | 07b (done: `chesscore.Move` / `chesscore.Board`) |
| docs/endgames/DESIGN.md | §5.4, l. 309 | "the real classes wrap python-chess `chess.engine.SimpleEngine`" | 10b (done: "the core's UCI client (`chesscore.engine.UciEngine`)") |
| docs/endgames/spike.md | l. 40 | "(`torch`, `numpy`, `python-chess`, `huggingface-hub`)" | none (Maia-3's own dependencies) |
| docs/endgames/spike.md | l. 325 | "**8,467 games/s** on 10 processes (python-chess)" | none (historical measurement); 11 noted the deleted scripts (l. 8 and the appendix: done) |
| docs/player_eval/DESIGN.md | l. 21 | "`moves: tuple[chess.Move, ...]`" | 07c (done: `chesscore.Move`) |
| docs/player_eval/DESIGN.md | l. 123 | "`chess.engine.SimpleEngine` processes" | 10b (done: "`chesscore.engine.UciEngine` processes") |
| docs/player_eval/DESIGN.md | l. 130–131 | "`charts.py`: matplotlib charts … using the `Agg` backend only, returning PNG bytes" | 14 (done: `svg_charts/` for the view, `charts.py` for the PDF), 15 (done: `svg_charts/` for both) |
| docs/player_eval/DESIGN.md | l. 133–134 | "New runtime deps: `matplotlib`, `fpdf2` (Pillow and numpy come with matplotlib)" | 15 (done: "`fpdf2` (with Pillow) and `fonttools`; matplotlib … left with numpy") |
| docs/sync/DESIGN.md | — | no mention | — |
| THIRD_PARTY_NOTICES.md | l. 62 | the `mpchess/*.svg` row | 03 (done, with "Six further piece sets" → "Five") |
| THIRD_PARTY_NOTICES.md | l. 109 | "The PyInstaller builds (`packaging/`, SPEC §11) bundle these libraries" | 16 |
| THIRD_PARTY_NOTICES.md | l. 116 | the python-chess row | 11 (done: removed) |
| THIRD_PARTY_NOTICES.md | l. 121–130, 133 | the Matplotlib rows and "embed the DejaVu Sans fonts that ship with Matplotlib" | 14 (done: section "DejaVu Sans", the note names it), 15 (done: the Matplotlib, NumPy, contourpy, Cycler, kiwisolver, packaging, pyparsing and python-dateutil rows removed, Pillow "(with fpdf2)", fontTools "(chart text; also with fpdf2)", the note: PDFs embed the bundled DejaVu Sans; the "DejaVu Sans" section lists four files) |

## 8. Layout (c)

### 8.1 Where things live

```
rust-toolchain.toml          the exact stable toolchain, 1.100.0 (≥ 1.85, PyO3 0.30's MSRV;
                             §8.9), profile minimal + rustfmt, clippy; at the repo root, not in
                             rust/, because rustup looks for it from the current directory
                             upwards and every command runs from the root with --manifest-path
                             (card 04's deviation, accepted)
rust/                        Cargo workspace (not a Python package)
  Cargo.toml                 [workspace] members = ["core", "py"], resolver = "3";
                             [workspace.package] version = "0.0.0", edition = "2024",
                             publish = false; [profile.release] panic = "unwind",
                             strip = "debuginfo" (card 16; was debug = "line-tables-only")
  Cargo.lock                 committed (reproducible builds; the hook builds it --locked)
  deny.toml                  cargo-deny: licence allowlist, no git or unknown sources
  core/                      crate `chesscore` (rlib, no PyO3): board, move generation,
                             FEN/SAN/UCI (05a, §11), the .wpset codec (06a), PGN (09a, §12),
                             Syzygy (08); unit, perft, golden-fixture and garbage-input
                             tests; `cargo test` needs no Python
    vendor/fathom/           Fathom (MIT) at commit c9c6fef, copied unchanged: LICENSE,
                             src/tbprobe.c, tbchess.c, tbprobe.h, tbconfig.h; VENDORED.md
                             (provenance, SHA-256 of each file; §8.8)
    fathom/stdendian.h       ours: the byte-order header tbprobe.c includes (Fathom's own copy
                             is public domain, not vendored; §8.8)
    build.rs                 compiles Fathom with the `cc` crate (card 08)
    src/fathom.rs            the crate's only `unsafe`: the calls into Fathom, one process-wide
                             lock; src/syzygy.rs the safe layer (names, probes, §8.8)
  py/                        crate `chesscore-py` (cdylib, [lib] name = "_chesscore",
                             test = false): PyO3 bindings only — argument conversion, GIL
                             release, error mapping; tested from Python (a Rust test binary
                             would have to link libpython). Depends on `chesscore` from card 05b
                             (card 04 left the dependency out: cargo 1.100 warns on an unused
                             one): src/lib.rs (the module, free functions), board.rs (`Board`),
                             convert.rs (what crosses), errors.rs (§11.10)
    build.rs                 embeds the build id, a hash of the sources (§8.4)
src/chess_trainer/
  _chesscore.pyi             hand-written stub of the compiled module (incl. its `__all__`)
  _chesscore.<EXT_SUFFIX>    the compiled module (built, gitignored: e.g.
                             _chesscore.cpython-314-x86_64-linux-gnu.so, .pyd on Windows)
  chesscore/                 the facade package (core, Qt-free): __init__.py (the public
                             names, `build_id`), and from card 05b _guard.py (`_native`,
                             `NativePanicError`, the move error classes), _types.py
                             (constants, `Move`, `Piece`, `SquareSet`, `Status`, tables),
                             _board.py (`Board`) (§11.10), _wpset.py (06a), syzygy.py (08,
                             §8.8), pgn.py (09a, §12), engine.py (10a, the pure Python UCI
                             client, §13)
  _chess_bridge.py           temporary adapters (§9.3), from card 05b; deleted by card 11
  py.typed                   already present
hatch_build.py               build hook (§8.3)
```

### 8.2 The facade and the compiled module

- The compiled module is **`chess_trainer._chesscore`**, a file in the package directory.
- The facade is the package **`chess_trainer.chesscore`**. Its submodules mirror python-chess's
  split (`chesscore`, `chesscore.pgn`, `chesscore.syzygy`, `chesscore.engine`) so that migrating
  a module is an import change (`import chess` → `from chess_trainer import chesscore`) plus
  mechanical renames.
- **Only the facade imports `_chesscore`.** Card 04 adds a guard to `tests/test_package.py`
  (AST: no module outside `chess_trainer/chesscore/` imports `chess_trainer._chesscore`) and adds
  `chesscore` to `CORE_PACKAGES` (Qt-free).
- The facade is where invariant 5 meets Python: every native entry point is wrapped; Rust errors
  arrive as the module's own exception types and PyO3's `PanicException` (a `BaseException`,
  re-exported by the module so the facade can name it) is caught there and raised as the caller's
  existing problem class (`SetFileError`, `PgnError`, `GameFileError`, …). Release builds keep
  `panic = "unwind"` (never `abort`), or a panic would kill the process instead.
- **As built (card 04):** every facade function calls the native one through
  `_native(function, *args)`, which turns `_chesscore.PanicException` into
  `chesscore.NativePanicError(RuntimeError)` (message = the panic's, `__cause__` = the
  `PanicException`). Callers that read untrusted input catch `NativePanicError` next to the
  module's own error types and raise their problem class. The hidden, test-only
  `_chesscore._panic_for_tests(message)` (wrapped as `chesscore._panic_for_tests`) proves the
  path (`tests/chesscore/test_native.py`); the panic message also goes to stderr through Rust's
  default panic hook.
- Long native loops release the GIL (`Python::detach`, PyO3's name since 0.26 for the former
  `allow_threads`); bulk calls take and return bytes, ints and tuples (invariant 6).

### 8.3 Build backend and the one version

Today `pyproject.toml` uses **hatchling** with `dynamic = ["version"]` and
`[tool.hatch.version] path = "src/chess_trainer/__init__.py"`; the About dialog and the logs read
`__version__` directly, the save files write it (`savefile/*.py`), the PyInstaller spec parses it
with a regex, and `importlib.metadata.version("chess-trainer")` agrees because hatch wrote it.
maturin as a PEP 517 backend could only take a dynamic version from `Cargo.toml` (maturin's
metadata docs: `version` comes from `package.version` when `[project]` lists it as dynamic; it has
no `attr`/file source), which would make Cargo.toml the version. So:

- **hatchling stays the build backend**; `dynamic = ["version"]` and `[tool.hatch.version]` stay
  exactly as they are. `__version__` remains the only version.
- **maturin is a build requirement** and builds the extension from a **hatch build hook**
  (`hatch_build.py`, hatchling's built-in `custom` hook):

  ```toml
  [build-system]
  requires = ["hatchling==1.33.0", "maturin==1.16.0"]   # card 04's exact pins
  build-backend = "hatchling.build"

  [tool.hatch.build.targets.wheel.hooks.custom]         # hatch_build.py

  [tool.maturin]                                        # read by the hook and by `maturin develop`
  manifest-path = "rust/py/Cargo.toml"
  module-name = "chess_trainer._chesscore"
  python-source = "src"
  ```

  The hook's `initialize(version, build_data)` runs `maturin build --release --locked
  --interpreter <sys.executable> --compatibility off --out <tmp>` (from the repo root, so
  rustup reads `rust-toolchain.toml`; maturin from PATH, which pip and build put the isolated
  environment's scripts on, else next to the interpreter) and takes
  `chess_trainer/_chesscore<EXT_SUFFIX>` out of the wheel maturin wrote (maturin's own wheel is
  thrown away, so its version is irrelevant; it also holds the Python sources and the stub,
  which the hook ignores). `--locked` builds exactly `Cargo.lock`, which the About rows are
  checked against; `--compatibility off` skips the manylinux audit of the throw-away wheel. For
  a normal wheel it adds the file through `build_data["force_include"]` and sets
  `build_data["pure_python"] = False`, `build_data["infer_tag"] = True` (a
  `cp314-cp314-<platform>` wheel). Under pip, hatchling defines no metadata hooks, so pip
  builds the wheel once while "preparing metadata" and reuses it: one maturin run per install.
  For an editable install (`version == "editable"`) it copies the file into
  `src/chess_trainer/` (a new file replacing the old, so a running app keeps its loaded copy),
  where the editable `.pth` (which
  points at `src`) finds it. If `cargo` is missing the hook fails with one line naming rustup
  and CLAUDE.md (`raise SystemExit`); before that it looks in `$CARGO_HOME/bin` and
  `~/.cargo/bin`, which a shell started from a desktop launcher often lacks, and puts that
  directory on maturin's PATH. hatchling's inferred tag is `cp314-cp314-linux_x86_64` on Linux
  (not manylinux). **Verified on Linux only; the Windows (`.pyd`) and macOS paths are written
  but unverified** (card 16 builds on those).
- **Cargo.toml version policy**: `version = "0.0.0"` and `publish = false`, never changed;
  nothing reads it. A test (card 04) asserts it stays `0.0.0` so nobody mistakes it for the app's
  version. Crates are internal; cargo-deny ignores private crates (`[licenses] private = { ignore
  = true }`).
- `pip install -e ".[dev]"` therefore builds everything in one step (build isolation installs
  hatchling and maturin; `cargo`/`rustc` come from rustup). The About dialog keeps reading
  `__version__` and `importlib.metadata` keeps agreeing (checked: fresh venv and wheel both say
  0.15.0).
- **Crate rows (card 04, instead of a list the module embeds):** `about.CRATES`, a tuple of
  `_Crate(name, crate, version, license, source)` kept apart from `about.LIBRARIES`, because
  the PyInstaller spec runs `copy_metadata()` on every `LIBRARIES` entry and the About dialog
  would read their versions from distribution metadata, which crates do not have. The
  versions are constants. Reading them from the module would need the app to import it, which
  card 04 forbids, and a constant is enough because `tests/test_about.py` checks it.
  `library_credits()` returns the `LIBRARIES` rows, then the `CRATES` rows, with the version
  as detail. The rule: **the Rust standard library (version = the toolchain pin) plus every
  crate in the cdylib's normal, non-proc-macro dependency graph on the shipped targets**
  (`cargo tree --manifest-path rust/Cargo.toml -p chesscore-py -e normal,no-proc-macro
  --target all`; x86_64/aarch64 Linux, x86_64/aarch64 macOS and x86_64 Windows all give
  `pyo3`, `pyo3-ffi`, `libc`, `once_cell`). Proc-macro and build-only crates run only while
  compiling; cargo-deny vets them but the notices don't list them. `tests/test_about.py` walks
  `rust/Cargo.lock` with tomllib (no cargo at test time) from `chesscore-py`: every reachable
  registry crate must be in `CRATES` at its locked version or in the test's `NOT_LINKED` set
  (each with why, like `LEFT_OUT` for Python packages). It also checks the std row against
  `rust-toolchain.toml` and the notices' "| Crate | Licence | Source |" table by name, licence
  and source. Card 08's `cc` is a build dependency and goes into `NOT_LINKED`; Fathom (vendored C,
  linked) gets a `CRATES`-style row of its own (or a `LIBRARIES` row with
  `distribution=None`), whichever card 08 finds simpler. *As built (08)*: `cc`,
  `find-msvc-tools` and `shlex` in `NOT_LINKED`; Fathom in a tuple of its own,
  `about.VENDORED` (`_Vendored(name, version = the abbreviated commit, licence, author,
  source)`), listed by `library_credits()` after `CRATES`, and in its own table "| Code |
  Licence | Source |" of `THIRD_PARTY_NOTICES.md` with the MIT notice and its copyright lines.
  `tests/test_about.py` checks the table, the folder's `VENDORED.md` (commit, files, SHA-256)
  and the copyright lines (a `LIBRARIES` row with `distribution=None` would have shown
  Python's version).
- `.gitignore` already ignored `*.so` and `target/` (which covers `rust/target/`); card 04
  added `*.pyd` (Windows) and `*.dylib`.
- Card 04 verified the hook with maturin reading a `[project]` table it does not own (`dynamic
  = ["version"]` → maturin's throw-away wheel is `chess_trainer-0.0.0-…`): no problem, so the
  fallback (`cargo build --release` with PyO3's extension-module linking, copying the cdylib
  to `_chesscore<EXT_SUFFIX>`) was not needed. maturin sets `PYO3_BUILD_EXTENSION_MODULE`
  itself, so `chesscore-py` doesn't enable PyO3's `extension-module` feature.

### 8.4 Edit-and-rebuild loop

- Python facade or app code: nothing to rebuild (editable install).
- Rust: `.venv/bin/maturin develop --skip-install --release` (maturin also goes into the `dev`
  extra) rebuilds `src/chess_trainer/_chesscore*.so` in place, incrementally; then rerun
  pytest/the app. Rerunning `.venv/bin/pip install -e ".[dev]"` also works (slower).
- Tests and the app use the release profile (the chess core is hot in the slow tests). Card 16
  replaced its `debug = "line-tables-only"` with `strip = "debuginfo"`: the module went from
  9,172,464 to 1,456,664 B (line tables, mostly the standard library's; card 04 measured 5.7 MB
  when the module held nothing but a smoke function). What the line tables bought was line
  numbers in `RUST_BACKTRACE` frames; a panic's message still names its file, line and column
  (`py/src/lib.rs:69:9`, compiled in by `#[track_caller]`, not debug information) and the
  backtrace keeps the function names (the symbol table stays; fully stripped it is
  1,086,984 B). Panics on input data are forbidden anyway (invariant 5), so the message is what
  a bug report carries. For line numbers while debugging, build with
  `CARGO_PROFILE_RELEASE_STRIP=none CARGO_PROFILE_RELEASE_DEBUG=line-tables-only
  .venv/bin/maturin develop --skip-install --release`.
- A stale `.so` silently tests old Rust. Card 04's check: `rust/py/build.rs` embeds
  `CHESSCORE_BUILD_ID`, a 64-bit FNV-1a hash (16 hex digits) over `Cargo.toml`, `Cargo.lock`
  and every `.rs`, `.c` and `.h` under `rust/` outside `target` and hidden directories, in
  byte order of their relative `/` paths. Each file contributes its path, a NUL, its length
  (u64 LE) and its bytes. `_chesscore.build_id()` returns it, and
  `tests/chesscore/test_native.py` computes the same hash from the checkout and fails with the
  rebuild command. build.rs reruns when anything in `rust/` but `target/` changes. Measured:
  after a one-line edit in `core` or `py`, `maturin develop --skip-install --release` takes
  0.4 s; the first `pip install -e ".[dev]"` in a fresh venv takes 20 s with an empty target
  directory and pip's cache warm (the Rust release build is 6 s of it); rerunning it in `.venv`
  with the target directory warm takes 2 s.

### 8.5 Stubs and type checking

- `src/chess_trainer/_chesscore.pyi` (hand-written, strict) + the existing
  `src/chess_trainer/py.typed`; mypy reads the stub, the facade is ordinary typed Python.
- Stub check (invariant 1): `.venv/bin/python -m mypy.stubtest chess_trainer._chesscore
  --mypy-config-file pyproject.toml` (an allowlist file in `rust/` only if PyO3 forces one).
  None needed so far. PyO3 gives the module an `__all__` listing every export, private ones
  included, so the stub declares it too.
- `hatch_build.py` is type-checked too (`[tool.mypy] files`); hatchling is in the `dev`
  extra for that.

### 8.6 Checks and where they run

There is no CI in the repo; checks run on the developer's machine and are listed in CLAUDE.md's
Commands ("all checks must pass before a change is done"). From card 04:

```bash
cargo fmt --manifest-path rust/Cargo.toml --all --check
cargo clippy --manifest-path rust/Cargo.toml --workspace --all-targets -- -D warnings
cargo test --manifest-path rust/Cargo.toml --workspace
cargo deny --manifest-path rust/Cargo.toml check licenses bans sources   # cargo install --locked cargo-deny
.venv/bin/python -m mypy.stubtest chess_trainer._chesscore --mypy-config-file pyproject.toml
```

`rust/deny.toml` allows exactly the licences of invariant 4: `MIT`, `Apache-2.0`,
`BSD-2-Clause`, `BSD-3-Clause`, `ISC`, `Zlib`, `Unicode-3.0` (and `Unicode-DFS-2016` if a crate
still uses it), `CC0-1.0`; anything else (e.g. `Apache-2.0 WITH LLVM-exception`) is a decision
for the user, not a quiet addition. As built (card 04): no crate uses `Unicode-DFS-2016`, so it
is not on the list; `unused-allowed-license = "allow"` keeps the rest without warnings;
`private = { ignore = true }`, `allow-wildcard-paths = true` (our path dependencies),
crates.io as the only registry and no git sources.

**The one exception (user's decision, 2026-11-18):** `target-lexicon` (0.13.6), licence
`Apache-2.0 WITH LLVM-exception`, allowed for that crate only by a
`[[licenses.exceptions]]` entry in `rust/deny.toml`; the global allowlist stays exactly the
list above. Why: PyO3's `pyo3-build-config` always depends on it, so PyO3 can't be used
without it. It is build-only: it runs while compiling and is not linked into the module, so
by §8.3's crate-row rule it gets **no** About or notices row (it is in `tests/test_about.py`'s
`NOT_LINKED`). It is **not a precedent**: any other crate that fails the allowlist, build-only
or not, is again the user's decision.

Fathom is vendored C, not a crate: its `LICENSE` sits next to it, and its row is in
`THIRD_PARTY_NOTICES.md` and the About list (card 08: `about.VENDORED`, §8.3). Its build
crate `cc` (with `find-msvc-tools`, `shlex`; all MIT OR Apache-2.0) passes `cargo deny`
unchanged.

### 8.7 PyO3 and Python 3.14

PyO3 0.25.0 (May 2025) first supported 3.14 betas; 0.27.0 (2025-10-19) is the first release
tested against 3.14.0 final; the current release is **0.30.1 (2026-10-14), MSRV Rust 1.85**
(0.30.0 never reached crates.io; 0.30.1 is the same code, says its changelog). Card 04 pins
`pyo3 = "0.30.1"`. No `abi3`: the app ships one interpreter, so a `cpython-314` build is
simpler and allows the full API. PyO3 ≥ 0.28 declares modules
free-threading-compatible by default; we build for the regular (GIL) interpreter, but `#[pyclass]`
types with interior mutability must still be `Sync` or marked `unsendable`.

### 8.8 Fathom (card 08)

*The plan* (card 01): vendor `github.com/jdart1/Fathom` (MIT) at a pinned commit into
`rust/core/vendor/fathom/`, compile it with `cc` from `rust/core/build.rs`, and settle Fathom's
global state, its thread safety, MSVC's C11 atomics and the DTZ conventions. *As built* (card 08):

**What is vendored.**
- Upstream `https://github.com/jdart1/Fathom`, commit `c9c6fef0dddc05d2e242c183acf5833149ab676d`
  (2025-12-23), fetched into an empty scratch directory. Copied unchanged into
  `rust/core/vendor/fathom/`, at their upstream paths: `LICENSE`, `src/tbprobe.c` (which
  includes `src/tbchess.c`), `src/tbchess.c`, `src/tbprobe.h`, `src/tbconfig.h`.
- `VENDORED.md` there records the URL, the commit, every file with its SHA-256 and what was left
  out. `tests/test_about.py` checks the hashes, so an edit or an unrecorded file fails.
- **Licence check**: `LICENSE` is MIT (Ronald de Man 2013–2018, basil00 2015, Jon Dart
  2016–2025), and each copied file's header carries the MIT notice; none mentions the GPL.
  Fathom's README says the probing code derives from Cfish's `tbprobe.c`, which Ronald de Man
  released for unrestricted use, and the board code is basil00's MIT code: nothing comes from
  Stockfish's GPL `tbprobe`.
- **Not vendored: `src/stdendian.h`**, whose header says "Public Domain" (a gist by Michael
  Clark), not MIT. The user's decision (2026-11-19): write our own. `rust/core/fathom/stdendian.h`
  supplies the byte order and 16/32/64-bit swaps that `tbprobe.c` uses, and stops a big-endian
  build. `tbprobe.c` includes it with quotes; the vendored folder has none, so the include path
  finds ours. Also left out: `src/apps/`, `Makefile`, `README.md`.

**Build.**
- `rust/core/build.rs` uses `cc` 1.11.2, a build-only crate (with `find-msvc-tools` and `shlex`;
  in `tests/test_about.py`'s `NOT_LINKED`; `cargo deny` passes). It compiles `tbprobe.c` alone
  into `libfathom.a`, linked into `chesscore`.
- Include path: `fathom/` (ours) before `vendor/fathom/src` (`tbprobe.h` includes
  `<tbconfig.h>`). `TB_NO_HELPER_API` drops Fathom's unused helpers.
- Flags: `-std=gnu11 -w` with gcc and clang (C11 `<stdatomic.h>`, POSIX `mmap` and `pthread`);
  `/std:c11 /experimental:c11atomics /w` with MSVC (Visual Studio 2022 17.5 or later; current
  Fathom has no no-atomics configuration). Warnings are off for the vendored code only.
- `NDEBUG` is not defined, so Fathom's `assert`s stay on: a table that failed one (it never
  reaches Fathom, below) would stop the process with a message rather than read out of bounds.
  Optimisation follows the cargo profile.
- Verified on Linux (gcc 15.2). macOS (clang, Fathom's POSIX code) and Windows (MSVC, Fathom's
  Win32 mutexes and file mapping) are written but not built: card 16.
- The build id (§8.4) already hashes every `.c` and `.h` under `rust/`.

**Code.**
- `rust/core/src/fathom.rs` holds the crate's only `unsafe`. The crate went from
  `forbid(unsafe_code)` to `deny`, because `forbid` cannot be lifted for one module; this module
  has `allow` and a `SAFETY` comment per call. It declares `tb_init`, `tb_probe_wdl_impl` and
  `tb_probe_root_impl`. The header's `tb_probe_wdl`/`tb_probe_root` are `static inline`
  wrappers that refuse castling rights and, for WDL, a non-zero halfmove clock: we refuse
  castling ourselves and always pass a zero clock.
- `rust/core/src/syzygy.rs` is the safe layer. The names: `material_key`, `is_tablename`,
  `dependencies`. `Tables` (`open`, `close`, `probe_wdl`, `probe_dtz`, `probe_root`) and
  `ProbeError`.
- Before every Fathom call, `check` refuses castling rights and more than 7 pieces (python-chess's
  `KeyError` texts) and invalid positions (`MissingTableError`). So Fathom only sees what its
  fixed-size move arrays (`TB_MAX_MOVES`, `TB_MAX_CAPTURES`) are sized for.
- Bindings (`rust/py/src/syzygy.rs`): a frozen pyclass `Tablebase(directory=None)` whose probes
  release the GIL; `TableError(kind, message)`; and `syzygy_key`, `syzygy_dependencies`
  (GIL released), `syzygy_is_tablename`.
- `dependencies` refuses a material of more than 7 pieces (`ValueError` in Python), where
  python-chess computes the closure: no such table exists, and the closure grows
  combinatorially (a 26-piece key took 90 s and gigabytes, a full board never finished). The
  tablebase service checks the piece count before it asks (`MISSING_TABLES` naming the key).
- Facade `chess_trainer.chesscore.syzygy`, with python-chess's names:
  - `Tablebase()`; `add_directory(directory)`, one directory per instance, which returns the
    number of table files; `probe_wdl`, `probe_dtz`, `close`, and a context manager.
  - `open_tablebase`, `calc_key`, `all_dependencies`, and `is_tablename` with python-chess's
    keywords.
  - `MissingTableError(KeyError)`.
  - Added: `probe_root(board)` → `RootProbe(dtz, moves)`, each `RootMove(move, dtz, zeroing,
    end)` in `legal_moves` order, `end` a `MoveEnd` (none, checkmate, stalemate, insufficient
    material). It is one native call per position.

**Names** were matched to python-chess by observing it, never by reading its code:
- `is_tablename` against every string of up to 7 characters over `KQRBNPvx` with six keyword
  combinations: 14.4 million cases, no difference.
- `all_dependencies` against every material of up to 7 pieces (3,003), and `calc_key` against
  the fixtures.
- The rules: a material key is White's pieces, `v`, Black's, each in `K Q R B N P` order. A
  table name puts the side with more pieces first; between equal counts, the side with the
  stronger pieces (Q > R > B > N > P). The dependencies close under captures of non-kings and
  promotions, with KvK left out. `is_tablename` wants two non-empty sides of piece letters;
  with `one_king`, each side starts with `K` and the name is not KvK; then the piece count; then,
  if `normalized`, sorted sides with the stronger side first.

**From Fathom to python-chess's raw values** (also in `syzygy.rs`):
- **WDL** is `tb_probe_wdl_impl` minus 2. It is clock-blind like the raw value.
- **DTZ** comes from `tb_probe_root`, which first runs Ronald de Man's `probe_dtz` (the algorithm
  python-chess's probe follows: capture resolution, en passant, the off-by-one) and then probes
  every legal move. Its result holds |DTZ| and a WDL computed from the DTZ, whose sign is the
  DTZ's. A root without moves comes back as `TB_RESULT_CHECKMATE` (raw DTZ −1, python-chess's
  value, §5.6) or `TB_RESULT_STALEMATE` (0).
- **Per move**, Fathom gives the DTZ counted from the root, for the mover:
  - 1 for a mate;
  - after a zeroing move, −1, −101, 0, 101 or 1 from the child's WDL (win, cursed win, draw,
    blessed loss or loss for the opponent);
  - after any other move, the child's DTZ, negated and one ply further from 0.
- That is the service's `MoveEval.dtz` exactly. `tablebase/service.py` recovers the child's raw
  DTZ for the clock judgement:
  - after a non-zeroing move, it is exact;
  - after a zeroing move, Fathom gives only the child's WDL, so the service uses a DTZ with the
    same sign and on the same side of 100. That is all a judgement at clock 0 reads, because a
    win's raw DTZ is within 1…100 exactly when its WDL is 2 (likewise for losses, cursed wins
    and blessed losses). Every pin and both dumps below agree.
- Per-move results are matched to our legal moves by from, to and promotion. A count or a move
  that does not match is `ProbeError::Inconsistent`, a `MissingTableError`; it has never
  happened.
- No raw value differs on a valid position:
  - `tests/chesscore/test_golden_syzygy.py` passes for both implementations, so the 74 chesscore
    skips are gone;
  - `rust/core/tests/syzygy.rs` checks the same fixture plus the service's per-move DTZ from
    `probe_root`;
  - a throw-away differential matched python-chess byte for byte on 56,084 positions: 20,000
    seeded random valid ≤ 5-piece positions (382 with an en passant square, 23 cursed or
    blessed), the fixture positions, and every fourth ≤ 5-piece pool position in all four
    orientations with all its children.
- **Invalid positions** differ, and nothing probes them. python-chess's values there are
  accidents of its search: `4k3/8/8/8/8/8/8/P3K3 w` (a pawn on the first rank) and
  `3kk3/8/8/8/8/8/8/4K3 w` probe 0/0; `4k3/4Q3/8/8/8/8/8/4K3 w` (the side not to move in check)
  raises `MissingTableError` for "KQv" after "capturing" the king. The facade raises
  `MissingTableError` for every invalid board, because Fathom's own validity check is weaker
  and some invalid boards are unsafe to hand it. The service checks `is_valid()` first, and the
  golden tests skip invalid positions.

**Global state and locking** (also in `fathom.rs`):
- Fathom keeps one process-wide index. `tb_init(path)` indexes a directory, opening each table
  file only to check its size, and probes map the tables they need lazily.
- Every call into Fathom happens under one Rust `Mutex` (`fathom::STATE`); a `Prober` exists
  only while it is held. So `tb_init` never runs during a probe, and the root probe, which
  Fathom says is not thread-safe, is serialised. The WDL probe, which is thread-safe, goes
  through the same lock: one rule, and a probe takes microseconds.
- The index follows the `Tables` probing. It is rebuilt when another directory probes, or a
  `Tables` opened after the last rebuild (a generation number): a finished download or a new
  settings folder is seen by the next service. It is freed when the last `Tables` closes.
- **A Fathom quirk found here**: freeing is `tb_init("")`, which unmaps every table but leaves
  the hash index pointing at the freed entries, and the path list freed. A probe after it
  segfaulted: a facade test caught it. So nothing probes until `tb_init(path)` has rebuilt the
  index, and a `Tables` without a usable directory never calls Fathom; it answers bare kings,
  the one position Fathom needs no table for, itself (0/0, every move 0). Pinned by
  `probes_after_the_last_close_are_safe` (Rust) and the facade tests.
- The bindings call `py.detach` before taking the lock, and nothing under the lock takes the
  GIL, so they cannot deadlock.
- **Our threads**:
  - In the app, only the endgame session's worker thread probes. `start_engines` creates the
    session's one service on the worker; the endgame page (`ui/endgame_view.py`) creates none;
    the settings Engines tab uses only `TablebaseStore`, which downloads and checks files and
    never opens a service (`open_service` is used by tests only).
  - A session closing while the next one starts may leave two services on one folder for a
    moment. The newer one's first probe rebuilds the index, and the older one keeps working on
    it.
  - The pool scripts' `multiprocessing` workers (`scripts/endgame_pool/sim.py`'s `JudgePool`;
    `forkserver` on Linux since Python 3.14, `spawn` on macOS and Windows) each create their
    own service in their own process, so each has its own Fathom; the parent never probes.
  - `tests/tablebase/test_tablebase_service.py`'s eight-thread test and
    `tests/chesscore/test_syzygy.py`'s two-directory thread test match one thread's results.

**Untrusted table files** (invariant 5; the user's decision, 2026-11-19: "hash on first use"):
- Fathom does not bounds-check what it reads. Corrupt header fields become wild offsets; a
  symbol count trips an `assert` (abort); a failed `mmap` calls `exit()`.
- Table files reach it from:
  - the app's download folder (`user_data_dir/tablebases`; each file checked for size and
    SHA-256 as it arrives, `tablebase/store.py`);
  - a user-chosen folder (`engines.syzygy_path`, never checked before);
  - `data/syzygy` (dev only; `scripts/fetch_tablebases.py` checks it against
    `scripts/tablebases.sha256`, the same hashes).
- The tablebase service, the app's only way to Fathom, checks before every probe that every
  table the probe may read matches the bundled manifest (both files, size and SHA-256): the
  position's own table and every table reachable by captures and promotions, a superset of
  what Fathom opens for it.
- Each file is hashed once per run, keyed by path, size and modification time, the first time
  a probe needs it. The service also remembers each checked material key.
- A table that fails, or is not in the manifest (more than 5 pieces), is `MISSING_TABLES` with
  the table names, and the judge uses Stockfish, as SPEC §12.13 already promised. Today that
  promise did not hold: python-chess raised `ValueError`, `OSError`, `struct.error` or
  `IndexError` on a damaged file, which the session worker's last guard turned into `CRASHED`,
  or it returned wrong values (a zeroed tail of a WDL file).
- `supports()` and `tables` stay name-based (`tests/tablebase/test_tablebase_support.py` builds
  services on empty files). `tb_init` only opens, `fstat`s and closes the files it indexes
  (printing "Incomplete tablebase file" for a size that is not 16 mod 64), so an unchecked file
  is never read.
- Tests: `tests/tablebase/test_tablebase_files.py` covers a damaged body behind an intact header
  (only the hash shows it), a truncated file, a table not in the manifest, and a restored file
  hashed again.
- Cost: hashing runs at about 334 MiB/s on the reference machine. The median dependency closure
  is 5.5 MiB (about 16 ms); the largest, KPPvKP, is 850 MiB (about 2.5 s), once per run; all 290
  files take 2.8 s.
- **Residual risk**:
  - (a) a file changed during a run after it was hashed: truncated in place while mapped
    (`SIGBUS`, which python-chess's `mmap` shared), or replaced between hashing and Fathom's
    first open;
  - (b) Fathom's `exit()` if mapping a checked file fails (address space or memory exhausted);
  - (c) the facade trusts the directory it is given (only the service, the golden tests and
    the scripts use it, the last two on `data/syzygy`);
  - (d) a bug in Fathom itself on valid tables (mature, widely used code).

**Platform notes for card 16.**
- Fathom takes a list of directories separated by `:` (`;` on Windows), so a folder whose path
  contains one holds no tables for it. The facade then probes nothing: `MISSING_TABLES`, and
  Stockfish judges. Stockfish's `SyzygyPath` has the same limit.
- On Windows, Fathom opens files with `CreateFileA` (`_UNICODE` not defined), so a non-ASCII
  folder path (a user name with accents in the default download folder) works only if the
  process code page is UTF-8. The packaged app's manifest can set that (`activeCodePage`);
  otherwise the tables are not found (`MISSING_TABLES`, never a crash).
- `THIRD_PARTY_NOTICES.md`, which holds Fathom's MIT notice, is not bundled in builds today. A
  binary distribution must ship that notice.

### 8.9 What each build machine needs

- **rustup** (installs the toolchain `rust/rust-toolchain.toml` names, with rustfmt and clippy)
  and **cargo-deny** (`cargo install --locked cargo-deny`).
- **A C compiler** for Fathom, for linking and for Nuitka's output (card 16): Linux gcc or
  clang (`build-essential`), macOS the Xcode Command Line Tools (clang, `otool`, `codesign`),
  Windows Visual Studio Build Tools with "Desktop development with C++" (also what Rust's MSVC
  target links with; 2022 17.5 or later for `/experimental:c11atomics`, card 08). Card 16
  verified Linux only (gcc 15.2): **macOS and Windows remain unverified**: neither Fathom's
  `build.rs` flags nor the Nuitka build has been run there.
- For the builds (card 16): Nuitka and, on Linux, patchelf come from the `build` extra; ccache
  speeds rebuilds when installed (Nuitka finds it on PATH; the reference machine has none).
- maturin comes from pip (build requirement, `dev` extra).
- The cargo commands of §8.6 configure PyO3 from the `python3` on PATH (`PYO3_PYTHON`
  overrides it); the build hook and `maturin develop` pass the venv's interpreter themselves.
- **Reference machine (§10.1)**: card 01 found no Rust toolchain. Before card 04 the user
  installed rustup 1.29.3 with the stable toolchain (cargo and rustc 1.100.0, rustfmt,
  clippy) and cargo-deny 0.21.0, all in `~/.cargo/bin`, which isn't on the PATH of every
  shell (`. "$HOME/.cargo/env"`). gcc 15.2 is the C compiler and linker.
- **The pin is exact** (`channel = "1.100.0"`, profile minimal, rustfmt + clippy; user's
  decision, 2026-11-18). `cargo clippy -- -D warnings` gates every card, and a floating
  `stable` would pick up new lints from `rustup update` and fail with no change in the repo.
  rustup treats `1.100.0` and `stable` as different toolchains, so the reference machine now
  has both: `stable` (1.5 GB, the default) and `1.100.0` (624 MB, fetched by rustup on card
  04's first cargo call). The user may drop the duplicate with
  `rustup default 1.100.0 && rustup toolchain uninstall stable`. **Bumping the pin is a
  deliberate change**: rerun clippy and fix the new lints in that change, and update the
  "Rust standard library" row in `about.CRATES` (`tests/test_about.py` checks it against the
  pin).

## 9. Migration order (d)

### 9.1 How python-chess types flow between modules

Derived from every public function, method, dataclass field and Protocol typed with a
python-chess class, and every import of such a name (§A.3 has the command). `Color` (bool) and
`Square`/`PieceType`/`Bitboard` (int) flow everywhere but need no conversion (§5.3). The objects
that do — `Board`, `Move`, `Piece`, `SquareSet`, `chess.pgn` nodes, `chess.engine` scores — meet
in seven hubs:

1. **`setfile`**: `Puzzle(position: Board, setup_move: Move, solution: tuple[Move, …])` and the
   position/move codecs. Consumed by `storage` (`events`, `set_cache`), `solving`, `openings`,
   `setbuild`, `savefile` (opaque puzzles only, no chess calls), `player_eval.cache.game_store`
   (`encode_move`/`decode_move` on `Game.moves`), `player_eval.missed_tactics.lines` (builds
   puzzles), `endgames.pool` (`encode_position`, `normalize_board`, `read_position`), the build and
   pool scripts, and the UI that shows puzzles.
2. **`solving`**: `PuzzleSolver`, `MoveHistory`, `Hint`, `premove_targets`. Consumed by
   `openings` (training drives `PuzzleSolver`; `RepertoireSolver` mimics it), `ui/board.py`
   (premoves), `ui/solving_view.py`, `ui/player_eval/game_view.py` (`MoveHistory`).
3. **`ui/board.py`** `ChessBoardWidget` (takes a `Board`, emits `Move`s, paints `Piece`s on
   `Square`s). Used by the solving, endgame-session, analysis and evaluation pages, the settings
   preview and `scripts/board_demo.py`.
4. **`player_eval.models.Game.moves: tuple[Move, …]`**: produced by the adapters (`chess.pgn`,
   `push_san`) and `game_store`; consumed by the statistics, the engine pass, live evaluation,
   missed tactics, the book, `analysis.sources.from_eval_game` and the game view.
5. **`engines.types`** Protocols (`MaiaEngine.go(Board)`, `Judge.evaluate(Board)`; `Candidate`,
   `MaiaReply`, `Evaluation` carry `Move`s) between `endgames` and `engines`;
   `tests/engines/fakes.py` implements them.
6. **`tablebase.service`** (`Board` in; `Move`, `MoveEval` out): `endgames.judge`,
   `endgames.turn`, `ui/endgame_session_view.py`, the pool scripts and the demo.
7. **`analysis.tree.AnalysisTree`** (a `chess.pgn.Game`): `ui/analysis/*`, `analysis.engine`,
   `analysis.sources`, `analysis.files`.

### 9.2 Final order and boundaries

| Card | Moves to the new core | Why here | Size (lines with `chess.` in its files: src / tests / scripts) |
|---|---|---|---|
| 06a | the `.wpset` decoder/encoder only, behind the unchanged python-chess API | proves move generation and the §3.5/§3.6 encoding against the **unchanged** suite (sets, storage, save files, openings) before any type changes; the decode speed-up lands early | Rust + a few Python lines |
| 06b | hub 1 + hub 2 together with their tight consumers: `setfile`, `storage.set_cache`, `storage.events`, `setbuild`, `solving`, `openings`, `analysis.eco`, set build and pool scripts | `openings` drives `PuzzleSolver` and passes puzzle positions around, `storage.events` validates the solver's moves: splitting them would put adapters in the solving loop | 167 / 257 / 17 |
| 07a | hub 3 and the UI that only shows puzzles and openings, `pieceset`, `app.py` | every input of these modules is native after 06b | 134 / 288 / 3 |
| 07b | hubs 5–6: `endgames`, `engines.types`, the endgame session view; the public types of the tablebase and engine modules turn native with python-chess left inside | every input is native after 07a; endgames meet player evaluation only in `engines.process` (card 10's), so they move alone | 243 / 348 / 14 with 07c (planned as one card) |
| 07c | hub 4: `player_eval` (no PGN parsing, no engine internals), its UI; the public types of the report-pass, live-evaluation, missed-tactics and chess.com modules turn native with python-chess left inside | after 07c every module boundary carries native types; python-chess survives only inside one module per subsystem, which 08/09/10 replace one at a time | in 07b's count |
| 08 | `tablebase/service.py` internals → Fathom | the riskiest build change (C on three platforms) first among the subsystems | 17 / 17 / 0 (in 07b's counts) |
| 09a | the PGN reader, writer and game tree as `chesscore.pgn`, no app module | proves the PGN layer against card 02's fixtures before any app module depends on it, as 05a/05b did for the core | Rust + the facade |
| 09b | hub 7: `analysis/*`, `ui/analysis/*`, PGN reading everywhere, `scripts/build_eco.py` | the game tree is its own subsystem; nothing else depends on `chess.pgn` once 07c has built `Game` natively | 83 / 56 / 2 |
| 10 | `engines/process.py` and the engine internals left by 07b and 07c, `analysis/engine.py`'s engine Protocols, engine scripts | independent of 08/09 | 20 / 20 / 11 (+ the 07b/07c modules' internals) |
| 11 | the rest; `scripts/spikes/` deleted | | 0 / 6 / 0 (+ 13 spike files) |

- 07 is split because one card would touch ≈ 380 src and ≈ 640 test lines across every page; the
  cut follows hub 3 (the widget), so 07a needs only three outward adapters (B10, B8, B7). The
  coordinator split 07b again while 07a landed: endgames (07b) and player evaluation (07c) share
  only `engines.process`, which card 10 replaces, so neither waits for the other.
- `scripts/spikes/endgames/*` (13 files) are throwaway measurement scripts excluded from ruff and
  mypy; their results live in `docs/endgames/spike.md`. Card 11 deletes them rather than porting
  them; if the user wants them kept, card 11 ports them mechanically instead.
- `chess.svg.Arrow` moves with the game tree in 09 (it is the type of `[%cal]`/`[%csl]`), not in
  11 as first planned: 09a built it as `chesscore.pgn.Arrow`, 09b moves `analysis/tree.py` to it.
- 08 → 09a → 09b → 10 keep their planned order; after 07c none of them depends on another.
- `legal_moves` **order** is observable: SPEC §12.3 specifies `classify_moves` in that order, and
  `openings/training.py` takes the first legal move that reaches a position. Card 05a reproduced
  the order card 02 pins as a rule derived from the observed output, never from python-chess's
  code (§11.3); it matches every fixture position in and out of check, so the alternative (a
  SPEC change with proof that no result depends on the order) was not needed.

### 9.3 Temporary adapters

Two kinds, both gone by card 11 (11 deletes the module and adds the guard that nothing imports
`chess`). *Done (11): the module and its test are deleted, the table below is closed.*

- **A0** — 06a only: `setfile/codec.py` turns the native decoder's output into python-chess
  objects with the decoded-set cache's existing converters (`storage/set_cache.board_from_json`,
  `move_from_json`; the decoder returns exactly the cache's 14-int boards and packed move ints),
  and feeds the native encoder through `board_to_json` / `move_to_json`. Removed by 06b, when
  `setfile` builds native objects.
- **A0 as built (06a):** the converters moved to `setfile/_convert.py` (`storage` imports
  `setfile`, so `setfile` cannot import `storage`); `storage/set_cache.py` re-exports them
  unchanged (`set_cache.board_to_json` …, as the tests call them). The sites, each marked
  `# bridge: removed by card 06b` in `setfile/codec.py`: `_packed` (a python-chess move as
  `move_to_json` plus `drop << 15`; a move outside python-chess's ranges as a value never
  legal), `_native_line` (a puzzle's board as `board_to_json`, refused unless a plain
  `chess.Board` of standard chess, clocks saturated to the native range), the illegal-move
  message in `_records` (rewritten with the python-chess move's own `uci()`, so drops and
  out-of-range moves read as before), and the puzzle list `decode_payload` builds with
  `board_from_json` / `move_from_json` (§11.12).
- **A0 removed (06b):** `setfile` builds native puzzles from the decoder's output
  (`chesscore.Board.from_raw`, `chesscore.Move.from_packed`) and feeds the encoder
  `board.to_raw()` and `move.packed`; the illegal-move message is the facade's unchanged.
  `setfile/_convert.py` stays as the decoded-set cache's converters, now over native boards
  (both removed after 06b, §4.2).
- **`src/chess_trainer/_chess_bridge.py`** — added (unused) by 05b, deleted by 11. Qt-free; the
  only module that imports both `chess` and `chess_trainer.chesscore`. Functions:
  `board_to_native` / `board_from_native` (root FEN + the move stack replayed, so repetition
  history survives), `move_to_native` / `move_from_native` (from, to, promotion; null ↔ null),
  sequence variants, and `mainline_to_native(game)` (root board + mainline moves of a
  `chess.pgn.Game`). Every call site carries `# bridge: removed by card NN`, so
  `grep -rn "_chess_bridge\|bridge: removed" src tests scripts` lists them all. Colours, squares,
  piece types and masks are never converted.
- **As built (05b):** the root position crosses as the decoded-set cache's 14 integers
  (`chesscore.Board.from_raw` / `to_raw`, python-chess's own fields), not as FEN, so unclean
  castling rights, promoted marks and an en passant square nobody can take survive too; then
  the stack is replayed move by move (python-chess's `root()`; the native root by popping a copy).
  A Chess960 board is a `ValueError`. Moves cross as `Move(from, to, promotion, drop)` both ways;
  `moves_to_native` / `moves_from_native` return tuples; `mainline_to_native` returns
  `(game.board() as native, mainline moves)`. Tests: `tests/chesscore/test_bridge.py` (every
  accepted fixture FEN and query position without a stack, every edge and variation line with
  it, repetition history, an exact root, null moves, promotions and drops, a mainline).

| ID | Site | Converts | Added | Removed |
|---|---|---|---|---|
| — | `_chess_bridge.py` itself, no call site yet (05b) | the functions above; `tests/chesscore/test_bridge.py` | 05b | 11 (deleted with its test) |
| A0 | `setfile/codec.py` (4 marked sites, converters in `setfile/_convert.py`) | native codec ints ↔ python-chess `Board`/`Move` | 06a (added) | 06b (removed) |
| B1 | `setbuild/pgn.py` | a `chess.pgn.Game`'s root and mainline → native, for `puzzle_from_game` | 06b | 09b |
| B2 | `endgames/pool.py` | its calls into `setfile.position` (`encode_position`, `normalize_board`, `read_position`) | 06b | 07b |
| B3 | `player_eval/cache/game_store.py` | `Game.moves` (python-chess) ↔ native `encode_move`/`decode_move` | 06b | 07c |
| B4 | `player_eval/book.py` | `openings.training.line_start` results → python-chess | 06b | 07c |
| B5 | `player_eval/missed_tactics/lines.py` | candidate positions and lines → native `Puzzle`/`normalize_board` | 06b | 07c |
| B6 | `ui/solving_view.py`, `ui/board.py` (`premove_targets`), `ui/mini_board.py`, `scripts/board_demo.py` (06b added it); planned but not needed: `ui/opening_view.py`, `ui/opening_library.py`, `ui/set_info_dialog.py` | solver and opening boards/moves ↔ the python-chess widget | 06b (added) | 07a (removed) |
| B7 | `ui/player_eval/game_view.py` | `Game.moves` → the native `solving.MoveHistory` (06b; `openings.Opening` needed none, B4 covers it); the widget and `move_sound` take the history's native boards and moves directly since 07a | 06b | 07c |
| B8 | `ui/analysis/page.py` (07a: `move_text.py` and `engine_box.py` hand nothing to the widget, no site there) | tree boards → `analysis.eco.opening_name` (06b), ↔ the native widget (07a), → native `player_eval.positions.position_key` and `live_eval.terminal_eval` (07c; the quick pass's boards are B15's) | 06b || 09b |
| B9 | `analysis/sources.py` | native lines from the solving view (07a: `from_line`), endgame session (07b: `from_endgame`) and `Game` (07c: `from_eval_game`) → `chess.pgn.Game`; `line_game` takes the tree's python-chess boards until 09 | 07a || 09b |
| B10 | `ui/endgame_session_view.py` | python-chess `endgames` ↔ the native widget | 07a | 07b |
| B11 | `tablebase/service.py` | native board → `chess.Board` for `chess.syzygy`; `MoveEval` moves back | 07b | 08 |
| B12 | `engines/maia.py`, `engines/stockfish.py` | native board → `chess.Board` for `chess.engine`; candidate and best moves back | 07b | 10b |
| B13 | `player_eval/engine_pass.py`, `missed_tactics/lines.py` (planned in `live_eval.py` too: not needed, it searches through `engine_pass.search_eval`) | the same for the report pass, live evaluation and missed tactics | 07c | 10b |
| B14 | `player_eval/adapters/chesscom.py` | `chess.pgn` mainline moves → native `Game.moves` | 07c | 09b |
| B15 | `analysis/engine.py` | tree boards (python-chess until 09b) → the native `player_eval` functions | 07c | 09b |
| B16 | `scripts/endgame_pool/selection.py`, `scripts/fit_endgame_offsets.py` (added by 06b, not planned) | `Candidate.board()` (native from 06b: `setfile.decode_position`) → python-chess for `endgames.pool.PoolPosition` and `endgame_pool/sim.Attempt` | 06b | 07b |
| B17 | `analysis/engine.py` (`LiveSearch._search`, `_follow`; added by 09b) | the live search's native board (with its stack) → `chess.Board` for `chess.engine`'s `analysis`; the principal variation's moves back native | 09b | 10b |

**As built (06b).** Every site carries `# bridge: removed by card NN`. What each converts:
- **B1** (`puzzle_from_game`): python-chess still reads the game and refuses a board that is not
  a plain standard `chess.Board`; then `board_to_native(game.board())` and
  `moves_to_native(mainline)`. A `FEN` clock above 2^64 − 1, which python-chess takes and the
  core does not (§11.6), is a `ConversionError` (`bad FEN or variant: …`) instead of a puzzle
  with its clocks reset: no exception escapes (invariant 5). Card 09's native reader refuses
  such a FEN anyway.
- **B2**: `position_id` and `_encode_record` convert the python-chess board once
  (`board_to_native`) and work on the native result of `normalize_board`; `Pool.position`
  returns `board_from_native(read_position(…))`, so served boards stay python-chess
  (`test_golden_app.py` takes the tablebase's board type from there).
- **B3**: the replay board is native; `Game.moves` cross with `moves_to_native` (writing) and
  `moves_from_native` (reading).
- **B4**: `book_graph` walks `line_start`'s native board and stores the moves as python-chess.
- **B5**: `extract` builds the `Puzzle` from `board_to_native(candidate.position)`, the setup
  move and the line converted.
- **B6**: `solving_view` converts the solver's board for `set_board`, its moves for
  `play_move`, both for `move_sound` (one helper), the review history for
  `analysis.from_line`, and the widget's `move_made` move for the solver; `ui/board.py` runs
  `premove_targets` on a stackless native copy and converts the targets back;
  `MiniBoards.pixmap` now takes the native opening board (its cache key is `board_fen()`) and
  paints a python-chess copy on a miss, so `opening_view`, `opening_library` and
  `set_info_dialog` pass `Opening.board` through unchanged (they use only colours otherwise);
  `scripts/board_demo.py` converts puzzles for the widget and compares the widget's move with the
  solution natively.
- **B7**: `game_view` keeps a native `MoveHistory` (SAN from a native board) and converts its
  moves and boards for `move_sound` and the widget.
- **B8**: the tree's starting board and the path's moves for `opening_name`; the board's clocks
  are set to 0/1 first (no EPD key holds them, and the core refuses clocks above 2^64 − 1).
- **B16**: candidate boards for the python-chess pool and simulation code.

Tests of not-yet-migrated modules that build a `Puzzle` or call `setfile` directly build those
objects with the core (mechanical; listed in §4.2's 06b row); they keep python-chess otherwise.

**B6 removed (07a).** The widget takes native boards and emits native moves, so the solving view,
`ui/board.py`'s premoves (`premove_targets(self._board, square)`, no copy), `MiniBoards` and
`scripts/board_demo.py` are back to their pre-06b form with the core's names; `solving_view`'s
`_move_sound` helper went (`ui/sound.move_sound` takes the native board and move).

**As built (07a).** Every site carries `# bridge: removed by card NN`; the conversions sit at the
page, never in the widget:
- **B7** (`game_view`): only `show_game`'s `moves_to_native(game.moves)` is left; the history's
  native boards and moves go to `move_sound` and the widget unconverted (three 06b conversions
  removed), and the start position is `chesscore.Board()`.
- **B8** (`ui/analysis/page.py`): `_native_board(path)` builds the position for the widget and
  `move_sound` from `tree.game.board()` with its clocks reset to 0/1 (neither reads them; the
  core refuses clocks above 2^64 − 1, as for `opening_name`) and the path's moves converted
  (`go_to`, `_show`, `_on_board_move`); `go_to` converts the stepped move for `play_move`; the
  widget's `move_made` move is converted back for `tree.play`. Nothing reads the widget's board
  back in `src/`, so the reset clocks are invisible. Fixed arrows carry squares only.
- **B9** (`analysis/sources.py`): `from_line(start, moves, …)` takes the native board and moves
  (the solving view's review and free play, §15.6) and converts both before `line_game`.
  `from_endgame` and `from_eval_game` keep python-chess inputs until 07b, `line_game` until 09.
- **B10** (`ui/endgame_session_view.py`): the attempt's board → native for every `set_board`
  (`_begin`, `take_back`, the refused-move path); the widget's move → python-chess for
  `attempt.play`; the judge's reply → native for `play_move`; `move_sound` gets the board before
  the move converted. Hints and the attempt's annotations use squares only.

**B2, B10, B16 removed (07b).** `endgames.pool` works on native boards end to end:
`position_id` and `_encode_record` normalise and encode the native board, `Pool.position` returns
`read_position`'s board unconverted, and `orient` calls the native `transform` with the facade's
own `flip_horizontal` and `mirror()`. The session view is back to its pre-06b form with the
core's names (the attempt's boards go to `set_board`, the widget's move to `attempt.play`, the
reply to `play_move`, both to `move_sound`). `scripts/endgame_pool/selection.py` and
`scripts/fit_endgame_offsets.py` take `Candidate.board()` as it is. The bridge markers of B3, B4,
B5 and B7 still read `removed by card 07b` (written before the split); they are 07c's.

**As built (07b).** Every site carries `# bridge: removed by card NN`:
- **B9** (`analysis/sources.py`, until 09): `from_endgame(start, moves, …)` takes the served
  native board and the attempt's native moves and converts both before `line_game`, like
  `from_line`. `from_eval_game` keeps python-chess input until 07c.
- **B11** (`tablebase/service.py`, until 08): every public method (`unsupported`, `supports`,
  `probe_wdl`, `probe_dtz`, `result`, `classify_moves`, `result_preserving_moves`) takes a native
  board and converts it once, `board_from_native(board.copy(stack=False))` (`_work`: the private
  copy the probes needed anyway, since `probe_dtz` pushes and pops; no probe reads the history).
  The internals (`_unsupported`, `_classify`, `_judge_move`) stay on python-chess;
  `_judge_move` turns each move into the native `MoveEval.move`. The moves come in
  python-chess's `legal_moves` order on the converted board, the order SPEC §12.3 pins and the
  core reproduces (§11.3); the golden pins are unchanged.
- **B12** (`engines/maia.py`, `engines/stockfish.py`, until 10): `MaiaProcess.go` and
  `StockfishJudge.evaluate` convert the board with its move stack (`board_from_native`: the
  root's 14 integers, then the stack replayed), so python-chess sends the same
  `position fen <root> moves …` (or `startpos moves …`) and the engines see the game's
  repetitions (§5.4 row 15); the sampled move, each candidate line's first move (`candidates`)
  and the best move of `stockfish.evaluation` come back through `move_to_native`. Options,
  validation, process handling and score parsing are untouched.

**B11 removed (08).** `tablebase/service.py` imports no `chess`: it probes through the facade's
`chesscore.syzygy` (Fathom, §8.8). `_work(board)` is now `board.copy(stack=False)`, a private
native copy so that no other thread can change the position mid-call (the copy the probes needed
for python-chess's push/pop is no longer needed for that). `classify_moves` makes one native call
per position (`probe_root`) instead of a python-chess probe per move, and `_judge_move` reads the
root probe's `RootMove` (the move native already). The service's own logic (support, the 50-move
judgement, terminal and dead positions, `MoveEval`) is unchanged; the probes now first check
every table they may read against the manifest (§8.8). The golden pins are unchanged.

**B3, B4, B5, B7 removed (07c).** `Game.moves` is native (hub 4), so `game_store` encodes and
decodes it directly (one native call per game since 07c, §10.11), `book.book_graph` stores
`line_start`'s native moves, `missed_tactics.lines.extract_puzzle` builds the `Puzzle` from the
candidate's native board and line, and the game view's `MoveHistory` takes `game.moves` as they
are: all four back to their pre-06b form with the core's names.

**As built (07c).** Every site carries `# bridge: removed by card NN`:
- **B8** (`ui/analysis/page.py`, until 09) extended: `position_key` and `terminal_eval` get
  `_native_board(path)` (the tree's start with its clocks reset, then the path's moves; neither
  reads the clocks) in `play_engine_line`, `_restart_search`, `_on_quick_result` and
  `_show_engine`; the live search still gets the tree's python-chess board.
- **B9** (`analysis/sources.py`, until 09): `from_eval_game(game, …)` takes the native
  `Game.moves` and converts them before `line_game`.
- **B13** (until 10): `engine_pass.search_position` (and so `search_eval`, which live evaluation
  and the analysis board's quick pass call) and `missed_tactics.lines.Searcher.search` take a
  native board and hand the engine `board_from_native(board)`, the root's 14 integers and the
  move stack replayed, so the engine still gets `position fen <root> moves …` (or `startpos
  moves …`) and sees repetitions; the searched line's first move comes back through
  `move_to_native` (`SearchLine.move` is native). The engine Protocols (`engine_pass.Engine`,
  `lines.PuzzleEngine`: what `chess.engine.SimpleEngine` offers) keep python-chess boards, and
  `chess.engine` (limits, scores, the exception classes in `engine_pass.start_engine` and
  `missed_tactics.generate.start_puzzle_engine`) stays inside; the tests' engine stubs keep
  python-chess boards with them. The conversion costs about 3 µs per ply of the stack per search
  (≈ 80 µs at report game length): under 0.1 % of a depth-14 Stockfish search, but visible with
  the tests' stub engines (§10.11).
- **B14** (`player_eval/adapters/chesscom.py`, until 09): `chess.pgn` still reads the archive's
  PGN (errors, headers, `[%clk]`); each mainline move becomes native through `move_to_native`.
- **B15** (`analysis/engine.py`, until 09): `quick_pass_boards` converts each tree node's board
  once (`_native_board`: the root, its move counters reset only when the core refuses them, above
  2^64 − 1, then the move stack), so `position_key`, `terminal_eval` and the `QuickPass` (and
  through B13 the engine) work on native boards with the same history. `SearchResult`/`Line`
  (their moves feed the tree and `engine_box.py`, 09) and `LiveSearch` (its board goes to
  `chess.engine` as it is, 10) stay python-chess.

**B1, B8, B9, B14, B15 removed (09b).** The analysis board's tree is the facade's
(`chesscore.pgn.Game`, with `analysis.tree.AnalysisHeaders` for the `Variant` rule, §12.7), so its
boards and moves are native end to end: `ui/analysis/page.py` hands `tree.board(path)` to the
widget, `move_sound`, `position_key`, `terminal_eval`, `opening_name` and the live search (its
real clocks: the reader refuses counters above 2^64 − 1, and none of them reads the clocks),
and the widget's move to `tree.play`; `analysis/sources.py` builds the game from the native
lines as they are; `analysis/engine.py`'s `quick_pass_boards` takes each `node.board()` (the
moves from the root on its stack). `setbuild/pgn.py` and `player_eval/adapters/chesscom.py`
read with `read_mainlines`, whose games carry native boards and moves.

**As built (09b).** One new site, marked `# bridge: removed by card 10`:
- **B17** (`analysis/engine.py`): `LiveSearch.search` keeps the native board's copy in its request;
  `_search` hands the engine `board_from_native(request.board)` (the root's 14 integers and the
  stack replayed, so the engine gets `position fen <root> moves …` as before) and `_follow` turns
  each `info["pv"]` into native moves (`moves_to_native`), so `Line.moves` (the engine box's SAN,
  the best-move arrow, `play_engine_line`) is native. The `AnalysisEngine` Protocol keeps
  `chess.Board` (what `chess.engine.SimpleEngine` takes; the module's only `import chess`), and so
  do the tests' stub engines. `SearchResult.of` builds its move with `chesscore.Move.from_uci`.

**B12, B13, B17 removed (10b).** The engines run on the core's UCI client (`chesscore.engine`,
§13.8), which takes native boards with their move stacks and returns native moves, so nothing is
left to convert: `engines/maia.py` and `engines/stockfish.py` hand `go` and `evaluate` the board as
it is and take the best move, the candidates' first moves and the PV's first move unconverted;
`engine_pass.search_position` and `missed_tactics.lines.Searcher.search` likewise, with the
`Engine`/`PuzzleEngine` Protocols on `chesscore.Board`; `analysis/engine.py`'s `LiveSearch._search`
passes `request.board` and `_follow` takes `info["pv"]` as it is (the `AnalysisEngine` Protocol on
`chesscore.Board`). The engines receive the same `position … moves …` lines (the transcripts, §13.6,
and the 13,198 commands of §10.13's comparison). **Only `_chess_bridge.py` itself remains**, with no
call site in `src/`, `tests/` or `scripts/` (its own test `tests/chesscore/test_bridge.py` aside),
for card 11 to delete.

**The bridge deleted (11); the table is closed.** `src/chess_trainer/_chess_bridge.py` and
`tests/chesscore/test_bridge.py` are gone, and `chess_trainer._chess_bridge` left
`tests/test_package.py`'s `CORE_PACKAGES`. The test exercised only the bridge's interop with
python-chess (boards and moves converted both ways and back), nothing the app runs, so no
protection was lost. No temporary adapter is left; the guard of §5.1 fails on any file that
imports python-chess again.

Tests follow their module's card; tests of not-yet-migrated modules keep building python-chess
objects. `tests/conftest.py` builds puzzles natively from 06b; its engine fixture moved from
`chess.engine.SimpleEngine.popen` to `chesscore.engine.UciEngine.popen` in 10b. The lichess adapter needs no adapter (07c replaces `push_san` with the native
board's); neither do `scripts/endgame_pool/pgn.py` (06b moved its boards; 09b kept its own
splitter, §12.9), `label.py` and `maia_worker.py` (FEN strings in, 10; 10b moved `label.py` onto the client and left
`maia_worker.py` unchanged, §13.8).

### 9.4 The API subset card 05b mirrors

Same names and call signatures where the app calls them (invariant 4 allows it), so that 06b–10
are import changes plus the few renames noted:

- **Representations**: `Color` = `bool` (`WHITE = True`, `BLACK = False`, `COLORS`),
  `PieceType` = `int` 1–6 (`PAWN` … `KING`, `PIECE_TYPES`), `Square` = `int` with a1 = 0 … h8 = 63
  (`A1` … `H8`, `SQUARES`), `Bitboard` = `int`; `FILE_NAMES`, `RANK_NAMES`, `STARTING_FEN`.
- **Functions and tables**: `square`, `square_file`, `square_rank`, `square_name`,
  `parse_square`, `square_distance`, `piece_name`, `piece_symbol`, `flip_horizontal`,
  `popcount`, `scan_forward`, `BB_SQUARES`, `BB_EMPTY`, `BB_RANK_1`, `BB_RANK_8`, `BB_A1`,
  `BB_H1`, `BB_KNIGHT_ATTACKS`, `BB_KING_ATTACKS`, `BB_PAWN_ATTACKS[color]`, and empty-board rays
  for the sliders (the app reads `BB_DIAG/RANK/FILE_ATTACKS[square][0]` only; a function such as
  `ray_attacks(piece_type, square)` is fine, `solving/premove.py` adapts in 06b).
- **`Move`**: `Move(from_square, to_square, promotion=None, drop=None)`, `from_uci`, `null`,
  `uci`, the four fields, value `==` and `hash`, falsy null move, `str` = UCI.
- **`Piece`**: `Piece(piece_type, color)`, `from_symbol`, `symbol`, the two fields, `==`, `hash`.
- **`SquareSet`**: from a mask, ascending iteration, `len`.
- **`Board`**: `Board(fen=STARTING_FEN)`, `Board.empty()`, `copy(stack=…)`, `==`; `push`, `pop`,
  `peek`, `push_uci`, `push_san`, `parse_uci`, `parse_san`, `is_legal`, `legal_moves` (iterable,
  `in`, `.count()`, **python-chess's order**), `generate_legal_moves`,
  `generate_legal_captures(to_mask=…)`, `generate_legal_ep`; `fen`, `epd`, `board_fen`, `san`,
  `san_and_push`, `variation_san`; `is_check`, `gives_check`, `is_capture`, `is_en_passant`,
  `is_castling`, `is_kingside_castling`, `has_kingside_castling_rights`,
  `has_queenside_castling_rights`, `piece_at`, `piece_type_at`, `color_at`, `king`, `pieces`,
  `pieces_mask`, `piece_map`, `attacks`, `attacks_mask`; `is_checkmate`, `is_stalemate`,
  `is_insufficient_material`, `is_repetition`, `is_game_over`; `status`, `is_valid`,
  `clean_castling_rights`, `has_pseudo_legal_en_passant`, `has_legal_en_passant`; `mirror`,
  `transform`; `set_piece_at`, `remove_piece_at`; `ply` and a text diagram for the scripts; the
  fields `turn`, `ep_square`, `castling_rights` (rook-square bitboard, as the set cache stores
  it), `halfmove_clock`, `fullmove_number`, `move_stack`, `occupied`, `occupied_co`, `pawns` …
  `kings`, `promoted`, `chess960` (always `False`), and a way to build a board from the set
  cache's 14 integers.
- **Errors and messages**: `Status` as an `enum.IntFlag` with python-chess's member names and
  values and `STATUS_VALID` (their names and `repr` reach the UI, §5.4 row 13);
  `InvalidMoveError`, `IllegalMoveError`, `AmbiguousMoveError` as `ValueError` subclasses; FEN
  `ValueError` messages as card 02 pins them.
- Not in card 05b: `chess.pgn` (09), `chess.syzygy` (08), `chess.engine` (10).
- 05a's core provides all of it, the extras of §5.6 included; §11.7 maps it onto the bindings;
  §11.10 is the facade as built and §11.11 what still differs for 06b–07c.

## 10. Baselines (e)

### 10.1 Reference machine and method

- **Machine**: AMD Ryzen 5 5600 (6 cores, 12 threads), 30 GiB RAM, Ubuntu 26.04.1 LTS, Linux
  7.0.0-43-generic x86_64; an ordinary desktop session (other apps open), measured on
  2026-11-18 at commit `7ab9809`.
- **Software**: CPython 3.14.4 (GCC 15.2.0), python-chess 1.11.2, PySide6-Essentials 6.12.0,
  zstandard 0.25.0, matplotlib 3.11.2, numpy 2.5.5, PyInstaller 6.22.3 (the versions pinned in
  `packaging/requirements-build.txt`). No Rust toolchain; local Syzygy 3-4-5 tables in
  `data/syzygy` (290 files, 939 MiB); the Lichess puzzle CSV and the 2026-10 Lichess game month in
  `data/` (dev-only, not committed).
- **Method**: medians of 7 runs (5 for the slow ones), min and max in brackets, wall clock
  (`time.perf_counter`), `gc.collect()` before each run, nothing else heavy running. The scripts
  are in §B; save them outside the repo and run them from the repo root. A later card reruns the
  same script on the same machine before and after its change and adds a line under the matching
  table ("card NN: before … after …").

### 10.2 Decoding the bundled sets (decoded-set cache bypassed)

`setfile.loads(bytes)` on each bundled file: decompression + full decode, every move replayed,
no `DecodedSetCache`. Command: `.venv/bin/python bench.py decode`.

| What | Puzzles | Median | (min–max) |
|---|---|---|---|
| `sets/default.wpset` | 1,128 | 232.5 ms | 230.2–236.7 |
| `sets/hard_endgames.wpset` | 1,000 | 198.1 ms | 197.2–204.0 |
| `openings/alien_gambit.wpset` | 83 | 73.5 ms | 73.4–75.1 |
| `openings/counter_damiano_defense.wpset` | 27 | 11.3 ms | 11.2–11.4 |
| `openings/halloween_gambit.wpset` | 32 | 24.2 ms | 24.0–24.3 |
| **all bundled** | **2,270** | **537.3 ms** | 531.5–542.0 |
| of which zstd decompression (all) | | 0.1 ms | |
| `decode_payload` of all payloads (no zstd) | | 549.0 ms | 534.1–554.7 |

Decoding is all move replay: zstd is negligible. Openings cost ~4× more per puzzle than the
default set (longer lines).

Card 06a (native record codec, adapter A0; same machine, `bench.py decode`, 2026-11-19): before
`default.wpset` 236.2 ms, `hard_endgames.wpset` 203.0, `alien_gambit` 72.7,
`counter_damiano_defense` 11.2, `halloween_gambit` 23.9, all bundled 539.5 ms (536.6–555.3),
`decode_payload` without zstd 539.1 ms; after 14.0, 11.4, 2.5, 0.4, 0.7 ms, **all bundled
26.9 ms** (26.7–27.2, 20×), `decode_payload` without zstd 27.0 ms, zstd still 0.1 ms. Of
`decode_payload` (28.5 ms in the same run of a second script), the native call is 9.6 ms (34 %,
building its result lists included), A0 building the python-chess puzzles 13.8 ms (48 %; 8.1 ms
of it `board_from_json`), the header, theme tuples and `PuzzleSet` the rest. Encoding moved too:
`encode_payload` of all bundled sets 556.4 → 21.2 ms, `lines_digest` 536.0 → 17.8 ms. Reading
all bundled sets from the decoded-set cache takes 23.2 ms, now barely faster than decoding them
(§11.12).

Card 06b (A0 removed: `setfile` builds native puzzles; same machine, `bench.py decode` and the
card's own script, 2026-11-19, both runs back to back on an idle machine, "before" =
`106835b` from a scratch copy with the same compiled module): before `default.wpset` 14.3 ms,
`hard_endgames.wpset` 11.5, `alien_gambit` 2.5, `counter_damiano_defense` 0.4,
`halloween_gambit` 0.7, all bundled 27.5 ms (27.3–28.6), `decode_payload` without zstd
27.4 ms; after 9.7, 7.4, 1.4, 0.3, 0.5 ms, **all bundled 18.6 ms** (18.5–19.3),
`decode_payload` 18.3 ms. Of `decode_payload` (18.8 ms in a second script): the native call
9.6 ms, building the native puzzles from its output 5.4 ms (`Board.from_raw` 2.5 ms of it,
`Move.from_packed` dictionary lookups the rest), the header, theme tuples and `PuzzleSet` the
rest. `encode_payload` of all bundled sets 21.2 → 15.8 ms, `lines_digest` 17.6 → 12.6 ms.
**The decoded-set cache: reading all bundled sets from it takes 19.8 ms (before 22.3 ms),
decoding them 18.3 ms**, so a cache hit is now ~8 % *slower* than decoding (decompression and
the digest, 0.2 ms, are paid either way). Recommendation (not done: removing the cache changes
SPEC §4.2, the user's decision): remove the cache, its directory and `prune`, and SPEC §4.2's
paragraph (whose rationale, "decoding … is slow", no longer holds); until then it is harmless.

After 06b (the cache's removal, not a card; same machine, idle, 2026-11-19; `storage.library._parse`
per file, as the library loads it, median of 15 runs, before removing anything): the bundled sets
and openings (5 files, 2,270 puzzles) take 18.7 ms (18.5–19.4) decoded, 25.6 ms on a cold miss
(decode + write the entry) and **20.5 ms on a warm hit, 9 % slower than decoding** (entries
0.50 MB); a 50,000-puzzle set (the first 50,000 rows of the dev-only Lichess puzzle CSV,
`wpset from-lichess --limit 50000 --section-size 1000`: 1.21 MB file, 1.86 MB payload) takes
336.6 ms (334.6–341.8) decoded, 485.4 ms on a cold miss and **453.4 ms on a warm hit, 35 %
slower** (entry 10.6 MB: parsing the JSON costs more than the native decode). A hit never paid
off, so the cache was removed (§4.2); loading a set is now always the decode figure.

### 10.3 Importing PGN

Command: `.venv/bin/python bench.py pgn` (python-chess's per-error log lines silenced).

| What | Input | Median | (min–max) |
|---|---|---|---|
| `setbuild.pgn.read_pgn` (what `wpset from-pgn` runs per file) | the 3 opening PGNs in `scripts/openings/`, 142 games | 174.4 ms | 173.9–178.5 |
| analysis board: `list_games` + `load_game` + `AnalysisTree` per game | same, 142 games | 60.3 ms | 59.9–61.1 |
| analysis board, same | `tests/data/endgame_pool/games.pgn`, 5 Lichess games, 381 plies | 7.2 ms | 7.2–7.4 |
| `AnalysisTree.pgn()` × 100 (writing) | first game of `games.pgn` | 231.9 ms (2.3 ms per write) | 228.9–233.1 |
| `chess.pgn.read_game` loop (bulk, one process) | first 10,000 games (22 MiB) of `data/endgame_pool/lichess/lichess_db_standard_rated_2026-10.pgn.zst` (dev-only) | 12.55 s = **797 games/s** | 12.41–12.76 s |
| pool mining `endgame_pool.pgn.mine_games(split_games(…))` (own splitter + `parse_san`) | same 10,000 games | 7.46 s = **1,340 games/s** | 7.38–7.62 s |

The wpset CLI end to end adds interpreter start-up and file writing to the first row; time it
with `time .venv/bin/wpset from-pgn scripts/openings/*.pgn -o /tmp/x.wpset --new-id` if needed.

Card 09a (library level: no app module uses the facade yet, so the app rows above are 09b's to
remeasure; python-chess 1.11.2 against `chesscore.pgn` in one process on 2026-11-19, load
≈ 0.6, medians of 7, of 5 for the Lichess rows; script kept outside the repo):

| What | Input | python-chess | `chesscore.pgn` |
|---|---|---|---|
| `read_game` until `None` (trees) | the 142 opening games | 49.7 ms | 3.2 ms (15×) |
| `read_headers` with the offsets, then `read_game` at each (the analysis board's load) | same | 52.1 ms | 4.6 ms (11×) |
| same | `games.pgn`, 5 games | 7.2 ms | 0.5 ms |
| `accept(StringExporter(headers=True, variations=True, comments=True)) + "\n"` × 100 (`AnalysisTree.pgn()`'s call) | first game of `games.pgn` | 229.4 ms (2.29 ms per write) | 22.5 ms (0.23 ms per write) |
| `str(game)` × 100 | same | 231.0 ms | 19.0 ms |
| the exporter on every game | the 142 opening games | 61.6 ms | 5.7 ms |
| `read_game` until `None` (trees) | the 10,000 Lichess games | 12.26 s = 816 games/s | 1.03 s = 9,665 games/s |
| `read_mainlines` (bulk: headers, root, main line, clocks, errors) | same, as one text or a stream read in 1 Mi chunks | — | 0.52 s = 19,400 games/s |

The bulk path's moves, clocks and errors equal python-chess's `read_game` on all 10,000 games.

Card 09b (the app on `chesscore.pgn`; `bench.py pgn` plus a script for the analysis board's other
hot paths, both kept outside the repo; before = `06833ed` from a scratch copy with the same
compiled module, back to back on 2026-11-20 with a game running, load ≈ 3–5; medians of 7, of 5
for the Lichess rows):

| What | Input | before | after |
|---|---|---|---|
| `setbuild.pgn.read_pgn` | the 142 opening games | 76.6 ms | 6.2 ms (12×) |
| analysis board: `list_games` + `load_game` + `AnalysisTree` per game | same | 70.6 ms | 7.2 ms (10×) |
| same | `games.pgn`, 5 games, 381 plies | 8.3 ms | 0.6 ms |
| `AnalysisTree.pgn()` × 100 | first game of `games.pgn` | 257.7 ms (2.58 ms per write) | 25.5 ms (0.26 ms) |
| the move list (`move_text_html`) | the sample's longest game, 109 plies | 44.0 ms | 0.4 ms |
| same × 10 | a 21-ply game with 4 variations, comments, NAGs, shapes | 27.4 ms | 1.1 ms |
| an edit + undo + redo × 10 (each snapshot written and read back) | the sample's first game | 54.9 ms | 8.4 ms |
| the engine box's `san_line`, 16 moves × 100 | the longest game, ply 20 | 34.5 ms | 1.7 ms |
| `quick_pass_boards` | the longest game | 23.3 ms | 1.3 ms |
| chess.com `parse_game` | the fixture's 7 games × 200 | 141.0 ms | 35.0 ms |
| same | 1,500 corpus games (07c's) | 2,376 ms | 143 ms (17×) |
| pool mining `mine_games(split_games(…))` (code unchanged, §12.9) | the 10,000 Lichess games | 1,846 ms = 5,418 games/s | 1,889 ms = 5,293 games/s |

Card 01 measured the first two rows at 174.4 and 60.3 ms on an idle machine (06b has since made
the set building after the reading native); the first table's python-chess `read_game` row is
unchanged (706 games/s here).

### 10.4 Parsing report games (no network)

Command: `.venv/bin/python bench.py games` (fixtures in `tests/player_eval/fixtures/`).

| What | Input | Median | (min–max) |
|---|---|---|---|
| `adapters.chesscom.parse_game` | the 7 games of `chesscom_games_2024_05.json` × 200 (3,600 plies parsed) | 114.2 ms | 113.5–118.2 |
| `adapters.lichess.parse_game` | the 9 games of `lichess_games.ndjson` × 200 (4,000 plies) | 76.7 ms | 76.1–77.5 |
| `.wpgames` `game_store.dumps` | 2,000 games (the parsed fixtures with new ids and end times), 18,000 plies | 754.4 ms | 745.1–793.1 |
| `.wpgames` `game_store.loads` | the same file (5,738 bytes) | 642.2 ms | 639.2–649.3 |

Card 06b (`setfile.moves` native, `Game.moves` bridged, B3; `bench.py games`, before/after back
to back): `.wpgames` `dumps` 766.0 → 244.6 ms, `loads` 645.8 → 135.0 ms; the adapters' rows are
unchanged (07c).

Card 07c (`Game.moves` native, the lichess adapter on the core's `push_san`, one native call
per game for the `.wpgames` moves): measured on a larger corpus, §10.11. On it the lichess
adapter parses 1,500 games in 64.8 ms instead of 1,155 ms; chess.com's (still `chess.pgn`, B14)
is unchanged (2,062 → 2,053 ms); `.wpgames` `dumps`/`loads` 1,272/1,153 → 325/335 ms.

### 10.5 Save files at year scale (~300k events)

Reuses `a_year()` from `tests/savefile/test_scale.py` (300,080 events across 20 sets; the save
file is 3.1 MB). Command: `.venv/bin/python bench_save.py 5` (≈ 6 min). The slow test itself
(`pytest -m slow tests/savefile/test_scale.py`, generous bounds) passes too (§10.8).

| What | Median | (min–max) |
|---|---|---|
| export (the year) | 7.99 s | 7.84–8.15 |
| preview restore (the year's file) | 4.02 s | 3.91–4.59 |
| restore into an empty device | 6.52 s | 6.46–6.65 |
| merge preview: the year into a device with its own 1,000 events (all 300k new) | 6.83 s | 6.79–6.92 |
| merge: the same | 10.06 s | 9.96–10.38 |
| merge preview: the laptop's file (the year + 900 events) into the year's device (`test_scale`'s direction) | 5.65 s | 5.63–5.77 |
| merge: the same | 13.91 s | 13.73–13.98 |

Card 12 (re-measured on `75c61a7`, same machine and script, 2026-11-20, idle: load 0.2 before,
1.6 after, the bench's own core): export 7.96 s (7.94–8.06), preview restore 4.07 (3.97–4.08),
restore 6.57 (6.49–6.70), merge preview all new 6.82 (6.79–6.84), merge 10.03 (9.87–10.25),
merge preview laptop → year 5.69 (5.66–5.79), merge 13.92 (13.76–13.97): unchanged within 1 %.
In the app, the export on quit fills the 5 s wait and finishes 8.0 s after quitting began
(`quit_app.py`, §B.4). Where the time goes, and card 13b's boundary: §14.

Card 13a (§14.6's Python fixes, same machine and script, 2026-11-20, load 1.0–2.0: the bench's
core plus desktop apps; before = `5d98a22`, two runs averaged): export 8.04 → **5.55 s**,
preview restore 4.05 → 3.29, restore 6.60 → 5.77, merge preview all new 6.82 → 6.00, merge
10.06 → 8.69, merge preview laptop → year 5.76 → 5.28, merge 13.97 → 11.10. Each fix alone
(export / merge laptop → year): contents once 6.61 / 12.78, one encoder 7.70 / 13.72,
verify-only read-back 7.60 / 13.59, keys hashed in C 7.89 / 13.75, plans that skip 8.14 / 14.06
(and the restore and all-new merge −0.4 to −0.8 s); every column in §14.9. In the app the export
on quit ends 5.64 s after quitting began (8.36 before), still after the 5 s wait. Python heap
peak of an export 321 → 308 MB.

Card 13b (the native events codec, §14.10; same machine and script, 2026-11-20; before =
`8d23f7b` and after run back to back, load 1.8–3.2: a browser and a chat client at about a
quarter of a core each, swap in use): export 5.79 → **2.95 s**, preview restore 3.58 → 1.38,
restore 6.13 → 4.07, merge preview all new 6.41 → 4.39, merge 9.31 → 7.53, merge preview laptop →
year 5.61 → 3.51, merge 11.82 → 6.63. On a quieter round (load 1.0–1.6) `8d23f7b` measured 5.57,
3.35, 5.74, 6.00, 8.73, 5.42 and 11.26 s, and 13b's first build (the same speed as the final one)
2.80, 1.32, 3.79, 4.06, 6.91, 3.27 and 6.39 s. In the app the export on quit is done 2.97 s after
quitting began, **within the 5 s wait** (6.06 s before). Python heap peak of an export
308 → 303 MB, RSS growth 320 → 321 MB.

### 10.6 Start-up

Process spawn until the first event-loop turn after the main window's `show()` (a
`QTimer.singleShot(0)` scheduled by a patched `QApplication.exec`), `QT_QPA_PLATFORM=offscreen`.
Cold = a fresh `CHESS_TRAINER_DATA_ROOT` in a scratch dir (empty decoded-set cache, first-run
migrations); warm = a second start on the same root. Command: `.venv/bin/python
bench_startup.py 7`.

| What | Median | (min–max) |
|---|---|---|
| cold (fresh data root) | 1.28 s | 1.27–1.33 |
| warm (second start, same root) | 0.42 s | 0.40–0.44 |

The ≈ 0.86 s difference is mostly the first decode of the bundled sets and openings (§10.2)
before the cache exists.

**Card 16 (the builds; 2026-11-21, idle machine, back to back).** The same measurement for a
frozen executable needs code in the process, so a throw-away probe package (kept outside the
repo) whose `__main__` patches `QApplication.exec` as the script above does and then calls
`chess_trainer.app.main` was built twice: with `8f1fce0`'s own PyInstaller spec (only the entry
script changed) and with `packaging/build.py`'s app options (only the entry and the names
changed); a variant of the script above runs the executable instead of `python -c` (7 cold and
7 warm runs each):

| What | cold (fresh data root) | warm (second start) |
|---|---|---|
| PyInstaller build of `8f1fce0` | 0.41 s (0.41–0.45) | 0.39 s (0.39–0.40) |
| **Nuitka build (card 16)** | **0.41 s** (0.40–0.41) | **0.39 s** (0.39–0.39) |
| from source (same probe, dev venv) | 0.38 s (0.38–0.41) | 0.38 s (0.37–0.39) |

Start-up is the same in both builds. Card 01's cold-start gap (1.28 against 0.42 s) is gone:
since card 06's native decoding (§10.2) and the cache's removal, a cold start decodes the
bundled sets in about 19 ms. Compiling fontTools and Pillow too (§10.7) changes nothing here:
neither is imported while starting (`STARTUP_FREE`, `tests/test_package.py`).

### 10.7 Packaged size (Linux, PyInstaller)

```bash
.venv/bin/pyinstaller --noconfirm --clean --distpath /tmp/pyi/dist --workpath /tmp/pyi/build packaging/chess-trainer.spec
du -sb /tmp/pyi/dist/chess-trainer; du -sh /tmp/pyi/dist/chess-trainer
cd /tmp/pyi/dist/chess-trainer/_internal && du -sb * | sort -rn | head -30
```

(`--distpath`/`--workpath` keep the repo's own `build/` and `dist/` untouched; the build took
24 s.) **Total `dist/chess-trainer`: 273.2 MB (263 MiB)**; the executable is 12.8 MB (it embeds the
PYZ archive of pure-Python modules, 12.6 MB compressed).

| Contributor | Size | Notes |
|---|---|---|
| Qt / PySide6 (`PySide6/`, `shiboken6`) | 97.3 MB | Qt libraries 73.6 MB, plugins 6.1 MB, QtWidgets/QtGui/QtCore bindings 15.1 MB |
| **matplotlib stack** | **63.7 MB** on disk + 3.9 MB in the PYZ = **67.6 MB (64.4 MiB)** | numpy + numpy.libs 38.5, matplotlib 18.4 (mpl-data 9.7), kiwisolver 5.7, contourpy 1.0, cycler/pyparsing/dateutil < 0.1; PYZ: matplotlib 2.1, numpy 1.4, pyparsing 0.2, dateutil 0.1 |
| system libraries pulled in by Qt's GTK3 platform theme | 33.3 MB | libgtk-3, glycin, cairo, X11, GLib, OpenSSL, systemd … (§6.2) |
| Pillow (`PIL`, `pillow.libs`) | 15.6 MB | stays (fpdf2) |
| zstandard | 11.0 MB | one C backend file (§6.2) |
| libpython3.14 + `python3.14` stdlib extensions + `base_library.zip` | 12.2 MB | |
| fontTools | 6.9 MB (+ 1.7 MB PYZ) | stays (fpdf2, card 14) |
| chess_trainer | 3.2 MB on disk (resources 3.1 MB, of which the endgame pool 2.2 MB) + 1.7 MB PYZ | |
| miniaudio + cffi | 2.1 MB | |
| fpdf2 | 0.7 MB PYZ | stays |
| **python-chess** | **0.28 MB** (PYZ, compressed) + metadata | its removal saves little size; it is about the licence |

Card 04 (native module, built with the Rust toolchain of §8.9, at `151f896` + card 04): before
(same tree with the module and stub moved away) **273,123,262 B**, after **278,843,131 B**
(+5,719,869 B = `_chesscore.cpython-314-x86_64-linux-gnu.so` 5,719,136 B + `_chesscore.pyi`
733 B, which `collect_data_files` picks up). The `.so` is 395 KB stripped: the rest is debug
information (`debug = "line-tables-only"`, mostly the standard library's), worth stripping in
card 16's build. The frozen app launches cleanly; a throw-away probe built from the same spec,
loading the module only through `importlib`, imports it and catches a panic. The wpset
executable contains it too.

**Installed venv size of the matplotlib stack** (`.venv/lib/python3.14/site-packages`):
matplotlib 36.6 MB, numpy 41.0 MB, numpy.libs 23.9 MB, kiwisolver 5.8 MB, contourpy 1.3 MB,
pyparsing 1.1 MB, python-dateutil 0.7 MB, tzdata 0.5 MB, cycler 0.04 MB, dist-info 0.6 MB:
**111.3 MB**. Pillow (21.9 MB) and fontTools (28.4 MB) stay.

```bash
cd .venv/lib/python3.14/site-packages && du -scb matplotlib numpy numpy.libs kiwisolver contourpy cycler pyparsing dateutil tzdata {matplotlib,numpy,kiwisolver,contourpy,cycler,pyparsing,python_dateutil,tzdata}-*.dist-info
```

**Card 15 (matplotlib stack removed)**, measured from scratch on both sides the same way
(`measure_sizes.sh` in card 15's notes): `git archive HEAD` (`2d98504`) and a copy of the
card's working tree, each with a fresh venv (`pip install -e ".[dev]"` for the installed size;
another with `pip install -e ".[build]" -c packaging/requirements-build.txt`, then the
PyInstaller build above with `--distpath`/`--workpath` outside the tree).

| | Before (`2d98504`) | After (card 15) | Change |
|---|---|---|---|
| installed: `site-packages` of the `.[dev]` venv | 544,288,028 B (519.1 MiB) | 431,295,812 B (411.3 MiB) | **−112,992,216 B (−107.8 MiB)** |
| packaged: `dist/chess-trainer` | 283,438,439 B (270.3 MiB) | 216,809,029 B (206.8 MiB) | **−66,629,410 B (−63.5 MiB)** |
| of which the executable (PYZ inside) | 12,492,808 B | 8,325,536 B | −4.2 MB (matplotlib 2.09, numpy 1.44, pyparsing 0.23, dateutil 0.14, mpl_toolkits 0.12 MB of PYZ) |
| PyInstaller build time | 23 s | 17 s | |

Before, the stack in `_internal` was numpy.libs 23.8, matplotlib 18.2, numpy 14.4, kiwisolver
5.7 and contourpy 1.0 MB (63.2 MB) plus the 4.2 MB in the PYZ and its metadata; `chess_trainer`
grew 13.77 → 15.04 MB, the two oblique DejaVu files (1.28 MB). The 283.4 MB before is card 01's
273.2 MB plus card 04's native module (+5.7 MB), card 14's fonts (+1.5 MB) and what the cards
since added to `chess_trainer`; after is 56.4 MB below card 01's build. **Biggest
contributors after**: Qt / PySide6 96.8 MB; the system libraries of Qt's GTK3 platform theme
≈ 33 MB (§6.2); `chess_trainer` 15.0 MB on disk (resources with the endgame pool 2.2 MB and the
fonts 2.7 MB, the native module 5.7 MB) + 1.9 MB PYZ; Pillow 15.4 MB (`pillow.libs` 11.5,
`PIL` 3.9) + 0.6 MB PYZ; zstandard 11.0 MB; libpython + stdlib ≈ 12 MB; fontTools 6.7 MB + 1.7 MB
PYZ; fpdf2 0.7 MB PYZ. The frozen app launches offscreen with a fresh `CHESS_TRAINER_DATA_ROOT`
(10 s, no traceback in its output or `trainer.log`); a throw-away probe built from the same spec
(entry script calling `pdf.write_pdf`) writes the fixture report's PDF byte-identical to a run
from source but for `/CreationDate` and `/ID`, so the frozen build finds the bundled fonts and
draws the SVG charts.

**Card 16 (Nuitka replaces PyInstaller)**, both built on 2026-11-21 on this machine from scratch:
`8f1fce0` (`git archive`) with its own specs in a fresh `.[build]` venv, as above (it measured
216,809,053 B, 24 B off card 15's figure), and a copy of card 16's working tree exactly as
the README says: a fresh venv, `pip install -e ".[build]" -c packaging/requirements-build.txt`
(14 s, the Rust module built cold), then `python packaging/build.py`.

| | PyInstaller (`8f1fce0`) | Nuitka (card 16) | Change |
|---|---|---|---|
| app folder `dist/chess-trainer` | 216,809,053 B (206.8 MiB) | 210,492,273 B (200.7 MiB) | **−6.3 MB** |
| the same as a `tar.gz` (what users download) | 86,280,647 B | 76,397,503 B | **−9.9 MB** |
| `wpset` (one file) | 17,600,920 B | 11,229,392 B | −6.4 MB |
| build time (app; wpset), 12 cores, no ccache | 17 s; 10 s | 154 s; 29 s (19.4 CPU-minutes in all) | |

Biggest contributors of the Nuitka folder: **Qt / PySide6 95.9 MB** (ICU 39.1 MB, the Qt
libraries 34.5 MB, `PySide6/` 21.5 MB with the bindings and the plugins' 5.6 MB, libpyside6 and
libshiboken6 0.8 MB; PyInstaller 96.8 MB); **the executable
46.4 MB**: the app's code compiled to C plus the standard library, fontTools and Pillow as
bytecode and the constants (PyInstaller's executable was 8.3 MB, with every pure-Python module
as compressed bytecode); libpython, the standard library's extension modules and the system
libraries they need (OpenSSL, SQLite, libffi, liblzma, libbz2, expat, uuid, zstd) 21.6 MB;
Pillow 17.6 MB (`PIL` with its extension modules 3.9 MB, its bundled libraries 13.7 MB);
zstandard 11.0 MB (its C backend; the cffi backend stays out); `chess_trainer` 7.3 MB (the
resources 5.9 MB with the fonts 2.7 MB, the native module 1.47 MB, stripped: 5.7 MB before,
§8.4); fontTools' compiled extensions 6.7 MB; miniaudio and cffi 2.2 MB; fpdf2's sources and
metadata 1.6 MB; licences and notices 0.15 MB (with the GPL-3.0 and LGPL-3.0 texts the user's decision added, §2). **Gone**: the ≈ 33 MB of system libraries Qt's
GTK3 theme pulled into the PyInstaller folder (GTK 3, GLib, cairo, X11, krb5, systemd, …):
Nuitka bundles no system libraries but those the standard library's modules need, and the GTK3
theme plugin uses the system's GTK. **Larger**: the code, compiled C being bigger than
compressed bytecode.

**Compiled or bytecode** (`BYTECODE_PACKAGES` in `build.py`): a first build compiled every
module Nuitka followed; fontTools (233 modules, 44 MB of object files, a third of the total)
and Pillow made its executable 76.9 MB against 46.5 MB with the two packages as bytecode, and
its build 4 min 52 s against 2 min 34 s (36 against 18 CPU-minutes); the report PDF with its 8
SVG charts, the work both packages do, took 1.25 s compiled and 1.17 s as bytecode (5 runs
each, the fixture report in a probe build). The app's own code stays compiled (the point of
the change); third-party open-source code gains nothing from it.

Built once more in the developer's `.venv` (stale NumPy, matplotlib, defusedxml and PyInstaller
in it, `dist/wpset` an old one-file executable): `build.py` warned about the 33 unpinned
packages, left NumPy out of fpdf2's imports with a note, replaced `dist/wpset` and left
`dist/chess-puzzle-trainer` alone, and made an app folder with the same files and sizes as the
fresh environment's; neither build's report nor folder holds NumPy or defusedxml (the user's
first run, before the fix, had bundled 145 NumPy modules: 263.7 MB). The frozen app launches
offscreen with a fresh `CHESS_TRAINER_DATA_ROOT` (10 s, no traceback in its output or
`trainer.log`) and, running, maps Qt, PySide6, shiboken6, the Qt plugins and the
native module from its own folder (`/proc/PID/maps`). The throw-away probe built from the same
options (§10.6) shows the About dialog with every library's version read from metadata, writes
the fixture report's PDF byte-identical to a run from source but for `/CreationDate` and `/ID`
(the fonts read as files from `chess_trainer/resources/fonts/`, fpdf2 imported by
`SourceFileLoader` from `fpdf/`), and with `fpdf/output.py` in the built folder replaced by a
copy whose PDF header comment is changed, the next PDF carries the change (pypdf reads it).
`wpset --help`, `from-pgn` on `scripts/openings/*.pgn` (with and without `--strict`), `info`
and a missing input give stdout, stderr, exit status and `.wpset` bytes identical to a run from
source.

### 10.8 Checks on the unchanged code (card 01)

`ruff check .` — all checks passed; `ruff format --check .` — 387 files already formatted;
`mypy` — no issues in 387 source files; `pytest` — 3,211 passed, 301 deselected (6 min 25 s);
`pytest -m slow` — 301 passed, 3,211 deselected (3 min 55 s); launch smoke check (offscreen,
fresh scratch data root, `timeout 10`) — ran until the timeout, no traceback.

Card 02: `pytest` — 4,249 passed (3,211 + 1,038 golden), 313 deselected (6 min 50 s);
`pytest -m slow` — 313 passed (301 + 12 golden; 4 min 43 s); ruff, ruff format and mypy clean
(398 files); `generate_chess_golden.py --check` up to date; launch smoke check (offscreen,
fresh scratch data root, `timeout 12`) — ran until the timeout, no traceback.

Card 04: `pytest` — 4,274 passed (+10), 313 deselected (6 min 59 s); `tests/chesscore` 1,044;
ruff, ruff format and mypy clean (402 files); stubtest clean; `cargo fmt --check`, `clippy -D
warnings`, `cargo test` (1 test) and `cargo deny check licenses bans sources` pass on the
pinned 1.100.0; `generate_chess_golden.py --check` up to date; launch smoke check from source
and from the PyInstaller dist — ran until the timeout, no traceback. `pytest -m slow` not run
(no save-file, merge, event-log or set-cache change).

Card 05a: `pytest` — 4,274 passed (unchanged; no Python change), 313 deselected (7 min 30 s);
`tests/chesscore` 1,044; ruff, ruff format and mypy clean (402 files); stubtest clean after
`maturin develop`; `cargo fmt --check`, `clippy -D warnings` (crate-wide deny lints), `cargo
test` (27 unit tests, 13 golden, 7 perft + 1 ignored, 4 garbage) and `cargo deny` pass;
`generate_chess_golden.py --check` up to date; launch smoke check (offscreen, fresh scratch data
root, `timeout 10`) — ran until the timeout, no traceback. `pytest -m slow` not run (no
save-file, merge, event-log or set-cache change). Core timings in §11.9.

Card 05b: `pytest` — 5,108 passed (+834), 165 skipped (the native core's pgn and syzygy golden
tests, cards 09 and 08), 325 deselected (7 min 32 s); `pytest -m slow tests/chesscore` — 24
passed (12 per implementation, 61 s); ruff, ruff format and mypy clean (407 files); stubtest
clean after `maturin develop`; `cargo fmt --check`, `clippy -D warnings`, `cargo test` (27 unit,
4 garbage, 13 golden, 6 observed, 7 perft + 1 ignored; the ignored deep perft passes in 5.45 s)
and `cargo deny` pass; `cargo tree -p chesscore-py -e normal,no-proc-macro --target all` lists
`chesscore`, `pyo3`, `pyo3-ffi`, `libc`, `once_cell`, `portable-atomic` (no dev crate);
`generate_chess_golden.py --check` up to date; launch smoke check (offscreen, fresh scratch data
root, `timeout 12`) — ran until the timeout, no traceback. Full `pytest -m slow` not run (no
save-file, merge, event-log or set-cache change).

Card 16: `pytest` — 4,507 passed (+10: `QML2_IMPORT_PATH`, `build_folder()`, the metadata
spelling, the licence texts, the Nuitka notices row, and `tests/test_build.py`'s 5), 315
deselected (4 min 37 s); ruff and ruff format clean (428 files), mypy clean (428 files, now
with `packaging/build.py`); stubtest clean; `cargo fmt --check`, `clippy -D
warnings`, `cargo test` (119) and `cargo deny` pass; launch smoke check from source and of the
Nuitka build (offscreen, fresh scratch data root, `timeout 10`) — ran until the timeout, no
traceback in the output or `trainer.log`. `pytest -m slow` not run (no save-file, merge,
event-log or set change); `-m real_engines` not run (the engines were checked by hand, §4.2).

### 10.9 Loading the openings (card 06b)

The bundled openings (3 files, 142 lines) as the app loads and uses them: `OpeningLibrary.scan()`
(decode or cache read, `Opening.of`), `conflicts` over every line (what the folder dialog and
"add to folder" compute, SPEC §14.7), the line selector's `line_groups`, the About's `eco_info`
(SPEC §14.10) and repertoire practice's pools (SPEC §14.8). Same machine and method, before = `106835b`,
both runs back to back (2026-11-19):

| What | Before | After |
|---|---|---|
| `scan()`, no decoded-set cache | 4.29 ms | 2.34 ms |
| `scan()`, warm decoded-set cache | 3.29 ms | 2.03 ms |
| `conflicts` (repertoire of every line) | 153.5 ms | 2.32 ms |
| `line_groups` of every opening | 138.3 ms | 3.44 ms |
| `eco_info` of every opening (ECO table already loaded) | 200.2 ms | 2.94 ms |
| repertoire practice pools, both sides | 199.4 ms | 4.27 ms |
| **`scan()` (no cache) + `conflicts`** | **160.3 ms** | **4.67 ms** |

Most of the old time was `openings.training.line_start`, which pushed and popped all 20 first
moves per line on a python-chess board; 06b looks the position up in a table of the 20 first
moves' piece bitboards built once (`to_raw()[:8]`, the first legal move in `legal_moves` order
wins, as before). The rest is the native board's `push`/`epd`. Other dev paths on the new core:
`build_endgame_pool.py --check` 17.6 → 10.4 s (the B2/B16 conversions are about 15 % of what is
left), `build_default_openings.py --check` 0.25 → 0.23 s (start-up dominated).

### 10.10 The endgame pool and the endgame checks (card 07b)

The bundled pool (`resources/endgames/pool.wpend`, 99,599 records, 2.2 MB) as the app and the
pool scripts use it, and the tablebase side of the judge. Same machine and method (medians of 7
rounds, 5 for the loops over every record), before = `086c662` (`git archive` with the same
compiled module first on `PYTHONPATH`), both runs back to back (2026-11-19):

| What | Before | After |
|---|---|---|
| `loads` (decompress, check every record; builds no board) | 592.0 ms | 598.9 ms |
| `Pool.position(i)` per record (decode and validate the board) | 27.6 µs | 11.3 µs |
| `oriented(o)` per record, o = 0 / 1 / 2 / 3 | 1.76 / 6.45 / 6.78 / 11.64 µs | 0.65 / 1.26 / 1.04 / 1.42 µs |
| `Serving.from_pool` per record (decode, position id, orient) | 57.5 µs | 29.0 µs |
| `PoolPosition.position_id` per record | 11.7 µs | 8.4 µs |
| `Pool.validate()` (every record) | 2,625 ms | 1,086 ms |
| `encode_pool` (every record: the writer of `select`) | 1,824 ms | 1,244 ms |
| `game_end` per served position (300) | 6.65 µs | 0.93 µs |
| `TablebaseService.result` per served ≤ 5-piece position (300) | 124.3 µs | 132.5 µs |
| `TablebaseService.classify_moves` (same positions) | 10.92 ms | 11.22 ms |
| `PositionJudge.check`, exact (same positions) | 10.96 ms | 11.35 ms |
| `build_endgame_pool.py --check` (wall, two runs each) | 10.18 / 10.29 s | 8.16 / 8.07 s |

Loading builds no board, so it is unchanged; serving no longer converts (B2) and the native
`mirror`/`transform` are 5–8× faster. The tablebase calls pay B11's conversion (about 8 µs per
call and 1 µs per move, +3 %) on top of python-chess's probing, which dominates; card 08 removes
both. The throw-away scripts are kept with card 07b's notes, outside the repo.

### 10.11 Player evaluation (card 07c)

A corpus of 1,500 real games (the first 1,500 decisive or drawn standard games, ≥ 2 plies, of
the local Lichess database dump `lichess_db_standard_rated_2026-10`, 102,216 plies), turned into
lichess export objects and chess.com archive objects (PGN with `[%clk]`) and read through both
adapters, plus the engine pass's cache for both platforms written by the report job with a stub
engine (hash and material scores, every class from brilliant to blunder occurs). Same machine
and method, medians of 5 rounds, before = `fec58f7` (`git archive` with the same compiled module
first on `PYTHONPATH`), both runs back to back (2026-11-19); "both" = the lichess and chess.com
copies (3,000 games, 204,432 plies; 2,000 analysed):

| What | Before | After |
|---|---|---|
| lichess `parse_game`, 1,500 games | 1,155 ms | 64.8 ms |
| chess.com `parse_game`, 1,500 games (`chess.pgn`, B14) | 2,062 ms | 2,053 ms |
| `.wpgames` `dumps`, every month of both | 1,272 ms | 325 ms |
| `.wpgames` `loads`, the same files | 1,153 ms | 335 ms |
| report job from cached games and analysis, 1,000 games (lichess / chess.com) | 2,287 / 2,238 ms | 919 / 871 ms |
| `build_engine_sections`, both | 3,227 ms | 1,033 ms |
| of it: `games_tactics_analysis` / `analyze_forks` / `analyze_skewers` | 482 / 1,195 / 1,002 ms | 284 / 143 / 243 ms |
| `review_game` over the 2,000 analysed games | 6,997 ms | 1,562 ms |
| missed tactics `find_candidates`, 2,000 games | 873 ms | 168 ms |
| engine pass position walk (`_positions` + `position_key`), every game | 5,194 ms | 207 ms |
| live evaluation's `game_positions`, every game | 12,169 ms | 261 ms |
| `book_graph` of the bundled openings | 3.83 ms | 2.68 ms |
| `book_length` + `missed_book_moves`, every game × 3 openings | 1,182 ms | 55.2 ms |
| report job with fresh analysis, stub engine, 1,000 games (lichess / chess.com, one run) | 28.5 / 28.1 s | 35.6 / 36.1 s |
| live evaluation of 120 games, stub engine (one run) | 3.73 s | 3.96 s |
| analysis board's quick pass over 40 trees, stub engine (one run) | 1.58 s | 1.93 s |

The last three rows pay B13 (§9.3): each search hands the engine a python-chess board rebuilt
from the native one with its whole move stack, about 3 µs per ply of the stack (≈ 80 µs per
search at this corpus's game length; the quick pass converts twice, B15 then B13). The stub
engine answers in about 200 µs; a depth-14 Stockfish search takes tens of milliseconds, so with
the real engine it is under 0.1 % (the real-engine run of the 07c row in §4.2: 20.08 → 20.28 s).
Card 10 removes it (10b did: §10.13). Everything else is the native board (`push`, `epd`, `copy` and the queries
5–50× faster, §11.9), the `.wpgames` codec's one call per game (§11.12) and the statistics'
mask reads (§11.11). The throw-away scripts (`make_corpus.py`, `dump.py`, `bench.py`,
`real_engine.py`, `render_game_view.py`) are kept with card 07c's notes, outside the repo.

### 10.12 Syzygy probing (card 08)

The tablebase service and the raw probes, before (python-chess's `chess.syzygy` plus B11's
conversion) and after (Fathom through `chesscore.syzygy`). Same machine and method, medians of
5 rounds per call, warm (tables mapped, files hashed), both runs back to back on an idle machine
(2026-11-19); "before" = `385ff13` (`git archive` with the same compiled module first on
`PYTHONPATH`); `data/syzygy`. "Pool" = the first 300 served ≤ 5-piece positions of the bundled
pool, 19.8 legal moves each; "golden" = the 100 valid, supported positions of `syzygy.json`,
11.7 legal moves each.

| What (per position) | Pool before | Pool after | Golden before | Golden after |
|---|---|---|---|---|
| `TablebaseService.classify_moves` | 10,849 µs | 121 µs | 6,366 µs | 88 µs |
| `result_preserving_moves` | 10,851 µs | 120 µs | 6,388 µs | 84 µs |
| `PositionJudge.check`, exact (`result` + `classify_moves`) | 10,983 µs | 203 µs | 7,137 µs | 139 µs |
| `TablebaseService.result` | 138 µs | 80 µs | 761 µs | 61 µs |
| `TablebaseService.probe_dtz` | 129 µs | 79 µs | 763 µs | 62 µs |
| `TablebaseService.probe_wdl` | 69 µs | 4.2 µs | 56 µs | 3.6 µs |
| raw `Tablebase.probe_wdl` (pool) | 49.4 µs (20,000/s) | 0.6 µs (1.6 M/s) | | |
| raw `Tablebase.probe_dtz` (pool) | 106 µs (9,400/s) | 75 µs (13,400/s) | | |

`classify_moves` is now one root probe in Fathom instead of a python-chess DTZ probe per move
(90×); the judge's exact check, which also calls `result`, is 54× faster. A DTZ alone gains
least (1.4–1.7×): Fathom's public route to it, `tb_probe_root`, probes every legal move too.
A one-entry cache of the last root probe would halve the judge's check (`result` then
`classify_moves` on the same position); not done, since 0.2 ms per check is already far below
a Stockfish call. B11's conversion (about 3 %, §10.10) is gone with python-chess.

First use, in a fresh process (hashing every table a probe needs, once per run, §8.8): the
first exact check of one KPvKB position 4.9 ms (0.05 ms again); all 2,666 served ≤ 5-piece
positions of the pool 0.89 s in the first pass, 0.33 s in the second. Hashing runs at about
334 MiB/s; the worst single closure, KPPvKP's 850 MiB, takes about 2.5 s, once per run.

Whole runs: the 56,084-position raw differential (§8.8) 3.6 s after; the service dump over the
pool's ≤ 5-piece positions (38,387 records, every orientation, several clocks, children) 9.6 s
after (each run took minutes before). The throw-away scripts (`card08.py`, `damage.py`,
`firstuse.py`) are kept with card 08's notes, outside the repo.

### 10.13 The engines on the UCI client (card 10b)

Same machine (§10.1), 2026-11-20; before = `bb9d091` (`git archive` with the same compiled module
first on `PYTHONPATH`), each pair run back to back on an idle machine. Throw-away scripts, kept with
card 10b's notes outside the repo: `dump10b.py` (07c's `dump.py` with stubs that take whichever
board the app hands them, plus a live-search stub streaming 20 depths × 3 lines), `bench10b.py`,
`bench_process.py`, `live_board.py`, `session_close.py`, `cancel_report.py`.

**Stub engines, 07c's corpus** (§10.11). The stubs' own work (legal moves, EPD, checks) ran on the
python-chess boards B13/B17 handed them before and runs on native ones now, so these rows are the
app plus a faster stub, as 07c's were:

| What | Before | After |
|---|---|---|
| report job with fresh analysis, stub engine, 1,000 games (lichess / chess.com, one run) | 36.1 / 36.1 s | 6.95 / 6.90 s |
| missed tactics from those reports (lichess / chess.com) | 4.86 / 4.79 s | 1.75 / 1.92 s |
| live evaluation of 120 games | 3.91 s | 0.71 s |
| analysis board's quick pass over 40 trees | 1.35 s | 0.20 s |
| analysis board's live search, 1,372 positions (stacks of 44 plies on average) | 1.99 s | 0.43 s |

Every output byte-identical before and after: both adapters' games, the `.wpgames` files, every
row of both analysis databases, the saved report files, the missed-tactic puzzles and `.wpset`
bytes, live evaluation with move review (all ten classes) and book, the quick pass, the live
search's lines (scores and PVs at every depth), and the 13,198 lines the logging fake engine
(`tests/engines/fake_uci.py`, behind a tee) received from the engine pass, the quick pass and
missed tactics. 07c's fresh-pass row was 28.5 s before B13 and 35.6 s with it.

**The app's own cost per search** (stubs that return a fixed answer: the same work whatever the
board type; medians of 3):

| What | Before | After |
|---|---|---|
| engine pass, 1,000 games (68,371 plies), one engine | 10.32 s | 0.91 s |
| quick pass, 13,554 boards (stacks of 40.9 plies on average) | 1.81 s | 0.034 s |
| live evaluation, 200 games | 2.18 s | 0.22 s |
| live search, 2,635 positions × 20 depths × 3 lines | 0.73 s | 0.23 s |

B13 cost about 130 µs per search at these stack lengths (the root's 14 integers and the stack
replayed into python-chess); the quick pass paid nothing else. The stubs build no `position`
command; the client's (24.7 µs for 80 plies, §13.8) is in the next row.

**Against an engine process**: the engine pass over 100 games (6,782 plies), one engine, the
logging fake as a real process (plain `stockfish,varied` mode), best of 3: **10.52 → 6.42 s**, about
0.5 ms less per search (chess.engine's event-loop round trip and B13, against the client's
`position` command and reader thread; the fake replays each position with python-chess, which is
most of what is left).

**Real engines, by hand, outside the tests:**
- `scripts/rated_endgame_demo.py --auto --count 6 --seed 7` (Stockfish 17.1 `/usr/games/stockfish`,
  Maia-3 from the user's settings, `data/syzygy`, a scratch `CHESS_TRAINER_DATA_ROOT`): the same six
  positions (1006, 1213, 1344, 1440, 1493, 1508) and rating path (1178, 1308, 1407, 1486, 1548,
  1594) before and after, exit 0, nothing on stderr; 33 → 39 moves played (two-thread Stockfish),
  11.9 → 12.1 s.
- 07c's report comparison (Stockfish 17.1, one engine, one thread, depth 10, 20 corpus games, 1,451
  plies): the report JSON, all 1,434 analysis rows and the 6 missed-tactic puzzles (53 candidates)
  with their `.wpset` byte-identical; report 20.31 → 18.86 s, puzzles 0.82 → 0.77 s.
- The analysis board's live search, offscreen (`AnalysisPage` with its real engine factories,
  Stockfish 17.1, two threads, three lines, after 1. e4 e5 2. Nf3 Nc6 3. Bb5): three lines at
  depth 21 after 4 s; turning the engine off ended the search (its `bestmove` came, the live
  search's analysis was gone 1.5 s later); `shutdown` left no process and no `uci-*` or
  `live-search` thread.
- Cleanup, checked with `ps`: an endgame session's engines (the judge, Maia-3 after one turn, and
  the next attempt's Maia-3 still starting) closed in 0.27 s, nothing left once the spare's start
  ended; a report's engine pass on four Stockfish processes at depth 18, cancelled after 2 s:
  returned 0.34 s later, no process and no reader thread left; a Python process that exited with
  the live search's Stockfish searching and nothing closed: the engine was killed at exit (exit
  code −9), none left.
- `pytest -m real_engines`: 2 passed (`test_real_stockfish_smoke`,
  `test_a_real_engines_test_sees_the_real_lookup`).

### 10.14 Report charts (card 14)

Same machine, offscreen, load 0.6–1.0, three rounds of fresh processes each (the rounds agree
within 5 %; medians shown), before = `5239a2a`'s view loaded from `git show HEAD:` beside the
working tree's, both on the fixture report in the app's light colours. Script `measure.py` with
card 14's notes (outside the repo).

| What | Before (matplotlib PNG) | After (SVG + QtSvg) |
|---|---|---|
| draw all 8 charts, warm (median of 10) | 1,313 ms | 46.7 ms (SVG ≈ 20 ms, rendering to `QImage`s ≈ 26 ms) |
| draw all 8 charts, first in the process (imports, fonts) | 1,692 ms | 284 ms |
| report view: first chart shown, warm / cold | 208 / 561 ms | 128 / 205 ms |
| report view: all charts shown, warm / cold | 1,547 / 1,996 ms | 133 / 213 ms |
| bytes kept per report in the cache (PNG / SVG) | 465,603 | 252,434 |
| RSS growth drawing the 8 charts 11 times | 182 MB | 66 MB |
| RSS after four reports in fresh views (base 79–80 MB) | 408 MB | 246 MB |

The view's time to its first chart is now mostly building the report's widgets before the
drawing thread starts; each chart takes 2–6 ms to draw and 2–7 ms to render. A cache hit
renders the 8 SVGs on the GUI thread (≈ 26 ms in all; it decoded and scaled 8 PNGs before).

### 10.15 Report PDF (card 15)

Same machine, idle, three rounds of fresh processes (agreeing within 2 %; medians shown).
Before = `2d98504` (an export of HEAD with its built module, put first on `PYTHONPATH`), after =
the card's tree; `build_pdf` drawing its own charts, the first build in the process and the
median of 7 more (`time_pdf.py` with card 15's notes, outside the repo).

| What | Before (matplotlib PNG) | After (SVG as vectors) |
|---|---|---|
| fixture report (8 charts, 9 pages): first / warm | 1.71 / 1.60 s | 0.87 / 0.83 s |
| no-engine variant (4 charts, 4 pages): first / warm | 0.85 / 0.84 s | 0.48 / 0.49 s |
| PDF size, fixture / no-engine | 458,318 / 291,823 B | 212,787 / 132,392 B |

fpdf2 converting the 8 SVGs is ≈ 0.53 s of the fixture's 0.83 s (25–103 ms per chart, measured
by the probe of §15.8); drawing them is 0.05 s (§10.14). The charts are ≈ 156 KB of the
fixture's PDF; without them it is 56.8 KB (text and the four font subsets).

## 11. The chess core (card 05a)

Card 05a wrote the chess core in `rust/core` (crate `chesscore`) from the rules of chess and the
FEN, SAN and UCI conventions, and proved it with `cargo test` against card 02's fixtures, read in
place. This section is what card 05b binds: the representation, the move order, every behaviour
decision, the error model and the binding surface; 05b's bindings and facade are §11.10, and
the behaviour 05b matched to python-chess beyond the fixtures is marked *observed* in §11.4 and
§11.5. The code cites "native DESIGN §11.n".

### 11.1 Modules

```
rust/core/
  Cargo.toml       no dependencies; dev-dependencies ruzstd (MIT) and serde_json (MIT OR
                   Apache-2.0) for the fixture tests and the bench only
  src/lib.rs       crate lints (below), re-exports, STARTING_FEN
  src/types.rs     Color, PieceType, Piece, Square, Move (uci(), set-cache packing)
  src/bitboard.rs  Bitboard = u64; BB_* constants; popcount, lsb, msb, scan_forward (ascending),
                   scan_reversed (descending), flip_vertical/horizontal/diagonal/anti_diagonal
  src/attacks.rs   compile-time tables: knight, king, pawn attacks, empty-board rays
                   (FILE/RANK/DIAG_RAYS = BB_*_ATTACKS[sq][0]), between, line; slider attacks
  src/position.rs  Position (the 14 integers) and RawPosition; piece queries, editing, attacks,
                   checkers and pins, castling rights, en passant, keys and board_eq, mirror,
                   transform, insufficient material
  src/movegen.rs   legal moves in the pinned order, masks, captures, en passant, is_legal,
                   normalize_castling, move flags, play_unchecked (push semantics), perft
  src/fen.rs       FEN in (pluggable clock parser) and out, epd, board_fen, text diagram
  src/uci.rs       Move::from_uci, Position::parse_uci
  src/san.rs       san, parse_san, variation_san
  src/status.rs    Status flags, status(), is_valid()
  src/board.rs     Board = Position + move stack: push/pop/peek, copies, push_uci/push_san/
                   san_and_push, is_repetition, is_game_over; is_checkmate, is_stalemate
  src/error.rs     FenError (+ FenQuote), UciError, ParseUciError, SanError, IllegalMoveInLine
  src/wpset.rs     (06a) the `.wpset` records: positions, sorted move indices, extensions (§11.12)
  tests/golden.rs  card 02's fixtures (§11.8); tests/perft.rs; tests/garbage.rs;
                   tests/observed.rs (05b: python-chess's observed outputs, §11.4);
                   tests/decided.rs (05b follow-up: kings marked promoted, §2, §11.4);
                   tests/wpset.rs (06a: the record codec, §11.12)
  examples/bench.rs  the timings of §11.9
```

**Invariant 5 in the crate.** `#![forbid(unsafe_code)]`, and outside tests
`deny(clippy::unwrap_used, expect_used, panic, indexing_slicing)` for the **whole crate**, not
only the parsers, so `cargo clippy -D warnings` enforces it everywhere. Table lookups go through
`get` with a `Square` whose index is always below 64 (the bounds check folds away); the one
scoped `allow(indexing_slicing)` covers the `const` table builders, where an index out of range
fails the build instead of panicking. No recursion depends on input (perft recurses on its
depth argument). Clocks saturate; the FEN parser bounds its row split and column counts, so a
huge input costs time linear in its length and nothing else.

### 11.2 Representation

- `Square(u8)` (a1 = 0 … h8 = 63, built only through checked constructors), `Color` with
  `Black = 0`, `White = 1` (python-chess's `bool`, so `index()` is also the index of
  `occupied_co` and `BB_PAWN_ATTACKS`), `PieceType` 1–6, `Piece`, and `Move { from, to,
  promotion, drop }`. The null move is a1a1 with neither promotion nor drop (`is_null()`, Python's
  falsy move); `Move(0, 0, promotion=QUEEN)` is not null and writes `a1a1q`. Drops only come
  from UCI parsing and are never legal.
- `Position` is `Copy` (about 120 bytes): `by_type[6]` (pawns … kings), `by_color[2]`,
  `promoted`, `turn`, `castling_rights` (the **raw** rook-square bitboard, possibly unclean),
  `ep_square` (as set: after any double push, or whatever square the FEN names), and the clocks as
  `u64`. These are the decoded-set cache's 14 integers: `Position::from_raw(&RawPosition)` and
  `to_raw()` convert exactly. `from_raw` refuses only bitboards that contradict each other
  (`RawPositionError`: a square in two piece bitboards or both colours, or piece and colour
  bitboards covering different squares); unclean castling rights, any en passant square and a
  promoted mask beyond the pieces round-trip as they are. 06b can treat the error as a stale cache.
  (The cache was removed after 06b, §4.2; the 14 integers remain the codec's form.)
- `Board` is a `Position` plus a stack of `(move, position before it)`: `pop` restores the
  earlier position exactly and `is_repetition` compares earlier positions. `copy(false)` drops the
  stack, `copy_with_last(n)` keeps the last `n` (`copy(stack=n)`).
- Attack tables are built by `const` evaluation (between and line, 32 KB each, are `static`);
  slider attacks walk each ray to its first blocker (classical, no magics).
- With several kings of one colour (an invalid position) `king()` is the highest one; without a
  king of the side to move nothing is ever in check and every pseudo-legal move is legal.
- `piece_map` lists squares from h8 down to a1, as python-chess iterates it.

### 11.3 Legal-move order

Derived from the observed outputs (§5.6), implemented as this rule (`movegen.rs`):

- **Not in check:** every non-pawn piece of the side to move, the king among them, by
  from-square descending, each piece's targets descending; then castling, kingside before
  queenside; then pawn captures by from-square descending, each pawn's targets descending,
  promotions `q r b n`; then single pushes, then double pushes, each by square descending;
  en passant last, capturers by from-square descending.
- **In check:** the king's moves first, targets descending; with a single checker, the other
  pieces' moves onto the checker or the squares between in the order above (castling never);
  en passant last.

The generator emits moves in that order and drops illegal ones as it goes: a king target must
not be attacked once the king has left its square, a pinned piece stays on the line through its
king, an en passant capture is played out and the king tested, and castling (standard chess
only) needs a clean right, empty squares between king and rook, no check, and no attacked square
on the king's path. So `from_mask`/`to_mask` filtering and `legal_captures` keep the order
(captures = the masked generation onto enemy pieces, then en passant). **Every fixture position
matches**: the 164 valid positions of `edge.json` (2,717 legal moves, 12 positions in check) and
all 24,410 of `sweep.jsonl.zst` (559,636 moves, 2,930 in check), with no special cases.

### 11.4 Behaviour decisions

From the fixtures, unless marked *unpinned* (a choice 05a made where no fixture decides;
05b may revisit any of them, and card 02's generator can pin one if it matters) or *observed*
(05b: matched to python-chess's outputs on probe inputs where a differential fuzz found the core
disagreeing; pinned by `rust/core/tests/observed.rs` with the recorded values, never from
python-chess's code):

- **FEN reading.** Fields split on Python's `str.split()` whitespace (Unicode White_Space plus
  U+001C–U+001F); 1 to 6 fields, missing ones `w - - 0 1`. Checks in this order: empty, turn
  (`w`/`b`), castling, en passant (`-` or a square name), half-move clock, fullmove number (0
  becomes 1), extra fields, and the position part last (`not a fen` gets the turn message,
  `nonsense` the rows message). In the position part: the row count first, then each row from
  rank 8 in turn: `two subsequent digits` and `invalid character` as met (digits are 1–8; `~`
  marks the piece before it promoted), the column count at the row's end. *Unpinned:* `~` not
  directly after a piece is an invalid character.
- **Castling field.** `-`, or at most two of `KQA–H` followed by at most two of `kqa–h` (so
  `qkQK`, `KKQ`, `e4` are refused). With that colour's rooks on its back rank and its king where
  it stands (`king()`: the highest if several), squares compared by number: `K` is the highest
  rook if it stands above the king, else the h-file corner (no rook, no king, or the highest rook
  below the king); `Q` is the lowest rook if it stands below the king, nothing if there is no
  rook, else the a-file corner (also with no king at all); a file letter is that square of the
  back rank whatever stands there; lowercase for black. *Observed* (05a took the highest/lowest
  rook whatever the king): `R3K3 w K` gives h1 (unclean, so `BAD_CASTLING_RIGHTS`), not a usable
  a1; `4K2R w Q` gives a1; a king off the back rank compares by square (`K7/1R6`, king a2: `K`
  h1, `Q` b1). `QK` is accepted.
- **FEN writing.** Castling from the clean rights (`KQkq` order; *observed*: when `king()`
  stands on the a-file, which takes several kings of a colour, an a-file corner right is written
  `K` if it is that colour's highest back-rank rook, else `A`, after `K` for the h-file corner);
  the en passant square by mode
  (`EnPassantMode::Legal` default: only if a legal capture exists; `Fen`: whenever set; `Xfen`:
  if a pseudo-legal capture exists); `board_fen(promoted)` writes `~` only when asked; `epd` is
  the first four fields.
- **Clean castling rights:** a right on a corner with that side's own rook, while that side's
  king stands on e1/e8. `has_kingside/queenside_castling_rights` read the clean rights.
- **Valid en passant square** (for `status()` only): on rank 6 (white to move) or 3, empty, an
  enemy pawn on the square in front of it, the square behind it empty. **En passant captures**
  ask less (*observed*): the square on rank 6 (3), empty, and a pawn of the side to move
  attacking it. That is pseudo-legal en passant; legal en passant also a safe king with the
  square in front emptied whatever stood there; the generator emits those captures, `fen()` /
  `epd()` / equality / repetition use that square, and `push` takes whatever stands in front. In
  a valid position (`INVALID_EP_SQUARE` not set) the two agree; 05a's stricter capture test
  dropped the square from `fen()` of an invalid position python-chess writes it into (e.g. the
  `SetFileError` "invalid position: <fen>" text).
- **SAN writing:** piece letter, disambiguation among the *legal* moves of that piece type to
  that square (file if no rival shares it, else rank if none shares that, else both), `x`,
  target, `=Q`, `O-O`/`O-O-O`, then `#` (no legal reply) or `+`; `--` for the null move. Not
  pinned for illegal input: a move from an empty square writes its UCI text.
- **SAN reading** (`parse_san`):
  1. `O-O`/`0-0`, `O-O-O`/`0-0-0` with at most one trailing `+`/`#`: the legal castling move,
     else `Illegal`.
  2. `--`, `Z0`, `0000`, `@@@@` exactly: the null move (no legality check, like `parse_uci`).
  3. The whole string must match `[NBKRQ]?[a-h]?[1-8]?[-x]?[a-h][1-8](=?[nbrqkNBRQK])?[+#]?`,
     else `Invalid` (so no surrounding whitespace, `!`/`?`, `e.p.`, lowercase pieces, `P`).
     *Unpinned:* a trailing newline is refused too.
  4. No piece letter but a file and a rank (`e2e4`, `e2-e4`, `e2xe4`, `e1h1`): the legal move
     from that square to that target with exactly that promotion, the king taking its own rook
     counting as castling; else `MissingPromotion` if only a promotion would be legal, else
     `NoMatchingLegalMove`.
  5. Otherwise the legal non-castling moves of that piece type (pawn without a letter) to the
     target, filtered by the given file and rank and by exactly the given promotion; a pawn
     without a file must stay on its file, so `xe4` is the push `e4` and `xb8=N` is illegal.
     One match is the move, several `Ambiguous`, none `Illegal`. `x` is never checked
     (`Kxd7` onto an empty square is accepted).
- **UCI reading:** `0000` first; a four-character `X@sq` is a drop (piece letter in either case,
  written uppercase); otherwise four or five characters (counted as characters) with a lowercase
  promotion letter from `pnbrqk`; from = to is `SameSquare`. *Unpinned:* a bad promotion letter
  is reported before from = to. `parse_uci` turns `e1h1`-style castling into `e1g1` and checks
  legality; `is_legal` does the same (so `e1h1` is legal and `in legal_moves`), and refuses
  drops and the null move.
- **Playing (`push`)**, not checked: clocks first (half-move clock reset by a pawn move or
  capture, fullmove number after black), the en passant square is the square a double push
  passed (whether or not anyone can take), castling rights lost for every square the move touches
  and for the whole back rank of a side whose king moves, starting from the **clean** rights
  (*observed*: every push, the null move included, drops rights standard chess cannot use, as
  python-chess does); castling is the king moving more than one file or onto its own rook; a
  promotion marks the new piece promoted and a moving piece keeps its mark. *Unpinned:* the null
  move otherwise only passes the turn; a move from an empty square moves nothing; a drop puts the
  piece down.
- **Status** (`Status` bits are python-chess's): no king of a colour; *more than two kings in
  all* (unpinned for two of one colour and none of the other); more than 8 pawns or 16 pieces of
  a colour; a pawn on rank 1 or 8; raw ≠ clean castling rights; an en passant square that isn't
  valid; the side not to move in check; no pieces (`EMPTY`, with both no-king flags = 2051). For
  the side to move: more than two checkers → `TOO_MANY_CHECKERS | IMPOSSIBLE_CHECK`; two checkers
  on one line through the king (`r3K2r`), or through another king of that side in an invalid
  position (*observed*), → `IMPOSSIBLE_CHECK`; with a valid en passant square,
  a checker that is neither the pushed pawn nor uncovered through the square the pawn left →
  `IMPOSSIBLE_CHECK`. Two pawns giving check, or any two checkers off one line, are valid;
  `RACE_*` are never set.
- **Insufficient material** (only `is_insufficient_material()`, both sides): no pawns, rooks or
  queens, and either exactly one knight and no bishops, or no knights and every bishop on one
  square colour. That gives K v K, KB v K, KN v K and same-coloured bishops of any number, and
  refuses KNN v K, KN v KN, KN v KB and opposite-coloured bishops, as pinned.
- **Repetition and game end.** A position's key is placement, side to move, clean castling rights
  and the en passant square only if a legal capture exists; `is_repetition(n)` counts the
  current position and earlier stack positions with the same key, stopping at a pawn move or
  capture (nothing before one can repeat). `is_game_over`: no legal move, insufficient material,
  half-move clock ≥ 150, or `is_repetition(5)`.
- **Equality** (`board_eq`, Python's `==`): the key plus both clocks, so the stack, unclean
  rights, an untakeable en passant square and promoted marks don't count. The derived Rust `==`
  compares every field (tests use it for exact restores).
- **Mirror / transform:** `mirror()` flips every bitboard vertically, swaps the colours and the
  side to move, flips castling rights and the en passant square, keeps the clocks;
  `transform(f)` maps every bitboard and the en passant square through `f` (a square mapped off
  the board is dropped) and keeps side and clocks. Neither keeps a stack.
- **Editing:** `Position::set_piece_at(square, piece, promoted)` / `remove_piece_at` leave
  castling rights and en passant alone. *Unpinned:* `Board::set_piece_at` and `remove_piece_at`
  clear the move stack (the app only edits fresh `copy(stack=False)` boards).
- `ply()` = 2 × (fullmove − 1) + 1 if black to move, saturating.
- **Kings marked promoted** (*decided, not observed*: the user's exception to invariant 2 of
  2026-11-19, §2). The core reads `K~`/`k~` as an ordinary king that keeps its promoted mark
  (`promoted`, `board_fen(promoted=True)`, `mirror`/`transform`): `king()`, check, pins,
  evasions, castling (a marked king on e1 castles), en passant safety, `status()`, SAN `+`/`#`
  and game end all treat it as the king. python-chess (05b's probes) splits it: the highest
  *unmarked* king is "the king" for `king()`, `is_check()`, checkmate/stalemate, SAN suffixes,
  `gives_check`, `OPPOSITE_CHECK`/`TOO_MANY_CHECKERS`/`IMPOSSIBLE_CHECK`, clean castling rights,
  castling as written, `has_legal_en_passant()`/`generate_legal_ep()` (hence `fen()`'s ep field,
  `==`, repetition) and `is_legal()`; the highest king *marked or not* is the king for
  `legal_moves` (pins, evasions, its own safety, en passant there), castling comes from the
  unmarked king on e1/e8; the status king counts include marked kings. So its `is_legal` and
  `legal_moves` disagree (`k7/8/8/8/8/8/1q6/K~7 w`: `is_legal` takes a1b1, `legal_moves` only
  a1b2), and so do its en passant paths (`4k3/8/8/K~2pP2r/8/8/8/8 w - d6`). Visible differences,
  only for FENs with the mark: `r3k2r/8/8/8/8/8/8/R3K~2R w KQkq` python-chess refuses (bad
  castling rights), the core accepts and castles; `k7/8/8/8/8/8/8/K~5r1 b` python-chess accepts,
  the core refuses (`OPPOSITE_CHECK`); check highlights and `+` suffixes follow. **Where a marked
  king can enter the app** (nothing else makes one: a promotion to king is never legal, and the
  `.wpset`/`.wpend` encodings carry no promoted marks): the analysis board's pasted FEN
  (`analysis/files.fen_game` → the `_position` status gate) and PGN `FEN` headers
  (`load_game` → the same gate, then the tree plays on `game.board()`); `opening.fen` metadata of
  a user-supplied opening set (`openings/library.representative_board`, no status gate); the
  wpset CLI's Lichess CSV `FEN` column (`setbuild/lichess.py`) and PGN `FEN` headers
  (`setbuild/pgn.py`); `FEN` headers of chess.com/lichess games (never produced in practice); a
  hand-edited decoded-set cache entry (14 ints with a promoted bit on a king; the cache is
  disposable). No golden fixture entry has a marked king (checked when this was decided), and
  none may be added: fixtures record python-chess.
- **Not matched, invalid positions only:** with several unmarked kings of a colour (always
  `TOO_MANY_KINGS` or `NO_*_KING`), python-chess generates castling from the king on e1/e8 even
  when another king is higher (`4k3/8/8/8/8/8/K7/R3K2R w KQ`: it lists `e1g1`, `e1c1`); the core
  generates from `king()`, the highest. Legal moves of invalid positions reach no app path (every
  gate refuses them first) and no fixture compares them.

### 11.5 Errors and messages

Rust returns an enum; 05b raises the Python class with the message built from it, the input,
and `board.fen()` (legal mode) where the message names a position. **Quoting is Python's `repr`**
(05b calls it; it picks `"` when the text holds `'` but no `"`, and escapes control characters).
`tests/golden.rs` rebuilds every pinned message this way with a small `repr` stand-in, so the
mapping below is checked against the fixtures.

| Rust | Python class | Message |
|---|---|---|
| `FenError::*` | `ValueError` | `message()` gives the fixed text and a `FenQuote`: append nothing (`empty fen`), `repr(fen)` (`Whole`) or `repr(fen.split()[0])` (`BoardPart`: rows, columns, subsequent digits, invalid character) |
| `UciError::Length` / `Invalid` / `SameSquare` | `InvalidMoveError` | `expected uci string to be of length 4 or 5: {r}`, `invalid uci: {r}`, `invalid uci (use 0000 for null moves): {r}` (`message()` + `repr(uci)`) |
| `ParseUciError::Invalid(e)` | as `e` | as `e` |
| `ParseUciError::Illegal` | `IllegalMoveError` | `illegal uci: {repr(uci)} in {fen}` |
| `SanError::Invalid` | `InvalidMoveError` | `invalid san: {repr(san)}` |
| `SanError::Illegal` | `IllegalMoveError` | `illegal san: {repr(san)} in {fen}` |
| `SanError::Ambiguous` | `AmbiguousMoveError` | `ambiguous san: {repr(san)} in {fen}` |
| `SanError::NoMatchingLegalMove { shown, from, to }` | `IllegalMoveError` | `no matching legal move for {shown.uci()} ({from} -> {to}) in {fen}`: `from`/`to` as given; `shown` (*observed*, 05b) the squares and promotion given, except a pawn's move to rank 1 or 8 without a promotion shows `q` (`b2g8q`) and a king's move from e1/e8 to a corner of its rank shows as castling (`e8c8 (e8 -> a8)`), whatever the colours |
| `SanError::MissingPromotion` | `IllegalMoveError` | `missing promotion piece type: {repr(san)} in {fen}` |
| `IllegalMoveInLine` (`variation_san`) | `IllegalMoveError` | its `Display`: `illegal move {uci} in position {fen}` (index, move and FEN included) |
| `RawPositionError` | 06b's choice (stale cache) | — |

`Status` names reach the UI through `repr(status)` and `analysis/files.py`; `Status::MEMBERS`
has the 17 names and bits in definition order for the `IntFlag`.

### 11.6 The FEN-clock hand-off

`Position::from_fen_with(fen, clock)` parses everything in Rust and calls
`clock(field) -> ClockValue` for each clock field that is present, at its place in the check
order. 05b passes a closure that calls Python's `int(field)`: `ValueError` → `Invalid`, a
negative result → `Negative`, a result above `u64::MAX` → `Invalid`, else `Value`. That keeps
`+3`, `1_0` and full-width digits (`０`) as python-chess accepts them, and the error order
intact. **The one deviation:** python-chess keeps any integer, so a clock above
18,446,744,073,709,551,615 now fails with `invalid half-move clock in fen` (or the fullmove
message) instead of reading. `Position::from_fen` (Rust callers, bulk paths) uses
`parse_clock_ascii`: an optional sign, ASCII digits, single underscores between digits; it
refuses non-ASCII digits. `tests/golden.rs` runs all of `fen.json` through `from_fen_with`
with a stand-in for `int()`, and checks that `from_fen` agrees on every ASCII case.

### 11.7 What the bindings should expose (05b)

- One `#[pyclass]` holding a `chesscore::Board` (plain data, `Send + Sync`), behind the facade's
  `Board`; its python-chess fields (`pawns` … `kings`, `occupied`, `occupied_co`, `promoted`,
  `turn`, `castling_rights`, `ep_square`, `halfmove_clock`, `fullmove_number`) as properties over
  `Position`'s getters and setters, `chess960` always `False`. `Board(None)` and
  `Board.empty()` are `Position::empty()`.
- `Move`, `Piece`, `SquareSet`, `Status` and the constants are best kept as Python classes and
  values in the facade (cheap to build, hashable, no boundary crossing); moves cross as
  `(from, to, promotion, drop)` or one packed int (`from | to << 6 | promotion << 12 | drop <<
  15` for the facade's own use; `Move::to_packed` is the set cache's form without drops).
- **Batch crossings** (invariant 6): `legal_moves` returns the whole list in one call (the
  facade's `LegalMoveGenerator` iterates it, `in` calls `is_legal`, `count()` is its length);
  SAN of a whole line (`variation_san`), and later cards' batch calls (06a: decode or encode a
  set payload in one call; 07b/09: replay a line of packed moves returning per-ply FEN/EPD/SAN
  or flags) cross once per batch, with the GIL released (`py.detach`).
- `transform(f)`: map the facade's own `flip_vertical`, `flip_horizontal`, `flip_diagonal`,
  `flip_anti_diagonal` to the Rust functions; for any other callable, call it from Python once
  per bitboard and build the board from the results (`Position::transform` takes any
  `Fn(u64) -> u64`).
- `BB_DIAG/RANK/FILE_ATTACKS[sq][0]`: export `DIAG_RAYS`, `RANK_RAYS`, `FILE_RAYS` as lists, or
  offer a ray API and point `test_empty_board_rays` at it (§5.6).
- Errors as in §11.5; `NativePanicError` handling as in §8.2 (the core should never panic, the
  garbage tests say so, but the facade still guards every call).
- The text diagram (`unicode(...)`, `str(board)`) is `Position::diagram(unicode, invert_color,
  orientation)`.
- **`tests/test_about.py`:** once `rust/py` depends on `chesscore`, the `Cargo.lock` walk also
  reaches chesscore's dev-dependencies (the lock file doesn't separate them): `ruzstd`,
  `twox-hash`, `serde_json`, `serde`, `serde_core`, `serde_derive`, `itoa`, `memchr`, `zmij`. They go
  into `NOT_LINKED` ("chesscore's dev-dependencies: its tests and bench only"); `cargo tree -p
  chesscore-py -e normal,no-proc-macro` will confirm none is linked. All are MIT, MIT OR
  Apache-2.0 or Unlicense OR MIT and pass `cargo deny`.

### 11.8 Tests

`cargo test --manifest-path rust/Cargo.toml --workspace` runs 27 unit tests and three test
files in about 8 s (debug profile, reference machine), so the test profile keeps its defaults:

- `tests/golden.rs` (13 tests) reads the fixtures from `tests/chesscore/golden/` without copying
  them: `fen.json` (60 cases and `Board.empty()`: fields, status, every rejection's message),
  `edge.json` (76 scenarios, 185 positions pushed and popped: FEN forms, status, castling and en
  passant state, `ply`, mirror and transform; for the 164 valid ones the legal moves in order,
  captures whole and by target, en passant, `is_legal` and `not_legal`, SAN, per-move flags,
  game end, `is_repetition(1..5)`), **all 24,410 records of `sweep.jsonl.zst` in full**
  (decompressed with ruzstd), `queries.json` (157 positions: the 14 integers and `from_raw`
  round trip, `piece_map` order, every square's piece, `pieces`, `king`, `attacks_mask`,
  castling queries, mirror, transform, both), `moves.json` (`from_uci` 30, constructed moves 7,
  `parse_uci` 32, `parse_san` 115 with exact messages, `variation_san` and `san_and_push` 8,
  `is_legal` 23, equality 9, copies 2) and `names.json` (constants, square functions, piece
  symbols and names, `Status` members, every `BB_*` table, the empty-board rays, masks). Not read:
  `pgn.json`, `syzygy.json`, `app.json` (cards 09, 08 and the app) and `pool_fens.txt.zst`
  (05b's slow test round-trips it).
- `tests/perft.rs`: the Chess Programming Wiki's published counts for the initial position,
  Kiwipete, positions 3–6 and position 4 mirrored, every depth up to 5 million leaves by default,
  and a stack-based perft through `push`/`pop`. All published depths (up to 193,690,690 leaves)
  run with `cargo test --manifest-path rust/Cargo.toml -p chesscore --release --test perft --
  --ignored` (5.4 s).
- `tests/observed.rs` (05b, 6 tests): the *observed* rows of §11.4 and §11.5 with the values
  python-chess gave on the probe inputs: castling letters by the king's square, castling written
  with the king on the a-file, rights cleaned by every push, the aligned double check through
  another king, en passant on an empty sixth-rank square, the move a `NoMatchingLegalMove`
  message shows.
- `tests/decided.rs` (05b follow-up, 4 tests): kings marked promoted behave as ordinary kings
  (the user's decision, §2, §11.4): `king()`, castling from e1, check and evasions, status
  flags, SAN `+`, en passant safety, the mark kept by `board_fen(promoted=True)` and `mirror`.
- Since 05b's follow-up the fixture counts `tests/golden.rs` asserts are 75 FEN cases, 83 edge
  scenarios (197 positions, 170 valid, 2,779 legal moves), 158 query positions and 128
  `parse_san` cases (§5.6).
- `tests/garbage.rs`: seeded SplitMix64 input, no dependency: random bytes and strings into
  `from_fen`, `from_uci`, `parse_uci`, `parse_san`; mutated real FENs and SAN; random impossible
  positions (any number of kings, pawns on back ranks, random castling bits, en passant squares,
  clocks near `u64::MAX`) and random 14-integer sets through every query, the generator, SAN,
  flags, `play_unchecked`, push/pop, `variation_san`, with overflow checks on. Accepted FENs must
  write back and parse to the same FEN.

### 11.9 Speed (reference machine, release)

`cargo run --manifest-path rust/Cargo.toml -p chesscore --release --example bench` (AMD Ryzen 5
5600):

| Measure | Result |
|---|---|
| perft(6) from the initial position, last ply counted | 119,060,324 leaves in 0.93 s (127.5 M leaves/s) |
| perft(5), every leaf pushed and popped on a `Board` | 4,865,609 in 0.126 s (38.6 M moves/s) |
| `legal_moves()` over the sweep's 24,410 positions | 249 ns per position (22.9 moves on average) |
| SAN of every legal move over the sweep | 2.0 µs per position |
| FEN written and parsed over the sweep | 0.81 µs per position |

Card 05b, after its core changes (§11.4, *observed*): perft(6) 0.96 s (123.8 M leaves/s);
perft(5) with push and pop 0.132 s (36.7 M moves/s: every push now cleans the castling rights);
`legal_moves()` 255 ns, SAN 2.0 µs, FEN 0.79 µs per sweep position; the deep perft 5.45 s.

There is no target yet; 05b compares with python-chess through the facade (below).

**Through the facade (card 05b),** `chess_trainer.chesscore` against python-chess 1.11.2, same
machine, release build. Each operation runs over the same 2,035 sweep positions (every 12th
record of `sweep.jsonl.zst`; per-move rows: their 45,865 legal moves); a run is one pass,
the table shows the median of 7 runs divided by the number of operations, `gc.collect()` before
each run and the inputs frozen (`gc.freeze()`: Python 3.14's incremental collector otherwise
rescans the 24,410 loaded records on every burst of new objects, which inflated both sides'
numbers 2–3×). The script, `bench_facade.py`, is kept outside the repo with card 05b's notes;
rerun it from the repo root with `.venv/bin/python bench_facade.py`.

| Operation | python-chess | facade | ratio |
|---|---|---|---|
| `Board(fen)` | 24.1 µs | 0.87 µs | 27.8× |
| `fen()` | 20.1 µs | 0.59 µs | 34.1× |
| `epd()` | 20.0 µs | 0.45 µs | 44.9× |
| `copy()`, no stack | 1.16 µs | 0.38 µs | 3.0× |
| `copy()`, 20-move stack | 25.0 µs | 0.50 µs | 50.4× |
| `copy(stack=False)`, 20-move stack | 0.98 µs | 0.34 µs | 2.9× |
| `list(legal_moves)` | 26.2 µs | 1.71 µs | 15.4× |
| `legal_moves.count()` | 24.1 µs | 0.52 µs | 46.8× |
| `move in legal_moves` | 4.69 µs | 0.39 µs | 12.1× |
| `push` + `pop` | 3.16 µs | 0.35 µs | 9.0× |
| `san(move)` | 9.59 µs | 0.29 µs | 33.2× |
| `parse_san(san)` | 7.39 µs | 0.33 µs | 22.6× |
| `is_checkmate()` | 1.85 µs | 0.15 µs | 12.1× |
| `is_game_over()`, no stack / 20-move stack | 7.55 / 14.1 µs | 0.41 / 0.45 µs | 18× / 31× |
| `status()` | 3.15 µs | 0.36 µs | 8.8× |
| `Move.from_uci` | 1.42 µs | 0.26 µs | 5.4× |
| `piece_at(e4)` | 0.13 µs | 0.16 µs | **0.8×** |
| `turn` (a field read) | 0.01 µs | 0.12 µs | **0.1×** |
| **one pass over the sweep**: `Board(fen)`, SAN of every legal move, `fen()`, all 24,410 positions | 8.15 s | 0.244 s | 33.5× |

**Slower than python-chess:** plain field reads (`turn`, `ep_square`, the bitboards, `castling_rights`,
the clocks …) are a plain attribute in python-chess and a property plus `_native` plus a native
call here (≈ 0.12 µs, of which the native call is 0.03 µs); `piece_at` is about even. Every
per-call operation costs ≈ 0.1–0.2 µs of Python overhead on top of the native work (the property
or method frame, `_native`, PyO3's argument conversion): a native `legal_moves()` returning
packed ints takes 0.59 µs on a middlegame, `list(board.legal_moves)` 2.0 µs (building the list
of interned `Move`s through a dict). Bulk paths that later cards add (06a: a whole set payload
per call; 07b/09: a line per call) avoid both.

### 11.10 The facade (card 05b)

**Bindings (`rust/py`).** `lib.rs` declares the module: `build_id`, `_panic_for_tests`,
`move_from_uci` (UCI text → packed move), `move_uci` (packed move → text), `flip_vertical` /
`flip_horizontal` / `flip_diagonal` / `flip_anti_diagonal`, `scan_forward` (a list),
`attack_tables` (the knight, king, black and white pawn tables and the three empty-board ray
tables, one call at import), the classes `Board` and `MoveError`, and the re-exported
`PanicException`. The crate has the core's deny lints (`unwrap`, `expect`, `panic!`,
indexing). What crosses (`convert.rs`):
- a move as one int, `from | to << 6 | promotion << 12 | drop << 15` (0 = none; the null move is
  0); a square as an int, `IndexError` outside 0–63 (a negative or huge int too, not PyO3's
  `OverflowError`); a piece as its type plus 8 for white; a colour as a bool (`True` white);
  bitboards as ints below 2**64; the clocks as ints 0 to 2**64 − 1 (`ValueError` otherwise);
  `copy`'s count saturating (`ValueError` when negative) and `is_repetition`'s count any int
  (1 or less is true, as in python-chess). Such arguments cross as Python objects and
  `convert.rs` checks them; a non-int stays PyO3's `TypeError`;
- text as the Python `str` itself: parsed as UTF-8 (each lone surrogate, which UTF-8 cannot hold,
  becomes one U+FFFD, which no field accepts either, so a character count in the text is one in
  the string), while messages quote the *original* string with
  Python's own `repr` (`PyString::repr`), and the board part of a FEN message is Python's
  `fen.split()[0]`;
- FEN clocks (§11.6): `parse_clock_ascii` first, and whatever it calls invalid goes to Python's
  `int()`; the ASCII parser agrees with `int()` on everything it accepts, so the result is exactly
  `int()`'s, and the common case makes no Python call.

`board.rs`: one `#[pyclass] Board` holding a `chesscore::Board`. Every field is a pair of
*methods* (`turn()` / `set_turn(white)`, `castling_rights()`, `ep_square()`, the clocks,
`promoted()`, `by_type(piece_type)`, `occupied()`, `occupied_co()` → `(black, white)`), not PyO3
getters, so the facade's `_native` wraps every entry point. Then `from_raw(list of 14 ints)` /
`to_raw()`, `copy(keep)` (`None` = whole stack), `board_eq`, the stack (`move_stack()`, `push`,
`pop`/`peek` → int or `None`), legal moves (`legal_moves()` one list per call,
`generate_legal(from_mask, to_mask)`, `legal_captures`, `legal_ep`, `count_legal_moves`,
`has_legal_moves`), one-move queries (`is_legal`, `is_capture`, `is_en_passant`,
`is_castling`, `is_kingside_castling`, `is_queenside_castling`, `is_zeroing`, `gives_check`,
`san`, `san_and_push`), `variation_san(list)` one call per line, parsing (`parse_uci`,
`push_uci`, `parse_san`, `push_san`), text (`fen(mode)` / `epd(mode)` with 0 legal, 1 fen,
2 xfen, `board_fen(promoted)`, `diagram(unicode, invert_color, white)`), state (`is_check`,
`is_checkmate`, `is_stalemate`, `is_insufficient_material`, `is_repetition(n)`,
`is_game_over`, `status()` → bits, `is_valid`, `clean_castling_rights`, the en passant and
castling-right queries, `ply`), pieces (`piece_at` → code, `piece_type_at`, `color_at`, `king`,
`pieces_mask`, `piece_map(mask)` → `(square, code)` pairs h8 → a1, `attacks_mask`,
`set_piece_at(square, code, promoted)`, `remove_piece_at`), `mirror()`, `transform(flip)` (0–3:
the core's four flips) and `transform_with(callable)` (called from Rust once per bitboard, its
first error raised). No call is long, so none releases the GIL yet (invariant 6 is for the bulk
calls of 06a onwards).

**Errors as built** (`errors.rs`, §11.5's table): a FEN error is raised by the binding as the
builtin `ValueError` with its final text; a move error as `_chesscore.MoveError(kind, message)`
(0 invalid, 1 illegal, 2 ambiguous) with its final text, which `_native` re-raises as the
facade's `InvalidMoveError` / `IllegalMoveError` / `AmbiguousMoveError` (`ValueError`
subclasses, `from None`); a panic as `NativePanicError`. `Board.from_raw` raises `ValueError`
(PyO3's `OverflowError` / `TypeError` for absurd ints mapped to it by the facade); `pop()` and
`peek()` on an empty stack `IndexError`.

**Facade (`chess_trainer.chesscore`)**, public names on the package, code in `_guard.py`,
`_types.py` and `_board.py`:
- constants and functions with python-chess's names and values (§9.4); `Color`, `PieceType`,
  `Square`, `Bitboard` are `type` aliases of `bool`/`int`; `SQUARES` and `PIECE_TYPES` are
  `range`s, the tables tuples; `popcount` is `int.bit_count`; `scan_forward` and the flips call
  the core (masking their argument to 64 bits);
- `BB_DIAG_ATTACKS`, `BB_RANK_ATTACKS`, `BB_FILE_ATTACKS`: per square a read-only mapping that
  holds only the key 0 (the empty-board ray; any other occupancy is a `KeyError`), so
  `[square][0]`, all the app reads, and `test_empty_board_rays` work unchanged;
- `Move` and `Piece`: frozen slotted dataclasses, **interned** (one object per value, built on
  first use from a dict keyed by the packed int or code), so the board turns its packed ints
  into moves by dictionary lookup; `==` and `hash` on the packed int; `Move(...)` raises
  `ValueError` for a square outside 0–63 or a piece type outside 1–6 (python-chess takes
  anything); `str`/`repr` as python-chess (`Move.from_uci('e2e4')`); copies return the object;
  `move.packed` and `Move.from_packed(int)` (`ValueError` for an int that does not unpack) give
  the packed form the codecs and the decoded-set cache use (added by 06b);
- `SquareSet`: immutable and hashable (python-chess's is a mutable set), from a mask (masked to
  64 bits) or squares; iteration ascending, `len`, `in`, `int`, `bool`, `==` with an int, the
  set operators;
- `Status`: an `enum.IntFlag` with `VALID = 0` and the 17 members in order; `STATUS_VALID`;
- `Board` (slots, subclassable; copies keep the subclass): `Board(fen=STARTING_FEN)`,
  `Board(None)`, `Board.empty()`, `Board.from_raw(14 ints)` and `to_raw()` (the decoded-set
  cache's form), `copy(stack=True | False | n)`, `__copy__`/`__deepcopy__`, `==`
  (unhashable, like python-chess's); the fields as properties, `turn`, `castling_rights`,
  `ep_square`, the clocks and `promoted` settable; `pawns` … `kings`, `occupied`,
  `occupied_co` (a tuple), `move_stack` (a fresh list) and `chess960` (always `False`)
  read-only; `legal_moves` → `LegalMoveGenerator` (iteration: one native call; `in` →
  `is_legal`; `count()`; `bool`); `generate_legal_*` return iterators over a list made when
  called (python-chess's generators are lazy: the same moves unless the board changes during
  the iteration); `fen`/`epd(en_passant=...)` only (no `shredder`, `promoted` or EPD
  operations); `board_fen(promoted=)`; `unicode(invert_color=, orientation=)` and `str(board)`
  (borders: `NotImplementedError`); `set_piece_at(square, None)` empties the square;
  `transform(f)` hands the facade's four flips to the core by index, any other callable runs
  from Rust per bitboard with its result masked to 64 bits.

**Deviations from §11.7:** fields are methods rather than getters (above); the rays stay under
python-chess's names as partial tables instead of a ray API; messages are built in the binding
(with Python's `repr`) rather than in the facade; one native exception type with a kind carries
every move error.

**The differential check.** Beyond the golden tests, 05b ran a throw-away fuzz against
python-chess (scripts kept outside the repo with card 05b's notes, not committed): 32,000 random
positions (random pieces, `~` marks, castling fields, en passant squares, clocks) with random
legal playouts and null moves,
comparing the 14 integers, `status()`, every FEN form, castling and en passant queries, check,
attacks, `piece_map`, `mirror`/`transform`, legal moves, SAN, `gives_check`, game end and
repetition after every push and pop; and 600,000 SAN/UCI strings (random and near-SAN) through
`parse_san`, `parse_uci` and `Move.from_uci`, comparing results and exact messages. It found the
*observed* rows of §11.4/§11.5, fixed in the core with `tests/observed.rs`, after which nothing
differed but the kings marked promoted (§11.4: decided by the user, 2026-11-19). The six
behaviours are also pinned in card 02's fixtures since 05b's follow-up (§5.6).

### 11.11 API gaps for 06b, 07a, 07b and 07c

Every python-chess name §A lists for `src/` modules of these cards is offered by the facade
(the pgn, syzygy, engine and svg modules belong to 08–10). What differs, by card:

**06b** (all done in 06b: `from_raw`/`to_raw` in `setfile/_convert.py` and the codec,
`type(board) is not chesscore.Board` in `setfile/position.py` and `setbuild/pgn.py` (the
latter on the python-chess board it reads, B1), the Chess960 test case replaced by a `Board`
subclass, `to_raw()` read once per position in the encoder and `setfile.position`)
- `storage/set_cache.board_from_json` assigns `pawns` … `kings`, `occupied_co[…]` and `occupied`
  on `Board.empty()`: those fields are read-only. Use `Board.from_raw(values)` (the same 14
  integers in the same order; `ValueError` for overlapping or out-of-range ones, the checks
  `board_from_json` makes itself) and `board.to_raw()` for `board_to_json`.
- `tests/setfile/test_position.py` builds `chess.Board(chess960=True)` to see `encode_position`
  refuse it: the facade has no Chess960 board (no `chess960` parameter; `board.chess960` is always
  `False`), so that case only exercised python-chess's variant support.
- `type(board) is not chess.Board` (`setfile/position.py`, `setbuild/pgn.py`) becomes
  `chesscore.Board`; subclasses of the facade's `Board` are possible but none exists.
- `Move(...)` validates its arguments (`move_from_json` already checks them); `Move`, `Piece` and
  `SquareSet` are immutable (nothing in `src/` assigns to them); `SquareSet` has no
  `add`/`discard` (unused).
- `generate_legal_moves()` snapshots the moves when called (no caller pushes during iteration).
- A field read costs ≈ 0.12 µs (§11.9): code reading many fields per position (the `.wpset`
  encoder, `board_to_json`) should read `to_raw()` once instead.
- python-chess's `Board.root()` is not offered (only the bridge needed it; it pops a copy).

**07a** (all done in 07a: no facade change; the widget's paint code no longer reads
`move_stack`, and `ui/pieces.py` needed nothing)
- Nothing missing by name. `move_stack` builds a fresh list on every access, so
  `len(board.move_stack)` (`ui/board.py`, `endgames/attempt.py`) is O(stack); fine at game length,
  a cheap length call can be added if profiling asks for it. *Done:* `ui/board.py` reads the
  stack's length once per move (`set_board`, `_transition`) and keeps it with the shown board,
  so painting the last-move highlight costs one `peek()`, not the stack; `endgames/attempt.py`
  is 07b's.
- `Piece`'s hash differs from python-chess's (pixmap cache keys in `ui/pieces.py`); equality is
  the same. *Done:* nothing to change: `PiecePixmaps` keys its cache on `piece_key(piece)` (the
  `wN` string), and `MiniBoards` on `board_fen()`; the offscreen renders hit the same images.

**07b** (all done in 07b: no facade change; the endgame half of what was planned as one 07b card)
- Nothing missing by name (`mirror`, `transform`, `is_game_over`, `popcount` are there).
  `endgames/pool.py` must pass the facade's own `flip_horizontal` to `transform` to get the
  native path (another callable works, one call per bitboard). *Done:* `orient` passes
  `chesscore.flip_horizontal`; serving a position no longer converts (§10.10).
- `len(board.move_stack)` in `endgames/attempt.py` builds the stack per call. *Done:* fine at
  game length; `take_back` now reads it once (the number of pops) instead of once per pop, and
  `play` and `TurnRequest.ply` once per move, as before. No length call was added.
- Kings marked promoted behave as ordinary kings (§11.4): no pool, game or engine path makes one.
- Native moves cross worker processes in `scripts/endgame_pool/sim.py` (`Check.best` in the
  judge pool's results): `Move.__reduce__` rebuilds them through the interning table.

**07c** (the player-evaluation half of the planned 07b; all done in 07c)
- Nothing missing by name (`generate_legal_captures(to_mask=…)`, `generate_legal_ep`,
  `attacks`, `piece_name`, `PIECE_TYPES`, `scan_forward` are all there). *Done:* no rename was
  needed; `piece_name` in `PIECE_TYPES` order keys the report's tactic tables as before.
- Field reads in the statistics' loops. *Done:* `stats/forks.py` counts the attacked enemy
  pieces as one mask (`attacks_mask(to) & occupied_co[not colour]`, two reads instead of a
  `piece_at` per attacked square) and `stats/skewers.py` reads `occupied` once and calls
  `piece_at` only on occupied ray squares; same results (§10.11).
- `.wpgames` crossed the boundary once per move (sorted legal moves and a push per ply,
  invariant 6). *Done:* `chesscore.encode_game_moves(packed moves) -> bytes` and
  `decode_game_moves(bytes) -> packed moves`, one call per game with the GIL released, over
  the core's `wpset::encode_game` / `decode_game` (the set codec's move indices, §11.12);
  failures are `SetRecordError` with `setfile`'s messages, and `game_store` reads a truncated
  record's moves up to the end of data, so even its end-of-data offset is the old one.

**08** (all done in 08)
- `chess.syzygy` is the facade's `chesscore.syzygy` (§8.8) with python-chess's names for what
  the service and the golden tests use: `Tablebase()`, `add_directory` (one directory per
  instance), `probe_wdl`, `probe_dtz`, `close`, `open_tablebase`, `calc_key`,
  `all_dependencies`, `is_tablename`, `MissingTableError`. Not offered: `add_directory`'s
  `load_wdl`/`load_dtz`, `calc_key`'s `mirror`, `all_dependencies`'s `one_king` (no caller), the
  DTM probes. Added: `probe_root`, a position's DTZ and every move's in one call, which the
  service's `classify_moves` uses (invariant 6). Invalid boards raise `MissingTableError`
  (python-chess probes some of them, with arbitrary values; §8.8).

**09** (09a built the PGN layer, §12; 09b moved the app onto it; all done)
- `chess.pgn` → `chesscore.pgn` and `chess.svg.Arrow` → `chesscore.pgn.Arrow`, same names (§12.9).
  *Done:* nothing renamed. One addition: `pgn.tree_sans(game)`, every move's SAN, fullmove number
  and side in one native call, for the analysis board's move list (`ChildNode.san()` replays the
  moves from the start for each node). `node.board()` builds the stack in one call (`push_many`);
  `quick_pass_boards` and the page call it per node or per refresh as before.

**Later cards:** `chess.engine` (10), `chess.__version__` in `tests/test_about.py` (11).

### 11.12 The `.wpset` codec (card 06a)

The first app code on the native core: `setfile` decodes and encodes payload records natively,
behind its unchanged python-chess API (adapter A0, §9.3).

**Native.** `rust/core/src/wpset.rs` decodes the records of a payload: each position (§3.5: the
occupancy, the piece nibbles and their padding, the state byte, clean castling rights, the en
passant candidates, `is_valid()`), the setup move and the solution as indices into the legal
moves sorted by `(from, to, promotion or 0)` (§3.6), replayed with `play_unchecked`, and the
v1.1 extension (the rating, the theme mask, the canonical-extension checks); then it checks that
nothing follows the last record. It encodes a record's *line* (position, setup move, ply count,
solution) with the writer's checks. The bindings (`rust/py/src/wpset.rs`) add
`decode_set_records`, `encode_set_lines` and the exception `RecordError`; `Board.from_raw` and
the encoder share `convert::raw_position` for the 14 integers (messages unchanged). The facade
module `chesscore/_wpset.py` exposes `decode_set_records`, `encode_set_lines` and
`SetRecordError`.

**Python, and why.** The header stays in `setfile/codec.py`: magic, version, set id, name,
metadata, tiers, sections and the theme list. Its strings must be NFC (`unicodedata`) and its
messages quote them with Python's `repr` (`metadata keys not unique and sorted at 'é'`, `theme
'x' is listed but no puzzle has it`). Matching either natively would take Unicode tables that
must agree with CPython's own Unicode version, for a few hundred bytes a set. The extension
*writer* stays too: ratings are Python ints and theme names strings, and its messages quote them.
zstd stays in Python (0.1 ms, §10.2; no C crate).

**What crosses.** Decoding is one call per payload: `decode_set_records(payload, start, count,
minor, theme_count)`, with the payload borrowed (no copy) and the GIL released (`py.detach`) for
the whole decode. It returns, per record, `(14 ints, setup, [solution], rating or None, mask
index)`, plus the distinct non-zero theme masks as bytes (index 0 is empty: no themes), so
`setfile` builds one theme tuple per distinct mask (shared, as before). Encoding is one call per
batch (a payload, a `lines_digest`, or one record for `encode_record`): `encode_set_lines([(14
ints, setup, [solution]), …])` gives each line's bytes, with the GIL released. Moves cross as
`from | to << 6 | promotion << 12 | drop << 15`; a value that does not unpack is "no move", never
legal. The result lists are built after the GIL is taken back.

**Errors.** The core returns `RecordError { puzzle, error }`. `error` is `Message(text)` (the
Python codec's complete text), `InvalidPosition { fen, status }`, or, when encoding,
`IllegalMove { ply, uci, fen }`. The binding raises `_chesscore.RecordError(puzzle, kind, text,
fen, number)`. The facade raises `SetRecordError` (a `ValueError`) with the final message (the
status written by its own `Status`, §11.10) and `puzzle`, `ply` and `fen`. `setfile` raises
`SetFileError`, prefixed `puzzle i: ` when `puzzle` is set (a record's length prefix and trailing
bytes have no prefix, as before). For an illegal move, A0 writes the message with the
python-chess move's own `uci()`, so drops (`N@e4`) and moves outside python-chess's ranges read
exactly as before. A Rust panic arrives as `NativePanicError`, an ordinary `Exception`.
`setfile` lets it propagate like any other exception its decoder did not anticipate:
`storage.library` and `savefile.merge` report `cannot be decoded (NativePanicError: …)`, as
SPEC §4.2 asks (`tests/setfile/test_native_codec.py` forces one).

**Order of checks.** Unchanged, so the first error is the same message:
- **Decoding.** The header in Python. Then the records natively, in order, each in the old
  order: piece bytes and padding, piece codes, castling, the en passant index, validity, the
  setup move, the ply count, each solution move, then the extension. Then trailing bytes. Last,
  in Python, a listed theme no puzzle has.
- **Encoding.** Python walks the puzzles first: the ply count, then a board that is not a plain
  standard `chess.Board`, then (after the line) the extension. It stops at the first failure
  and sends the lines up to it to the native encoder. A failure the encoder finds is earlier, so
  it wins; otherwise the pending one is raised.

**Untrusted bytes** (invariant 5). Every read is bounds-checked. Records are reserved for only
as far as the bytes left could hold them (13 bytes at least each), masks are borrowed slices,
the ply count is at most 255, and nothing recurses. `rust/core/tests/wpset.rs` covers:
- the SPEC §3.9 vectors;
- `app.json`'s set-codec pins (messages, move indices, the cache's 14 ints and move ints);
- every bundled set and opening decoded and re-encoded byte for byte;
- 600 random legal lines round-tripped;
- every truncation and 4,000 mutations of 40 real records;
- 20,000 random byte strings with absurd arguments (`count`, `theme_count` = `usize::MAX`);
- 20,000 random encoder inputs.

**The comparison** (old python-chess codec kept outside the repo during the card, then
removed). Every codec call of the whole suite ran through both and compared results and error
texts: 4,687 calls by the default suite (5,228 tests) and 2,732 by `pytest -m slow` (325
tests), with 0 differences. A standalone corpus covered:
- every unique `.wpset` in the checkout, older copies in `dist/` and old worktrees included:
  decoded, re-encoded (equal to the payload) and their lines digested;
- 6,500 truncated and mutated payloads;
- 3,000 seeded encoder inputs, each through `encode_line` and twice through `encode_record`:
  illegal and random moves, drops, null moves, even, empty and 257-ply solutions, invalid
  positions, positions after a double push, odd clocks, promoted marks, bad ratings and themes;
- 400 multi-puzzle sets with failures in different places;
- a `Board` subclass and a Chess960 board.

Decoding never differed. Encoding differed only on boards with a **king marked promoted**, the
user-approved exception (§2, §11.4). The core reads the marked king as the king, python-chess as
"not the king" in `status()`, so validity can differ. Example: python-chess refuses KQ castling
rights with a `K~` on e1 (`BAD_CASTLING_RIGHTS`), and the core accepts them. Decoded sets never
carry a promoted mark. A puzzle reaches the encoder with one only from a hand-typed FEN with `K~`
or `k~` in the wpset CLI's inputs (Lichess CSV, PGN `FEN` headers, §11.4). There `normalize_board`
first drops the castling rights python-chess calls unclean, so what remains is a different
verdict on checks involving the marked king (`OPPOSITE_CHECK`, `TOO_MANY_CHECKERS`,
`IMPOSSIBLE_CHECK`).

**Kept on python-chess until 06b** (single positions, outside the payload path; moved to the
facade by 06b, in Python, with the same `SetFileError` texts: `read_position` builds the board
with one `Board.from_raw`, the encoder and `en_passant_candidates` read `to_raw()` once; the
core's `wpset` single-position functions have no binding, an option for 07b if the pool scripts
need it):
- `setfile.position`: `encode_position`, `decode_position`, `read_position`, `normalize_board`,
  `en_passant_candidates`. Used by `endgames.pool`, `setbuild` (`curate`, `retro`,
  `endgame_mix`, `lichess`, `pgn`), `player_eval.missed_tactics.lines`, scripts, tests and the
  golden app pins.
- `setfile.moves`: `sorted_legal_moves`, `encode_move`, `decode_move`. Used by
  `player_eval.cache.game_store` and the golden app pins.

The core already has their counterparts: `wpset::read_position`, `write_position`,
`en_passant_candidates` and `sorted_legal_moves`.

**For 06b** (done; §9.3, §10.2):
- Remove the four A0 sites (§9.3): the decoder's 14 ints go to `Board.from_raw` (or a batch
  constructor), its moves to `Move` by packed int; the encoder reads `to_raw()` once per
  puzzle; the illegal-move message comes from the facade unchanged.
- `setfile.position` and `setfile.moves` move onto the core's functions above.
- The decoded-set cache now saves little: reading all bundled sets from it takes 23.2 ms
  against 28.5 ms decoding (§10.2), and A0 is half of the decode. Measure again once A0 is gone.
- `savefile/merge.py`'s docstring still says decoding takes "about 0.1 s per opening"; it is now
  about 2.5 ms.

**Games (07c).** A `.wpgames` record stores its moves as the same indices from the initial
position (SPEC §13.4), so the core's `wpset::encode_game(&[Option<Move>])` and
`decode_game(&[u8])` reuse `encode_move` / `decode_move`: the first illegal move is
`IllegalMove { ply, … }` (ply 0 for the game's first), the first index out of range the
`move index … out of range (n legal) in <fen>` message, with the clocks as played. Bindings
`encode_game_moves` / `decode_game_moves` (`rust/py/src/wpset.rs`, GIL released, `puzzle`
`None` in a `RecordError`), facade wrappers in `chesscore/_wpset.py`. Tests:
`rust/core/tests/wpset.rs` (`random_games_round_trip`, `game_messages`,
`random_game_bytes_never_panic`) and `tests/setfile/test_native_codec.py` (the facade against
`setfile.encode_move` / `decode_move` move by move, messages and garbage).

## 12. The PGN layer (card 09a)

Card 09a built the PGN reader, the game tree and the writer behind `chess_trainer.chesscore.pgn`,
proven by card 02's `pgn.json` for both implementations and **not wired into the app**: card 09b
moves the app onto it (§4.1, §12.9). The behaviour is python-chess 1.11.2's as observed: card
02's fixtures, then black-box probes and differential fuzzing during the card (python-chess called
as a library, its source never read; invariant 4). SPEC wins where they differ.

### 12.1 Modules

- `rust/core/src/pgn.rs`: `read_game` (one game from the start of a text), `read_games` (every
  complete game of a text), `mainline`, `comment_clock`, `tree_sans_numbered`; its module
  documentation is the reading rule of §12.2 in full. Tests: `rust/core/tests/pgn.rs` and unit
  tests.
- `rust/py/src/pgn.rs`: `pgn_read_game`, `pgn_read_mainlines`, `pgn_tree_sans`; `Board.push_many`
  in `board.rs` (a line pushed in one call). Stub entries in `_chesscore.pyi`.
- `src/chess_trainer/chesscore/pgn.py`: the facade (§12.3, §12.5–§12.7). Tests:
  `tests/chesscore/test_pgn.py`, and `test_golden_pgn.py` now runs for both implementations.
- No new crate, no `unsafe`.

### 12.2 Reading, as built

**Lines.** A game is read line by line (a line ends after `\n`, as `readline()` gives it); the
first line a reading starts with loses its byte-order marks (U+FEFF), no other line does. Before
a game, blank lines (only Python whitespace, `str.isspace`), `%` lines and `;` lines are
skipped; a `[` line starts the headers, any other line the movetext. In the headers a `[` line
is a tag pair if the whole line matches `[Name "value"]`: the name an ASCII letter or digit then
letters, digits and `_+#=:-`, one or more whitespace, the value up to the **last** `"]` that only
whitespace follows (Python's `\s`, so `\r`, NBSP, U+001C… count), escapes kept as written; a line
that does not match is dropped, and so is one whose value would hold a `\r` (found by card 09b's
differential fuzz: the reader had kept such values, which python-chess drops; a `\r` around the
value is whitespace as before); a repeated name keeps its first place and takes the last value.
`%` and `;` lines are skipped; a blank line ends the headers, after which a `[` line continues
them and a second blank line ends the game (a game of headers only); any other line starts the
movetext. The movetext ends after a blank line outside a brace comment, or at the end of the
text; `%` lines outside a comment are skipped (`%` in column 0 only). A brace comment runs to the
first `}`, across lines and blank lines, or to the end of the text (unclosed); one space after
`{`, and one before a closing `}`, are not part of it. So a game always ends at a line end.

**Tokens.** At each place of a movetext line the first of these matches; a character none starts
is skipped: `{`, `;` (to the line's end), `$` + ASCII digits (a NAG, any size), `(`, `)`, one or
two of `!?` (`!` 1, `?` 2, `!!` 3, `??` 4, `!?` 5, `?!` 6), a result (`1-0`, `0-1`, `1/2-1/2`,
`*`), castling (`O-O-O`, `O-O`, `0-0-0`, `0-0`), a null move (`--`, `Z0`, `0000`, `@@@@`), SAN
(`[NBKRQ]?[a-h]?[1-8]?[-x]?[a-h][1-8](=?[nbrqkNBRQK])?` as a greedy backtracking regex takes
it: `Nf3Nc6` is the token `Nf3N`), a drop (`[PNBRQK]?@[a-h][1-8]`, which `parse_san` refuses).
Move numbers are no token: their digits and dots are skipped one by one, so `12e4` holds the SAN
`2e4` (a pawn from the second rank: e4 is played), `10-0` the castling `0-0`, `10000.` the null
move `0000`. A check sign is skipped like any other character, so errors quote the token without
it (`illegal san: 'Qxe7'`). Lowercase piece letters are skipped too (`nf3` plays f3).

**Recovery.** The reader keeps two stacks: the positions moves are parsed in (one per open
variation; each knows the position before its last move: an arena of `(position, previous)`, so
nothing is copied) and the nodes moves are added to.
- `(` opens a variation from the position before the last move and the current node's parent;
  with no move to take back it is ignored. `)` closes one; at the top level it is ignored.
- A move that does not parse is recorded (`InvalidMoveError`, `IllegalMoveError`,
  `AmbiguousMoveError` with `parse_san`'s text, quoting the token, and `fen()` of the position it
  was parsed in); then everything is skipped up to the `)` that closes its variation (nested
  parentheses counted). At the top level that is a `)` too many, so usually the game simply ends;
  a stray `)` resumes reading in the same position, and the next error is recorded too.
- The closing `)` of a skipped variation takes the node stack back to the parent line but **not**
  the position stack: later moves of the parent line are parsed in the variation's position and
  added to the parent line. This is what the pinned `invalid san: '*'` after an illegal move in a
  variation comes from (a result inside a variation is read as a move), and it puts moves in the
  tree that may be illegal at their node (§12.4).
- A node operation on an empty node stack (a `)` too many after such an error): §12.4.
- A result at the top level sets `Result` when the header is missing or `*` (the first one wins
  over a later one); reading goes on after it.
- Comments go to the current node (the game's, before the first move), joined with a space, empty
  ones dropped. From a `(` until the next move is added, comments are that move's starting
  comment, even past the variation's `)` when it had no move: `( {x} ) {y} e5` gives `e5` the
  starting comment `x y`. NAGs always go to the current node: a `$1` right after `(` is the
  parent's.
- The `FEN` header is parsed with the core's FEN reader (`Board(fen)`); if it does not parse, the
  whole movetext is skipped (still lexed for the game's end) and the error is recorded. A clock
  field that is not an ASCII integer (full-width digits, which Python's `int()` reads) is decided
  by Python: the native call returns the game as deferred and the facade reads it again with the
  root `Board(fen)` gave (§12.3). The `Variant` header does not affect reading (§12.7).

### 12.3 The boundary (invariant 6)

- **One game, one call.** `pgn_read_game(text, at_eof, headers_only, root=None)` reads the game
  at the start of `text` with the GIL released and returns `None` (the text ends inside the game
  and more may follow), the characters taken (no game before the end), or the game as flat data:
  headers, root (`(0, 14 integers)`, `(1, None)` a FEN that does not parse, `(2, None)` deferred),
  `parents` and packed `moves` (node `i + 1`), `(node, text)` comments and starting comments,
  `(node, value)` NAGs (an int, or the digits of one above 2^64 − 1), errors `(kind, token, fen,
  message)` (the message only for `no matching legal move`, built in Rust; the others in Python
  with the real `repr`), characters taken. The facade builds `ChildNode`s from that without
  another native call.
- **Streams.** `read_game` / `read_headers` read their stream with `readline()` only: skipped
  lines before a game in Python, then the game's lines, calling the native reader at each blank
  line and at the end until it says the game is complete (usually two calls: after the headers,
  after the movetext). A game always ends at a line end and a game read from such a prefix is the
  game read from the whole text (tested in Rust), so the stream ends up exactly after the game:
  `tell()` before each `read_headers` gives `list_games`' offsets, and a stream that cannot seek
  works too. Types: `LineReader` (anything with `readline()`), `ChunkReader` (`read(size)`).
- **Bulk path.** `read_mainlines(text or stream, chunk_chars=1 Mi)` yields `MainlineGame`s:
  `headers` (with the roster's defaults, as `Game.headers`), `errors`, `moves` (the main line),
  `clocks` (`clock()` of each main-line node), `board()` (as `Game.board()`). One native call
  (`pgn_read_mainlines`, GIL released) reads every complete game of the text so far; a stream is
  read in chunks, the incomplete last game kept for the next call (the chunk doubles while one
  game does not fit). Clocks are computed in Rust for ASCII comments and by the facade's regex
  otherwise (Python's `\d` takes other digits); a deferred root goes through `read_game`.
- **Writing.** `pgn_tree_sans(root, parents, moves)` gives the SAN, fullmove number and side to
  move of every node written, in one call; the layout is Python (§12.6).

### 12.4 Deviations from python-chess

Library level only; none touches a pinned behaviour.

1. **Unbalanced variations.** Where python-chess's `read_game` raised (`IndexError` from its node
   stack, e.g. `1. e4 (1. d4 Qxd2) e5 ) Nc6 *`: a `)` too many after an error in a variation
   empties the node stack, then a move, comment, NAG, `(` or `)` needs it), the reader records
   `ValueError(UNBALANCED_MESSAGE)` and skips the rest of the game. 667 of 9,000 fuzzed texts
   made python-chess raise; the facade never raised. App effect (09b, approved, §2): the analysis
   board showed "list index out of range" as its open error and now opens the game with "moves
   left out"; wpset from-pgn crashed and now skips the game; chess.com excludes it (`BAD_MOVES`).
2. **Moves illegal at their node.** After an error in a variation, moves of the parent line are
   parsed in the variation's position (§12.2) and may be illegal where the tree puts them.
   Both trees hold the same moves; their SAN, the positions after them and the text written
   follow the core's handling of odd moves (§11.4), where python-chess moved the piece and gave
   it to the side to move, wrote other SAN (`exe5`, `Nxf3+`) or raised `AssertionError` (a move
   from an empty square) in `san()`, `board()` and the exporter. 25 of 9,000 fuzzed texts, none
   of the 30,000 real games. App effect (09b): reachable in the analysis board, approved
   2026-11-20 (§2).
3. **Variants.** python-chess played Crazyhouse, Atomic, Three-check … on its variant boards; the
   core plays standard chess only, so those games are `unsupported variant: X` (python-chess's own
   error for a name it did not know) with their moves read as standard chess, and `board()`
   raises. Chess960 names: python-chess used its standard board in Chess960 mode, the facade plays
   standard chess (no error); they differ on a Chess960 start position other than the standard
   one (castling rights and moves) and in python-chess's castling UCI (king takes rook). The app
   refuses every non-standard variant before using the moves (§12.9).
4. **FEN counters above 2^64 − 1** (§2, approved): the core's refusal (`invalid fullmove number in
   fen: …`) is the recorded FEN error, the movetext is skipped and `board()` raises; python-chess
   read the game.
5. Strings with lone surrogates cross the boundary lossily: each becomes one U+FFFD in headers
   and comments, so `consumed` still counts the string's characters (PyO3's own lossy
   conversion made three, and the streaming `read_mainlines` then cut the next game two
   characters late). The app's decoders (UTF-8, Latin-1) never make them.
6. Not mirrored: other visitors (`accept` takes only `StringExporter`), python-chess's log line
   per skipped error (log text is not a format, §5.2), `Arrow.__eq__` (python-chess compares
   arrows by identity, so does the facade).

### 12.5 Comment commands

Observed rules (18,000 random comments and edits equal):
- `clock()`: the first `[%clk\s(\d+):(\d+):(\d+(\.\d*)?)]` (one whitespace character, Python's
  `\d` and `\s`), `h * 3600 + m * 60` (integers) plus `float(s)`; else `None` (`[%clk  0:01:00]`,
  `[%clk -0:01:00]`, `[%clk 0:01]` are `None`).
- `set_clock(s)`: `[%clk h:mm:ss.fff]` from `max(0, s)` split into hours, minutes and seconds
  before the seconds are formatted to three decimals, trailing zeros dropped (59.9999 writes
  `0:00:60`, 0.0005 writes `0:00:00.001`); it replaces the first `[%clk]` the clock rule matches,
  else it is appended with a space unless the comment is empty or ends with a space or `\n`.
- `arrows()`: every `[%csl …]` and `[%cal …]` in text order, each a comma list of
  `[RGYB][a-h][1-8]([a-h][1-8])?` after one whitespace character (`[%csl Ga1h8]` is an arrow,
  `[%cal Ga1]` a highlight).
- `set_arrows(arrows)`: each such command is removed with at most one whitespace character on
  each side, and when it had both, the one after it stays; then `[%csl …][%cal …]` (squares, then
  arrows, in the given order; a colour other than the four is green) is written first, with a
  space before the rest unless the rest is empty or starts with a space or `\n`.

### 12.6 Writing

`StringExporter(columns=80, headers=True, comments=True, variations=True)`, `game.accept(…)` and
`str(game)` (`columns=None`) write python-chess's text byte for byte: each header as
`[Name "value"]` (nothing escaped), roster first; a blank line if there were headers; the root
comment; per move its starting comment, `N.` for white or `N...` for black when forced (the first
move, after a comment, after variations, and after a starting comment; not after NAGs), the SAN,
the NAGs sorted, the comment, then the other variations in `( … )`; the `Result` header's value
(`*` without one). Comments are written `{ text }` with every `}` removed and the text stripped
(a non-empty comment of whitespace writes `{  }`). Tokens are joined with spaces; a token goes to
a new line when the line would reach `columns` (lines hold at most `columns − 1` characters,
counting a token's own newlines; a longer token stands alone). The whole text is right-stripped,
so an empty result leaves no trailing space or blank line. `comments=False` drops comments and
NAGs. The walk is iterative (a work stack), so 100,000 nested variations write (2.3 MB in 0.7 s).
`tree_sans(game)` (09b) gives the SAN, fullmove number and side of every move from the same
native call, for the analysis board's move list.

### 12.7 The `Variant` hook (for 09b)

`Headers.is_supported_variant()` says whether the reader plays a game's `Variant`: missing, or
python-chess's names for standard chess (`standard`, `chess`, `classical`, `normal`, `illegal`,
`from position`) or Chess960 (`chess960`, `chess 960`, `fischerandom`, `fischerrandom`,
`fischer random`), compared after `str.lower()`. Reading never depends on it: a game whose
variant is not supported is read as standard chess and gets `ValueError("unsupported variant:
X")` first in `errors`; `Headers.board()` (so `Game.board()` and the exporter) raises that
error. `Headers.is_chess960()` names the Chess960 spellings. Card 09b's rule (every spelling that
strips and casefolds to `""`, `standard`, `chess` or `from position` is standard chess, written
back as read, §5.6) replaces python-chess's `_Headers.variant()` override and `read_game`'s
`Visitor=…GameBuilder(Game=AnalysisGame)` with:

```python
class AnalysisHeaders(pgn.Headers):
    def is_supported_variant(self) -> bool:
        return is_standard(self.get("Variant", ""))

class AnalysisGame(pgn.Game):
    def __init__(self, headers=None):
        super().__init__(headers)
        self.headers = AnalysisHeaders(self.headers)

game = pgn.read_game(stream, Game=AnalysisGame)  # the hook applies while reading
```

`tests/chesscore/test_pgn.py::test_the_variant_hook_applies_while_reading` runs exactly this for
`" Standard "`, `""` and `"ſtandard"`. A Chess960 game is then `unsupported` under the app's rule
as before (`load_game` refuses it by its own check first anyway).

*As built (09b):* `analysis.tree.AnalysisHeaders.is_supported_variant` returns
`is_standard(self.get("Variant", "")) or super().is_supported_variant()`: python-chess's
`_Headers.variant()` override fell back to python-chess's own lookup, so the names the reader plays
itself (`Classical`, `Normal`, the Chess960 names …) stay readable as they were; `load_game`
refuses every one `is_standard` does not accept before using the game, so only the spellings above
change anything visible. `AnalysisGame` sets `self.headers = AnalysisHeaders(self.headers)`;
`read_game(stream)` is `pgn.read_game(stream, Game=AnalysisGame)`; `sources.line_game` builds an
`AnalysisGame` ("Copy PGN from here" copies the tree's headers).

### 12.8 Evidence

- `test_golden_pgn.py`: 91 tests per implementation, all passing (the chesscore ones skipped
  until this card).
- `rust/core/tests/pgn.rs` (6): every `pgn.json` text read natively and checked (headers with the
  roster's defaults, errors with their messages rebuilt, root, every node in preorder with SAN,
  comment, NAGs and clock, the main line, `read_headers` offsets in characters); a prefix ending
  at a line end gives the whole text's game or none; 3,000 seeded garbage texts (random bytes,
  token soup, mutated fixture texts) and truncations of every fixture text through `read_game`
  (four option sets) and `read_games` (no panic, consumed on a character boundary, parents before
  children, SAN for every node); variations nested 100,000 deep both ways; the FEN refusals.
- `tests/chesscore/test_pgn.py` (20): streams that cannot seek, a real file, `read_headers`, the
  bulk path against `read_game` on every fixture text (as text and as a stream in chunks of
  1 Mi, 64 and 7 characters), the variant hook, Chess960, the FEN refusals, 100,000-deep nesting
  (read, `board()` at the deepest node, write, a round trip at 8,000), garbage, unbalanced
  variations, the tree, `Arrow` and exporter API.
- Throw-away differential fuzzers (outside the repo): comment commands, 18,000 cases equal;
  9,000 texts (6,000 mutations of the fixture, opening and Lichess PGN, 3,000 token soup) equal
  in headers, errors, root, every node (SAN, comment, starting comment, NAGs, clock, arrows,
  `is_mainline`), exporter text (three option sets), `str(game)` and `read_headers` offsets,
  except §12.4's classes 1 and 2; 30,000 games of the 2026-10 Lichess month byte-identical
  (headers, errors, `str`, exporter, stream offsets); the bulk path equal on 10,000 of them.

### 12.9 For card 09b (done in 09b)

- **Names.** `chess.pgn` → `chesscore.pgn` with the same names (`read_game`, `read_headers`,
  `Game`, `GameNode`, `ChildNode`, `Headers`, `StringExporter`); `chess.svg.Arrow` →
  `chesscore.pgn.Arrow`; `Visitor=lambda: GameBuilder(Game=AnalysisGame)` → `Game=AnalysisGame`
  with the headers subclass of §12.7. `node.board()` returns a native board with the moves from
  the root on its stack (one native call), `node.san()` the move's SAN.
- **Bulk users.** `setbuild/pgn.py`: `read_mainlines(stream)` gives what `puzzle_from_game` reads
  (`errors[0]`, headers, `board()`, the main line); to keep "only standard chess is supported"
  for a Chess960 or other variant game (python-chess read those without errors), check
  `headers.is_chess960()` / `is_supported_variant()` before `errors`. `adapters/chesscom.py`:
  `read_mainlines(text)` per game (or one call for a month's PGNs) gives `errors`, headers,
  moves and `clocks`. `scripts/build_eco.py`: `game.end().board()` → `MainlineGame.board()` with
  the moves pushed (`epd()`, `ply()`). `scripts/endgame_pool/pgn.py`: its splitter yields a game
  only when its movetext ends with a result token (a cut last game is never yielded) and its
  clock rule takes whole seconds with two-digit minutes and seconds, unlike `clock()`: keep both
  rules or show that the pool and the mining output do not change (`build_endgame_pool.py
  --check`, a mining run on a sample).
- **Bridges to remove:** B1, B8 (and its four 07c sites), B9, B14, B15, and in `analysis/tree.py`
  `_Headers`, `AnalysisGame`'s python-chess base and `read_game`'s visitor (§5.6).
- **SPEC** lines that name python-chess in §15: §15.2 "The tree is a `chess.pgn.Game`" (09b);
  §15.1 "python-chess `Board.is_valid()`" (11, §7).
- **App effects of §12.4** to state in 09b's report (class 1: an error dialog's text becomes an
  opened game; classes 2–3: none reachable or visible).
- **Timings:** the app rows of §10.3 (wpset from-pgn, the analysis board's load and write, the
  pool mining) before and after.

*As built (09b)* (§4.2's row has the evidence):
- Names and the hook as above (§12.7). `analysis.tree.read_game`, `AnalysisTree`, `files`,
  `sources`, the page, `move_text.py` (`tree_sans`, §11.11) and `engine_box.py` use the facade;
  `analysis/engine.py` hands the live search's engine a python-chess board (B17, card 10).
- `setbuild/pgn.py`: `read_mainlines(stream)`; `puzzle_from_game` takes a `MainlineGame` and
  refuses `is_chess960()` or not `is_supported_variant()` first ("only standard chess is
  supported"), then the errors, the missing `FEN`, the board. For standard games every message is
  as before. For other `Variant`s the game is skipped as before, but the reason is now always
  that one (approved 2026-11-20, §2): python-chess said `PGN error: unsupported variant: X` for a name it did not know
  (e.g. `" Standard "`, which the analysis board accepts) and, for Chess960 and the variants it
  played, `no FEN header` or a `PGN error` judged by the variant's own rules, which the core
  cannot judge. On 208 combinations of 13 `Variant` values, 4 `FEN` headers and 4 movetexts the
  old text comes back in 34 (50 with the `FEN` check first); more needs python-chess's variant
  table and rules.
- `adapters/chesscom.py`: the first game of `read_mainlines(pgn)`; clocks from `MainlineGame.clocks`.
- `scripts/build_eco.py`: `MainlineGame.board()` with the moves pushed (`ply()`, `epd()`). The
  source tables are downloaded from GitHub (`COMMIT`); 09b did not download them (no network
  without the user's leave): `table()` was compared on 757 rows in the tables' format built from
  the opening and sample games (byte-identical output, the same refusal of a bad row), and
  `eco.tsv` is untouched.
- `scripts/endgame_pool/pgn.py`: kept as is (its own splitter and clock rule, allowed above):
  mining reads byte prefixes of the months, whose cut last game its splitter drops, and its
  workers parse the movetexts in parallel. `build_endgame_pool.py --check` passes; mining the
  10,000 sample games gives the same entries and counts (unchanged code, new compiled module).
- App effects of §12.4: §2 (class 1 and class 2 approved, class 2 in the analysis board only;
  class 3 none).

## 13. The UCI client (card 10a)

Card 10a built `chess_trainer.chesscore.engine` and recorded the engine transcripts (H22); card 10b
moved every engine user onto it and dropped
`tests/test_package.py::test_no_app_module_uses_the_uci_client_yet` (§13.8, as built).

### 13.1 How the behaviour was found

The client is written from the UCI protocol description. Wherever python-chess's `chess.engine`
behaviour matters (the command forms, option handling, the parsing of untrusted engine lines), it
was found by observation only: python-chess driven against the logging fake and the scripted fake,
recording what it sent and what it returned (throw-away probes outside the repo); its source was
not read (invariant 4). The differential test (§13.7) pins the result against python-chess while it
is installed.

### 13.2 The API, and what replaces what

One module, pure Python, Qt-free, no asyncio. Names follow `chess.engine` where the app uses them.

| `chess.engine` (as the app uses it) | `chesscore.engine` | Notes |
|---|---|---|
| `SimpleEngine.popen(UciProtocol subclass, command, timeout=, env=, stderr=PIPE, creationflags=)`, `popen_uci` (scripts) | `popen_uci(command, *, timeout=10, env=None, cwd=None, on_stderr=None, on_spawned=None, creationflags=None)`, the same as `UciEngine.popen` | `engines/process.py`'s subclass hooks become arguments: `error_line_received` → `on_stderr` (each stderr line, from the stderr thread), `connection_made` → `on_spawned` (the process exists, before the handshake) |
| `engine.id`, `engine.options` (`Option`: `name type default min max var`) | the same; `options` is an `OptionMap` (looked up ignoring case, as chess.engine does) | `engine.config` gives the values the client knows |
| `configure(options)` | `configure(options, *, timeout=None)` | the same validation and messages (§13.4) |
| `protocol.ping()` | `ping(*, timeout=None)` | `isready` / `readyok` |
| `analyse(board, limit, multipv=, game=, info=)` | the same, plus `timeout=` | an `InfoDict`, or with `multipv` a list |
| `analysis(board, limit=None, multipv=, game=, info=)` → iteration, `stop`, `wait`, `multipv`, `info`, `with` | `analysis(...)` → `AnalysisResult`: the same, plus `next(timeout)`, `wait(timeout)`, `finished`, `last` | `stop` safe from any thread |
| `play(board, limit)` | `play(board, limit, *, game=, info=, timeout=)` → `PlayResult(move, ponder, info)` | no pondering (unused) |
| `quit()`, `close()` | `quit(*, timeout=None)`, `close()` | §13.3 |
| `Limit(time, depth, nodes, mate)` | `Limit(time, depth, nodes, mate)` | no clock fields (unused) |
| `InfoDict`, `INFO_*`, `PovScore` (`relative`, `turn`, `pov`, `white`, `black`), `Cp`, `Mate`, `MateGiven` (`score(mate_score=)`, `mate()`, `is_mate()`, negation, order), `Wdl`, `PovWdl`, `BestMove`, `Option` | the same names and behaviour | scores are hashable here |
| `EngineError(RuntimeError)`, `EngineTerminatedError(EngineError)`; builtin `TimeoutError` | the same | §13.5 |
| coroutines run on `UciProtocol` through `EngineProcess.call(coroutine, timeout)` (`maia.py`, `stockfish.py`) | direct calls with `timeout=` | `EngineProcess`'s event-loop plumbing (`_call`, `_consume`, `exited` from the loop) goes; `exited` → `engine.terminated` |

Moves and boards are the core's (`chesscore.Board`, `chesscore.Move`): a search takes a native
board with its move stack, and principal variations, best and ponder moves come back native, so
B12, B13 and B17 have nothing left to convert.

### 13.3 Threads and the process

- **Model.** The API is synchronous, for the worker threads that own engines today (the endgame
  session's worker, the pass's workers, the live search's thread). Each engine has one reader thread
  for its stdout and one for its stderr (always piped: each line goes to `on_stderr`, else to the
  log at WARNING, as python-chess logs them). One `threading.Condition` guards the protocol state;
  the reader parses each line as it arrives and wakes the waiters. Commands from several threads
  take turns on a lock; `AnalysisResult.stop` takes only the write lock, so the analysis board can
  stop a search from the UI's side while the live thread iterates it. Why not asyncio: a loop thread
  per engine is what `engines/process.py` works around today (a loop that closes under a call,
  coroutines never awaited, cancelled futures logging "Event loop is closed":
  `tests/engines/test_maia.py::test_closing_an_exited_process_is_quiet_and_quick`); plain threads end
  and join deterministically, which the tests check after every case.
- **Waits.** Every blocking call takes a `timeout`. Defaults: the engine's `timeout` (10 s, as
  python-chess) for the handshake, `isready`, the wait for a running search to end before the next
  command, and `quit`; for a search, none, or the limit's time plus the engine's timeout. That is
  python-chess's rule, observed: a depth search on a hung engine blocks it for ever, a timed one
  raises `TimeoutError` after the time plus 10 s; a depth-30 MultiPV search may take minutes, so no
  general bound fits. Every wait also ends when the process exits or the engine is closed from
  another thread (`EngineTerminatedError`), so a dead engine never hangs a caller. **Since 10b** a
  `timeout` given to a command is one deadline for the whole command (the wait for a running
  search to end, a new game's `isready`, and for `analyse` and `play` the search too), as the app's
  `EngineProcess.call` bounded a whole python-chess call; `analysis` takes a `timeout` for what
  comes before the search (Maia-3's `go` bounds the rest with what is left of `GO_TIMEOUT_S`).
  Without one, each wait before a search has the engine's timeout, as before.
- **Lifecycle.** `quit` sends `quit` (mid-search too, without `stop`, as python-chess), waits up to
  `timeout`, then terminates, waits `TERMINATE_TIMEOUT_S` (2 s), then kills; `close` kills at once.
  Both reap the process (no zombie), close its stdin, join the reader threads and are idempotent; a
  dead engine never makes them raise. An engine nobody closes is killed when it is collected or
  when Python exits (`weakref.finalize` on the connection; the reader threads hold only the
  connection, not the engine), so quitting the app mid-search leaves no engine running. A wrapper
  script without `exec` keeps its engine as a child holding the pipes: closing the engine's stdin
  makes it quit, and the reader threads are not waited for longer than 2 s.
- **Process hooks.** The command (`str` or argv), `env` (`None`: this process's), `cwd`,
  `on_spawned`, `on_stderr`; `creationflags` defaults to `CREATE_NO_WINDOW` on Windows, as
  `engines/process.py`'s `popen_flags`. The frozen-build environment (`child_environment`, §6.2) and
  the DLL-directory reset (`spawning()`, whose `restore` becomes `on_spawned`) stay in
  `engines/process.py`; 10b passes them in.
- **The end, as 10b needs it.** Waiters learn of an exit only once the stderr reader has ended
  (bounded by `TERMINATE_TIMEOUT_S`), so every line the engine wrote on stderr before exiting has
  reached `on_stderr`: Maia-3's checkpoint lines decide between `MODEL_NOT_CACHED` and `CRASHED`,
  and a crash's problem names its last stderr line. A write that fails because the process is gone
  waits up to the same time for the reader to see the exit, so the error names the exit code
  (`engine process died unexpectedly (exit code: N)`) whichever comes first. `configure` on an
  ended engine raises `EngineTerminatedError` even with nothing to send, as chess.engine did
  (observed in 10b; the app's old `EngineProcess.call` refused a closed process the same way).

### 13.4 What is sent, and how engine output is read (chess.engine's behaviour, observed)

**Commands.**
- Handshake: `uci`, then lines until exactly `uciok`; `id KEY value` (last wins) and `option`
  declarations are kept, anything else ignored. Nothing else is sent until the first command.
- `configure`: every option is checked before any is sent: unknown (`engine does not support option
  X (available options: A, B)`), managed (`cannot set X which is automatically managed`: `MultiPV`,
  `Ponder`, `UCI_Chess960`, `UCI_Variant`, in any case), spin (`expected integer for spin option 'X',
  got: 'v'`; `expected value for option 'X' to be at least N, got: v` / `at most`), combo (`invalid
  value for combo option 'X', got: v (available: A, B)`). A value goes out only when it differs from
  what the client knows, the declared default at first (`Hash` 16 on an engine whose default is 16
  sends nothing); spin values as `int(value)`, strings as `str(value)` (`setoption name SyzygyPath
  value ` for an empty one, the space kept), a button as `setoption name X`, every time.
- A search: first the managed options, each only if the engine declares it and its value differs:
  `Ponder false`, `UCI_AnalyseMode` (true for `analyse`/`analysis`, false for `play`), `MultiPV`
  (`multipv` or 1 for an analysis, the declared default for `play`; more than 1 on an engine without
  `MultiPV` is an `EngineError`); then `ucinewgame` and `isready` on the first search and whenever
  `game` differs from the last one; then `UCI_Variant chess` and `UCI_Chess960 false` if declared and
  different; then `position`, then `go`.
- `position startpos` when the root's FEN, written with the en passant square as the board stores
  it (`fen(en_passant="fen")`), is exactly the start FEN, else `position fen <root>`; then
  ` moves …` with the whole stack, so the engine sees repetitions. A stack holding a null move is not
  sent: the position alone goes as a FEN (warning logged), as python-chess does.
- `go depth D nodes N mate M movetime MS`, in that order; `go` for an empty `Limit`; `go infinite`
  for an analysis without one.
- `stop`: once per search through `AnalysisResult.stop` (leaving its `with` block calls it), and
  only while it runs; any command while a search runs sends `stop` itself, even after one, and waits
  for its `bestmove` (so leaving a `with` block early and then configuring sends two `stop`s, as
  python-chess does). `quit` sends no `stop`.

**`info` lines.** A line whose first word is exactly `info`; `\r\n` stripped, bytes that are not
UTF-8 replaced, lines over 1 MiB dropped. Tokens are split on whitespace; a field whose value does
not parse is logged and left out, and parsing goes on with the next token.
- `depth seldepth multipv nodes nps time hashfull tbhits cpuload currmovenumber`: Python's `int()`
  of the next token (so `+5`, `1_000` and fullwidth digits read, `1.5` and `1e3` do not); `time`
  in seconds; `ebf`: `float()`.
- `score cp|mate N`: the two tokens after `score` are always consumed; `lowerbound`/`upperbound`
  counts only right after them (Stockfish's `score cp 18 wdl 51 934 15 upperbound`, with WDL on,
  sets no bound; a second bound is ignored) and is set even when the value does not parse. `mate 0`
  (and `-0`) is `Mate(0)`: the side to move is mated, `score(mate_score=M)` is −M, its negation
  `MateGiven`. Scores and WDL are relative to the searched position's side to move.
- `wdl W D L`: three integers (more are ignored, fewer fail).
- `currmove`: syntax only (`Move.from_uci`: drops, `e2e4q`, `0000` accepted).
- `pv`: consumes the tokens that start like a move (`[a-h][1-8][a-h][1-8]…`, `[PNBRQK]@[a-h][1-8]…`,
  exactly `0000`); each must be a legal move written as the core writes it (castling `e1g1`, not
  `e1h1`), `0000` plays a null move; one bad move drops the whole `pv`. A token that does not start
  like a move ends it (`pv E2E4` is an empty pv).
- `refutation M M…` (`{move: line}`) and `currline CPU M…` (`{cpu: line}`): castling as king takes
  rook is read; an error leaves the field as `{}`; repeated ones merge.
- `string`: the rest of the line, leading spaces stripped, trailing ones kept.
- A repeated field overwrites; unknown tokens are skipped one at a time.
- `INFO_NONE` parses nothing; any other selector keeps the basic fields (`wdl`, `currmove` and
  `string` included) plus `score`/bounds, `pv`, `refutation`, `currline` as its flags say.
- Streaming yields every non-empty `info` in order. MultiPV lines merge per index (`dict.update`,
  so a field stays until a later line replaces it) into a list that starts as `[{}]` and grows with
  `{}`; the index is `multipv − 1`, negative as in Python (`multipv 0` is the last line). `analyse`
  returns the first line, or every line when `multipv` is given (more than asked if the engine sent
  more).
- `bestmove`: `(none)` or nothing is no move; `0000` the null move; otherwise `parse_uci` on the
  searched position (castling as king takes rook read), and an illegal or malformed move is an
  `EngineError` with the core's text (`illegal uci: 'e2e5' in <fen>`, `expected uci string to be of
  length 4 or 5: 'garbage'`); a ponder move that does not parse is `None`.
- Option declarations: the text between the keywords `name type default min max var`, ends
  stripped (later `name` wins); spin: the default must be an integer within `min`/`max` (a `min` or
  `max` that is no integer is `None`); check: `false` is False, any other default True, none `''`;
  combo: the default must be one of the `var`s; string: as written (`<empty>` kept); button: `None`;
  an unknown or missing type fails the handshake (`unknown option type: 'slider'`), as does a bad
  default; a repeated name replaces the earlier option.

**Deviations from chess.engine** (none reached by the app, the transcripts or the differential
corpus):
- python-chess's reader dies (and the call then hangs) on `info multipv -1` while one line exists,
  and on an illegal `bestmove` during `analysis()`; here the `info` is streamed but merged into no
  line, and `wait` raises the `EngineError`.
- An `info` numbered above 4,096 is streamed but not merged (no list grown without bound).
- Check-option values other than booleans and `"true"`/`"false"`, and option names given in another
  case than declared, are sent plainly; python-chess re-sent odd lines for them. A button is not
  remembered as a value.
- A value holding a line break is refused (`EngineError`) instead of being sent.
- Leaving an engine's `with` block quits it (python-chess closes it).

### 13.5 Errors, for 10b's mapping onto `EngineProblem`

| Raised | When | `engines/process.py` maps it to (unchanged) |
|---|---|---|
| `FileNotFoundError`, `PermissionError`, other `OSError` | the executable cannot start (from `subprocess.Popen`) | `NOT_FOUND`, `NOT_EXECUTABLE` |
| `TimeoutError` (builtin; an `OSError`, so `failure` checks it first) | no `uciok`, `readyok` or `bestmove` in time | `TIMEOUT` |
| `EngineTerminatedError` | the process exited: `engine process died unexpectedly (exit code: N)`; after `quit`: `engine has quit`; after `close`: `engine closed` | `CRASHED` (`exited while …`, with stderr's last line) |
| `EngineError` | an option declaration it cannot use (handshake), `configure` refused, an illegal best move, `MultiPV` unsupported | `NOT_UCI` at start, else `CRASHED` with its text |

The process is gone whenever `popen` raises; a search's waiters raise what ended it.

**As mapped (10b).** `engines/process.failure` and `start` keep their order and texts: `TimeoutError`
first (`no answer while …`, `no answer to uci within N s`), then `FileNotFoundError`, other
`OSError`, then `chesscore.engine.EngineTerminatedError` (`exited while …: <last stderr line>`),
then any other exception with its text (`NOT_UCI` at start, `CRASHED` later). The client's texts are
chess.engine's (`engine process died unexpectedly (exit code: N)`), so `NOT_UCI` details read as
before. `engine_pass.start_engine` and `missed_tactics.start_puzzle_engine` catch `OSError` and
`chesscore.engine.EngineError` (which `EngineTerminatedError` derives from, as in chess.engine).
The existing tests for crashes, timeouts, a missing executable, the options check and Maia's
checkpoint line pass unchanged.

### 13.6 The engine transcripts (H22)

- **The fake** (`tests/engines/fake_uci.py`, additive): `FAKE_UCI_TRANSCRIPT` (or `--transcript
  FOLDER`) makes each process write its whole conversation to the next free `NN.txt` in the folder,
  in start order: `> ` each line received, `< ` each line sent, `! ` stderr, `> (eof)` when stdin
  ends without `quit`. Mode words: `hold` keeps `go infinite`'s `bestmove` until `stop`; `lines`
  answers one `info` per `MultiPV` line (two-move pvs, scores 10 cp apart; depths 1 and 2 for `go
  infinite`); `varied` gives each position its own score from a CRC of its EPD (one in eleven a
  mate) so that move classes vary. Existing tests see no change.
- **The launcher** (`uci_transcripts.launcher`): a POSIX `#!/bin/sh` script that `exec`s this
  Python on the fake, made at test time, for the call paths that start an engine by its path alone;
  on Windows a `.cmd` file, written but **unverified**.
- **Scenarios** (`tests/engines/uci_transcripts.py`), each through the app's own wrappers:
  `maia_turn` (`MaiaProcessLauncher.start` with a seed and validation, `configure(2400, 1312)`, three
  `go`s: a repetition, an en passant root, the start), `maia_check` (`status.check_maia`),
  `maia_missing_option` (the options check refusing a Maia-3 without `SelfElo`), `judge`
  (`start_judge` with threads, hash and a Syzygy folder, two checks), `stockfish_check`
  (`status.check_stockfish`: `uci`, `isready`, `compiler`, `quit` written at once), `engine_pass`
  (`analyze_games`, one engine, two threads, depth 14, MultiPV 3: 9 MultiPV searches),
  `live_evaluation` (the game view's `LiveEvaluations`, depth 18: the preview at 12 then the
  depth), `missed_tactics` (`generate_puzzles` on the pass's analysis), `analysis_quick_pass`
  (`QuickPass` on an `EnginePool`), `analysis_live_search` (`LiveSearch`: 3 lines, `go infinite`,
  another position with more threads, `stop`, `close`), `pool_labels` (`label.py`'s
  `engine_name`, `_init`, `_score`, in-process). The game has 32 plies whose first eight bring back
  the start position twice, so every `position … moves …` carries a repetition.
- **Not recorded**: `scripts/endgame_pool/maia_worker.py` speaks JSON lines from Maia-3's own Python
  with torch, not UCI; the endgame session's spare process makes the same wrapper calls as
  `maia_turn`; crashes and timeouts are not deterministic transcripts (the misbehaving-engine tests
  cover them on the client).
- **Normalised**: paths only (the scenario's folder `<tmp>`, the Python `<python>`, the fake
  `<fake>`); the fake writes no timing fields. Deterministic: engines start one after another,
  every pool has one engine, and the fake answers each line before reading the next.
- **Fixtures** `tests/engines/transcripts/*.txt` (11 files, 753 lines), written by
  `scripts/generate_engine_transcripts.py` (`--check` compares; temporary, card 11 deletes it);
  `tests/engines/test_engine_transcripts.py` compares each scenario with its fixture. Recorded on
  python-chess; 10b must pass them unchanged.
- **Card 11:** the generator is deleted and the fixtures are frozen (changed only by hand, with
  §5.6's rule). `fake_uci.py` now answers from the core (`chesscore.Board`: its legal moves, EPD,
  FEN and the `position … moves …` replay) instead of python-chess. Every transcript holds the
  fake's own output (`< ` lines: its `info` lines' moves, scores from the EPD's CRC, best moves),
  so the transcript tests passing unchanged show that it answers exactly as before.

### 13.7 Tests

- `tests/chesscore/test_engine.py` (library, against the logging fake and the scripted fake): the
  handshake, options and `configure` (sent lines, refusals with nothing sent), position and `go`
  forms, MultiPV and new games, `play`, streaming, `stop` from another thread, the implicit `stop`,
  `quit` (mid-search too), `close`, closing from another thread under a waiting caller, the
  finaliser, the process hooks, stderr, a ping timeout, the parsers and the value types. Every test
  ends with no engine process and no reader thread left.
- `tests/chesscore/test_engine_misbehaving.py` (`tests/engines/scripted_uci.py`): a crash
  mid-search (iteration keeps what came, then raises; every waiter raises; later calls raise), a
  crash inside `analyse`, garbage and non-UTF-8 lines in the handshake and the search, no `uciok`
  (timeout, process gone), an exit at once, an unusable option declaration, a missing or
  unrunnable executable, a slow `quit` (terminated), an engine deaf to SIGTERM (killed), 10,000
  stderr lines (no deadlock), 3 MB and 500 kB lines, a search that never ends (timeouts), illegal
  best moves (an error, the engine goes on), odd MultiPV numbers, an engine that closes its input,
  four threads stopping a dying search, an absurd MultiPV number, a wrapper that keeps its engine as
  a child.
- `tests/chesscore/test_engine_differential.py` (both clients until card 11, then against a
  recording of python-chess's, below): the same output through both clients gives equal values,
  in order, key order included (each
  streamed `info`, the merged lines, best and ponder moves, `play`'s results and errors) and equal
  commands: the real Stockfish 17.1 sample (`tests/engines/data/stockfish_17_1.json`: its handshake
  and five searches, 125 lines: MultiPV 3 with WDL, mate in 2 at MultiPV 2, mated, stalemate, a
  3.5 s search with `currmove` lines; recorded once by hand on the reference machine, outside the
  tests), 92 written searches (176 lines: every case of §13.4), 11 handshakes, and a command session
  against the logging fake (configure, MultiPV and game changes, roots with an en passant square
  stored but not capturable, a null move in the stack, streaming, `stop`, the implicit `stop`,
  `ping`, `play`). Proven to bite: a parser off by one node fails three of its tests.
- **The differential test against a recording (card 11).** Before python-chess was removed, a
  throw-away script outside the repo ran the test's python-chess side once on `7c9d6ce` (the
  test module's own inputs and `plain()`, python-chess 1.11.2) and wrote
  `tests/engines/data/python_chess_engine_1_11_2.json` (148 KB): for `recorded_stockfish` and
  `edge_cases` the inputs of every search, each outcome and the commands the scripted engine
  received; for each of the 11 handshakes its lines and result; for the command session its values
  and the logging fake's transcript. Tuples are written `{"tuple": [...]}`, so the JSON keeps
  `plain()`'s difference between a tuple and a list; repeated runs gave identical bytes, with no path
  in them. The test now runs `chesscore.engine` alone and compares with the recording exactly as
  it compared with the live `chess.engine`: the same outcomes per search (failing with the search
  as the message), the same commands, the same handshake results, the same session values and the
  same transcript text, byte for byte. Its strength is unchanged; it gained checks that the
  recording was made from the test's current inputs (each search's inputs, the handshake list),
  so an input changed without the recording fails (+1 test, `test_every_handshake_was_recorded`).
  Proven to bite again: the same off-by-one-node parser fails the same three tests. Cases on
  which python-chess hung stay out, as before.
- **Provenance of the Stockfish sample** (the user decided to keep it, 2026-11-20; the note is in the
  file's `provenance` member since 10b): recorded once on 2026-11-20 on the reference machine by a
  throw-away script outside the repo that drove the distribution's Stockfish 17.1
  (`/usr/games/stockfish`) directly, one thread, 16 MB hash, `ucinewgame` before each of the five
  searches above (the opening after 1. e4 e5 2. Nf3 at depth 16, the mate in 2 at depth 12, the
  mated and stalemate positions at depth 5, the middlegame for 3.5 s). It is the engine's output,
  not Stockfish code: protocol text only (a banner, the `id` lines, option declarations, `info`
  lines and best moves). The GNU GPL FAQ treats a program's output as outside the program's
  licence unless the output contains parts of the program itself. Test data only, never shipped
  (the builds collect data from the `chess_trainer` package alone).
- **Added by 10b**: `test_engine.py::test_configure_after_quit_raises_even_with_nothing_to_send`;
  `test_engine_misbehaving.py`: stderr written before an exit reaches `on_stderr` first, a failed
  write names the exit code, `analyse(timeout=)` bounds the whole call, `analysis(timeout=)` bounds
  what comes before the search (each proven to fail without its change);
  `tests/engines/test_engine_cleanup.py`: the live search closed mid-search, the engine pass
  cancelled, and Python quitting with the live search's engine searching (a scripted engine that
  reads no more input, so only the client's kill at exit ends it; proven to fail without the
  finaliser). `tests/conftest.py`'s `no_engine_left_running` checks every engine's process and
  both reader threads after each test.

### 13.8 For card 10b (done in 10b)

- `engines/process.py`: `start` and `popen_uci` call `chesscore.engine.popen_uci(command,
  timeout=…, env=child_environment(env), on_stderr=stderr.append, on_spawned=restore)` inside
  `spawning()`; `EngineProcess.call(coroutine, timeout)` becomes direct calls with `timeout=`;
  `exited` → `engine.terminated`; `close` → `engine.quit(timeout=CLOSE_TIMEOUT_S)` (it kills after
  that by itself); `failure` keeps checking `TimeoutError` before `OSError`.
- `engines/maia.py`: `go` → `engine.analysis(board, Limit(depth=1), multipv=MULTIPV)`,
  `.wait(GO_TIMEOUT_S)`, `.multipv`; `option_problem` reads the same `Option` fields; `_load` →
  `ping(timeout=…)`. `engines/stockfish.py`: `analyse(board, Limit(nodes=…),
  info=INFO_SCORE | INFO_PV, timeout=CHECK_TIMEOUT_S)`. No board or move conversion (B12 goes).
- `player_eval/engine_pass.py`, `live_eval.py`, `missed_tactics/lines.py`, `generate.py`: the
  `Engine`/`PuzzleEngine` Protocols take native boards; `search_position` and `Searcher.search` pass
  the board as it is (B13 goes); `Limit` and the exception classes from `chesscore.engine`.
- `analysis/engine.py`: the `AnalysisEngine` Protocol takes native boards; `_search` passes
  `request.board`, `_follow` reads `info["pv"]` as native moves (B17 goes).
- `scripts/endgame_pool/label.py`: `chesscore.engine.popen_uci`, boards from the facade.
  `scripts/endgame_pool/maia_worker.py` is no UCI client: it imports python-chess inside Maia-3's
  own environment (where python-chess is Maia-3's dependency, and the repo's facade is not
  importable: it runs with `-I`) for its tokens and legal moves; 10b or 11 decides.
- **As built (10b).** `engines/process.py`: `start` and `popen_uci` call
  `chesscore.engine.popen_uci` inside `spawning()` with `env=child_environment(…)`,
  `on_spawned=restore` and `**popen_flags()` (`start` also `on_stderr=stderr.append`);
  `EngineProcess` keeps `engine`, `stderr`, `name`, `options`, `problem` and `close`
  (`engine.quit(timeout=CLOSE_TIMEOUT_S)`, which terminates and then kills by itself); `call`,
  `_call`, `exited` (nothing reads it now: `engine.terminated`), `_spawned`, `CALL_GRACE_S` and the
  asyncio plumbing are gone.
  `popen_uci`'s stderr is now piped and logged at WARNING (chess.engine inherited it: Stockfish
  writes nothing there). `maia.py`: `configure(…, timeout=GO_TIMEOUT_S)`; `go` =
  `analysis(board, Limit(depth=1), multipv=MULTIPV, timeout=GO_TIMEOUT_S)`, then `wait` with what is
  left of `GO_TIMEOUT_S`, then `multipv`; `_load` = `ping(timeout=…)`. `stockfish.py`:
  `analyse(board, Limit(nodes=…), info=INFO_SCORE | INFO_PV, timeout=CHECK_TIMEOUT_S)`, `configure`
  and `ping` with `START_TIMEOUT_S`. `engine_pass.py`, `missed_tactics/lines.py`, `generate.py`,
  `analysis/engine.py`: the Protocols take `chesscore.Board` and `chesscore.engine.Limit`; the board
  goes to the engine as it is, PV moves come back native (`Line.moves = tuple(info["pv"])`).
  `live_eval.py` and `ui/analysis/engine_box.py` needed nothing. `label.py`:
  `chesscore.engine.popen_uci`, `chesscore.Board(fen)`. `scripts/rated_endgame_demo.py` quiets the
  client's logger instead of `chess.engine`'s. The client gained the changes listed in §13.3
  (*Waits*, *The end, as 10b needs it*). Module docstrings that named python-chess or
  `chess.engine` (`engines/{process,maia,stockfish,types}.py`, `analysis/__init__.py`,
  `analysis/engine.py`, the client's) were rewritten.
- **`maia_worker.py` (10b): option (a) is not possible; the file is unchanged (its `import chess`
  remains) and the user decides between the options of card 11** (§4.2 row 10b). The worker needs
  three things from a FEN: Maia-3's input tokens, the legal moves, and the side to move. Maia-3's
  own API gives the tokens (`Maia3UCIEngine.cmd_position("position fen …")`, then
  `dataset.get_historical_tokens(engine.history, …)`) and a legal-move mask
  (`dataset.get_legal_moves_mask(board, moves)`), but no list of legal moves: its one FEN-in,
  scores-out entry point, `Maia3UCIEngine.score_moves`, samples a move, keeps only the top
  `multipv` (at most 20) moves and gives each the WDL after it, not the policy over every legal move
  and the position's own WDL the pipeline uses. Building the policy from the mask changes the order
  of the softmax's inputs (python-chess's legal-move order today), and on Maia-3's torch 2.15 that
  changes about half the probabilities in the last bit (308,079 of 631,800 elements, random vectors
  of 2–79 values, measured in Maia-3's Python), so the output would not be identical. What is left:
  (1) exempt the file in card 11's guard with its reason (dev-only, runs only inside the user's
  Maia-3 environment where python-chess is Maia-3's own dependency, never imported by the app,
  never shipped); (2) move the worker out of the repository; (3) take the board from Maia-3
  (`Maia3UCIEngine.board` after `cmd_position`) and read its legal moves in their order: identical
  output and no `import chess` in the file, but the file still calls python-chess's API on an
  object Maia-3 hands it (untested); (4) Maia-3's mask: no python-chess call in the file, outputs
  differ in the last bit of about half the probabilities (what the pipeline computed before
  would not be reproduced bit for bit).
- Tests: `tests/conftest.py`'s `no_engine_left_running` patches `chess.engine.SimpleEngine.popen`;
  it moves to `chesscore.engine.UciEngine.popen`. The engine stubs (`HashEngine`, `StubEngine`,
  `TableEngine`, `PassEngine`, `FakeAnalysis`, `FakeEngine`, `LiveEngine`) move to native boards,
  moves and `chesscore.engine`'s value types (mechanical). The transcript tests pass unchanged and
  `generate_engine_transcripts.py --check` stays up to date without rewriting a fixture.
  `test_no_app_module_uses_the_uci_client_yet` goes.
  - **As built (10b):** `UciEngine.popen` is patched with a wrapper that keeps each engine's
    connection (not the engine, so that one nobody holds can still be collected and killed);
    after the test it waits up to 5 s for every process and both reader threads to end, kills
    what is left and fails the test. The stubs take `chesscore.Board`, return core moves and
    `chesscore.engine`'s scores (imported as `uci_engine`: `uci` is a variable name in those
    tests); every python-chess name in their eight files became the core's (`chess.WHITE`,
    `chess.F1`, `chess.STARTING_FEN`, `chess.Board` for expected positions), and
    `test_player_eval_live_eval.py::_white` hands its stub the board itself again instead of
    `chess.Board(board.fen())`. No assertion changed.
- Real engines, outside the tests: `scripts/rated_endgame_demo.py --auto --count 6 --seed 7`, a
  report with Stockfish (07c's 20-game depth-10 comparison), the analysis board.
  `pytest -m real_engines` runs the gated smoke test.
  - **As built (10b):** results in §10.13.
- Doc mentions (§7): `docs/endgames/DESIGN.md` §5.1 (l. 254, python-chess `analysis(…,
  multipv=10)`), §5.4 (l. 309, "the real classes wrap python-chess `chess.engine.SimpleEngine`");
  `docs/player_eval/DESIGN.md` l. 123 ("`chess.engine.SimpleEngine` processes"). SPEC.md names no
  engine module (§12.5, §13.10, §13.12 and §15.4 describe behaviour only): nothing to change there.
  The module docstrings that say "python-chess" or "chess.engine" in `engines/*.py`,
  `engine_pass.py`, `lines.py`, `analysis/engine.py` change with their code.
- Cost: `position_command` copies the board and pops its stack once per search (one native call
  per ply): 24.7 µs for an 80-ply game on the reference machine, against 231 µs for B13's
  `board_from_native` of the same board alone (283 µs with python-chess writing the same command
  text), so 10b's searches pay a tenth of B13's per-search cost (§10.11's "fresh stub-engine pass
  +25 %"). A native `root()` would remove the pops if a profile ever asks for it.

## 14. Save files: profile and native boundary (card 12)

Card 12 profiled every save-file operation on the synthetic year of §10.5 to decide what card 13
moves to Rust (§1 goal 2). Nothing in `src/`, `tests/` or `scripts/` changed. Short answer: the
time is the per-record Python of the **events member** (reading: JSON per line, field checks,
record objects; writing: dicts and `json.dumps` per line, done twice), plus SQLite and zstd,
which are C already. A native events codec plus a few Python fixes brings an export of the year
from 8.0 s to about 2.8 s, under the 5 s export-on-quit wait (SPEC §16.14), and halves a merge
that backs up the year. Python fixes alone take about a quarter off an export (≈ 5.8 s, still
over the wait) and 2–17 % off the other operations (§14.6). Card 13a landed those fixes and
measured them, each alone and together (§14.9): export 8.04 → 5.55 s, the rest −8 to −21 %.
Card 13b landed the native codec (§14.10): export 5.79 → 2.95 s on the same machine and day,
now within the export-on-quit wait, and the other operations within 5 % of §14.7's estimates or
under them.

### 14.1 Method and commands

- **Machine and code:** §10.1's machine, `75c61a7`, CPython 3.14.4, SQLite 3.46.1 (WAL,
  `synchronous` NORMAL), zstandard 0.25.0; 2026-11-20. `uptime` before and after each batch
  showed load 0.2–1.6, the bench itself (one core of 12); nothing else heavy ran. Temporary
  directories are on `/tmp`, a tmpfs here (as in card 01's runs): commits, `VACUUM` and file
  writes cost more on the disk under a real data folder, so the database rows below are a floor.
- **Inputs:** `prof_save.py prepare` replays `bench_save.py`'s setup (§B.2) once and keeps it on
  disk: *desk* (the year, 300,080 events in 20 known sets, no user files), *other* (1,000 events
  of its own origin, the same sets), *lap* (the year restored + 300 puzzles), `desk.wpsave`
  (3,129,502 bytes; its `events.jsonl.zst` holds 58,179,346 bytes, 300,080 lines of 194 bytes on
  average: 115,380 `move_attempted`, 92,300 `puzzle_shown`, 92,300 `puzzle_solved`, 100
  `cycle_started`, the only lines with `d`) and `lap.wpsave` (the laptop's file, 900 events new
  to the desk). Every operation runs on fresh copies of the roots with `bench_save.py`'s
  `ManualClock`, so its input is exactly §10.5's.
- **Phase tracer** (`prof_save.py time`): wrappers around the save-file phases (about 60 functions:
  `format.read`, `_records`, `_check_records`, `_tallies`, `_contents`, `_compress`, `encode`,
  the generators `_raw_chunks`/`_unzstd`/`_verified` per `next()`, `export_to`, `build_save`,
  `write_backup`, the restore and merge plans and applies, `EventStore.snapshot`,
  `replace_history`, `merge_history`) and a proxy around the store's `sqlite3.Connection` that
  times every `execute`/`executemany` and its fetch (`sqlite.<VERB>`). Exclusive wall time per
  path of named phases, median of 3 runs. Traced totals are within 1–2 % of §10.5 except where
  300,080 per-row `execute` calls go through the proxy (merge of the year into *other*: +0.8 s a
  pass), which `micro2.py` measures without it.
- **Micro-benchmarks** (`micro.py`, `micro2.py`, `micro3.py`, median of 5) split the per-record
  phases into their parts on the same file and databases. **cProfile** (`prof_save.py cprofile`)
  ranks the functions; it inflates Python calls about 2.2× (an export profiles at 17.5 s), so its
  times are used for ranking only. **Memory**: `ru_maxrss` against `VmRSS` before the operation,
  in a fresh process per operation, and `tracemalloc`'s peak in another.
- **Export on quit as the user meets it** (`quit_app.py`, §B.4): the real main window
  (`create_main_window`, offscreen) on a copy of the year's data folder with a transfer folder set;
  `window.close()` runs `closeEvent`'s export on quit, then `wait_for_lingering` waits as `main`
  does after the window closed.
- **Native estimate** (a throw-away Cargo project in the scratchpad, serde_json 1.0.154 and zmij
  1.0.23 from the local Cargo cache, never part of the repo): a typed, borrowed parse of every
  event line, its checks and a direct canonical writer, on the year's events content; and
  float, integer and string formatting against Python's on 239,937 floats and a list of edge
  values.

The scripts are kept with card 12's notes outside the repo
(`~/.config/Claude/side-session-notes/local_c47dc332-366a-4a0e-96c3-a7acf75238e4/card-12-scripts/`);
run them from the repo root, with FIX a scratch directory outside the repo:

```bash
.venv/bin/python bench_save.py 5                       # §10.5 baseline (§B.2), ≈ 6 min
.venv/bin/python prof_save.py prepare FIX              # once, ≈ 30 s
for op in export preview_restore restore preview_merge_new merge_new preview_merge_lap merge_lap quit_export; do
  .venv/bin/python prof_save.py time FIX $op 3 > results/time-$op.json
  .venv/bin/python prof_save.py cprofile FIX $op results/cprof-$op.prof
  .venv/bin/python prof_save.py mem FIX $op >> results/mem.jsonl
  .venv/bin/python prof_save.py tracemalloc FIX $op >> results/tracemalloc.jsonl
done
python3 summarize.py results                           # the stage and kind tables below
.venv/bin/python micro.py FIX 5; .venv/bin/python micro2.py FIX 5; .venv/bin/python micro3.py FIX
.venv/bin/python quit_app.py 5                         # the export on quit in the app (§B.4)
cargo build --release --offline --manifest-path rs12/Cargo.toml   # the native estimate
rs12/target/release/rs12 typed events.jsonl            # events.jsonl = the year's events content
rs12/target/release/rs12 floats < floats.txt           # Python reprs in, Rust formats out
```

### 14.2 The baseline, re-measured

`bench_save.py 5` on `75c61a7` (also §10.5): within 1 % of card 01's. Nothing since card 01
touched the save-file path; merges decode set files natively now (§10.2), but the synthetic year
carries no `files/`, and the bundled sets are decoded once per process (≈ 19 ms, cached).

| What | card 01 | card 12 | (min–max) |
|---|---|---|---|
| export (the year) | 7.99 s | 7.96 s | 7.94–8.06 |
| preview restore | 4.02 s | 4.07 s | 3.97–4.08 |
| restore into an empty device | 6.52 s | 6.57 s | 6.49–6.70 |
| merge preview, the year into *other* (300k new) | 6.83 s | 6.82 s | 6.79–6.84 |
| merge, the same | 10.06 s | 10.03 s | 9.87–10.25 |
| merge preview, *lap* into the year (900 new) | 5.65 s | 5.69 s | 5.66–5.79 |
| merge, the same | 13.91 s | 13.92 s | 13.76–13.97 |
| export on quit, in the app (`quit_app.py 5`): the window closes / the export is done | — | 5.09 s / 8.02 s | 4.76–5.26 / 7.86–8.04 |

### 14.3 Where the time goes

**By stage** (seconds; tracer medians, whose totals run 1–2 % above §10.5's; the two
merge-into-*other* columns with the proxy's overhead taken out by `micro2.py`). Reading the file
is the same 2.8 s in all six operations that read one; the export's read-back (SPEC §16.9) is
the same read; a backup (SPEC §16.8) is a whole export.

| Stage | export / quit | preview restore | restore | merge preview new | merge new | merge preview lap | merge lap |
|---|---|---|---|---|---|---|---|
| read the file (SPEC §16.6) | — | 2.83 | 2.79 | 2.79 | 2.80 | 2.85 | 2.79 |
| snapshot of this device (`Event` objects) | — | 0.00 | 0.00 | 0.00 | 0.00 | 1.33 | 1.34 |
| plan: refusals, previews, `EventRecord` → `Event` | — | 1.30 | 1.25 | 1.00 | 1.00 | 1.27 | 1.26 |
| dry run (`merge_history`, rolled back) | — | — | — | 2.92 | 2.92 | 0.30 | 0.29 |
| backup (an export, SPEC §16.8) | — | — | 0.00 | — | 0.03 | — | 7.93 |
| apply: database | — | — | 2.53 | — | ≈ 3.2 | — | 0.35 |
| export: build (snapshot, records, manifest) | 2.87 | | | | | | |
| export: encode (contents, checks, zstd, ZIP) | 2.17 | | | | | | |
| export: read-back (SPEC §16.9) | 2.83 | | | | | | |
| other (wrappers, temporary file, results) | 0.06 | 0.05 | 0.05 | 0.10 | 0.10 | 0.07 | 0.06 |
| **total (§10.5)** | **7.96 / 7.99** | **4.07** | **6.57** | **6.82** | **10.03** | **5.69** | **13.92** |

**By kind of work**, the categories card 12 was asked for. *Read the file*, *read-back* and
*backup* are listed whole; their own splits are the next two tables.

| Kind | export | restore | merge new | merge lap |
|---|---|---|---|---|
| validation (records, cross-record, framing, manifest tallies) | 0.90 | 0.60¹ | 0.36¹ | 0.71¹ |
| JSON parsing | 0.00 | — | — | — |
| canonical encoding (`_event_json` + `json.dumps` per line) | **2.55** (1.28 of it a second, identical pass) | — | — | — |
| database: SQLite (C) | 0.44 | 2.13 | ≈ 3.8 | 0.76 |
| database: Python rows, objects, merge loop | — | 0.40 | ≈ 2.3 | 1.22 |
| zstd (C) | 0.50 | — | — | — |
| ZIP container | 0.01 | — | — | — |
| backups | — | 0.00 | 0.03 | **7.93** |
| read the file / read-back | **2.83** | **2.79** | **2.80** | **2.79** |
| else: `EventRecord` objects from rows | 0.57 | — | — | — |
| else: `EventRecord` → `Event`/`LogEntry` (`restore._history`) | — | 0.64 | 0.65 | 0.52 |
| else: SHA-256, other | 0.15 | 0.09 | 0.08 | 0.13 |

¹ The plan's refusals and preview counts over the records (`_copied_data`, `tombstones.covered`,
`_sets`): Python, and mostly avoidable (§14.6).

**Reading one file** (`format.read`, ≈ 2.83 s; `micro.py`, scaled to the traced total):

| Part | Time | Where |
|---|---|---|
| JSON parsing of 300,080 lines: UTF-8 decode 0.05, the C scanner 0.74 (≈ 2.5 µs a line, mostly the call and the objects), the `_pairs` hook for repeated keys 0.12 | 0.86 | C, called per line |
| field checks: `_event_from_json`'s getters and types 0.60, `EventRecord._check` 0.42 | 1.02 | Python |
| `EventRecord` construction (frozen slotted dataclass) | 0.38 | Python |
| cross-record checks (`_check_records`) | 0.25–0.31 | Python (`uuid.UUID.__hash__` is Python) |
| `_compare_manifest` (its `_tallies`) | 0.10 | Python |
| `_lines` (split, empty lines, 1 MiB) | 0.07–0.10 | C split, Python loop |
| zstd decompression (512-byte feeds; one call 0.045) | 0.04–0.08 | C |
| SHA-256 of 58 MB | 0.03 | C |
| ZIP (`zipfile`, CRC-32) | < 0.01 | C |

**Writing one file** (`export_to` ≈ 7.96 s, besides the read-back above):

| Part | Time | Where |
|---|---|---|
| the snapshot's `SELECT … LEFT JOIN … ORDER BY` + `fetchall` (300,080 tuples; `SELECT *` costs the same) | 0.44–0.60 | C |
| `export._event_record` per row: `EventRecord` 0.57, its checks 0.43 | 1.00 | Python |
| `_contents` in `SaveFile.build`: `_event_json` 0.37, `canonical_json` 0.91 (`json.dumps` makes a `JSONEncoder` and a C encoder per call) | 1.28 | Python + C per line |
| `_contents` **again** in `encode` (to compare the manifest) | 1.28 | the same |
| `_check_records` in `encode` | 0.27 | Python |
| `_tallies` twice (build, encode), digests twice | 0.25 | Python, C |
| zstd level 9 of 58 MB (level 3 would take 0.06 s and level 6 0.34 s, but the format fixes 9; 4 threads take 0.18 s but write **other bytes**) | 0.50 | C |
| ZIP writing | 0.01 | C |

**Database** (`micro2.py`, *other* and an empty device): inserting the year is SQLite's own cost
(the table has `UNIQUE (origin, origin_seq)`, `events_by_set`, `events_by_ord` and CHECKs):
`executemany` of 300,080 rows 1.68 s, 300,080 single `execute`s 1.84 s. `replace_history` on an
empty device 2.50 s (rows built in Python 0.40, `executemany` 1.79, `VACUUM` 0.22, commit and the
foreign-key check 0.11). The all-new dry run 2.92 s = the per-row inserts 1.84 + `_merge`'s Python
loop 1.08 (coverage per event, `_event_row`, the identity dicts); the real merge pays it again.
`snapshot()` with objects (the merge plans) 1.32 s against 0.60 s for its rows.

**Memory** (fresh process per operation; growth of peak RSS over RSS before, and Python's heap
peak): export 349 / 321 MB, preview restore 224 / 219, restore 287 / 257, merge preview new 239 /
220, merge new 241 / 221, merge preview lap 432 / 414, merge lap 523 / 491, export on quit 349 /
321 MB. It is Python objects: the content (58 MB) and its list of 300,080 line `bytes` (≈ 68 MB),
then `EventRecord`s, `Event`/`LogEntry`s and, in an export, a second content plus its
`bytearray` copy.

**The export on quit** (`quit_app.py`): the window says "Saving progress to the transfer folder…"
for the whole 5 s wait (a coarse Qt timer: 4.76–5.26 s), closes with the export still running
("left to finish" in the log), and the process lingers until it ends 8.0 s after quitting
began. The export holds the GIL for nearly all of it (Python bytecode), so the waiting window
paints only between switch intervals.

### 14.4 Python, C, or algorithmic

| Hotspot (year) | Time | Kind | Rust helps? |
|---|---|---|---|
| per-line JSON parse (0.86 per read) | 0.86 × reads | C scanner, but per-line call and object overhead + a Python hook | **yes**: one call per member, 0.18 s typed incl. repeated keys |
| field checks + `EventRecord._check` (1.02 per read), writer row checks (0.43) | 1.0–1.5 | Python bytecode | **yes**: ≈ 0.02 s |
| `_check_records`, `_tallies` (0.35 per pass, up to 3 passes in an export) | 0.35–1.0 | Python bytecode; `uuid.UUID` keys hash in Python | **yes** (or bytes keys in Python, −0.1 a pass) |
| canonical encoding (1.28 per pass, 2 passes per export) | 2.55 | Python dicts + C encoder built per call | **yes**: 0.05 s; but the second pass is **algorithmic** (−1.28 in Python) and a reused encoder saves 0.2 a pass |
| `EventRecord` construction (0.38 per read, 0.57 per export), `EventRecord` → `Event`/`LogEntry` (0.64), `Event` → row (0.15–0.40), snapshot objects (0.84 in the lap merges) | 1.5–2.4 per restore/merge | Python objects | no: object churn; avoidable only by not building them (the read-back needs none; restore could go file → rows) |
| zstd level 9 compress (0.50), decompress (0.04), SHA-256 (0.03–0.08), ZIP (< 0.01) | 0.6 | C | **no**; multi-threaded zstd changes the bytes |
| SQLite: fetch 0.44–0.60, inserts 1.7–1.8 per pass, `VACUUM` 0.22 | 0.4–4.0 | C | **no** |
| merge loop (1.08 per pass when all new), rows (0.40) | 0.4–2.2 | Python | partly: skip coverage when no tombstone is stored (Python) |
| `_copied_data` (0.34 with an empty device, 0.56 with the year), `tombstones.covered` (0.15 with no tombstone), `_sets` (0.1–0.4) | 0.6–1.0 per plan | Python, **algorithmic**: content tuples built for identities this device does not have; coverage walked with no tombstone | no: fix in Python (−0.3 to −0.5 a plan) |
| the read-back's `EventRecord`s (0.38) | 0.38 | **algorithmic**: built, then discarded | a verify-only read (Python or native) |
| merge = plan twice (preview, then merge), the dry run inserts everything then rolls back, a backup is a whole export with its read-back | — | by design (SPEC §16.10–§16.12, sync DESIGN §10) | not reopened here; faster reading and writing shrink each |

So about 60–65 % of every operation is Python bytecode or per-line calls into C; SQLite, zstd,
SHA-256 and ZIP, the parts Rust cannot speed up, are 0.6 s of an export and 2.1–4.0 s of a
restore or an all-new merge.

### 14.5 Canonical JSON: what card 13 must reproduce

`canonical_json(value)` is `json.dumps(value, ensure_ascii=False, sort_keys=True,
separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"` (SPEC §16.4), Python 3.14's C
encoder.

- **Numbers in the fields SPEC §16.5 defines are all integers**, in ±(2⁵³ − 1) or narrower: the
  manifest's `format`, `created_ms`, `utc_offset_s`, `schema_version`, `counts.*`,
  `max_seq.*`, `sets.*.events`/`solved`, `members.*.size`; events' `s`, `ord`, `ts`, `off`,
  `c`, `i`, `sh`, `p`, `ok` (0 or 1, never `true`); known sets' `puzzle_count`,
  `first_seen_ms`; tombstones' `s`, `ord`, `cycles`; endgame attempts' `s`, `ord`, `ts`,
  `off`, `orientation`, `seed`, `rated` (0 or 1), `position_rating`, `user_rating`,
  `user_moves`, `duration_ms`, `threshold`. **Floats appear only inside the values kept as
  they are**: an event's `d`, `settings.json`, the openings `document` (the app itself writes
  none there: every numeric setting is an int; another version or a hand edit can).
- Integers: decimal, `-` only for negatives, any size inside those kept values (the reader's
  limit is Python's 4,300 digits: `not JSON: Exceeds the limit (4300 digits) …`). `-0` reads as
  the integer 0 and is written `0`.
- Floats: `float.__repr__`, the shortest text that reads back: `1.0`, `100000.0` (read from
  `1E5`), `1.5` (from `1.50`), `-0.0`, and the exponent form when the decimal exponent is below
  −4 or at least 16, always signed and at least two digits: `1e-05`, `2.5e-07`, `1e+16`,
  `1.2345678901234568e+16`. NaN and the infinities are refused (reading: `NaN is not allowed`,
  `number out of range: 1e400`; writing: `Out of range float values are not JSON compliant`).
- `true`, `false`, `null`; no spaces; keys sorted by code point at every level (the same as UTF-8
  byte order: `{"z":2,"é":1,"😀":3}`); one `\n` after each value.
- Strings: UTF-8 as is (`ensure_ascii=False`); escapes `\"`, `\\`, `\n`, `\r`, `\t`, `\b`, `\f`,
  every other U+0000–U+001F as `\u00XX` with lowercase hex (`\u001f`); U+007F, U+2028, U+2029
  and `/` unescaped. A lone surrogate (which the reader's JSON accepts from `\ud800`) cannot be
  written: `not representable as JSON: 'utf-8' codec can't encode …`, and the readers reject it
  in the field checks first (`… is not valid Unicode`).
- Key order of the records, as written: events `c, d, i, m, o, off, ok, ord, p, s, set, sh, t,
  ts`; known sets `digest, first_seen_ms, lines_digest, name, puzzle_count, set`; tombstones
  `cycles, kind, o, ord, s, set`; attempts `duration_ms, mode, o, off, ord, orientation, outcome,
  position, position_rating, rated, reason, s, seed, target, threshold, ts, user_moves,
  user_rating`. From the year's file:
  `{"c":1,"d":{"program_cycle":1,"strategy":{"kind":"halving"}},"o":"da2368f09795d18e94034d90f43d03f7","off":3600,"ord":1760000007000,"s":1,"set":"5e7c0de5000040008000000000000000","t":"cycle_started","ts":1760000007000}`
  and
  `{"c":1,"i":0,"m":"h2h3","o":"da2368f09795d18e94034d90f43d03f7","off":3600,"ok":0,"ord":1760000021000,"p":0,"s":3,"set":"5e7c0de5000040008000000000000000","sh":2,"t":"move_attempted","ts":1760000021000}`;
  its manifest begins `{"app_version":"0.15.0","counts":{"endgame_attempts":0,"events":300080,…`.
  SPEC §16.7's vectors pin the rest.

**Where the obvious Rust choices differ** (measured, 239,937 floats: edge values, 200,000
random bit patterns, 40,000 ordinary decimals):

| Rust | differs from Python on | examples (Python → Rust) |
|---|---|---|
| `format!("{}", f64)` | 197,454 | `1.0` → `1`, `1e+16` → `10000000000000000`, `5e-324` → 324 digits |
| `format!("{:?}", f64)` | 96,554 | `1e+16` → `1e16`, `1e-05` → `1e-5` |
| serde_json 1.0.154 / zmij 1.0.23 | 1,651 | negative exponents unpadded, 1,306 (`2.5e-07` → `2.5e-7`); plain form in [1e-5, 1e-4), 345 (`1e-05` → `0.00001`). Positive exponents (`1e+16`) and the plain range agree. |
| serde_json `Value` integers | beyond i64/u64 | `18446744073709551616` → `1.8446744073709552e+19`; a 41-digit integer → `1e+40`; `-0` → `-0.0` |
| serde_json reading | — | a repeated key: the last wins silently (Python: `repeated key 'a'`); `NaN`: a syntax error (Python: `NaN is not allowed`); `"\ud800"`: an error (Python reads a lone surrogate); nesting deeper than 128: an error (Python reads about 1,000 levels, and ignores them under an unknown key) |

serde_json's string escapes and its `BTreeMap` key order equal Python's. Hence card 13 should
let **Rust write only integers and ASCII it controls** (hex ids, event types, UCI, enum names)
and hand every free-form value (`d`, settings, the openings document, set names) to Python's
`json`, which then never needs reproducing.

### 14.6 Python-level fixes (measured or estimated)

1. **Encode the contents once**: `SaveFile.build` keeps the contents (and tallies, digests) it
   made, and `encode` reuses them when the records are the same objects: **−1.28 s** per export
   and per backup (−0.13 s more for the tallies and digests).
2. **One prebuilt `json.JSONEncoder`** for `canonical_json` (same options, same errors): 1.02 →
   0.80 s for the 300,080 dicts, **−0.2 s** a pass (`micro3.py`; a reused C encoder through the
   private `c_make_encoder` would save 0.4 s but share `markers` across calls: not recommended).
3. **A verify-only read** for the export's read-back (every check, no `EventRecord`s kept):
   **−0.38 s** per export and backup.
4. **Bytes keys** (`origin.bytes`, or the hex text) instead of `uuid.UUID` objects in
   `_check_records`, `_tallies`, `_copied_data`, `_sets` and `covered`: about −0.1 to −0.2 s a
   pass (cProfile: 4.3 M `UUID.__hash__` calls per export).
5. **Plans that skip what cannot apply**: `_copied_data` builds content tuples only for
   identities this device holds (−0.3 s on an empty device or against *other*; nothing when this
   device already holds the file's records, as in the lap merges);
   `tombstones.covered` and `_merge`'s per-event coverage skip the walk when no tombstone applies
   (−0.15 s a plan, about −0.3 s a merge pass).

Together: export (and export on quit) 7.96 → **≈ 5.8 s**, preview restore 4.07 → ≈ 3.5, restore
6.57 → ≈ 6.0, merge new 10.03 → ≈ 9.1, merge lap 13.92 → ≈ 11.6. Worth doing whatever card 13
does (low risk, no format change), but not enough: the export on quit still outlasts the 5 s
wait, and reading a file stays at ≈ 2.4 s. (Measured by card 13a, §14.9: export 5.55 s,
preview restore 3.29, restore 5.77, merge new 8.69, merge lap 11.10; the export on quit still
ends after the wait, at 5.64 s.)

### 14.7 The native boundary recommended for card 13 (card 13b)

The user split card 13 (2026-11-20, §2): 13a landed §14.6 (§14.9); this boundary is card 13b's,
as built in §14.10.

**Scope: the events member only**, the one with 300,000 lines. The other JSONL members are tiny
(20 known sets, a handful of tombstones, a few thousand endgame attempts a year at most, ≈ 10 µs
each) and stay in Python, so does everything around the records.

Native (`rust/core/src/wpsave.rs` in crate `chesscore`, bindings `rust/py/src/wpsave.rs`, facade
`chesscore/_wpsave.py`, as 06a did for `.wpset`; a hand-written line parser: the grammar is
one flat object per line, and it keeps exact control of escapes, repeated keys, `-0` and the
number grammar without a new crate; serde_json was used only for the estimate):

1. **`decode_events(content: bytes) -> EventsTable`**, one call per member, the bytes borrowed and
   the GIL released (`py.detach`). Rule 3's framing first, over the whole member as `_lines`
   does (final newline, empty lines, 1 MiB lines), then each line on a **fast path**: valid
   UTF-8, one JSON object of known keys with scalar values, plain integers, strings whose
   escapes decode to what Python's `json` gives, every check of `_event_from_json` and
   `EventRecord._check`. A line it does not take (one with `d`,
   an unknown key holding anything but a scalar, a float, an integer beyond i64, a `\u`
   surrogate, a repeated key, any failure) is marked **for Python**: the facade runs the existing
   `_parse` + `_event_from_json` on just that line, which either gives its record or raises the
   exact `RecordError` (member and line set as `_records` does), so every per-line message stays
   Python's by construction, including `json`'s own syntax errors and `repr`s of values. The
   facade takes those lines in order (fast-path lines never fail, so the first failure is the
   file's first) and hands their records back to the table, so `check` sees every line.
   Framing errors (`does not end in a newline`, `empty line`, `line above 1048576 bytes`) carry
   only a line number and are built natively with the same class, member and line. The year has
   100 lines with `d`: the fast path takes 299,980 of 300,080; data with opening practice
   (`d.mode`) or hints sends more lines to Python, never slower than today.
2. **`EventsTable.check(known_sets, tombstones, attempts) -> (max_seq, per_set)`**, one call per
   file after Python has read the other members (so the first error is the same as today's:
   records of every member, then settings, openings and files, then the cross-checks): known-set
   order, events' log order, repeated identities across the three, unknown sets, indexes, every
   `sh`, then the tallies `_compare_manifest` compares. Its messages hold only integers and hex
   (`events must be in strictly ascending log order`, `repeats "o", "s" <hex> <n>`, `"set" <hex>
   is not in known_sets.jsonl.zst`, …) and are built natively, byte for byte. Small inputs in
   (the known sets' `(set, puzzle_count)`, the tombstones' and attempts' `(ord, origin, seq)`).
3. **`EventsTable.rows()`**, compact tuples (origin and set as indexes into two small tables of
   16-byte ids, `t` as a code, the integers, `m`), only when a caller needs records (restore,
   merge); the export's read-back (`format.verify`, new) never asks.
4. **`encode_events(rows, d_json) -> bytes`**, one call per member, GIL released after the
   inputs are read: the canonical line of each event from its typed fields, with `d` spliced in
   as the bytes `canonical_json(d)` gave in Python (`d` sorts between `c` and `i`; nested
   objects encode identically standalone), and the 1 MiB line check (`LimitError`, line n).
   `encode` then runs `decode_events` + `check` on its own output (0.2 s) instead of
   `_check_records` and the second `_contents`, which also makes "a writer cannot build a file a
   reader rejects" true by construction.

Errors: the facade maps native errors to the existing classes (`FramingError`, `LimitError`,
`RecordError`) with `member` and `line`; a `NativePanicError` inside `format` becomes a
`RecordError` (`cannot be read (NativePanicError: …)`, member `events.jsonl.zst`), so `read`,
`decode` and `read_manifest` keep raising `SaveFileError` and nothing else and every caller keeps
reporting a problem (SPEC §16.6, §16.15); a test forces one, as 06a's does.

**Stays in Python:** the ZIP container (`zipfile`, < 0.01 s), zstd (`zstandard`, C; level 9 on
one thread gives the format's bytes), SHA-256 (`hashlib`), the manifest and its checks, member names
and portability (`unicodedata`), `files/`, the known-sets, tombstones and endgame-attempts
members, `settings.json` and `openings.json` (free JSON: only Python's `json` formats its own
floats and big integers), `d` (its per-type checks call `strategy_from_config`), the per-line
error messages, `EventRecord` and its checks for writers, planning, previews and refusals, and
SQLite.

**Expected** (seconds, year scale; estimates from the parts above: native decode 0.20 s +
checks 0.03 + tuples ≈ 0.1, `EventRecord`s 0.38 where needed, encode 0.05 + its self-check 0.23;
with the fixes of §14.6):

| Operation | today | §14.6 only | card 13 (native + §14.6) | floor left |
|---|---|---|---|---|
| export | 7.96 | ≈ 5.8 | **≈ 2.8** | SQLite 0.44, `EventRecord`s from rows 1.0, zstd 0.50 |
| export on quit (window closes / done) | 5.09 / 8.02 | 5.0 / ≈ 5.8 | **≈ 2.8 / 2.8**, within the wait | as export |
| preview restore | 4.07 | ≈ 3.5 | **≈ 1.6** | `EventRecord` → `Event` 0.64 |
| restore | 6.57 | ≈ 6.0 | **≈ 4.2** | SQLite 2.1, rows 0.40 |
| merge preview new | 6.82 | ≈ 6.2 | ≈ 4.3 | dry run 2.6 (SQLite 1.84) |
| merge new | 10.03 | ≈ 9.1 | ≈ 7.2 | two insert passes |
| merge preview lap | 5.69 | ≈ 5.6 | ≈ 3.5 | snapshot objects 1.33 |
| merge lap | 13.92 | ≈ 11.6 | **≈ 6.8** | backup ≈ 2.8 |
| Python heap peak, export (rough) | 321 MB | ≈ 250 MB | ≈ 150–200 MB | the records |

The remaining time is SQLite, zstd and Python object churn (`EventRecord` → `Event`/`LogEntry` →
row tuples, ≈ 1.5 s per restore or merge). Building the database's rows straight from the native
table, and validating the export's rows natively instead of as `EventRecord`s (−0.6 s), are
possible later Python-side changes, not card 13's. The native calls also release the GIL, so the
"Saving progress…" window and the Data tab stay responsive while they run.

**Equivalence plan for card 13:**
1. Land and measure §14.6 first (`bench_save.py`), so the native gain is told apart.
2. Keep the old reading and encoding of the events member callable during the card and route
   every `read`/`decode`/`encode` of the default and slow suites through both, comparing the
   `SaveFile`s, the bytes, and the first error (class, member, line, message), as 06a did with
   its codec calls.
3. A standalone corpus: the year's file, SPEC §16.7's vectors, every SPEC §16.6 rule-5 case, every
   line of the year's file truncated at each byte and mutated (bytes flipped, keys dropped or
   repeated, values swapped for big integers, `-0`, floats, `1e400`, `NaN`, escapes, lone
   surrogates, deep nesting under unknown keys, whitespace, unknown keys), random JSONL: a line
   the fast path takes must be one Python takes, with the same record; tables of the cross-checks
   against `_check_records` and `_tallies`; random event tuples through `encode_events` against
   `_jsonl`.
4. Byte-identical: the exports of the year and of the vectors (SHA-256 before and after), the
   vectors' tests unchanged, `pytest -m slow` green.
5. Then remove the old path: the Python reading loop and cross-checks of the events member go;
   the Python line reader stays, deliberately, for the lines the fast path does not take and for
   the messages (§14.8, risk 1).
6. Before/after: `bench_save.py 5` (§B.2) and `quit_app.py 5` (§B.4).

### 14.8 Risks and decisions for the user

1. **Two acceptors of an event line remain** (the native fast path and the Python reader), against
   card 13's "leave one". Moving the rest to Rust means Python's `repr` of any JSON value in
   messages (Unicode-dependent `isprintable`, the reason 06a kept `.wpset` headers in Python),
   `json`'s own error texts and positions, and `strategy_from_config` in Rust. The fast path
   avoids all of it; the cost is that the differential tests must show the fast path takes only
   lines Python takes, with the same record. **Decided by the user (2026-11-20, §2):** card 13
   is split; 13a lands §14.6 alone (§14.9), and for 13b only "leave one implementation" becomes
   the native fast path plus the existing Python reader as the fallback for lines with free-form
   data and for every error's wording, proven equal by equivalence tests.
2. **Accept-set drift**: a fast-path rule looser than Python's would accept a file today's app
   rejects. Mitigation: the fast path takes only plain lines and hands everything unusual to
   Python, plus the corpus of step 3.
3. **Format bytes**: no float or free-form string is formatted natively, so §14.5's differences
   cannot reach a file; zstd and ZIP are unchanged.
4. **A real disk** makes the SQLite parts slower than on this tmpfs; the native gains are
   unaffected.
5. **Scale**: the user's own data (25,695 events in 32 days, sync DESIGN §14 item 4) exports in
   0.9 s today; the gain matters at a year of heavy use, mostly for the export on quit and for
   merges that back up the year. If that scale does not matter yet, §14.6 alone (no Rust: an
   export −27 %, the other operations −2 to −17 %) is the cheap option and card 13 can wait.
   (The user split the card instead: 13a is that cheap option, measured in §14.9; 13b the native
   codec.)

### 14.9 Card 13a: the Python fixes, as built and measured

§14.6's five fixes, no Rust, no format or behaviour change (SPEC unchanged). As built:

1. **Contents once.** `SaveFile.build` makes the contents of members 2–7 (`_contents`), the
   manifest's tallies (`_tallies`) and digests (`_members`) once and keeps them in
   `SaveFile._encoded` (an `_Encoded`; a field outside `__init__`, equality and `repr`) with the
   seven objects they were made from (`_sources`: the four record tuples, the settings, the
   openings, the files). `encode` reuses them when `_Encoded.made_from(save)` holds (each of
   those objects *is* the save's), and otherwise makes them as before (a `SaveFile` from
   `decode`, a constructor call or `dataclasses.replace` has none); it still runs the
   cross-checks and compares the manifest. `export_to` lets go of the save once it is encoded,
   so neither its records nor the kept contents live through the read-back (without that the
   export's heap peak grew by 23 MB).
2. **One encoder.** `canonical_json` calls `_ENCODER.encode`, a `json.JSONEncoder` with
   `json.dumps`'s options built once (each call still builds its own C encoder and markers, so
   threads share nothing; errors and messages unchanged). Not the private `c_make_encoder`.
3. **Verify-only read-back.** `format.verify(path) -> Manifest` is `export_to`'s read-back:
   `_read_save(…, keep_events=False)` sends every event line through the same getters
   (`_event_fields`) and checks (`_check_event`, which `EventRecord.__post_init__` calls too) as
   `read`, keeping only its view; the other members, the cross-checks and the manifest
   comparison are `read`'s own code. Two tests that faked a failed read-back by patching
   `fmt.read` now patch `fmt.verify` (the only test edits).
4. **Keys hashed in C.** The cross-checks and tallies read each event as an `_EventView`
   tuple, made by `operator.attrgetter` (C): `(ord, origin.int, origin_seq, set_id.int, cycle,
   puzzle_index, type, shown_seq)`. `UUID.int` is a slot; it orders and compares as `UUID.bytes`
   does (the log order's, §16.1) and prints as `UUID.hex` with `{:032x}`, while `.bytes`, `.hex`
   and `UUID.__hash__` are Python methods. Likewise `restore._copied_data`, the restore preview's
   `_sets` and `tombstones.Coverage` (its covered identities and per-set runs);
   `tombstones.covered` still returns `(UUID, int)` identities. (§14.6 said "bytes keys,
   `origin.bytes` or the hex text": both are Python properties, so each lookup would still call
   into Python; `.int` does not.)
5. **Skip what cannot apply.** `_copied_data` keeps a callable per local identity and builds
   content tuples only for the file's records whose identity is held here (none on an empty
   device or against *other*; all of them in the lap merges, as before). `Coverage.empty` (no
   `erase_all`, no `delete_run` with cycles): `covered` returns at once and `_merge` skips
   `covers`/`covers_attempt`. `restore._history` filters only when something is covered; the
   restore preview's `_sets` builds the file's identities only when this device has events.

**Proof of no change** (throw-away scripts with card 13a's notes, outside the repo; `5d98a22`'s
modules loaded beside the new ones in one process, or the two trees run on copies of the same
inputs):

- *Bytes*: every `encode` the default and slow suites make (1,679 and 22,215 calls, every save
  file the tests build, the year's included) gives the same bytes as `5d98a22`'s encoder on the
  same records; the year's export is byte-identical (SHA-256 `01c4ab06…`), so are the 22 backups
  the scenarios below write; SPEC §16.7's vectors and every rejection test pass unchanged.
- *Results*: 43 steps, run by both trees on copies of the same inputs: restore, merge preview,
  merge and undo on the year in both §10.5 directions, tombstone scenarios (a run deleted, an
  erase covering a file's own events and its endgame attempts, stored tombstones covering 164 to
  3,280 imported events) and *copied data* refusals (an own number at or beyond `next_seq`; an event, an endgame attempt and a
  tombstone with other content): every table of every database in log order, every preview and
  result, the tombstones and the backups' bytes identical. In the suites, `_copied_data`,
  `_sets`, `_history` and `covered` were run old against new on every call (28,853): identical.
- *Problems*: 1,569 corrupted and fuzzed save files (from SPEC §16.7's tiny save in both formats,
  the tests' basic and full saves, the scenarios' files and the year's: truncated and flipped
  bytes, members dropped, doubled, renamed or added, zstd frames without checksum or size, with
  trailing data or cut, manifest fields wrong, repeated keys, lines dropped, repeated, swapped or
  cut, bad JSON, `NaN`, `1e400`, big integers, `-0`, floats, lone surrogates, deep nesting,
  unknown keys, bad tombstones): `read`, `decode`, `read_manifest` and the new `verify` (against
  `read`) give the same outcome as `5d98a22` for every file, the same class, rule, member, line
  and text (397 `RecordError`s, 283 `ArchiveError`s, 246 `FramingError`s, 244 files read, …),
  and the 229 that read re-encode to the same bytes. In the suites: 1,060 + 13,330 reads and
  1,674 + 22,215 read-backs identical.
- *Append-only*: no SQL changed; the triggers are untouched.

**Measured** (§10.1's machine, 2026-11-20; `bench_save.py 5`, median of 5, and `quit_app.py 5`;
"before" is `5d98a22`, the mean of two runs 45 minutes apart that agree within 2 %; each "fix n"
column is `5d98a22` plus that fix alone, in a throw-away tree; "all five" is card 13a,
`8d23f7b`). Load average 1.0–2.0 throughout: the bench's own core of 12 plus a browser and a
chat client at a few percent, so differences under ≈ 0.2 s are noise.

| Operation | before | fix 1 | fix 2 | fix 3 | fix 4 | fix 5 | all five | §14.6 estimate |
|---|---|---|---|---|---|---|---|---|
| export (the year) | 8.04 | 6.61 | 7.70 | 7.60 | 7.89 | 8.14 | **5.55** (−31 %) | ≈ 5.8 |
| preview restore | 4.05 | 4.12 | 4.13 | 4.09 | 3.84 | 3.63 | **3.29** (−19 %) | ≈ 3.5 |
| restore into an empty device | 6.60 | 6.70 | 6.77 | 6.68 | 6.53 | 6.20 | **5.77** (−13 %) | ≈ 6.0 |
| merge preview, the year into *other* | 6.82 | 7.04 | 7.01 | 6.90 | 6.85 | 6.42 | **6.00** (−12 %) | ≈ 6.2 |
| merge, the same (300k new) | 10.06 | 10.39 | 10.34 | 10.25 | 10.12 | 9.22 | **8.69** (−14 %) | ≈ 9.1 |
| merge preview, *lap* into the year | 5.76 | 5.79 | 5.89 | 5.83 | 5.59 | 5.86 | **5.28** (−8 %) | ≈ 5.6 |
| merge, the same (laptop → year) | 13.97 | 12.78 | 13.72 | 13.59 | 13.75 | 14.06 | **11.10** (−21 %) | ≈ 11.6 |
| export on quit, in the app: window closes / export done | 4.88 / 8.36 | 5.13 / 6.75 | 4.94 / 7.83 | 4.83 / 7.74 | 4.83 / 7.97 | 5.16 / 8.10 | **4.96 / 5.64** | ≈ 5.0 / 5.8 |

Each fix where §14.6 said it would act: fix 1 −1.4 s per export and per backup (estimate
−1.41), fix 2 −0.3 (−0.4), fix 3 −0.4 (−0.38), fix 4 −0.15 to −0.25 a pass (−0.1 to −0.2),
fix 5 −0.4 a plan against an empty device or *other* and −0.84 for the all-new merge (its two
plans and two passes), nothing in the lap merges or the export (as predicted). Together they do
a little better than the sum of fixes 1–4 on the export (−2.49 s against −2.36). A run of all five before
`export_to` released the save gave the same times within 0.1 s (export 5.65, merge lap 11.19).

**The export on quit** now finishes 5.64 s after quitting began (8.36 before), but still after
the 5 s wait: the window waits it out (4.80–5.31 s, Qt's coarse timer), logs "left to finish" in
every run as before, and the process ends about 0.6 s later. Getting under the wait is 13b's
job, as §14.6 said.

**Memory** (fresh process per operation; growth of peak RSS over RSS before / Python heap peak,
MB, before → after): export and export on quit 348 / 321 → 320 / 308; preview restore 223 / 219
→ 224 / 219; restore 286 / 257 → 282 / 257; merge preview new 239 / 220 → 238 / 220; merge new
241 / 221 → 241 / 221; merge preview lap 431 / 414 → 390 / 370; merge lap 521 / 491 → 504 / 478.
The lap preview no longer holds 2 × 300,080 content tuples at once (fix 5 compares them one
pair at a time); the export's read-back keeps no `EventRecord`s (fix 3) and runs with the save
released (heap peak 191 MB, encoding 213 MB, `build_save` 308 MB). §14.7's "≈ 250 MB" for the export assumed the snapshot's rows were gone by then: they
are not (they live until `build_save` returns, through `SaveFile.build`'s encoding), which is
where the export's peak now is; freeing them first is a possible later change, not 13a's.

**For card 13b**, the shapes it plugs into:

- Writing: `SaveFile.build` → `_contents` (the events member is `_jsonl(map(_event_json, …))`:
  `encode_events` replaces that entry), `_tallies(map(_EVENT_VIEW, events), tombstones,
  attempts)`, `_members` (digests), kept in `SaveFile._encoded`. `encode(save)` reuses them
  (`_Encoded.made_from`), then runs `_check_records(known_sets, map(_EVENT_VIEW, events),
  tombstones, attempts)`: where §14.7 item 4 has `encode` check its own output with
  `decode_events` + `check` instead.
- Reading: `_read_save(zip, keep_events=…)` reads the events member with
  `_records(archive, EVENTS, _event_from_json)` (`read`, `decode`: records) or
  `_records(archive, EVENTS, _event_view_from_json)` (`verify`: views only). `decode_events`
  replaces that call; its per-line fallback is `_parse` + `_event_fields` (+ `_check_event`),
  which both paths share, with `_records`' error placement. Then `_check_records(…)` and
  `_compare_manifest(manifest, found_counts, views, tombstones, attempts)` take any iterable of
  `_EventView` tuples, so `EventsTable` can hand them views (the ids as ints) or replace both
  with `check`.
- `_check_event(…)` is `EventRecord`'s checks as a function of the field values: the Python
  reference for the fast path's checks. `verify` is §14.7 item 3's "`format.verify`, new".

### 14.10 Card 13b: the native events codec, as built

§14.7's boundary for the events member only; no format, behaviour or SPEC change. Native:
`rust/core/src/wpsave.rs` (crate `chesscore`, no PyO3) and its bindings `rust/py/src/wpsave.rs`;
facade `chesscore/_wpsave.py`; wiring in `savefile/format.py`; stub `_chesscore.pyi`. Tests:
`rust/core/tests/wpsave.rs`, `tests/chesscore/test_wpsave.py`,
`tests/savefile/test_native_events.py`. No new crate: std only (`HashMap`, `HashSet`, and the
newline search through `BufRead::skip_until`, which is std's `memchr`).

**The fast path** (`wpsave::parse_line`) is a hand-written reader of one flat object. It takes a
line only when Python's line reader (`_parse` + `_event_from_json`) gives a record for it, and
builds that record's fields; every other line is *pending*, left to Python. It takes:

- valid UTF-8 (`std::str::from_utf8`: the well-formedness Python's strict decoder checks);
- one object and nothing after it, with no white space anywhere;
- strings with no `\` and no byte below 0x20, so their bytes are their text (no escape,
  surrogate or control character to decode); keys are compared as bytes;
- integers `-?(0|[1-9][0-9]*)` that fit an `i64`, never `-0`, followed only by `,` or `}` (so no
  fraction, exponent, `01`, `NaN` or `Infinity`);
- the event keys, each at most once: `o` and `set` as 32 lowercase hex digits, `t` as one of the
  seven type names, `m` as `[a-h][1-8][a-h][1-8][qrbn]?`, the other nine as integers (a `null`,
  `true`, `false` or string there is pending, `"m":null` too, which Python reads as no `m`);
- no `d` (a line with `d` is pending, and so is every line of a type that needs it:
  `cycle_started`, `schedule_changed`, `goal_reached`, `run_archived`);
- at most 16 other keys, each once, each holding a string, an integer, `true`, `false` or
  `null` (an array or object there, or a 17th key, is pending);
- every check of `_event_fields` and `_check_event`: the eight keys every event has; of `i sh p m
  ok`, the type's required keys present and no other (`_EVENT_USES`); `ok` 0 or 1; `s`, `c` and
  `sh` 1..2⁵³−1; `ts` 0..2⁵³−1; `ord` `ts`..2⁵³−1; `off` −86,399..86,399; `i` 0..999,999; `p`
  0..254 and even.

The fast path never fails, so a member's first error is always the framing's or Python's.

**The boundary**, as §14.7 drew it, but for its shape in items 1, 3 and 4 (lines read in
resumptions, rows and lines in parts):

1. `decode_events(content) -> EventsTable` frames the whole member first, with the GIL released:
   rule 3 as `_lines` checks it (the final `\n`, then the first empty line or line above 1 MiB,
   numbered as `_lines` numbers them). The table keeps a reference to the `bytes` object, never a
   copy, until every line is read. The lines are then read by `EventsTable.next_pending` (the
   facade's `pending()` generator): it runs the fast path, GIL released, up to the next line it
   does not take, and returns that line's number and byte range. `format._read_events` reads
   that line with `_parse` and `_event_from_json` (or `_event_view_from_json` for `verify`),
   which gives its record or raises the `RecordError` `_records` raised, with member and line,
   and hands its `_EventView` back with `EventsTable.add`. So the year costs 101 native calls
   (one per pending line, plus the last), and a 256 MiB member of broken lines costs nothing per
   line before its first line fails. Collecting every pending line first, in one call, would have
   kept 24 bytes a line natively and far more as a Python list.
2. `EventsTable.check(known_sets, tombstones, attempts) -> (max_seq, sets)`, one call per file
   after the other members, the settings, the openings and the files, GIL released. It makes
   `_check_records`' checks in its order with its messages byte for byte, then the tallies in
   order of first appearance (`_tallies`' dict order). Inputs are `(set.int, puzzle_count)` and
   `(ord, origin.int, s)`. Its hash sets use std's randomly keyed SipHash, so crafted ids
   cannot slow them down.
3. `EventsTable.ids()` and `rows(ids, types, start, stop)` give the fast path's events in order, a
   part at a time, each as `EventRecord`'s 14 fields. The ids and types are the objects passed in
   (one `uuid.UUID` per distinct id, the `EventType` members), shared rather than made per row, and
   so is each distinct `m`. `_event_records` builds the records with `_prechecked_event`, which sets
   the slots directly without `__post_init__` (the fast path made `_check_event`'s checks): 0.27 s
   for the year, against 0.79 s through the constructor. It then puts the pending lines' records in
   their places. Only `read` and `decode` ask; `verify` and `encode`'s self-check never do. The rows
   come in parts of `_PART` (8,192) events, each part's tuples freed once its records are built.
4. `encode_events(rows, data, first_line) -> bytes`, called once per part of 8,192 events
   (`_events_part`; the parts' bytes are joined). The rows are `EventRecord`'s fields but `data`
   (one `operator.attrgetter`, ids as `UUID.int`), read with the GIL held; the lines are then
   written with it released. `first_line` numbers a part's lines within the member. `data` lists
   `(index, bytes)` for the events with `d`, the bytes being `canonical_json({"d": d})[5:-2]`:
   Python's canonical JSON of `d` at the depth it has in the line. Rust writes only integers
   (`int.__repr__`'s digits), hex ids, type names and the UCI it checked. The first line above 1 MiB
   is `LimitError` with its line. When Python cannot write an event's `d`, the lines before it are
   encoded first, so a long line before it is reported first, as `_jsonl` did. `encode` reads its
   own events member back (`_read_events` without records, then `check`) in place of
   `_check_records`, and takes `max_seq` and `sets` from `check`. It does so even when it reuses
   `SaveFile.build`'s contents, so every encode checks `build`'s Python `_tallies` against the
   native ones.

**Why parts.** The first build wrote the whole member in one call and built every row tuple
at once. The Python heap peak fell even so, but the export's RSS grew by 92 MB (320 → 412 MB:
the list of 300,080 field tuples, a 43 MB native vector of events, and the output buffer beside
its `bytes` copy). And the UI stalled once for 0.15 s: one C loop (`list(map(attrgetter, …))`)
and one native loop read every row with the GIL held, and Python's 5 ms switch interval cannot
preempt C. In parts of 8,192 events, each call holds the GIL for a few milliseconds and
nothing year-sized but the content exists twice. Times did not change.

**Errors.** The core returns `EventsError { kind, member, line, message }` (kind: framing, limit
or record; member: events, known sets, tombstones or endgame attempts). The binding raises
`_chesscore.EventsError(kind, member, line, message)`, the facade `chesscore.EventsError` (a
`ValueError`), and `format._native_error` makes it a `FramingError`, `LimitError` or
`RecordError` with the member's name and the line. A call out of order is a `ValueError` (a
bug). So is a row that no valid record gives (also `TypeError` or `OverflowError`), which
`encode` reports as `SaveFileError("not representable as JSON: …")`. A `NativePanicError` in any
of these calls becomes `RecordError("cannot be read (NativePanicError: …)")` on
`events.jsonl.zst`, or "cannot be written" from `encode_events`, so `read`, `decode`, `verify`
and `encode` raise only `SaveFileError`. `tests/savefile/test_native_events.py` forces one with
`_panic_for_tests` in each native call.

**Removed:** `_check_records` and `_identity` (the cross-checks), `_event_json` (the events'
dicts), the events member's `_records` loop, and the tallies kept in `_Encoded`. **Kept, by the
user's decision (§2):** `_parse`, `_event_fields`, `_event_from_json`, `_event_view_from_json`,
`_check_event`, and `EventRecord` with its checks, for writers, the pending lines and every
per-line message. Also kept: `_tallies` for `SaveFile.build`'s manifest, and `_jsonl`,
`_records` and `_lines` for the other members.

**Two edges differ, neither reachable from the app:**

- An `EventRecord` built by hand with `correct` neither a bool nor `None` (the dataclass does not
  check that field's type). The old encoder wrote `"ok": int(correct)`, a file whose read-back
  failed; `encode` now raises `SaveFileError("not representable as JSON: …")`. Every writer
  passes a bool or `None` (`export._event_record` uses `bool(ok)`).
- A `d` nested so deep that `json` overflows the C stack. Both encoders refuse it, but Python's
  message names the stack used (`Stack overflow (used N kB)`), which depends on the call path.
  The decoder reaches nearly twice the encoder's depth (57,940 against 30,674 nested objects on
  this machine), so what `encode` writes, its self-check reads.

**Proof of no change** (§14.7's plan, steps 2–5, on the final build; throw-away scripts kept with
card 13b's notes outside the repo; `8d23f7b`'s `format.py` loaded beside the new one, or run on
copies of the same inputs):

- *Suites routed through both*: every `encode`, `decode`, `read`, `verify` and `read_manifest`
  of the default suite (4,472 tests: 1,951, 721, 1,081, 1,678 and 126 calls) and of
  `pytest -m slow` (313 tests: 22,219 encodes, 13,336 reads, 22,219 read-backs) compared old
  against new: the bytes, the `SaveFile`s field by field, and the first error's class, rule,
  member, line and message. Identical everywhere but the 11 calls of the forced-panic test, which
  makes only the new codec panic.
- *Lines*: 117,769,291 lines: every line of the year truncated at each byte and changed about 45
  ways (bits flipped, keys dropped, repeated, escaped or reordered, values swapped for big
  integers, `-0`, floats, `1e400`, `NaN`, escapes, lone surrogates, 1,100-deep nesting under
  unknown keys, white space, unknown keys, a BOM, bad UTF-8), 1,000,000 random event lines (half
  valid, values at every check's bounds, keys in any order) and 200,000 random JSON-like lines.
  The fast path took 5,399,958 of them, and `8d23f7b`'s reader read every one of those to the same
  record (each field's value and type). On the in-repo corpus of
  `test_a_line_the_fast_path_takes_reads_the_same_in_python` (4,455 lines, 397 of which Python
  reads), the fast path takes 128; on the year, 299,980 of 300,080.
- *Cross-checks and encoder*: 20,000 random record sets with faults injected (order, repeated
  identities, unknown sets, indexes, `sh`, tombstones, attempts, known sets): `_read_events` +
  `_check_table` against `_check_records` + `_tallies`, 12,941 errors and 7,059 tallies identical.
  20,000 random event lists (`d` with floats, big integers, Unicode, U+2028, control characters,
  nesting; lines above 1 MiB and values `json` refuses at random places) through
  `_events_content` against `_jsonl(map(_event_json, …))`: 18,169 contents, 618 `LimitError`s and
  1,213 refusals identical.
- *Files*: 1,724 corrupted and fuzzed save files (card 13a's generator, from the tiny saves, the
  tests' basic and full saves, a save with `d` on 36 % of its lines, the laptop's file and the
  year's): `read`, `decode`, `verify` and `read_manifest` give the same outcome (440
  `RecordError`s, 297 `FramingError`s, 259 read, …), and the 236 that read re-encode to the same
  bytes.
- *Bytes*: copies of the same data folders exported by both trees with one fixed clock give the
  same files, the year's (SHA-256 `c5d55058…`, 3,129,270 bytes) and the laptop's (`4be79c07…`);
  the year's file read and re-encoded gives its own bytes; SPEC §16.7's tiny save and the tests'
  basic and full saves encode to the same bytes in both trees; the vector tests are unchanged.
- *Rust*: `rust/core/tests/wpsave.rs`, 17 tests: the vectors, the acceptance rules above (61
  lines left to Python, 6 taken), the messages, every truncation and bit flip of the vector
  lines, 200,000 random lines and 5,000 random members (never a panic; what is taken writes back
  and is taken again), 20,000 random valid events written and read back equal, 20,000 events of
  wild values written.

**Measured** (§10.1's machine, 2026-11-20; `bench_save.py 5`, median of 5, and `quit_app.py 5`,
§B.2, §B.4). Round 1 (load 1.0–1.6: the bench's core and desktop apps) put `8d23f7b` beside the
first build, which wrote the member in one call. The paired round put `8d23f7b` and the final
build back to back on a busier desktop (load 1.8–3.2: a browser and a chat client at about a
quarter of a core each, swap in use), which slows both by 4–7 %. In one process the first and
final builds take the same time (the year read in 0.61 and 0.64 s, a decoded save encoded in
0.93 and 0.91 s).

| Operation | `8d23f7b`, round 1 | first build, round 1 | `8d23f7b`, paired | **13b**, paired | §14.7 expected |
|---|---|---|---|---|---|
| export (the year) | 5.57 | 2.80 | 5.79 | **2.95** | ≈ 2.8 |
| export on quit: window closes / export done | 4.87 / 5.64 | 2.89 / 2.89 | 5.04 / 6.06 | **2.97 / 2.97** | ≈ 2.8 / 2.8 |
| preview restore | 3.35 | 1.32 | 3.58 | **1.38** | ≈ 1.6 |
| restore into an empty device | 5.74 | 3.79 | 6.13 | **4.07** | ≈ 4.2 |
| merge preview, the year into *other* | 6.00 | 4.06 | 6.41 | **4.39** | ≈ 4.3 |
| merge, the same (300k new) | 8.73 | 6.91 | 9.31 | **7.53** | ≈ 7.2 |
| merge preview, *lap* into the year | 5.42 | 3.27 | 5.61 | **3.51** | ≈ 3.5 |
| merge, the same (laptop → year) | 11.26 | 6.39 | 11.82 | **6.63** | ≈ 6.8 |

**The export on quit now ends within the 5 s wait**: in every run the window closes when the
export is done (2.9–3.0 s), with no "left to finish" in the log (5 of 5 runs before). One read of
the year (`format.read`, in one process): 2.57 → 0.61 s. Of that, framing takes 5 ms, the fast
path 0.10 s, `check` 0.05 s, the records 0.33 s, and zstd and SHA-256 the rest. `verify`:
2.12 → 0.26 s. Encoding a decoded save takes 1.87 → 0.91 s: contents 0.26 s, its self-check
0.16 s, zstd 0.51 s. In pure Rust, the year's 58 MB parse in 0.115 s and write in 0.071 s.

**Memory** (fresh process per operation; growth of peak RSS / Python heap peak, MB; `8d23f7b` →
first build → 13b): export and export on quit 320 / 308 → 412 / 296 → **321 / 303**; preview
restore 223 / 219 → 177 / 169 → **169 / 169**; restore 282 / 257 → 277 / 254 → **276 / 254**;
merge preview new 239 / 220 → 233 / 217 → **234 / 217**; merge new 240 / 221 → 235 / 218 →
**234 / 218**; merge preview lap 390 / 370 → 386 / 367 → **386 / 367**; merge lap 504 / 478 → 588
/ 463 → **493 / 470**. The export's peak is still `build_save`'s (§14.9): the snapshot's rows and
`EventRecord`s.

**The UI while it saves** (`ui_responsive.py`, kept with card 13b's notes; offscreen, the real main
window on a copy of the year's data folder, 3 runs a tree). A 16 ms timer in the UI thread asks
the watched widget to repaint, and an event filter timestamps every Paint event it gets.

- *Export on quit*, while the status bar says "Saving progress to the transfer folder…": 62.7
  paints a second (60.8 before), widest gap 51 ms (70–77 ms before), 95 % of gaps under 19 ms.
  The wait ends after 3.0 s (5.0 s before, with the export left to finish).
- *Merge of the laptop's file into the year*, with the settings dialog on the Data tab: 59.4
  paints a second (59.6), 95 % of gaps under 26 ms (17 ms), widest 103 ms (98–100 ms).

Phase timestamps (`ui_phase.py`) put each widest gap on a pass of Python's cyclic garbage
collector (generation 1, 50–80 ms, with the merge's millions of objects alive), in both trees,
never on a codec call. The first build stalled once for 0.15 s; hence the parts.

**For cards 14–16:** nothing here touches the charts. The compiled module gains a Rust module
but no crate or Python dependency, so Nuitka (card 16) packages it as before. What is left in
these operations is SQLite, zstd and Python objects (`build_save`'s rows and `EventRecord`s,
`EventRecord` → `Event`, the merge's snapshot). Building the database's rows straight from the
native table, and checking the export's rows natively, remain possible later changes (§14.7).

## 15. The SVG charts (card 14)

Card 14 draws the report view's 8 charts as SVG with our own Qt-free code and renders them with
QtSvg; card 15 embeds the same SVG in the PDF as vectors (§15.8) and removes matplotlib. The
behaviour is SPEC §13.14 and §13.15; the numbers are §10.14 and §10.15.

### 15.1 Modules (`player_eval/svg_charts/`)

- `fonts.py`: the bundled DejaVu Sans 2.35, Book and Bold (`resources/fonts/`, read with
  `importlib.resources`), through fontTools (`TTFont(lazy=True)`): character map, advances,
  the pairs of the `kern` table (format 0: the table FreeType, and so Matplotlib, kerns with),
  glyph ink bounds, outlines as SVG path data (`SVGPathPen`, font units, y flipped).
  `layout(runs, size, bold)` places the glyphs (advance + kerning) and gives the advance width
  and the line's ascent and descent by Matplotlib's rule (the larger of the text's and "lp"'s
  ink height, the larger of their descents). A `Run` sets mathtext-style superscripts as
  Matplotlib's mathtext does: 0.7 × the size, raised 0.413 em, 0.0096 em after the base,
  0.1949 em either side of "×". One lock guards fontTools' lazy glyph loading.
- `canvas.py`: `Canvas`, the SVG writer, in points with y down: paths (fill, then hatch, then
  stroke), rectangles, polylines, circles and texts; `extent` collects what the crop must show;
  `svg(background, pad)` writes the document.
- `plot.py`: Matplotlib 3.11's defaults and algorithms. Marks (`Bar`, `Line`, `HLine`, `Band`,
  `ErrorBars`, `Label`, a `Pie` of `Wedge`s); `Axes` (autoscale with 5 % margins and sticky
  bar bottoms, ticks, spines, tick labels, axis labels, title, legend); `Legend` packed as
  Matplotlib's offset boxes (borderpad 0.4, labelspacing 0.5, handles 2.0 × 0.7, handletextpad
  0.8, columnspacing 2.0, borderaxespad 0.5, in font sizes), with `loc="best"` scored as
  Matplotlib scores it (line vertices inside, overlapping bars and texts, crossing segments;
  the first best in code order); `max_n_ticks` (MaxNLocator, steps 1, 2, 2.5, 5, 10, bins from
  the axis length), `scalar_labels` (ScalarFormatter's shared decimals, U+2212 minus),
  `log_ticks` (decades and 2…9, LogFormatterSciNotation with its 3.11 rule for labelling
  minor ticks), `date_ticks` (AutoDateLocator: at least 5 ticks, its most ticks per frequency,
  DAILY intervals 1, 2, 4, 7, 14; AutoDateFormatter; UTC); `Figure`, laid out in two passes as
  `tight_layout` does (decorations measured around the default subplot boxes, then margins and
  the gap with a pad of 1.08 × 10 pt, `rect` for the schedule's figure legend) and cropped to
  its extent plus 0.1 in (`bbox_inches="tight"`).
- `charts.py`: the 8 charts, each a twin of the matplotlib function (same figure sizes,
  colours, keys and texts), and `CHARTS`, `iter_charts`, `render_charts` with the matplotlib
  module's signatures, returning SVG bytes.

### 15.2 Text: what is measured is what is drawn

There is no `<text>`: each glyph's outline is defined once (`<path id="gN">`, font units) and
placed with `<use xlink:href="#gN" transform="matrix(s 0 0 s x y)">` at the position
`fonts.layout` measured; a text is a `<g aria-label="…" fill="…" transform="translate(…)
rotate(…)">`. The brief suggested registering the bundled TTF with `QFontDatabase` and drawing
`<text>`; outlines were chosen instead because:

- measured and drawn widths agree by construction, on every platform: no hinting of advances,
  no kerning difference between fontTools and Qt's shaper, no fallback font;
- nothing registers a font: an application font named "DejaVu Sans" would compete with a system
  DejaVu Sans of another version (2.37 on most Linux distributions) under the same family name;
- QtSvg then paints only paths, which needs no font database in the drawing thread;
- the PDF (card 15) can embed the same SVG with no font mapping.

The price: no hinting (the text looks a touch lighter than Matplotlib's hinted, then
downscaled text) and larger files (15–45 KB per chart). `aria-label` keeps the text readable
for the tests. A character DejaVu Sans lacks draws its `.notdef` box, where Matplotlib fell back
to a system font; a language in another script would need another bundled font.

### 15.3 SVG conventions

- User units are points; the root's `width` and `height` are in `pt`, its `viewBox` is the
  crop (its origin need not be 0); a `<rect class="background">` covers the `viewBox`.
- Numbers have at most two decimals (`canvas.num`), glyph scales six significant digits;
  definitions are numbered in the order of first use: the same sections and style give the
  same bytes (tested in another process with another hash seed).
- Elements: `path` (M, L, H, V, A, Q, Z), `circle`, `g`, `use`, `pattern` (user-space tiles:
  `//` white 1 pt lines 12 pt apart, `..` white dots of radius 1.1 pt on a staggered 6 pt grid,
  Matplotlib's density 6), `stroke-dasharray` (Matplotlib's `--` 3.7/1.6 and `:` 1/1.65 per
  point of width), `fill-opacity` (the trend band). No `clipPath` (QtSvg 6.12 ignores it,
  probed), no `<text>`, CSS or filters: bars and whiskers are cut to the axes before drawing
  (a cap outside the axes is left out).
- Colours by role: marks name `text`, `muted`, `subtle` or `background`, or give a colour;
  `plot.Inks.of(style)` resolves them (on `PAPER` `subtle` is #555555 and `muted` #888888, as
  matplotlib's charts had them; on any other style both are the style's muted). Labels on
  marks are black (class `on-mark`), the schedule's counts white, hatching white.

### 15.4 The view

`report_view.py`'s worker imports `svg_charts` lazily, draws each chart and renders it with
`render_svg` (QSvgRenderer onto a 860 px wide `QImage`, ARGB32 premultiplied, antialiased: a
`QImage` because a `QPixmap` is for the GUI thread only), and emits (task, style, name, SVG,
image) to the slot `_on_chart_drawn`. `SectionBlock.set_chart(svg, image=None)` shows the image,
or renders the SVG itself on a cache hit. The cache and `view.charts` hold SVG bytes.
`ChartLabel` is unchanged: it scales the 860 px image down in a narrow view, as it scaled the
PNG. Not done, to keep the view as it was: rendering at the device pixel ratio (HiDPI), or at
the shown width instead of scaling.

### 15.5 Differences from the matplotlib charts, and the comparison

Invariant 2 allows small rendering differences. Measured against Matplotlib 3.11.2, the tick
positions and labels are identical on 3,000 random linear ranges, 2,000 random date ranges
(seconds to decades) and every log range of the chart (it spans at least a decade); legend
places, figure sizes and crops agree (chart heights at 860 px within 1 px). What differs:

- unhinted text (above), and kerning not grid-fitted (FreeType rounds it at 110 dpi);
- the slash hatch's phase; the draws' dots look slightly heavier;
- the zero-mistakes chart keeps the x axis of its bars, where Matplotlib squeezed it to the
  tick range and its "0.00" labels ran past the spines and over "10⁻²";
- not implemented because never reached: ScalarFormatter's offset and scientific notation
  (ratings, percentages, counts and seconds stay far from them), LogLocator's switch to linear
  ticks below about 0.4 decades.

The before/after sheet (every chart, its empty and edge states, light and dark, at 860 px) is
`card-14-charts/comparison.html` in the session notes, outside the repo, with the scripts
(`cases.py`, `before.py`, `after.py`, `sheet.py`, `ticks_check.py`, `measure.py`).
The user approved it before staging.

### 15.6 For card 15 (the PDF) (done, §15.8)

- fpdf2 2.9.0's `svg.py` supports `<pattern>`, `<clipPath>`, `<use>` (`xlink:href`),
  `<text>`/`<tspan>`, `stroke-dasharray`, `fill-opacity` and arcs. The charts use only paths,
  `use`, patterns, dashes and opacity, so `pdf.image(io.BytesIO(svg), w=…)` should embed them
  as vectors. Verify: pattern tiles in user space (the hatching), `use` with `matrix`
  transforms (55–250 per chart, one per glyph: the PDF's size), a `viewBox` whose origin is not 0, the
  `pt` units of `width`/`height`, and the scale (a chart is its figure size in points, e.g.
  640.8 × 309.6 pt for forks; the PNG was scaled to the content width).
- If fpdf2's patterns fall short, `Canvas` can emit the hatching as lines cut to each bar (the
  bars are rectangles; the donut's wedges would need a clip, which fpdf2 has), or the PDF can
  draw from the same `plot` model with fpdf2 calls.
- The PDF's font: point `pdf.py`'s `_font_files` at `resources/fonts/` and bundle
  `DejaVuSans-Oblique.ttf` and `DejaVuSans-BoldOblique.ttf` (its italic notes and footer;
  card 14 bundled what the charts need), with `LICENSE.md`, notices and test updated.
- Then remove matplotlib, `charts.py`, `tests/player_eval/test_player_eval_charts_matplotlib.py`
  and `chess_trainer.player_eval.charts` in `CORE_PACKAGES`, and re-pin (fontTools stays, now
  also a direct dependency).

### 15.7 Checks (card 14)

`pytest` 4,509 passed, 315 deselected (313 slow, 2 real_engines; 4,472 before, the 37 new
tests are card 14's); ruff check, ruff format --check and mypy (strict) clean; stubtest clean;
cargo fmt --check, clippy -D warnings, cargo test (119 passed) and cargo deny clean; the launch
smoke check (offscreen, fresh `CHESS_TRAINER_DATA_ROOT`, 10 s) without a traceback in its
output or `trainer.log`. `pytest -m slow` not run: nothing of save files, merging, the event
log or set caching changed. `STARTUP_FREE` holds; a report shown in the view loads neither
matplotlib nor NumPy.

### 15.8 Card 15: the PDF on the SVG charts, as built

**fpdf2 2.9.0's SVG support, verified** before any code changed, on all 16 chart cases of card
14's sheet (every chart, its empty and edge states) on `PAPER`: each SVG embedded with
`pdf.image(io.BytesIO(svg), x=10, w=190)` on its own A4 page, rasterised with `pdftoppm` and
compared with QtSvg's rendering at the same pixel width (`probe.py` in card 15's notes).
Everything the charts use works, and **no fallback was needed** (no hatching as clipped lines,
no drawing from the `plot` model):

- the SVG is drawn inline in the page's content stream (paths, no form XObject and no image);
- pattern tiles in user space: one tiling `/Pattern` (type 1, `XStep`/`YStep` 12 × 12 or
  6 × 12) per hatched path, its `/Matrix` the chart's own transform, so the hatching runs on
  across neighbouring bars as in the view (identical pattern objects are not shared: the
  fixture's PDF holds 72, 25 KB in all);
- `<use xlink:href>` with `matrix(s 0 0 s x y)`, one per glyph: each is drawn as the glyph's
  path where it is used, so the chart's share of the PDF grows with its glyphs (the fixture's
  8 charts are ≈ 156 KB of its 213 KB);
- a `viewBox` whose origin is not 0 and `width`/`height` in `pt`: placement and crop match
  QtSvg's; with `w` given, the height follows the `width`/`height` ratio (the `viewBox`'s):
  forks 640.8 × 309.6 pt → 190 × 91.8 mm, within 0.3 mm of the PNG's height for every chart;
- dashes (`--`, `:`), `fill-opacity` (the trend band), arcs (the donuts), circles (markers);
- no warning or log record from fpdf2; the default `SVGLimits` (100,000 elements) are far off.

What differs in the rasters is the renderers': poppler snaps thin strokes to the pixel grid, so
whiskers and hatch lines look heavier at 100–150 dpi than in Qt's antialiased rendering.

**`pdf.py`**: `FONT_FILES` maps fpdf2's styles to the four bundled files and `_font_files`
finds them through `importlib.resources` as `Path(str(…))`, like `app._endgame_pool` (fpdf2's
`add_font` takes a path and fontTools reads the TTF lazily from it, so `as_file`'s temporary
copy would not do); `_svg_size` reads the root `viewBox` (the chart's size in points) where
`_png_size` read the PNG header, for the same keep-together arithmetic; `_chart` embeds the SVG
at `CONTENT_WIDTH`; `build_pdf` draws `svg_charts.render_charts` (on `PAPER`) when not given
charts. `report_view.py` is unchanged: `write_pdf` still draws the charts again on white.

**Layout unchanged**: the same page count (fixture 9, no-engine variant 4) and the same
extracted text on every page, so every break, keep-together, caption, footnote and "Page n"
falls where it did. **Fonts**: `DejaVuSans-Oblique.ttf` and `DejaVuSans-BoldOblique.ttf` copied
unmodified from Matplotlib 3.11.2's `mpl-data` (the release of card 14's two: `name` tables
"Version 2.35", the `LICENSE_DEJAVU` text byte-identical to the one `LICENSE.md` quotes), their
SHA-256 in `LICENSE.md` and checked by `tests/test_about.py`; the About credit's detail now
reads "Regular, bold and italic, for the report charts and PDFs".

**Tests** (mechanical): `test_player_eval_pdf.py` imports `render_charts` from `svg_charts`;
`test_given_charts_are_used` keeps its size check (without charts 56.8 KB < half of 212.8 KB)
and adds that the PDF holds no raster image and the hatching's tiling patterns, and that a PDF
without charts holds neither (HEAD's PDF: 8 images, 0 patterns). The PDF-button tests needed no
change. Deleted with `charts.py`: `test_player_eval_charts_matplotlib.py` (its assertions
introspected matplotlib artists; card 14 ported them to SVG in `test_player_eval_charts.py`).

### 15.9 Checks (card 15)

`pytest` 4,497 passed, 315 deselected (313 slow, 2 real_engines; 4,509 before: −14 deleted
matplotlib tests, −1 `test_core_does_not_import_qt` case for `player_eval.charts`, +3 guard
tests), in the dev venv and again in the fresh `.[dev]` venv of §10.7, which has neither
matplotlib nor NumPy installed (with the dev `data/` linked in; without it the 142 tests that
need `data/syzygy` skip); ruff check, ruff format --check and mypy (strict) clean; stubtest
clean; cargo fmt --check, clippy -D warnings, cargo test (119 passed) and cargo deny clean; the
launch smoke check from source (offscreen, fresh `CHESS_TRAINER_DATA_ROOT`, 10 s) and the frozen
app's (§10.7) without a traceback in their output or `trainer.log`. `pytest -m slow` not run:
nothing of save files, merging, the event log or set caching changed.

## A. Inventory tables

### A.1 APIs → files → cards

Generated from the AST walk and the runtime trace of §5.1 (scripts: AST plus grep for the traced
core methods). Paths are relative to `src/chess_trainer/`, `tests/` and `scripts/`; a symbol used
by more than 14 files shows counts (see §A.2 for the files). "Cards" lists every card that
migrates a file using it; `11 (spikes)` marks the deleted `scripts/spikes/`. `X()` is the
constructor. Card 09 was split after these tables were taken (§4.1): their `09` is 09b's (09a
added the facade module and touched no listed file).

#### Core types, constants and functions

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `BISHOP` | `player_eval/move_review.py`, `player_eval/stats/skewers.py`, `setbuild/endgame_mix.py`, `setbuild/retro.py`, `solving/premove.py`, `ui/board.py` | `ui/test_board.py` | — | 06b, 07a, 07b |
| `BLACK` | 13 files | 28 files | — | 06b, 07a, 07b, 09 |
| `Board` | 49 files | 63 files | 23 files | 06b, 07a, 07b, 09, 10, 11, 11 (spikes) |
| `Board()` | 19 files | 58 files | 2 files | 06b, 07a, 07b, 09, 10, 11 |
| `COLORS` | `player_eval/move_review.py`, `setbuild/endgame_mix.py`, `ui/analysis/page.py` | `ui/test_board.py`, `ui/test_theme.py` | — | 06b, 07a, 07b, 09 |
| `Color` | 29 files | 5 files | 2 files | 06b, 07a, 07b, 09, 10 |
| `FILE_NAMES` | `ui/board.py` | — | — | 07a |
| `InvalidMoveError` | `storage/events.py` | — | — | 06b |
| `KING` | `player_eval/missed_tactics/lines.py`, `player_eval/move_review.py`, `player_eval/stats/skewers.py`, `setbuild/retro.py`, `solving/premove.py`, `storage/set_cache.py` | `pieceset/test_pieceset.py`, `setbuild/test_curate.py`, `setbuild/test_endgame_mix.py`, `storage/test_set_cache.py` | — | 06b, 07a, 07b |
| `KNIGHT` | `player_eval/move_review.py`, `player_eval/stats/skewers.py`, `setbuild/endgame_mix.py`, `setbuild/retro.py`, `solving/premove.py`, `ui/board.py` | `pieceset/test_pieceset.py`, `setbuild/test_pgn.py`, `setbuild/test_retro.py`, `setfile/test_codec.py`, `storage/test_set_cache.py`, `ui/test_board.py`, `ui/test_theme.py` | — | 06b, 07a, 07b |
| `Move` | 40 files | 63 files | 9 files | 06b, 07a, 07b, 09, 10, 11, 11 (spikes) |
| `Move.from_uci` | 5 files | 60 files | 2 files | 06b, 07a, 07b, 09, 10, 11 |
| `Move.null` | — | `player_eval/test_player_eval_missed_tactics.py`, `setfile/test_codec.py`, `setfile/test_moves.py`, `storage/test_events.py` | — | 06b, 07b |
| `Move.uci` | 15 files | 26 files | 6 files | 06b, 07a, 07b, 09, 10, ?, 11 (spikes) |
| `PAWN` | `endgames/attempt.py`, `player_eval/move_review.py`, `player_eval/stats/skewers.py`, `setbuild/retro.py`, `setfile/position.py`, `solving/premove.py`, `storage/set_cache.py` | `endgame/test_attempt.py`, `ui/test_board.py`, `ui/test_solving_view.py` | — | 06b, 07a, 07b |
| `PIECE_TYPES` | `player_eval/stats/engine_sections.py` | `ui/test_theme.py` | — | 07a, 07b |
| `Piece` | `pieceset/folder.py`, `setbuild/retro.py`, `setfile/position.py`, `solving/premove.py`, `ui/board.py`, `ui/pieces.py` | `pieceset/test_pieceset.py`, `setbuild/test_curate.py`, `setbuild/test_endgame_mix.py`, `ui/test_board.py`, `ui/test_solving_view.py`, `ui/test_theme.py` | — | 06b, 07a |
| `Piece.from_symbol` | — | `setbuild/test_endgame_mix.py` | — | 06b |
| `Piece.symbol` | `pieceset/folder.py` | — | — | 07a |
| `PieceType` | `player_eval/stats/forks.py`, `player_eval/stats/skewers.py`, `player_eval/stats/tactics.py`, `ui/board.py` | — | — | 07a, 07b |
| `QUEEN` | `player_eval/move_review.py`, `player_eval/stats/skewers.py`, `setbuild/endgame_mix.py`, `setbuild/retro.py`, `solving/premove.py`, `ui/board.py` | `pieceset/test_pieceset.py`, `setfile/test_codec.py`, `ui/test_board.py` | — | 06b, 07a, 07b |
| `RANK_NAMES` | `ui/board.py` | — | — | 07a |
| `ROOK` | `player_eval/move_review.py`, `player_eval/stats/skewers.py`, `setbuild/endgame_mix.py`, `setbuild/retro.py`, `solving/premove.py`, `ui/board.py` | `setbuild/test_curate.py`, `setbuild/test_lichess.py`, `setfile/test_codec.py`, `ui/test_board.py` | — | 06b, 07a, 07b |
| `SQUARES` | `ui/board.py`, `ui/mini_board.py` | `ui/test_board.py` | — | 07a |
| `STARTING_FEN` | 2 files | 18 files | — | 06b, 07a, 07b, 09 |
| `STATUS_VALID` | `analysis/files.py` | — | — | 09 |
| `Square` | 10 files | 8 files | — | 06b, 07a, 07b, 09 |
| `WHITE` | 32 files | 35 files | 7 files | 06b, 07a, 07b, 09, 10, 11 (spikes) |
| `__version__` | — | `test_about.py` | — | 11 |
| `chess.A1 … H8 (A1, A2, A3, A4, A5, A6, A7, A8, B1, B5, B7, B8, C1, C4, C6, C7, D1, D2, D3, D4, D5, D6, D7, D8, E1, E2, E3, E4, E5, E6, E7, E8, F1, F3, F5, F6, F7, G1, G3, G6, G7, G8, H1, H3, H8)` | 2 files | 17 files | — | 06b, 07a, 07b, 09 |
| `flip_horizontal` | `endgames/pool.py` | — | — | 07b |
| `parse_square` | — | `setbuild/test_endgame_mix.py` | — | 06b |
| `piece_name` | `player_eval/stats/engine_sections.py`, `player_eval/stats/tactics.py` | — | — | 07b |
| `piece_symbol` | `setbuild/endgame_mix.py` | — | — | 06b |
| `square` | `player_eval/stats/skewers.py`, `setfile/position.py`, `ui/annotations.py`, `ui/board.py` | `setbuild/test_curate.py`, `setbuild/test_endgame_mix.py`, `solving/test_premove.py` | — | 06b, 07a, 07b |
| `square_distance` | `setbuild/retro.py` | — | — | 06b |
| `square_file` | `player_eval/stats/skewers.py`, `ui/annotations.py`, `ui/board.py`, `ui/mini_board.py` | — | — | 07a, 07b |
| `square_name` | `setfile/position.py` | `solving/test_premove.py` | — | 06b |
| `square_rank` | `player_eval/stats/skewers.py`, `setbuild/retro.py`, `solving/premove.py`, `ui/annotations.py`, `ui/board.py`, `ui/mini_board.py` | — | — | 06b, 07a, 07b |

#### Board methods

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `BaseBoard.board_fen` | `openings/about.py`, `openings/training.py`, `ui/mini_board.py` | `openings/test_openings.py` | — | 06b, 07a |
| `BaseBoard.color_at` | `ui/board.py` | — | — | 07a |
| `BaseBoard.king` | `ui/board.py` | — | — | 07a |
| `BaseBoard.piece_at` | `player_eval/stats/forks.py`, `player_eval/stats/skewers.py`, `setbuild/retro.py`, `solving/premove.py`, `ui/board.py`, `ui/mini_board.py` | `ui/test_solving_view.py` | — | 06b, 07a, 07b |
| `BaseBoard.piece_map` | `setfile/position.py`, `ui/board.py` | `engines/test_fakes.py` | — | 06b, 07a, 07b |
| `BaseBoard.piece_type_at` | `endgames/attempt.py`, `player_eval/move_review.py` | `endgame/test_attempt.py`, `setbuild/test_retro.py` | — | 06b, 07b |
| `BaseBoard.pieces` | `player_eval/missed_tactics/lines.py`, `player_eval/move_review.py`, `setbuild/endgame_mix.py` | — | — | 06b, 07b |
| `Board.clean_castling_rights` | `setfile/position.py` | `setfile/test_position.py` | — | 06b |
| `Board.copy` | 24 files | 11 files | 6 files | 06b, 07a, 07b, 09, ?, 11 (spikes) |
| `Board.empty` | `storage/set_cache.py` | — | — | 06b |
| `Board.epd` | 7 files | 12 files | 3 files | 06b, 07b, 09 |
| `Board.fen` | 11 files | 24 files | 7 files | 06b, 07a, 07b, 09, ?, 11 (spikes) |
| `Board.generate_legal_captures` | `player_eval/move_review.py` | — | — | 07b |
| `Board.generate_legal_ep` | `player_eval/move_review.py` | — | — | 07b |
| `Board.generate_legal_moves` | 6 files | 16 files | — | 06b, 07a, 07b, 09, 10 |
| `Board.gives_check` | — | `setbuild/test_retro.py` | — | 06b |
| `Board.has_kingside_castling_rights` | `solving/premove.py` | — | — | 06b |
| `Board.has_legal_en_passant` | — | `tablebase/test_tablebase_service.py` | — | 07b |
| `Board.has_pseudo_legal_en_passant` | `setfile/position.py` | — | — | 06b |
| `Board.has_queenside_castling_rights` | `solving/premove.py` | — | — | 06b |
| `Board.is_capture` | `endgames/attempt.py`, `player_eval/missed_tactics/lines.py`, `ui/board.py`, `ui/sound.py` | `endgame/test_attempt.py`, `player_eval/test_player_eval_missed_tactics.py`, `setbuild/test_retro.py` | `endgame_pool/pgn.py`, `spikes/endgames/mine.py` | 06b, 07a, 07b, 11 (spikes) |
| `Board.is_castling` | `ui/board.py` | `setbuild/test_retro.py`, `setfile/test_codec.py` | — | 06b, 07a |
| `Board.is_check` | `setbuild/retro.py`, `tablebase/service.py`, `ui/board.py` | `endgame/test_pool_pipeline.py`, `setbuild/test_retro.py` | `endgame_pool/pgn.py`, `spikes/endgames/mine.py` | 06b, 07a, 07b, 11 (spikes) |
| `Board.is_checkmate` | `endgames/judge.py`, `player_eval/live_eval.py`, `player_eval/missed_tactics/lines.py`, `player_eval/move_review.py`, `setbuild/curate.py`, `ui/analysis/page.py` | — | — | 06b, 07b, 09 |
| `Board.is_en_passant` | `player_eval/move_review.py` | `setfile/test_codec.py`, `setfile/test_moves.py` | — | 06b, 07b |
| `Board.is_game_over` | `endgames/pool.py`, `player_eval/missed_tactics/lines.py` | `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_game_store.py` | `spikes/endgames/judge_noise.py`, `spikes/endgames/session_cost.py`, `spikes/endgames/sim.py` | 07b, 11 (spikes) |
| `Board.is_insufficient_material` | `endgames/judge.py`, `player_eval/adapters/lichess.py`, `player_eval/live_eval.py`, `player_eval/missed_tactics/lines.py`, `tablebase/service.py`, `ui/analysis/page.py` | — | — | 07b, 09 |
| `Board.is_kingside_castling` | `ui/board.py` | — | — | 07a |
| `Board.is_legal` | `analysis/tree.py`, `endgames/attempt.py`, `openings/repertoire_practice.py`, `player_eval/stats/tactics.py`, `setbuild/retro.py`, `solving/solver.py`, `ui/analysis/engine_box.py`, `ui/board.py` | `endgame/test_judge.py`, `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py`, `setbuild/test_retro.py` | `rated_endgame_demo.py` | 06b, 07a, 07b, 09 |
| `Board.is_repetition` | `endgames/judge.py`, `player_eval/adapters/lichess.py`, `player_eval/missed_tactics/lines.py` | — | — | 07b |
| `Board.is_stalemate` | `endgames/judge.py`, `player_eval/live_eval.py`, `player_eval/missed_tactics/lines.py`, `ui/analysis/page.py` | — | — | 07b, 09 |
| `Board.is_valid` | `setbuild/retro.py`, `setfile/position.py`, `tablebase/service.py` | `endgame/test_pool.py`, `setbuild/test_retro.py` | — | 06b, 07b |
| `Board.legal_moves` | 8 files | 17 files | — | 06b, 07a, 07b, 09, 10 |
| `Board.mirror` | `endgames/pool.py` | — | — | 07b |
| `Board.parse_san` | — | `player_eval/test_player_eval_move_review.py`, `ui/test_player_eval_page.py` | `endgame_pool/pgn.py`, `rated_endgame_demo.py`, `spikes/endgames/mine.py` | 06b, 07b, 11 (spikes) |
| `Board.parse_uci` | `setbuild/lichess.py` | — | — | 06b |
| `Board.peek` | `ui/board.py`, `ui/endgame_session_view.py` | `analysis/test_engine.py`, `endgame/test_attempt.py`, `endgame/test_opponent.py`, `solving/test_solver.py`, `test_app.py`, `ui/test_board.py`, `ui/test_solving_view.py` | — | 06b, 07a, 07b, 09 |
| `Board.pop` | `endgames/attempt.py`, `openings/training.py`, `player_eval/engine_pass.py`, `player_eval/move_review.py`, `player_eval/stats/forks.py`, `player_eval/stats/skewers.py`, `setbuild/curate.py`, `tablebase/service.py`, `ui/board.py` | `endgame/test_attempt.py`, `player_eval/test_player_eval_engine.py`, `solving/test_premove.py` | — | 06b, 07a, 07b |
| `Board.push` | 30 files | 19 files | 8 files | 06b, 07a, 07b, 09, ?, 11 (spikes) |
| `Board.push_san` | `player_eval/adapters/lichess.py` | `openings/test_line_groups.py`, `openings/test_opening_about.py`, `player_eval/test_player_eval_book.py`, `player_eval/test_player_eval_move_review.py`, `test_app.py`, `ui/test_player_eval_page.py` | — | 06b, 07a, 07b |
| `Board.push_uci` | `setbuild/endgame_mix.py`, `ui/settings_dialog.py` | `analysis/test_engine.py`, `engines/test_fakes.py`, `engines/test_stockfish.py`, `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_live_eval.py`, `player_eval/test_player_eval_missed_tactics.py`, `setfile/test_position.py`, `test_app.py`, `ui/test_board.py` | — | 06b, 07a, 07b, 09, 10 |
| `Board.remove_piece_at` | `setbuild/retro.py` | — | — | 06b |
| `Board.san` | `ui/analysis/engine_box.py`, `ui/player_eval/game_view.py`, `ui/solving_view.py` | `ui/test_analysis_page.py` | `rated_endgame_demo.py` | 07a, 07b, 09 |
| `Board.san_and_push` | — | `ui/test_player_eval_page.py` | — | 07b |
| `Board.set_piece_at` | `setbuild/retro.py`, `setfile/position.py` | `setbuild/test_curate.py`, `setbuild/test_endgame_mix.py` | — | 06b |
| `Board.status` | `analysis/files.py`, `setfile/position.py` | — | — | 06b, 09 |
| `Board.transform` | `endgames/pool.py` | — | — | 07b |
| `Board.variation_san` | `openings/line_groups.py`, `openings/training.py` | — | — | 06b |
| `LegalMoveGenerator.count` | `analysis/engine.py`, `player_eval/missed_tactics/lines.py`, `player_eval/move_review.py` | `endgame/test_attempt.py`, `engines/test_fakes.py`, `player_eval/test_player_eval_missed_tactics.py`, `tablebase/test_tablebase_service.py` | — | 07b, 09 |

#### Bitboards, SquareSet and attack tables

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `BB_A1` | — | `setfile/test_position.py` | — | 06b |
| `BB_DIAG_ATTACKS` | `solving/premove.py` | — | — | 06b |
| `BB_EMPTY` | `setfile/position.py`, `solving/premove.py` | — | — | 06b |
| `BB_FILE_ATTACKS` | `solving/premove.py` | — | — | 06b |
| `BB_H1` | — | `setfile/test_position.py` | — | 06b |
| `BB_KING_ATTACKS` | `solving/premove.py` | — | — | 06b |
| `BB_KNIGHT_ATTACKS` | `solving/premove.py`, `ui/annotations.py` | — | — | 06b, 07a |
| `BB_PAWN_ATTACKS` | `solving/premove.py` | — | — | 06b |
| `BB_RANK_1` | `solving/premove.py` | — | — | 06b |
| `BB_RANK_8` | `solving/premove.py` | — | — | 06b |
| `BB_RANK_ATTACKS` | `solving/premove.py` | — | — | 06b |
| `BB_SQUARES` | `player_eval/move_review.py`, `setfile/position.py`, `solving/premove.py`, `ui/annotations.py` | — | — | 06b, 07a, 07b |
| `BaseBoard.attacks` | `player_eval/stats/forks.py` | — | — | 07b |
| `BaseBoard.attacks_mask` | `setbuild/retro.py` | — | — | 06b |
| `BaseBoard.pieces_mask` | `setfile/position.py` | — | — | 06b |
| `Bitboard` | `solving/premove.py` | — | — | 06b |
| `SquareSet` | `setbuild/retro.py`, `setfile/position.py` | `solving/test_premove.py` | — | 06b |
| `SquareSet()` | `setbuild/retro.py`, `setfile/position.py` | `solving/test_premove.py` | — | 06b |
| `popcount` | `endgames/judge.py` | `setfile/test_position.py` | `endgame_pool/pgn.py`, `spikes/endgames/mine.py`, `spikes/endgames/sim2.py` | 06b, 07b, 11 (spikes) |
| `scan_forward` | `player_eval/missed_tactics/lines.py`, `player_eval/move_review.py`, `player_eval/stats/forks.py`, `setbuild/retro.py`, `setfile/position.py`, `solving/premove.py` | `solving/test_premove.py` | — | 06b, 07b |

#### chess.pgn

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `pgn.ChildNode` | `analysis/tree.py`, `ui/analysis/move_text.py` | — | — | 09 |
| `pgn.ChildNode.board` | `analysis/engine.py`, `analysis/tree.py`, `ui/analysis/move_text.py` | — | — | 09 |
| `pgn.ChildNode.san` | `ui/analysis/move_text.py` | — | — | 09 |
| `pgn.Game` | `analysis/files.py`, `analysis/sources.py`, `analysis/tree.py`, `setbuild/pgn.py`, `ui/analysis/move_text.py`, `ui/analysis/page.py` | — | — | 09 |
| `pgn.Game()` | `analysis/files.py`, `analysis/sources.py`, `analysis/tree.py`, `ui/analysis/page.py` | — | — | 09 |
| `pgn.Game.accept` | `analysis/tree.py` | — | — | 09 |
| `pgn.Game.board` | `analysis/engine.py`, `analysis/tree.py`, `setbuild/pgn.py`, `ui/analysis/move_text.py`, `ui/analysis/page.py` | `analysis/test_files.py`, `ui/test_player_eval_page.py` | — | 09 |
| `pgn.Game.setup` | `analysis/files.py`, `analysis/sources.py` | — | — | 09 |
| `pgn.GameNode` | `analysis/sources.py`, `analysis/tree.py`, `ui/analysis/move_text.py` | — | — | 09 |
| `pgn.GameNode.add_variation` | `analysis/sources.py`, `analysis/tree.py` | — | — | 09 |
| `pgn.GameNode.arrows` | `analysis/tree.py` | — | — | 09 |
| `pgn.GameNode.clock` | `player_eval/adapters/chesscom.py` | `analysis/test_eco_and_sources.py` | — | 09 |
| `pgn.GameNode.is_mainline` | `analysis/engine.py` | — | — | 09 |
| `pgn.GameNode.mainline` | `analysis/engine.py`, `analysis/sources.py`, `player_eval/adapters/chesscom.py` | `analysis/test_eco_and_sources.py` | — | 09 |
| `pgn.GameNode.mainline_moves` | `setbuild/pgn.py` | `analysis/test_eco_and_sources.py`, `analysis/test_files.py`, `ui/test_analysis_page.py`, `ui/test_player_eval_page.py`, `ui/test_solving_view.py` | — | 09 |
| `pgn.GameNode.promote_to_main` | `analysis/tree.py` | — | — | 09 |
| `pgn.GameNode.remove_variation` | `analysis/tree.py` | — | — | 09 |
| `pgn.GameNode.set_arrows` | `analysis/tree.py` | — | — | 09 |
| `pgn.GameNode.set_clock` | `analysis/sources.py` | — | — | 09 |
| `pgn.StringExporter` | `analysis/tree.py` | — | — | 09 |
| `pgn.StringExporterMixin()` | `analysis/tree.py` | — | — | 09 |
| `pgn.read_game` | `analysis/files.py`, `analysis/tree.py`, `player_eval/adapters/chesscom.py`, `setbuild/pgn.py` | `analysis/test_engine.py`, `analysis/test_tree.py`, `setbuild/test_pgn.py`, `ui/test_analysis_page.py` | `build_eco.py` | 09 |
| `pgn.read_headers` | `analysis/files.py` | — | — | 09 |

#### chess.engine

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `engine.AnalysisResult.wait` | `engines/maia.py` | — | — | 10 |
| `engine.BestMove` | `engines/maia.py` | — | — | 10 |
| `engine.ConfigValue` | — | — | `endgame_pool/label.py` | 10 |
| `engine.Cp` | — | `analysis/test_engine.py`, `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py`, `player_eval/test_player_eval_report_job.py`, `ui/test_analysis_page.py`, `ui/test_player_eval_new_report.py`, `ui/test_player_eval_page.py` | — | 10 |
| `engine.Cp()` | — | `analysis/test_engine.py`, `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py`, `player_eval/test_player_eval_report_job.py`, `ui/test_analysis_page.py`, `ui/test_player_eval_new_report.py`, `ui/test_player_eval_page.py` | — | 10 |
| `engine.Cp.mate` | `engines/stockfish.py` | — | — | 10 |
| `engine.Cp.score` | `analysis/engine.py`, `engines/stockfish.py`, `player_eval/engine_pass.py`, `player_eval/missed_tactics/lines.py` | `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_live_eval.py`, `player_eval/test_player_eval_missed_tactics.py` | — | 10 |
| `engine.EngineError` | `player_eval/engine_pass.py`, `player_eval/missed_tactics/generate.py`, `player_eval/missed_tactics/lines.py` | `player_eval/test_player_eval_engine.py` | — | 10 |
| `engine.EngineTerminatedError` | `engines/maia.py`, `engines/process.py`, `player_eval/engine_pass.py`, `player_eval/missed_tactics/generate.py` | `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_live_eval.py`, `player_eval/test_player_eval_missed_tactics.py` | — | 10 |
| `engine.INFO_PV` | `engines/stockfish.py` | — | — | 10 |
| `engine.INFO_SCORE` | `engines/stockfish.py` | — | — | 10 |
| `engine.InfoDict` | `engines/maia.py`, `engines/stockfish.py` | — | — | 10 |
| `engine.Limit` | 4 files | 8 files | 5 files | 10, 11 (spikes) |
| `engine.Mate` | — | `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py` | — | 10 |
| `engine.Mate()` | — | `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py` | — | 10 |
| `engine.Mate.mate` | `engines/stockfish.py` | — | — | 10 |
| `engine.Mate.score` | `player_eval/engine_pass.py`, `player_eval/missed_tactics/lines.py` | `player_eval/test_player_eval_live_eval.py`, `player_eval/test_player_eval_missed_tactics.py` | — | 10 |
| `engine.Option` | `engines/maia.py`, `engines/process.py` | — | — | 10 |
| `engine.PovScore` | — | `analysis/test_engine.py`, `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py`, `player_eval/test_player_eval_report_job.py`, `ui/test_analysis_page.py`, `ui/test_player_eval_new_report.py`, `ui/test_player_eval_page.py` | `endgame_pool/label.py` | 10 |
| `engine.PovScore()` | — | `analysis/test_engine.py`, `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py`, `player_eval/test_player_eval_report_job.py`, `ui/test_analysis_page.py`, `ui/test_player_eval_new_report.py`, `ui/test_player_eval_page.py` | — | 10 |
| `engine.PovScore.pov` | `analysis/engine.py` | — | — | 10 |
| `engine.PovScore.white` | — | `player_eval/test_player_eval_live_eval.py` | — | 10 |
| `engine.Protocol.analyse` | `engines/stockfish.py` | — | — | 10 |
| `engine.Protocol.connection_made` | `engines/process.py` | — | — | 10 |
| `engine.Score` | — | `player_eval/test_player_eval_engine.py`, `player_eval/test_player_eval_missed_tactics.py` | — | 10 |
| `engine.SimpleAnalysisResult.stop` | `analysis/engine.py` | — | — | 10 |
| `engine.SimpleEngine` | `engines/process.py` | `conftest.py`, `engines/test_process_environment.py` | `endgame_pool/label.py`, `spikes/endgames/judge_noise.py`, `spikes/endgames/session_cost.py`, `spikes/endgames/sf_classify.py`, `spikes/endgames/sim.py` | 10, 11 (spikes) |
| `engine.SimpleEngine.analyse` | `player_eval/engine_pass.py` | — | — | 10 |
| `engine.SimpleEngine.analysis` | `analysis/engine.py` | — | — | 10 |
| `engine.SimpleEngine.close` | `engines/process.py` | — | — | 10 |
| `engine.SimpleEngine.configure` | `analysis/engine.py`, `player_eval/engine_pass.py` | — | — | 10 |
| `engine.SimpleEngine.id` | `analysis/engine.py`, `engines/process.py`, `player_eval/engine_pass.py` | — | — | 10 |
| `engine.SimpleEngine.options` | `engines/process.py` | — | — | 10 |
| `engine.SimpleEngine.popen` | `engines/process.py` | `conftest.py` | — | 10 |
| `engine.SimpleEngine.popen_uci` | — | — | `endgame_pool/label.py`, `spikes/endgames/judge_noise.py`, `spikes/endgames/session_cost.py`, `spikes/endgames/sf_classify.py`, `spikes/endgames/sim.py` | 10, 11 (spikes) |
| `engine.SimpleEngine.quit` | `analysis/engine.py`, `player_eval/engine_pass.py` | — | — | 10 |
| `engine.UciProtocol` | `engines/maia.py`, `engines/process.py`, `engines/stockfish.py` | `engines/test_process_environment.py` | — | 10 |
| `engine.UciProtocol()` | — | `engines/test_process_environment.py` | — | 10 |
| `engine.UciProtocol.analysis` | `engines/maia.py` | — | — | 10 |

#### chess.syzygy

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `syzygy.Tablebase` | `tablebase/service.py` | — | — | 08 |
| `syzygy.Tablebase()` | `tablebase/service.py` | — | — | 08 |
| `syzygy.Tablebase.add_directory` | `tablebase/service.py` | — | — | 08 |
| `syzygy.Tablebase.close` | `tablebase/service.py` | — | — | 08 |
| `syzygy.Tablebase.probe_dtz` | `tablebase/service.py` | — | — | 08 |
| `syzygy.Tablebase.probe_wdl` | `tablebase/service.py` | — | — | 08 |
| `syzygy.all_dependencies` | `tablebase/service.py` | — | — | 08 |
| `syzygy.calc_key` | `tablebase/service.py` | — | — | 08 |
| `syzygy.is_tablename` | `tablebase/service.py` | — | — | 08 |

#### chess.svg

| API | src | tests | scripts | Cards |
|---|---|---|---|---|
| `svg.Arrow` | `analysis/tree.py` | — | — | 09 |
| `svg.Arrow()` | `analysis/tree.py` | — | — | 09 |

### A.2 Files → cards

Every file that imports python-chess, with the card that migrates it and what it uses (same
sources as §A.1). A second card in brackets finishes the file: e.g. `07b (10: engine)` = its
public types in 07b, the python-chess left inside it in 10 (§9.3). Card 07b was split after this
table was taken (§4.1): card 07c set the rows of `player_eval/*`, `ui/player_eval/*` and their
tests to 07c (none is left for 09 in `adapters/lichess.py`, `live_eval.py` and
`test_player_eval_network.py`), and the player-evaluation APIs §A.1 lists under 07b are 07c's
too. `engines/test_maia.py`
and `engines/test_stockfish.py` (10) changed in 07b too, mechanically: they hand native boards to
`go` and `evaluate`, whose types turned native there.

#### src/chess_trainer/ (71 files)

| File | Card | python-chess it uses |
|---|---|---|
| `analysis/eco.py` | 06b | Board, Board.copy, Board.epd, Board.push, Move |
| `analysis/engine.py` | 09 (10: engine) | Board, Board.copy, Board.legal_moves, LegalMoveGenerator.count, Move, Move.from_uci, WHITE, engine.Cp.score, engine.PovScore.pov, engine.SimpleAnalysisResult.stop, engine.SimpleEngine.analysis, engine.SimpleEngine.configure, engine.SimpleEngine.id, engine.S… |
| `analysis/files.py` | 09 | Board, Board(), Board.status, Color, STATUS_VALID, WHITE, pgn.Game, pgn.Game(), pgn.Game.setup, pgn.read_game, pgn.read_headers |
| `analysis/sources.py` | 09 | Board, Board(), Board.copy, Color, Move, pgn.Game, pgn.Game(), pgn.Game.setup, pgn.GameNode, pgn.GameNode.add_variation, pgn.GameNode.mainline, pgn.GameNode.set_clock |
| `analysis/tree.py` | 09 | Board, Board.is_legal, Board.push, Color, Move, Move.uci, Square, WHITE, pgn.ChildNode, pgn.ChildNode.board, pgn.Game, pgn.Game(), pgn.Game.accept, pgn.Game.board, pgn.GameNode, pgn.GameNode.add_variation, pgn.GameNode.arrows, pgn.GameNode.promote_to_main, … |
| `app.py` | 07a | Color |
| `endgames/attempt.py` | 07b | BaseBoard.piece_type_at, Board, Board.copy, Board.is_capture, Board.is_legal, Board.pop, Board.push, Color, Move, Move.uci, PAWN |
| `endgames/judge.py` | 07b | Board, Board.copy, Board.is_checkmate, Board.is_insufficient_material, Board.is_repetition, Board.is_stalemate, Board.push, Color, Move, popcount |
| `endgames/opponent.py` | 07b | Board, Color, Move, Move.uci |
| `endgames/pool.py` | 07b | BLACK, Board, Board.copy, Board.fen, Board.is_game_over, Board.mirror, Board.transform, Color, WHITE, flip_horizontal |
| `endgames/turn.py` | 07b | Board, Board.copy, Color |
| `engines/maia.py` | 07b (10: engine) | Board, engine.AnalysisResult.wait, engine.BestMove, engine.EngineTerminatedError, engine.InfoDict, engine.Limit, engine.Option, engine.UciProtocol, engine.UciProtocol.analysis |
| `engines/process.py` | 10 | engine.EngineTerminatedError, engine.Option, engine.Protocol.connection_made, engine.SimpleEngine, engine.SimpleEngine.close, engine.SimpleEngine.id, engine.SimpleEngine.options, engine.SimpleEngine.popen, engine.UciProtocol |
| `engines/stockfish.py` | 07b (10: engine) | Board, engine.Cp.mate, engine.Cp.score, engine.INFO_PV, engine.INFO_SCORE, engine.InfoDict, engine.Limit, engine.Mate.mate, engine.Protocol.analyse, engine.UciProtocol |
| `engines/types.py` | 07b | Board, Move |
| `openings/about.py` | 06b | BLACK, BaseBoard.board_fen, Board, Board(), Color, Move, WHITE |
| `openings/catalog.py` | 06b | Color |
| `openings/folders.py` | 06b | Board.epd, Board.push, Color, Move |
| `openings/library.py` | 06b | BLACK, Board, Board(), Board.fen, Color, WHITE |
| `openings/line_groups.py` | 06b | Board, Board.copy, Board.epd, Board.push, Board.variation_san, Move |
| `openings/repertoire_practice.py` | 06b | Board, Board.copy, Board.epd, Board.fen, Board.is_legal, Board.push, Color, Move, Move.uci |
| `openings/training.py` | 06b | BaseBoard.board_fen, Board, Board(), Board.copy, Board.generate_legal_moves, Board.legal_moves, Board.pop, Board.push, Board.variation_san, Move |
| `pieceset/folder.py` | 07a | Piece, Piece.symbol, WHITE |
| `player_eval/adapters/chesscom.py` | 07c (09: parsing) | STARTING_FEN, pgn.GameNode.clock, pgn.GameNode.mainline, pgn.read_game |
| `player_eval/adapters/lichess.py` | 07c | Board, Board(), Board.is_insufficient_material, Board.is_repetition, Board.push_san, STARTING_FEN |
| `player_eval/book.py` | 07c | Board, Board(), Board.epd, Board.push, Color, Move |
| `player_eval/cache/game_store.py` | 07c | Board, Board(), Board.push |
| `player_eval/engine_pass.py` | 07c (10: engine) | Board, Board(), Board.copy, Board.pop, Board.push, Move.uci, WHITE, engine.Cp.score, engine.EngineError, engine.EngineTerminatedError, engine.Limit, engine.Mate.score, engine.SimpleEngine.analyse, engine.SimpleEngine.configure, engine.SimpleEngine.id, engin… |
| `player_eval/live_eval.py` | 07c | Board, Board(), Board.copy, Board.is_checkmate, Board.is_insufficient_material, Board.is_stalemate, Board.push, WHITE |
| `player_eval/missed_tactics/candidates.py` | 07c | Board, Board(), Board.copy, Board.epd, Board.push, Color, Move, Move.uci, WHITE |
| `player_eval/missed_tactics/generate.py` | 07c (10: engine) | engine.EngineError, engine.EngineTerminatedError |
| `player_eval/missed_tactics/lines.py` | 07c (10: engine) | BaseBoard.pieces, Board, Board.copy, Board.is_capture, Board.is_checkmate, Board.is_game_over, Board.is_insufficient_material, Board.is_repetition, Board.is_stalemate, Board.legal_moves, Board.push, Color, KING, LegalMoveGenerator.count, Move, engine.Cp.sco… |
| `player_eval/models.py` | 07c | BLACK, Color, Move, WHITE |
| `player_eval/move_review.py` | 07c | BB_SQUARES, BISHOP, BLACK, BaseBoard.piece_type_at, BaseBoard.pieces, Board, Board(), Board.copy, Board.generate_legal_captures, Board.generate_legal_ep, Board.generate_legal_moves, Board.is_checkmate, Board.is_en_passant, Board.legal_moves, Board.pop, Boar… |
| `player_eval/positions.py` | 07c | Board, Board.epd, WHITE |
| `player_eval/stats/engine_sections.py` | 07c | PIECE_TYPES, piece_name |
| `player_eval/stats/forks.py` | 07c | BaseBoard.attacks, BaseBoard.piece_at, Board, Board.pop, Board.push, Move, PieceType, scan_forward |
| `player_eval/stats/skewers.py` | 07c | BISHOP, BaseBoard.piece_at, Board, Board.pop, Board.push, KING, KNIGHT, Move, PAWN, PieceType, QUEEN, ROOK, Square, square, square_file, square_rank |
| `player_eval/stats/stats.py` | 07c | WHITE |
| `player_eval/stats/tactics.py` | 07c | Board, Board(), Board.is_legal, Board.push, Move, Move.from_uci, PieceType, piece_name |
| `setbuild/curate.py` | 06b | Board.generate_legal_moves, Board.is_checkmate, Board.legal_moves, Board.pop, Board.push, Move, Move.uci |
| `setbuild/endgame_mix.py` | 06b | BISHOP, BaseBoard.pieces, Board, Board(), Board.push_uci, COLORS, KNIGHT, QUEEN, ROOK, piece_symbol |
| `setbuild/lichess.py` | 06b | Board, Board(), Board.fen, Board.parse_uci, Board.push |
| `setbuild/pgn.py` | 06b (09: reading) | BLACK, Board, Color, WHITE, pgn.Game, pgn.Game.board, pgn.GameNode.mainline_moves, pgn.read_game |
| `setbuild/retro.py` | 06b | BISHOP, BaseBoard.attacks_mask, BaseBoard.piece_at, Board, Board.copy, Board.fen, Board.is_check, Board.is_legal, Board.is_valid, Board.push, Board.remove_piece_at, Board.set_piece_at, KING, KNIGHT, Move, PAWN, Piece, QUEEN, ROOK, Square, SquareSet, SquareS… |
| `setfile/model.py` | 06b | Board, Board.copy, Board.push, Color, Move |
| `setfile/moves.py` | 06b | Board, Board.fen, Board.generate_legal_moves, Board.legal_moves, Move, Move.uci |
| `setfile/position.py` | 06b | A1, A8, BB_EMPTY, BB_SQUARES, BLACK, BaseBoard.piece_map, BaseBoard.pieces_mask, Board, Board(), Board.clean_castling_rights, Board.copy, Board.fen, Board.has_pseudo_legal_en_passant, Board.is_valid, Board.set_piece_at, Board.status, H1, H8, PAWN, Piece, Sq… |
| `solving/navigation.py` | 06b | Board, Board.copy, Board.push, Move |
| `solving/premove.py` | 06b | BB_DIAG_ATTACKS, BB_EMPTY, BB_FILE_ATTACKS, BB_KING_ATTACKS, BB_KNIGHT_ATTACKS, BB_PAWN_ATTACKS, BB_RANK_1, BB_RANK_8, BB_RANK_ATTACKS, BB_SQUARES, BISHOP, BaseBoard.piece_at, Bitboard, Board, Board.has_kingside_castling_rights, Board.has_queenside_castling… |
| `solving/review.py` | 06b | Move, Move.uci |
| `solving/solver.py` | 06b | Board, Board.copy, Board.fen, Board.is_legal, Board.push, Color, Move, Move.uci, Square |
| `storage/events.py` | 06b | InvalidMoveError, Move, Move.from_uci, Move.uci |
| `storage/set_cache.py` | 06b | BLACK, Board, Board.empty, KING, Move, PAWN, WHITE |
| `tablebase/service.py` | 07b (08: probing) | Board, Board.copy, Board.generate_legal_moves, Board.is_check, Board.is_insufficient_material, Board.is_valid, Board.legal_moves, Board.pop, Board.push, Move, syzygy.Tablebase, syzygy.Tablebase(), syzygy.Tablebase.add_directory, syzygy.Tablebase.close, syzy… |
| `ui/analysis/engine_box.py` | 09 | Board, Board.copy, Board.is_legal, Board.push, Board.san, Move, WHITE |
| `ui/analysis/move_text.py` | 09 | WHITE, pgn.ChildNode, pgn.ChildNode.board, pgn.ChildNode.san, pgn.Game, pgn.Game.board, pgn.GameNode |
| `ui/analysis/page.py` | 09 | Board, Board.fen, Board.is_checkmate, Board.is_insufficient_material, Board.is_stalemate, COLORS, Color, Move, WHITE, pgn.Game, pgn.Game(), pgn.Game.board |
| `ui/annotations.py` | 07a | BB_KNIGHT_ATTACKS, BB_SQUARES, Square, square, square_file, square_rank |
| `ui/board.py` | 07a | BISHOP, BaseBoard.color_at, BaseBoard.king, BaseBoard.piece_at, BaseBoard.piece_map, Board, Board(), Board.copy, Board.fen, Board.generate_legal_moves, Board.is_capture, Board.is_castling, Board.is_check, Board.is_kingside_castling, Board.is_legal, Board.le… |
| `ui/endgame_session_view.py` | 07b | BLACK, Board.peek, Move, WHITE |
| `ui/mini_board.py` | 07a | BaseBoard.board_fen, BaseBoard.piece_at, Board, Color, SQUARES, WHITE, square_file, square_rank |
| `ui/opening_library.py` | 07a | BLACK, Color, WHITE |
| `ui/opening_view.py` | 07a | BLACK, Color, WHITE |
| `ui/pieces.py` | 07a | Piece |
| `ui/player_eval/eval_widgets.py` | 07c | Color, WHITE |
| `ui/player_eval/game_view.py` | 07c | BLACK, Board, Board(), Board.push, Board.san, Color, Move, Move.from_uci, Move.uci, Square, WHITE |
| `ui/set_info_dialog.py` | 07a | WHITE |
| `ui/settings_dialog.py` | 07a | Board, Board(), Board.push, Board.push_uci, Move, Move.from_uci, WHITE |
| `ui/solving_view.py` | 07a | BLACK, Board.san, Move, WHITE |
| `ui/sound.py` | 07a | Board, Board.is_capture, Move |

#### tests/ (81 files)

| File | Card | python-chess it uses |
|---|---|---|
| `analysis/test_eco_and_sources.py` | 06b, 09 (sources) | BLACK, Board, Board(), Board.fen, Move, Move.from_uci, Move.uci, WHITE, pgn.GameNode.clock, pgn.GameNode.mainline, pgn.GameNode.mainline_moves |
| `analysis/test_engine.py` | 09 | Board, Board(), Board.copy, Board.generate_legal_moves, Board.legal_moves, Board.peek, Board.push_uci, Move, Move.from_uci, Move.uci, engine.Cp, engine.Cp(), engine.Limit, engine.PovScore, engine.PovScore(), pgn.read_game |
| `analysis/test_files.py` | 09 | BLACK, Board.fen, Move, Move.from_uci, Move.uci, WHITE, pgn.Game.board, pgn.GameNode.mainline_moves |
| `analysis/test_tree.py` | 09 | BLACK, D4, E2, E4, Move, Move.from_uci, pgn.read_game |
| `conftest.py` | 06b (10: engine fixtures) | Board, Board(), Move, Move.from_uci, STARTING_FEN, engine.SimpleEngine, engine.SimpleEngine.popen |
| `endgame/test_attempt.py` | 07b | BLACK, BaseBoard.piece_type_at, Board, Board(), Board.copy, Board.epd, Board.fen, Board.generate_legal_moves, Board.is_capture, Board.legal_moves, Board.peek, Board.pop, Board.push, Color, LegalMoveGenerator.count, Move, Move.from_uci, Move.uci, PAWN, WHITE |
| `endgame/test_judge.py` | 07b | BLACK, Board, Board(), Board.epd, Board.is_legal, Board.push, Move, Move.from_uci, WHITE |
| `endgame/test_opponent.py` | 07b | Board, Board(), Board.epd, Board.peek, Move, Move.from_uci, WHITE |
| `endgame/test_pool.py` | 07b | BLACK, Board, Board(), Board.fen, Board.is_valid, D3, D6, E3, WHITE |
| `endgame/test_pool_pipeline.py` | 07b | Board, Board(), Board.fen, Board.is_check, WHITE |
| `endgame/test_sim.py` | 07b | Board, Board(), Board.fen, Board.generate_legal_moves, Board.legal_moves, Move.uci, WHITE |
| `endgame/test_turn.py` | 07b | BLACK, Board, Board(), Board.copy, Board.epd, Board.fen, Board.generate_legal_moves, Board.legal_moves, Board.push, Move, Move.from_uci, Move.uci, WHITE |
| `engines/fake_uci.py` | 10 | Board |
| `engines/fakes.py` | 07b (10) | Board, Board.epd, Board.fen, Board.generate_legal_moves, Board.legal_moves, Move, Move.from_uci, Move.uci |
| `engines/test_fakes.py` | 07b (10) | BaseBoard.piece_map, Board, Board(), Board.copy, Board.epd, Board.fen, Board.legal_moves, Board.push_uci, LegalMoveGenerator.count, Move, Move.from_uci, Move.uci |
| `engines/test_maia.py` | 10 | Board, Board(), Board.generate_legal_moves, Board.legal_moves, Move, Move.uci |
| `engines/test_process_environment.py` | 10 | engine.SimpleEngine, engine.UciProtocol, engine.UciProtocol() |
| `engines/test_stockfish.py` | 10 | Board, Board(), Board.push_uci, Move, Move.from_uci |
| `openings/test_catalog.py` | 06b | BLACK, Color, WHITE |
| `openings/test_folders.py` | 06b | Board, Board(), Board.epd, Board.push, Move, Move.from_uci, WHITE |
| `openings/test_line_groups.py` | 06b | Board, Board(), Board.push_san, STARTING_FEN |
| `openings/test_opening_about.py` | 06b | BLACK, Board, Board(), Board.push, Board.push_san, STARTING_FEN |
| `openings/test_openings.py` | 06b | BLACK, BaseBoard.board_fen, Board, Board(), Move, Move.from_uci, STARTING_FEN, WHITE |
| `openings/test_repertoire_practice.py` | 06b | BLACK, Board, Board(), Board.fen, Board.push, Color, E2, Move, Move.from_uci, Move.uci, STARTING_FEN, WHITE |
| `openings/test_training.py` | 06b | Board, Board(), Move, Move.from_uci |
| `pieceset/test_pieceset.py` | 07a | BLACK, KING, KNIGHT, Piece, QUEEN, WHITE |
| `player_eval/test_player_eval_book.py` | 07c | BLACK, Board, Board(), Board.epd, Board.push, Board.push_san, Move, Move.from_uci, WHITE |
| `player_eval/test_player_eval_engine.py` | 07c (10) | Board, Board(), Board.copy, Board.epd, Board.generate_legal_moves, Board.is_game_over, Board.is_legal, Board.legal_moves, Board.pop, Board.push, Board.push_uci, Move, Move.from_uci, Move.uci, WHITE, engine.Cp, engine.Cp(), engine.Cp.score, engine.EngineErro… |
| `player_eval/test_player_eval_game_store.py` | 07c | Board, Board(), Board.generate_legal_moves, Board.is_game_over, Board.legal_moves, Board.push, Move, Move.from_uci, Move.uci |
| `player_eval/test_player_eval_live_eval.py` | 07c (10) | Board, Board(), Board.push_uci, Move.uci, engine.Cp.score, engine.EngineTerminatedError, engine.Limit, engine.Mate.score, engine.PovScore.white |
| `player_eval/test_player_eval_missed_tactics.py` | 07c (10) | BLACK, Board, Board(), Board.copy, Board.epd, Board.generate_legal_moves, Board.is_capture, Board.is_legal, Board.legal_moves, Board.push, Board.push_uci, Color, LegalMoveGenerator.count, Move, Move.from_uci, Move.null, Move.uci, STARTING_FEN, WHITE, engine… |
| `player_eval/test_player_eval_models.py` | 07c | Move, Move.from_uci, WHITE |
| `player_eval/test_player_eval_move_review.py` | 07c | BLACK, Board, Board(), Board.parse_san, Board.push_san, D5, E4, E5, Move, WHITE |
| `player_eval/test_player_eval_network.py` | 07c | Move, Move.from_uci |
| `player_eval/test_player_eval_report_job.py` | 07c (10) | Board, Board.generate_legal_moves, Board.legal_moves, Move, Move.from_uci, Move.uci, engine.Cp, engine.Cp(), engine.Limit, engine.PovScore, engine.PovScore() |
| `player_eval/test_player_eval_stats.py` | 07c | Move, Move.from_uci |
| `savefile/test_export_restore.py` | 06b | Board, Board(), Move, Move.from_uci |
| `savefile/test_merge.py` | 06b | Board, Board(), Move, Move.from_uci |
| `savefile/test_transfer.py` | 06b | Board, Board(), Move, Move.from_uci |
| `savefile/test_trip_rehearsal.py` | 06b | Board, Board(), Move, Move.from_uci |
| `setbuild/test_assemble.py` | 06b | Board, Board(), Move, Move.from_uci |
| `setbuild/test_curate.py` | 06b | B1, Board, Board(), Board.fen, Board.set_piece_at, E2, KING, Move, Move.from_uci, Piece, ROOK, Square, WHITE, square |
| `setbuild/test_endgame_mix.py` | 06b | Board, Board(), Board.fen, Board.set_piece_at, E4, F6, KING, Piece, Piece.from_symbol, Square, WHITE, parse_square, square |
| `setbuild/test_lichess.py` | 06b | BLACK, Move, Move.from_uci, Move.uci, ROOK, STARTING_FEN, WHITE |
| `setbuild/test_pgn.py` | 06b (09) | BLACK, Board.fen, KNIGHT, Move, Move.from_uci, Move.uci, WHITE, pgn.read_game |
| `setbuild/test_retro.py` | 06b | BaseBoard.piece_type_at, Board, Board(), Board.copy, Board.gives_check, Board.is_capture, Board.is_castling, Board.is_check, Board.is_legal, Board.is_valid, Board.push, KNIGHT, Move, Move.from_uci |
| `setfile/test_codec.py` | 06b | BLACK, Board, Board(), Board.copy, Board.fen, Board.is_castling, Board.is_en_passant, Board.push, KNIGHT, Move, Move.from_uci, Move.null, QUEEN, ROOK, STARTING_FEN, WHITE |
| `setfile/test_moves.py` | 06b | A7, BLACK, Board, Board(), Board.is_en_passant, Move, Move.from_uci, Move.null, Move.uci, STARTING_FEN |
| `setfile/test_position.py` | 06b | A6, BB_A1, BB_H1, Board, Board(), Board.clean_castling_rights, Board.fen, Board.push_uci, C6, D3, D6, E3, F6, G6, STARTING_FEN, popcount |
| `solving/test_free_play.py` | 06b | Board, Board(), Move, Move.from_uci |
| `solving/test_navigation.py` | 06b | Board, Board(), Board.fen, Board.push, Move, Move.from_uci |
| `solving/test_premove.py` | 06b | A1, A7, BLACK, Board, Board(), Board.generate_legal_moves, Board.legal_moves, Board.pop, Board.push, E1, E2, E3, E4, E8, G7, Move.uci, Square, SquareSet, SquareSet(), WHITE, scan_forward, square, square_name |
| `solving/test_review.py` | 06b | Move, Move.from_uci |
| `solving/test_solver.py` | 06b | BLACK, Board.fen, Board.peek, D7, Move, Move.from_uci, STARTING_FEN |
| `solving/test_trainer.py` | 06b | Board.fen, Move, Move.from_uci, STARTING_FEN, WHITE |
| `stats/test_report.py` | 06b | Board, Board(), Move, Move.from_uci |
| `storage/test_events.py` | 06b | Board, Board(), Move, Move.from_uci, Move.null |
| `storage/test_library.py` | 06b | Board, Board(), Move, Move.from_uci |
| `storage/test_set_cache.py` | 06b | A8, B7, Board, Board(), Board.fen, E3, G7, G8, KING, KNIGHT, Move, Move.from_uci, STARTING_FEN |
| `storage/test_set_info.py` | 06b | Board, Board(), Move, Move.from_uci, STARTING_FEN |
| `tablebase/test_tablebase_service.py` | 07b (08) | Board, Board(), Board.copy, Board.fen, Board.generate_legal_moves, Board.has_legal_en_passant, Board.legal_moves, Board.push, LegalMoveGenerator.count, Move, Move.from_uci |
| `tablebase/test_tablebase_support.py` | 07b (08) | Board, Board() |
| `test_about.py` | 11 | Board, Board(), Move, Move.from_uci, __version__ |
| `test_app.py` | 07a | BLACK, Board, Board(), Board.peek, Board.push_san, Board.push_uci, D7, Move, Move.from_uci, Move.uci, Square, WHITE |
| `test_hard_endgames_set.py` | 06b | Board, Board.epd |
| `ui/test_analysis_page.py` | 09 | A2, A3, BLACK, Board, Board(), Board.copy, Board.epd, Board.generate_legal_moves, Board.legal_moves, Board.push, Board.san, F3, G1, Move, Move.from_uci, Move.uci, STARTING_FEN, WHITE, engine.Cp, engine.Cp(), engine.Limit, engine.PovScore, engine.PovScore(),… |
| `ui/test_annotations.py` | 07a | B1, B5, D1, D2, D5, E2, E4, F1, F3, G1, G3 |
| `ui/test_board.py` | 07a | A1, A2, A4, A5, A6, A7, A8, B5, B8, BISHOP, BLACK, Board, Board(), Board.copy, Board.fen, Board.peek, Board.push, Board.push_uci, C1, C4, COLORS, Color, D1, D2, D3, D4, D5, E1, E2, E4, E5, E6, E7, F1, F3, F5, F6, F7, G1, G7, G8, H1, H3, H8, KNIGHT, Move, Mo… |
| `ui/test_data_tab.py` | 06b | Board, Board(), Move, Move.from_uci |
| `ui/test_endgame_session_view.py` | 07b | Board, Board(), Board.fen, Board.generate_legal_moves, Board.legal_moves, Move, Move.from_uci, Move.uci, Square, WHITE |
| `ui/test_home_view.py` | 06b | Board, Board(), Move, Move.from_uci |
| `ui/test_opening_view.py` | 07a | BLACK, Board, Board(), Board.push, Move, Move.from_uci, WHITE |
| `ui/test_player_eval_new_report.py` | 07c (10) | Board, Board.generate_legal_moves, Board.legal_moves, Move, Move.from_uci, Move.uci, engine.Cp, engine.Cp(), engine.Limit, engine.PovScore, engine.PovScore() |
| `ui/test_player_eval_page.py` | 07c | BLACK, Board, Board(), Board.fen, Board.generate_legal_moves, Board.legal_moves, Board.parse_san, Board.push, Board.push_san, Board.san_and_push, C4, C6, C7, F1, Move, STARTING_FEN, Square, WHITE, engine.Cp, engine.Cp(), engine.Limit, engine.PovScore, engin… |
| `ui/test_player_eval_puzzles_dialog.py` | 07c | Board, Board(), Move, Move.from_uci |
| `ui/test_player_eval_reports.py` | 07c | Move, Move.from_uci |
| `ui/test_set_info_dialog.py` | 07a | BLACK, STARTING_FEN, WHITE |
| `ui/test_solving_view.py` | 07a | BLACK, BaseBoard.piece_at, Board.fen, Board.peek, D5, D7, D8, E5, E7, Move, Move.from_uci, Move.uci, PAWN, Piece, STARTING_FEN, Square, WHITE, pgn.GameNode.mainline_moves |
| `ui/test_sound.py` | 07a | Board, Board(), Move, Move.from_uci |
| `ui/test_stats_view.py` | 06b | Board, Board(), Move, Move.from_uci |
| `ui/test_theme.py` | 07a | COLORS, KNIGHT, PIECE_TYPES, Piece, WHITE |

#### scripts/ (24 files)

| File | Card | python-chess it uses |
|---|---|---|
| `board_demo.py` | 07a | Board, Move, WHITE |
| `build_default_set.py` | 06b | Board, Board.epd, Move.uci |
| `build_eco.py` | 09 | Board.epd, pgn.read_game |
| `build_hard_endgames_set.py` | 06b | Board, Board.epd, Move.uci |
| `endgame_pool/candidates.py` | 06b | Board |
| `endgame_pool/engine_phase.py` | 06b | Board, Board() |
| `endgame_pool/label.py` | 10 | Board, Color, engine.ConfigValue, engine.Limit, engine.PovScore, engine.SimpleEngine, engine.SimpleEngine.popen_uci |
| `endgame_pool/maia_worker.py` | 10 | Board, Move.uci, WHITE |
| `endgame_pool/pgn.py` | 06b (09: native parser) | Board, Board(), Board.fen, Board.is_capture, Board.is_check, Board.parse_san, Board.push, Move, popcount |
| `endgame_pool/sim.py` | 07b | Board, Board.copy, Board.fen, Board.push, Color, Move, Move.from_uci |
| `rated_endgame_demo.py` | 07b | Board, Board.is_legal, Board.parse_san, Board.san, Move, Move.from_uci, Move.uci, WHITE |
| `spikes/endgames/calibrate.py` | 11 (delete) | Board |
| `spikes/endgames/fixedcal.py` | 11 (delete) | Board |
| `spikes/endgames/flat.py` | 11 (delete) | Board, Board.copy, Board.fen, Board.push, Move, WHITE |
| `spikes/endgames/gapcal.py` | 11 (delete) | Board |
| `spikes/endgames/judge_noise.py` | 11 (delete) | Board, Board.copy, Board.fen, Board.is_game_over, Board.push, WHITE, engine.Limit, engine.SimpleEngine, engine.SimpleEngine.popen_uci |
| `spikes/endgames/maia_lib.py` | 11 (delete) | Board, Move, Move.uci, WHITE |
| `spikes/endgames/mine.py` | 11 (delete) | Board, Board.fen, Board.is_capture, Board.is_check, Board.parse_san, Board.push, Move, WHITE, popcount |
| `spikes/endgames/models_cmp.py` | 11 (delete) | Board |
| `spikes/endgames/session_cost.py` | 11 (delete) | Board, Board.copy, Board.is_game_over, Board.push, engine.Limit, engine.SimpleEngine, engine.SimpleEngine.popen_uci |
| `spikes/endgames/sf_classify.py` | 11 (delete) | Board, Move.uci, engine.Limit, engine.SimpleEngine, engine.SimpleEngine.popen_uci |
| `spikes/endgames/sim.py` | 11 (delete) | Board, Board.copy, Board.fen, Board.is_game_over, Board.push, Move, engine.Limit, engine.SimpleEngine, engine.SimpleEngine.popen_uci |
| `spikes/endgames/sim2.py` | 11 (delete) | Board, Board.copy, Board.fen, Board.push, Move, popcount |
| `spikes/endgames/sweep.py` | 11 (delete) | Board |


### A.3 Type-flow command

The hubs of §9.1 come from this walk: every public function, class and module-level annotation
in `src/` whose text names a python-chess type, and every `from chess_trainer… import` (in src,
tests and scripts) of such a name.

```bash
.venv/bin/python - <<'PY'
import ast, pathlib
from collections import defaultdict
T = ("chess.Board", "chess.Move", "chess.pgn", "chess.Piece", "chess.engine", "chess.SquareSet",
     "chess.Square", "chess.Color", "chess.PieceType", "chess.Bitboard", "chess.syzygy")
src = pathlib.Path("src")
def name(p): return ".".join(p.relative_to(src).with_suffix("").parts).removesuffix(".__init__")
exp = defaultdict(set)
for p in src.rglob("*.py"):
    for n in ast.parse(p.read_text(encoding="utf-8")).body:
        label = (n.name if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                 else ast.unparse(n.target) if isinstance(n, ast.AnnAssign) else None)
        if label and not label.startswith("_") and any(t in ast.unparse(n) for t in T):
            exp[name(p)].add(label)
for tree in ("src", "tests", "scripts"):
    for p in sorted(pathlib.Path(tree).rglob("*.py")):
        if "spikes" in p.parts: continue
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("chess_trainer"):
                hit = sorted({a.name for a in n.names for m, api in exp.items()
                              if (m == n.module or m.startswith(n.module + ".")) and a.name in api})
                if hit: print(p, "->", n.module, hit)
PY
```

## B. Benchmark scripts

Kept here, not in the repo (card 01 adds no code). Save each outside the repo and run it from
the repo root with the dev venv.

### B.1 `bench.py` (§10.2–§10.4)

```python
"""Card 01 baselines (native DESIGN §10). Save as bench.py outside the repo; run from the repo root:
    .venv/bin/python bench.py decode|pgn|games
"""

import gc
import logging
import io
import json
import statistics
import sys
import time
from collections.abc import Callable
from importlib import resources
from pathlib import Path


def median_s(action: Callable[[], object], runs: int = 7) -> tuple[float, float, float]:
    times = []
    for _ in range(runs):
        gc.collect()
        start = time.perf_counter()
        action()
        times.append(time.perf_counter() - start)
    return statistics.median(times), min(times), max(times)


def show(label: str, result: tuple[float, float, float], extra: str = "") -> None:
    med, lo, hi = result
    print(f"{label:<44} median {med * 1000:9.1f} ms  (min {lo * 1000:.1f}, max {hi * 1000:.1f}) {extra}")


def decode() -> None:
    from chess_trainer import setfile

    files = [("sets", "default.wpset"), ("sets", "hard_endgames.wpset")]
    files += sorted(
        ("openings", p.name)
        for p in resources.files("chess_trainer.resources.openings").iterdir()
        if p.name.endswith(".wpset")
    )
    blobs = {name: resources.files(f"chess_trainer.resources.{d}").joinpath(name).read_bytes() for d, name in files}
    total = 0
    for name, data in blobs.items():
        pset = setfile.loads(data)  # no DecodedSetCache: every move replayed
        n = len(pset.puzzles)
        total += n
        show(f"decode {name} ({n} puzzles)", median_s(lambda d=data: setfile.loads(d)))
    show(f"decode all bundled ({total} puzzles)", median_s(lambda: [setfile.loads(d) for d in blobs.values()]))
    payloads = {n: setfile.decompress(d) for n, d in blobs.items()}
    show("  of which zstd decompress (all)", median_s(lambda: [setfile.decompress(d) for d in blobs.values()]))
    show("decode_payload all (no zstd)", median_s(lambda: [setfile.decode_payload(p) for p in payloads.values()]))


def pgn() -> None:
    import chess.pgn

    from chess_trainer.analysis.files import list_games, load_game
    from chess_trainer.analysis.tree import AnalysisTree
    from chess_trainer.setbuild.pgn import read_pgn

    openings = sorted(Path("scripts/openings").glob("*.pgn"))
    text = "\n\n".join(p.read_text(encoding="utf-8") for p in openings)
    games = text.count("[Event ")

    def setbuild() -> int:
        return sum(1 for _ in read_pgn(io.StringIO(text), "bench", "bench"))

    show(f"setbuild.read_pgn, openings PGN ({games} games)", median_s(setbuild))

    pool = Path("tests/data/endgame_pool/games.pgn").read_text(encoding="utf-8")

    def analysis_load(src: str) -> int:
        heads = list_games(src)
        for head in heads:
            loaded = load_game(src, head.offset)
            AnalysisTree(loaded.game)
        return len(heads)

    show(f"analysis list+load+tree, openings ({games} games)", median_s(lambda: analysis_load(text)))
    n = pool.count("[Event ")
    plies = sum(len(list(g.mainline_moves())) for g in iter(lambda s=io.StringIO(pool): chess.pgn.read_game(s), None))
    show(f"analysis list+load+tree, pool games.pgn ({n} games, {plies} plies)", median_s(lambda: analysis_load(pool)))

    tree = AnalysisTree(load_game(pool).game)
    show("AnalysisTree.pgn(), first game of games.pgn", median_s(lambda: [tree.pgn() for _ in range(100)]), "(x100)")

    month = Path("data/endgame_pool/lichess/lichess_db_standard_rated_2026-10.pgn.zst")
    if month.exists():
        import zstandard

        limit = 10_000
        with month.open("rb") as raw:
            reader = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(raw), encoding="utf-8")
            lines = []
            count = 0
            for line in reader:
                if line.startswith("[Event "):
                    count += 1
                    if count > limit:
                        break
                lines.append(line)
        sample = "".join(lines)

        def bulk() -> int:
            stream = io.StringIO(sample)
            k = 0
            while chess.pgn.read_game(stream) is not None:
                k += 1
            return k

        result = median_s(bulk, runs=5)
        show(f"chess.pgn.read_game, Lichess sample ({limit} games, {len(sample) >> 20} MiB)", result,
             f"= {limit / result[0]:,.0f} games/s")
        sys.path.insert(0, "scripts")
        from endgame_pool.pgn import mine_games, split_games

        result = median_s(lambda: mine_games(split_games(io.StringIO(sample))), runs=5)
        show(f"endgame_pool mine_games, same sample", result, f"= {limit / result[0]:,.0f} games/s")


def games() -> None:
    from dataclasses import replace

    from chess_trainer.player_eval.adapters import chesscom, lichess
    from chess_trainer.player_eval.cache import game_store
    from chess_trainer.player_eval.models import Account, Game, Platform

    fixtures = Path("tests/player_eval/fixtures")
    cc_raw = json.loads((fixtures / "chesscom_games_2024_05.json").read_text(encoding="utf-8"))["games"]
    li_raw = [json.loads(line) for line in (fixtures / "lichess_games.ndjson").read_text(encoding="utf-8").splitlines() if line]
    cc_me = Account(Platform.CHESS_COM, "MeToo", "41")
    li_me = Account(Platform.LICHESS, "Me", "me")
    reps = 200
    cc = [g for g in (chesscom.parse_game(r, cc_me) for r in cc_raw) if isinstance(g, Game)]
    li = [g for g in (lichess.parse_game(r, li_me) for r in li_raw) if isinstance(g, Game)]
    plies = sum(len(g.moves) for g in cc) * reps
    show(f"chess.com parse_game ({len(cc_raw)} fixture games x{reps}, {plies} plies)",
         median_s(lambda: [chesscom.parse_game(r, cc_me) for _ in range(reps) for r in cc_raw]))
    plies = sum(len(g.moves) for g in li) * reps
    show(f"lichess parse_game ({len(li_raw)} fixture games x{reps}, {plies} plies)",
         median_s(lambda: [lichess.parse_game(r, li_me) for _ in range(reps) for r in li_raw]))

    base = cc[0]
    month = game_store.Month.of(base.end_time)
    many = tuple(
        replace(src, id=f"g{i:05d}", end_time=month.start_ms + (i + 1) * 1000)
        for i, src in ((i, cc[i % len(cc)]) for i in range(2000))
    )
    mf = game_store.MonthFile(Platform.CHESS_COM, cc_me.platform_id, month, many)
    data = game_store.dumps(mf)
    plies = sum(len(g.moves) for g in many)
    show(f".wpgames dumps (2000 games, {plies} plies)", median_s(lambda: game_store.dumps(mf)))
    show(f".wpgames loads (same, {len(data)} bytes)", median_s(lambda: game_store.loads(data)))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)  # python-chess logs each PGN error it skips
    {"decode": decode, "pgn": pgn, "games": games}[sys.argv[1]]()
```

### B.2 `bench_save.py` (§10.5)

```python
"""Card 01 save-file baselines at year scale (native DESIGN §10.5), reusing tests/savefile/test_scale.py's `a_year`.
Run from the repo root: .venv/bin/python bench_save.py [RUNS]"""

import importlib.util
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from chess_trainer.clock import ManualClock
from chess_trainer.savefile import export_to, merge_from, preview_merge, preview_restore, restore_from
from chess_trainer.settings import AppPaths
from chess_trainer.storage import EventStore

spec = importlib.util.spec_from_file_location("test_scale", "tests/savefile/test_scale.py")
assert spec is not None and spec.loader is not None
scale = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scale)

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 5
results: dict[str, list[float]] = {}


def timed(label: str, action):  # type: ignore[no-untyped-def]
    start = time.perf_counter()
    value = action()
    results.setdefault(label, []).append(time.perf_counter() - start)
    return value


for run in range(RUNS):
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        clock = ManualClock(datetime(2026, 11, 6, 12, 0, tzinfo=scale.LOCAL))
        paths = {n: AppPaths.under(tmp / n) for n in ("desk", "lap", "other")}
        for p in paths.values():
            p.create()
        desk = EventStore.open(paths["desk"].database, clock)
        lap = EventStore.open(paths["lap"].database, clock)
        other = EventStore.open(paths["other"].database, clock)
        year = scale.a_year(desk.device_id)
        desk.replace_history(year)
        end = year.events[-1].event.at.ts_ms
        clock.set(datetime.fromtimestamp(end / 1000 + 3600, scale.LOCAL))
        # The year's file (≈300k events): export, then restore it on an empty device.
        saved = timed("export (year)", lambda: export_to(tmp / "desk.wpsave", desk, paths["desk"])).path
        timed("preview restore (year)", lambda: preview_restore(saved, lap, paths["lap"]))
        timed("restore (year, into empty)", lambda: restore_from(saved, lap, paths["lap"]))
        # Merge the year's file into a device with the same sets and its own history (1,000
        # events of another origin): all of the year is new to it.
        scale.EVENTS = 1000
        other.replace_history(scale.a_year(other.device_id))
        scale.EVENTS = 300_000
        timed("preview merge (year into other)", lambda: preview_merge(saved, other, paths["other"]))
        timed("merge (year into other)", lambda: merge_from(saved, other, paths["other"]))
        # test_scale's direction: the laptop (restored year + 300 puzzles) exports, the desk
        # merges it: a year-sized file of which 900 events are new.
        for n in range(300):
            shown = lap.record_puzzle_shown(scale.SETS[n % 20], (700 + n) % scale.PUZZLES)
            lap.record_move(shown.id, 0, "e2e4", True, solves=True)
            clock.advance(seconds=10)
        small = export_to(tmp / "lap.wpsave", lap, paths["lap"]).path
        timed("preview merge (year+900 into year)", lambda: preview_merge(small, desk, paths["desk"]))
        timed("merge (year+900 into year)", lambda: merge_from(small, desk, paths["desk"]))
        size = saved.stat().st_size
        for store in (desk, lap, other):
            store.close()
    print(f"run {run + 1}/{RUNS} done", file=sys.stderr)

print(f"year: {len(year.events)} events, save file {size / 1e6:.1f} MB")
for label, times in results.items():
    print(f"{label:<36} median {statistics.median(times):7.2f} s  (min {min(times):.2f}, max {max(times):.2f})")
```

### B.3 `bench_startup.py` (§10.6)

```python
"""Card 01 startup baseline: process spawn → first event-loop turn after the main window's
show(), offscreen, each cold run in a fresh CHESS_TRAINER_DATA_ROOT (then one warm run on the
same root). Run from the repo root: .venv/bin/python bench_startup.py [RUNS]"""

import os
import statistics
import subprocess
import sys
import tempfile
import time

CHILD = r"""
import sys, time
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
_exec = QApplication.exec
def exec_(self):
    def shown():
        print(f"SHOWN {time.clock_gettime(time.CLOCK_MONOTONIC)!r}", flush=True)
        self.quit()
    QTimer.singleShot(0, shown)
    return _exec()
QApplication.exec = exec_
from chess_trainer.app import main
sys.exit(main([]))
"""

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 7


def once(root: str) -> float:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", CHESS_TRAINER_DATA_ROOT=root)
    start = time.clock_gettime(time.CLOCK_MONOTONIC)
    out = subprocess.run(
        [sys.executable, "-c", CHILD], env=env, capture_output=True, text=True, timeout=120
    )
    line = next((x for x in out.stdout.splitlines() if x.startswith("SHOWN ")), None)
    if line is None:
        raise SystemExit(f"no window shown:\n{out.stdout}\n{out.stderr}")
    if "Traceback" in out.stderr:
        raise SystemExit(out.stderr)
    return float(line.split()[1]) - start


cold, warm = [], []
for _ in range(RUNS):
    with tempfile.TemporaryDirectory() as root:
        cold.append(once(root))
        warm.append(once(root))
for label, xs in (("cold (fresh data root)", cold), ("warm (second start, same root)", warm)):
    print(f"startup {label:<32} median {statistics.median(xs):.2f} s (min {min(xs):.2f}, max {max(xs):.2f})")
```

### B.4 `quit_app.py` (§10.5, §14)

The export on quit as the user meets it. It builds the year of `test_scale.py` itself (like
§B.2), so it needs nothing else; cards 13a and 13b rerun it before and after.

```python
"""Card 12: the export on quit as the user meets it (SPEC §16.14 Quitting; native DESIGN §14):
the real main window, offscreen, on the year of tests/savefile/test_scale.py with a transfer
folder set. Run from the repo root: .venv/bin/python quit_app.py [RUNS]

Prints, per run, how long `window.close()` takes (the "Saving progress to the transfer folder…"
wait, at most QUIT_EXPORT_WAIT_MS) and how long until the export has finished and the process
could exit (`wait_for_lingering`, what `main` does after the window closed)."""

import importlib.util
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from chess_trainer.app import create_main_window  # noqa: E402
from chess_trainer.clock import SystemClock  # noqa: E402
from chess_trainer.settings import AppPaths, SettingsStore  # noqa: E402
from chess_trainer.storage import EventStore  # noqa: E402
from chess_trainer.ui.threads import wait_for_lingering  # noqa: E402

spec = importlib.util.spec_from_file_location("test_scale", "tests/savefile/test_scale.py")
assert spec is not None and spec.loader is not None
scale = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scale)

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 3
app = QApplication.instance() or QApplication([])
closes, finishes = [], []
with tempfile.TemporaryDirectory() as base_name:
    base = Path(base_name)
    AppPaths.under(base / "year").create()
    with EventStore.open(AppPaths.under(base / "year").database, SystemClock()) as store:
        store.replace_history(scale.a_year(store.device_id))  # the year, once (≈ 10 s)
    for run in range(RUNS):
        root, folder = base / f"run{run}", base / f"transfer{run}"
        shutil.copytree(base / "year", root)
        folder.mkdir()
        paths = AppPaths.under(root)
        SettingsStore(paths.settings_file).update(transfer_folder=str(folder))
        window = create_main_window(paths)
        window.show()
        for _ in range(50):  # let the home screen settle
            app.processEvents()
            time.sleep(0.01)
        started = time.perf_counter()
        window.close()
        closed = time.perf_counter() - started
        assert wait_for_lingering(120_000)
        finished = time.perf_counter() - started
        (saved,) = folder.iterdir()
        closes.append(closed)
        finishes.append(finished)
        print(f"run {run + 1}: window.close() {closed:.2f} s, export finished {finished:.2f} s, "
              f"{saved.name} {saved.stat().st_size} bytes", flush=True)
        window.deleteLater()
        app.processEvents()
print(f"median: close {statistics.median(closes):.2f} s, finished {statistics.median(finishes):.2f} s")
```
