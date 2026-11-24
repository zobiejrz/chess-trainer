# Rated endgames — design

Replaces the themed endgame trainer (tablebase-generated drills in rating-band cards, DTZ move
budgets) with **rated endgames**: real endgame positions mined from the Lichess game database
(CC0), rated with Maia-3, judged with Stockfish, and served adaptively against the user's own
Glicko-2 endgame rating. The measurements behind every number here are in the research spike,
[`spike.md`](spike.md) (its §9 supersedes the rating, threshold and band advice of its earlier
sections). This file records architecture and decisions; the behaviour it fixes is in **SPEC
§12** (with §4.1, §5, §8, §9.1, §13.10 and §16), which wins when they differ. Cite as
"DESIGN §n" (in SPEC §12 and endgame code; SPEC §13's DESIGN is player evaluation's, §16's is
sync's).

Items marked **Open: recommended X** are not decided by the user yet; code builds X and keeps it
a named constant so it can change without a format change. They are collected in §18.

**Layout.** Core, Qt-free (`tests/test_package.py` `CORE_PACKAGES` gains `chess_trainer.engines`):

```
engines/                 the engine processes, shared by rated endgames            §5
  maia.py                launch with the pinned model, validate, go → MaiaReply
  stockfish.py           the judge: evaluate(board) → Evaluation
  status.py              find executables, check them for the settings' Engines tab
  types.py               Protocols, value types, EngineProblem
endgames/                rated endgames (the themed modules were removed by WP 4)
  pool.py                .wpend 2 reader + writer, position ids, orientations   §4
  judge.py               mistake / completion rules over Evaluation + tablebases  §8
  opponent.py            sampling + veto + resample, chance reading              §6, §7
  attempt.py             the attempt state machine (pure, no engine calls)       §9
  turn.py                one turn's engine calls, run on a worker thread         §10
  rating.py              Glicko-2, rating history from attempts                  §11
  picker.py              modes, practice, no-repeat selection                    §12
  stats.py               statistics page figures                                  §16
storage/endgame_attempts.py   the endgame_attempts table: append, read, delete    §13
tablebase/               unchanged service + download (manifest: full 3-4-5 set)  §5.3
ui/endgame_view.py, ui/endgame_session_view.py, ui/endgame_stats_view.py   the pages (WP 4)
ui/settings_engines.py, ui/settings_players.py                              the two tabs (WP 2a)
scripts/build_endgame_pool.py + scripts/endgame_pool/                       the pool pipeline (WP 2b)
```

## 1. What changes

| Old (SPEC §12 before this change) | New |
|---|---|
| ~40 themed types × rating band × role, cards per band | One **Rated endgames** card; no themes (a themed tab may come later, out of scope) |
| Positions generated from templates with the tablebases (≤ 5 pieces) | Positions mined from Lichess games, any number of pieces |
| Perfect tablebase opponent (`best_defense`, `trickiest_try`) | Maia-3 5M at fixed Elo 2400, sampling its policy, vetoed by Stockfish |
| Correct = keeps the tablebase result; DTZ move budgets | Stockfish (or exact tablebase) mistake thresholds; chance threshold, mate, hold-10 completion; stall rule |
| No engine; tablebases required (one 950 MB download) | Maia-3 and Stockfish required for this page only; Syzygy optional |
| `endgame_stats`: aggregates per device, type and role | `endgame_attempts`: one append-only row per attempt; rating derived (Glicko-2) |
| `.wpsave` format 1 member `endgames.jsonl.zst` | Format 2 member `endgame_attempts.jsonl.zst`; old saves' endgame stats ignored |
| Settings tab "Evaluation" | "Players" (accounts, downloads) + new "Engines" (Stockfish, Maia-3, Syzygy) |

Kept: the tablebase service and its 50-move judging (SPEC §12.3–§12.4, now used for exact
judging with ≤ 5 pieces), the dev fetch script, the download mechanics (now an optional action
in the Engines tab), the board widget, premoves and *Open in analysis board*.

## 2. Positions

Source: Lichess monthly standard rated game files (`lichess_db_standard_rated_YYYY-MM.pgn.zst`,
CC0). Funnel (spike §5, §9.4):

- **Header filters**: `Event` starts with "Rated"; `TimeControl` base + 40 × increment ≥ 180 s
  (no correspondence); both Elos 600–2800; decisive or drawn result; `Termination` Normal or
  Time forfeit.
- **Endgame**: majors + minors of both sides (kings and pawns excluded) ≤ 6, the Lichess
  Divider's definition. No piece-count limit (mean ~15 pieces).
- **Entry point**: after a capture inside the endgame, the first position whose side to move is
  not in check and whose next game move is not a capture. The mover has ≥ 30 s on the clock
  (`[%clk]`). Positions with castling rights are dropped (they cannot be file-flipped, §4.3, and
  Syzygy refuses them). **At most 2 entries per game**: the two with the smallest
  SHA-256(`"pick:"` ‖ `game id` ‖ `ply`) — deterministic, not biased to the first capture. This
  pick key is independent of the sampling key (§4.4) on purpose: with one key for both, the
  kept entries of a game with *n* candidates are the minimum of *n* draws, so such games come
  early in the sampling order and fill the dense bands (WP 3b found shard 00 holding 7× the
  entries of shard ff).
- **Label**: Stockfish ~50k nodes, 1 thread, Syzygy, from the mover's view: **win** if ≥ +200 cp
  or a mate for the mover; **draw** if |cp| ≤ 50; otherwise dropped (losses and the grey zone).
  50k-node labels agree with 1M nodes on 98.8% of kept positions (spike §5.1).
- **Target**: win → the user plays the winning side (attack); draw → the user defends the draw.
  The user plays the side to move. (The record keeps a user-colour bit so a later build may use
  positions where the opponent moves first; this build never writes one.)

## 3. Rating positions

The opponent is Maia-3 5M at a fixed **O = 2400** for every user (spike §9.5: the scale tops at
≈ O + 200, so 2400 is the lowest O that fills bands to 2600).

- **r50**: f(R) = P(target result for the user) from Maia's value head at (SelfElo R, OppoElo O),
  user to move. r50 = the R with f(R) = 0.5, found in-process (build time only: stock UCI prints
  no root WDL, spike §1.3) on a 200-Elo grid over 0–3000 (16 evaluations) plus 5 bisection steps
  inside the crossing's bracket to ≤ 10 Elo, interpolated linearly there (≈ 21 evaluations at
  ~3.6 ms each batched: ~75 ms per position; the grid finds 2.0% multi-crossing curves where a
  50-Elo grid finds 2.4%).
- **Dropped**: r50 ≥ 2600 (above Maia's training range), curves crossing 0.5 more than once in
  0–3000, and positions whose stored rating falls below 600.
- **Stored rating** = r50 + **offset(target, band)**, band = the 100-pt band of the *raw* r50
  (so a position does not change band with its own offset): starting values **+50 (win), +100 (draw)**
  (spike §9.3 measured +47 / +97 at hold-10), refit by simulation per target and 100-pt band on
  ~1,200 simulated attempts each (± 0.05 success; ≈ 6 h on 10 cores, judge at 50k nodes) by
  `scripts/fit_endgame_offsets.py`, which plays the SPEC §12 attempt rules with Maia-5M as the
  user (sampling at (R, O)) and solves for the shift that makes success 50% at R = rating.
  **Flat cells keep the default** (+50 / +100): when success rises by less than 3 standard errors
  across a cell's tested shifts (`FLAT_SIGMAS`; a fall counts too), the slope cannot place 50%
  and the fit would extrapolate wildly (WP 3b's first cell, win at raw 500–599: 0.56 / 0.65 /
  0.65 at shifts −100 / +50 / +200, extrapolated to −400). **Every offset is capped at ±200**
  (`OFFSET_CAP`), so no cell moves positions more than two bands. The fit's report names the
  cells each rule changed, with their raw fits. **Then the offsets are smoothed** over ±2 bands
  (`SMOOTH_RADIUS`, a 5-band mean per target): a cell's fit is good to only about ±100 Elo
  (success moves 0.05–0.15 across 300 Elo against ±0.025 sampling error), and the zig-zag
  between neighbours tore holes in the stored scale. WP 3b's unsmoothed offsets (win +65 at raw
  2100 next to +200 at 2200, draws at raw 500–699 at −200 below 600, …) left six bands short
  (89,924 positions); smoothed, 99,599, only 600–699 and 1700–1799 slightly under 5,000.
  Offsets live in `scripts/endgame_pool/offsets.json` and in the pool's metadata.
- **Bands**: 100-pt bands [600, 700) … [2500, 2600): 20 bands of **~5,000 positions** each,
  ~100k positions in all. The bottom band [600, 700) also serves every user rated below 700
  (positions slightly harder than them: the "padded" band). **Open: recommended** — positions
  below 600 are dropped rather than clamped, because Maia's sub-600 data is one sparse bin
  (spike §2.2) and 55% of usable positions sit there (they are easy for everyone).
- Within a band the build keeps the pool's natural win/draw mix (high bands hold more draws,
  spike §9.4); it does not force a ratio.
- **Model pinning**: ratings are model-specific (5M vs 23M differ by 400–960 Elo at gaps ≥ 800,
  spike §9.1). The pool records the Maia model, revision and checkpoint sha256; the app refuses
  to rate with any other checkpoint (§5.1). Changing the model means re-rating the pool.

## 4. The pool file

### 4.1 Format

A new major version of `.wpend` (magic `WPEG`, major 2; version-1 themed files are removed by
WP 4 and a 2.x reader rejects them). SPEC §3.1 container (one checksummed zstd frame, level 19),
§3.2 primitives, §3.5 positions. Exact layout in SPEC §12.6. Per record: position, a task byte
(target + user colour), the stored rating, the Lichess game id (8 base-62 characters packed into
6 bytes) and the ply — ~26–29 bytes before compression; ~100k records → **~2–2.5 MB**.

Header: metadata pairs as in a `.wpset` (`license`, `source`, `created`, `maia.model`,
`maia.revision`, `maia.sha256`, `opponent_elo`, `stockfish`, `offsets`, `inputs`), then the
**bucket index**: `band_floor` 600, `band_width` 100, `band_count`, and the record count of
each band. Records are sorted by (rating, position id), so band *k* is a contiguous slice whose
start is the sum of the earlier counts; the reader never decodes a position it does not serve.

### 4.2 Identity

**Position id** = the first 16 bytes of SHA-256(`"WPEG-id"` ‖ encoded position (SPEC §3.5) ‖
task byte). It does not depend on the file index, the rating or the game, so it survives
rebuilds, re-rating and re-selection; events key positions by it (§13). Two games reaching the
same position give one record (the first by month, then game id). A position id that a later pool
no longer holds keeps its history (rating graph, statistics) but is never served again.

### 4.3 Orientations

Stored positions are as played. At serve time one of four **orientations** is applied:
bit 0 = horizontal file flip (`chesscore.flip_horizontal`, files a ↔ h), bit 1 = colour swap
(`chesscore.Board.mirror()`: vertical flip and colours swapped, side to move swapped; SPEC
§12.6). Both preserve the result; with a colour swap the user plays the other colour and the
board follows. No castling rights exist in the pool, so every orientation is valid. The event
stores the orientation (§13).

### 4.4 Build pipeline (`scripts/build_endgame_pool.py`, WP 2b)

Deterministic and checked in, like the bundled sets (CLAUDE.md "Assets and licensing"):

1. **Inputs** pinned in `scripts/endgame_pool/inputs.json`: month file names, their sha256
   (Lichess publishes them) and an optional byte-prefix length with its own sha256 (a month is
   31 GB; a prefix may be enough, spike §5.4). Files are read from a local folder
   (`--inputs DIR`, verified) or streamed from `database.lichess.org` and hashed as read.
2. **Mine** (`mine.py` over `pgn.py`, multiprocess, ~8k games/s on 11 processes): §2's filters
   and entry points → gitignored `data/endgame_pool/<profile>/mined/<month>/<xx>.jsonl.zst`, 256
   shards by the first byte of the sampling key, moved into place only after the input's
   SHA-256 verified.
3. **Screen + label + rate** (`engine_phase.py`, `label.py`, `rate.py`): entries in sampling-key
   order (shard by shard, months merged; sampling key = SHA-256 of `<game id>:<ply>`), in chunks
   of 2,048. Once some band holds its candidate cap, a Maia screen evaluates f for both targets
   at the **edges of the short region**, recomputed from the counts at each chunk's start: the
   lowest and highest 100-Elo raw-r50 band whose stored ratings (raw + offset, either target)
   reach a band still short of its cap, rounded outward to the 200-Elo grid (an edge at 0 is
   left out). With f monotone (98%) the count of those Elos with f < 0.5 gives the r50 region
   (below / inside / above), and a position whose regions hold only full bands is skipped before
   Stockfish, and after its label before the r50 search (the screen Elos are grid points, so the
   search reuses them). With every band short the edges are 400 and 2600; WP 3b's run, once the
   bands below 1100 and from 2000 were full, screened at 1000 and 2000, narrowing as the valley
   bands filled. (The first WP 3b shards used fixed Elos 1400, 2000 and 2400, which cannot skip
   anything below 1400 while a band under ~1450 is short: 39% of rated positions were dropped
   after their full search.) A two-point interpolated estimate was tried on the spike's curves
   and missed by ±450 Elo (p10/p90): region tests are what the screen can answer.
4. **Engine outputs** go to the committed intermediate
   `scripts/endgame_pool/candidates.jsonl.zst` (`candidates.py`): per rated candidate that lands
   in a band (up to 1.2× each band's quota under the run's offsets: the candidate cap, 6,000;
   WP 3b lowered it from 2× after 24 of 256 shards, so the bands then full keep up to 10,000,
   recorded as the header's `cap_changes`) the sampling key, game id,
   ply, month, encoded position, Stockfish label score, raw r50 and crossing count, after a
   header line with the Stockfish `id name`, the Maia model, revision, sha256 and maia3/torch
   versions, the inputs, the date (the pool's `created`) and the funnel counts.
5. **Select + write** (`selection.py`): apply offsets, drops, duplicates and per-band quotas (by
   sampling key), sort, write `src/chess_trainer/resources/endgames/pool.wpend` and print a
   markdown report (positions per band and target, drops by reason, time).
6. `--check` re-runs step 5 from the committed intermediate and offsets and compares the
   decompressed payload with the committed pool: **no engines and no Lichess files needed**.
   `tests/test_content_sync.py` runs it (fast: no engines).

**Maia at build time** runs in Maia-3's own Python environment (torch, maia3), never the
project's `.venv`: `maia_client.py` starts `maia_worker.py` with that Python (`--maia-python`,
`$MAIA3_PYTHON`, or the spike's `~/.local/share/maia3-spike/venv`) and talks JSON lines to it;
the worker imports nothing from the repository and refuses a checkpoint whose sha256 is not
the pinned one. `scripts/fit_endgame_offsets.py` uses the same worker (policy + value) with
`endgame_pool/sim.py`, which plays simulated attempts with the app's own rules: it imports
`endgames.attempt`, `endgames.opponent` and `endgames.judge` (§6–§9, WP 3) and judges with
Stockfish and the `TablebaseService`, so the offsets are fitted to exactly what the app serves
— except the judge's budget: the fit judges at 50k nodes, not the app's 150k (the spike found 0.7%
disagreement; ~3× faster). `--from-checkpoint` fits on the candidates the engine phase has
checkpointed so far, frozen on first use in `data/endgame_pool/<profile>/fit-candidates.jsonl.zst`,
so the fit runs alongside the engine phase (WP 3b did); each cell's record in `fit.jsonl` lists
the candidates it played. `--write` applies the flat and cap rules of §3 to what it saves.

The full run over real months (days of CPU) is WP 3b. WP 2b ships the pipeline and a **small
test pool**, built by the same script (`--profile small`): `tests/data/endgame_pool/` holds its
`inputs.json` (the first 8 MiB of the 2026-10 month, ~25k games), `offsets.json`, the
`candidates` intermediate and `small.wpend` (25 positions in each of the 20 bands, 500 in all),
plus `games.pgn` (5 real games) for the miner's tests. Every test of WP 3/4 uses it. Its short
run took 6.5 min on 12 threads (mining 5 s; Maia screen 106 s, Stockfish 124 s, r50 157 s).

## 5. Engines

Required for rated endgames only; the rest of the app works without them (the page shows a
setup prompt, SPEC §12.14). Neither is bundled. Paths are device-local settings (§15).

### 5.1 Maia-3

`github.com/CSSLab/maia3` (AGPL-3.0), never bundled: the user installs it (torch ≥ 1.1 GB). The
app launches the user's `maia3-uci` executable itself, so the model is pinned whatever the
user's defaults:

```
maia3-uci --model 5m --revision b6559de2398d7140b985f28fd2c19fb5e47ddabe
          --local-files-only --device cpu --seed <attempt seed>
```

- **Validation** (`engines/status.py`, on the Engines tab and when the endgame page opens, in a
  worker): the process starts and answers `uci` / `readyok` within 30 s; it declares `SelfElo`,
  `OppoElo` (spin, range covering 0–3000), `MultiPV` (max ≥ 10) and `Temperature`; its stderr
  line `loading Maia3 checkpoint <path>` names a file whose sha256 is
  `ba14208b2992d85502f5fb501934abf6aaaeb355e9f3fdf90e326911f562524f` (`maia3-5m.pt`; hashed once
  per path and modification time, kept in memory). A missing checkpoint (`--local-files-only`
  fails) is its own problem, "Model not downloaded", with the `maia3-cache` command. If a later
  maia3 stops printing that line, the pinned flags still select the file and the app logs that
  it could not verify the hash (**Open: recommended** accept with a log warning rather than
  refuse).
- **Install instructions**, shown in the Engines tab with a copy button (per OS):
  `git clone https://github.com/CSSLab/maia3.git`, a venv, **on Linux**
  `pip install --index-url https://download.pytorch.org/whl/cpu torch` first (the default
  wheel pulls several GB of CUDA), `pip install ./maia3`, then
  `maia3-cache --model 5m --revision b6559de2398d7140b985f28fd2c19fb5e47ddabe`; point the app at
  `<venv>/bin/maia3-uci` (`Scripts\maia3-uci.exe` on Windows). The checkpoint lives in the
  user's Hugging Face cache; the app never downloads it.
- **Use**: `setoption Temperature 1.0`, `MultiPV 10`, `SelfElo O`, `OppoElo R` once per attempt;
  each opponent turn is one `go` (≈ 30 ms): the UCI client's (`chesscore.engine`)
  `analysis(…, multipv=10)` gives the candidate lines (`info … multipv k … wdl W D L pv <move>`)
  and the sampled `bestmove`.
- **Seeds**: stock maia3-uci has no seed option and prints no policy probabilities, so the app
  cannot sample itself; the process's `--seed` seeds its sampler. Each attempt therefore runs in
  a process started with that attempt's seed (≈ 0.9 s startup). To hide it, the session starts
  a **spare** process with the next attempt's seed (drawn in advance) once the current outcome is
  decided, and a retry starts one with the stored seed. **Open: recommended** this restart; ask
  CSSLab upstream for a `Seed` option and a root-WDL / policy `info string`, which would remove
  it.
- Torch threads: the app sets `OMP_NUM_THREADS` = max(1, CPUs − judge threads) for Maia, so it
  does not fight Stockfish (spike §1.5: single-threaded Maia is 2.5–3× slower, still ~50 ms).

### 5.2 Stockfish (judge)

The user's Stockfish (`engines.stockfish_path`, default `stockfish` on `PATH`; the same engine
player evaluation and the analysis board use). The judge is one process per session:
`Threads` = `engines.judge_threads` (default 2), `Hash` = `engines.judge_hash_mb` (64),
`SyzygyPath` when tables are available, and a node budget per check, `engines.judge_nodes`
(default **150,000**; spike §6: 100–200k is ≈ 0.1–0.2 s on an AVX2 build with 2 threads, and
50k vs 1M disagree on 0.7% of moves). The Engines tab shows the engine's `id name` and, from its
`compiler` output, a hint when the build lacks AVX2 (slower checks).

### 5.3 Syzygy

Optional when this was decided; the endgame page now requires the full set (SPEC §12.14). With
tables, positions of ≤ 5 pieces (no castling rights) are judged **exactly** by
the existing in-process `TablebaseService` (SPEC §12.3–§12.4, 50-move rule included), and
Stockfish gets the folder as `SyzygyPath` so its searches use them too. Folder:
`engines.syzygy_path` (`null` = the app's own download folder, `user_data_dir/tablebases/`).
**Open: recommended** keep the download as an optional action in the Engines tab, switched from
the pruned 125-table manifest (derived from the themed position files, which go away) to the
**full 3-4-5 set** (290 files, ~1 GB, manifest generated from `scripts/tablebases.sha256`);
`select_tablebases.py` and its closure were removed (WP 4); `scripts/build_tablebase_manifest.py`
writes the manifest.

### 5.4 Interfaces (Qt-free, `engines/types.py`)

```python
class Candidate:      move: chesscore.Move; wdl: tuple[int, int, int]   # permille, mover's view
class MaiaReply:      move: chesscore.Move; candidates: tuple[Candidate, ...]   # policy order
class MaiaEngine(Protocol):                          # no method raises for an engine failure:
    def configure(self, self_elo: int, oppo_elo: int) -> EngineProblem | None   # it returns
    def go(self, board: chesscore.Board) -> MaiaReply | EngineProblem          # the problem
    def close(self) -> None                         # kills the process after 2 s; never fails
class MaiaLauncher(Protocol):
    def start(self, seed: int) -> MaiaEngine | EngineProblem   # validated, pinned flags
class Evaluation:     cp: int | None; mate: int | None; tb: Result | None; best: chesscore.Move | None
                      # side to move's view; tb only from the tablebase service
class Judge(Protocol):
    def evaluate(self, board: chesscore.Board) -> Evaluation | EngineProblem
    def close(self) -> None
class EngineProblem:  kind: ProblemKind; detail: str
                      # NOT_FOUND, NOT_EXECUTABLE, NOT_UCI, MISSING_OPTION, MODEL_NOT_CACHED,
                      # WRONG_MODEL, CRASHED, TIMEOUT
```

Core code takes these Protocols; the real classes wrap the core's UCI client
(`chesscore.engine.UciEngine`): `maia.MaiaProcessLauncher` / `MaiaProcess`,
`stockfish.start_judge` / `StockfishJudge` (with a `JudgeConfig`), and `status.check_stockfish` /
`check_maia` / `count_tables` for the Engines tab and the endgame page. After a `TIMEOUT` or
`CRASHED` the process is unusable: close it.
**Tests never run real engines**: `tests/engines/fakes.py` (importable as `fakes` from any test:
`tests/engines` is on pytest's `pythonpath`) provides `FakeMaia` (scripted candidates per FEN, a
seeded sampler over them), `FakeMaiaLauncher` and `FakeJudge` (an evaluation function or table),
shared by every endgame test; the wrappers' own tests drive a fake UCI script
(`tests/engines/fake_uci.py`). `scripts/rated_endgame_demo.py` plays a session against
real engines for development.

## 6. The opponent

- Maia-3 5M at **SelfElo O = 2400, OppoElo R**, `Temperature` 1 (it **samples** its policy:
  human-like; argmax halves win-target success, spike §3.2), MultiPV 10. R = the user's rating
  for the attempt (§11, §12).
- **Veto**: Stockfish checks the position after the sampled move. The opponent's *standing* is
  read at the start of its turn from the user's view (`u`, the previous check): *winning* if
  u ≤ −200 cp, a mate against the user or a tablebase loss; *losing* if u ≥ +200, a mate for
  the user or a tablebase win; else *holding*. A move is **vetoed** if it gives the standing
  away: holding → after the move u ≥ +150 or a tablebase/mate win for the user; winning → u >
  −100 or a tablebase draw/win for the user. A losing opponent has nothing to give away (win
  targets: no veto). Constants from spike §9.3.
- **Resample**: a vetoed move is followed by another `go` on the same position (the process's
  sampler moves on). After 8 vetoes the opponent plays the first candidate in policy order that
  is not vetoed (checking them in order), and if none, the judge's best move. It never gives
  away its result; a zugzwang concession happens only when every move concedes (earned).
- The seed makes a replay with the same user moves reproducible up to Stockfish's multi-thread
  nondeterminism near a veto threshold (SPEC §12.8 says so; it is not promised exactly).

## 7. The user's chance

After each opponent move, the chance is read from that `go`'s candidate line for the move
played: the line's WDL is the position after the move, user to move, evaluated at exactly
(SelfElo R, OppoElo O) and expressed from the opponent's side (spike §1.4). User chance =
opponent's L (win target) or D + L (draw target), in permille. If the played move is not among
the 10 candidates (only after the veto fallback), that turn has no reading and the last one
stands. There is no reading before the user's first move (the pool rating says ~50%); the panel
shows "—". Never use the peer (R, R) conditioning (off by up to 0.44, spike §9.2).

## 8. Judging the user

Every user move is judged on the position **before** it (the previous check: the start check,
or the check of the opponent's move) and **after** it (a new check). Scores are the user's view;
a mate counts as ±100,000 cp minus its distance, a tablebase win/loss as ±100,000.

- **Win target**: line = +100 cp (half the +200 label: hysteresis). With ≤ 5 pieces and tables,
  exact: a move is a mistake iff the user's tablebase result stops being a win (SPEC §12.4, the
  50-move rule included).
- **Draw target**: line = −300 cp: only a move into a **clear loss** (≤ −300 cp, a mate against
  the user, or a tablebase loss) is a mistake (spike §3.2: a −150 rule failed ~90% of draw
  attempts whatever the rating).
- **Crossing**: a mistake is a move whose *after* score is below the line while the *before*
  score was at or above it — or, when *before* was already below it (the judge's previous
  estimate was optimistic and the opponent's reply exposed it), a further fall of more than
  100 cp (the *drift margin*). Exact tablebase verdicts need no margin.
- Maia ignores the 50-move and repetition rules (no counters in its encoding); the app enforces
  them: threefold repetition and the 50-move rule (100 plies without capture or pawn move) end
  the game, as does every rule ending (mate, stalemate, insufficient material). A draw by rule is
  **success** for a defender and **failure** (`drawn`) for an attacker; a win is a success for
  both, a loss (the user mated) a failure recorded as `mistake`. Game-ending positions never go
  to an engine (`judge.game_end` decides them).

## 9. An attempt

`endgames/attempt.py`: a pure state machine fed with turn results; it makes no engine call.

- **Completion** (the rated success becomes available) at the first of: the chance ≥ the
  threshold (`endgames.threshold`, default **85%**) at a user turn; *attack:* the check after a
  user move shows a mate for the user or a tablebase win; *defence:* **10 user moves** held
  (none a mistake); the game ending with the target result.
- **Decision**: the rated outcome is decided — and the attempt event written — when the user
  presses **Next** (available from completion on, also if the chance later dips, but not while a
  move played after completion is still being judged), when the game
  ends (mate or a draw by rule: success iff the target result), or on a failure. A **mistake** or
  a **hint** before the decision fails, also after completion. **Leaving** before completion
  records nothing; leaving after completion (back, another page, quitting) records the success.
- **Hints**, Lichess-style: level 1 highlights the piece of the judge's best move from the
  *before* check; level 2 draws that move. Before the decision (in any mode) the first hint
  fails the attempt (the button's tooltip says so).
- **After a failure** the user may keep playing, **unrated**: take back (the user's move and the
  reply before it, repeatedly) and continue against the same opponent; nothing more is recorded.
- **Retry this position**: always available; replays the same position, orientation and seed
  from the start as mode `retry`, never rated (recorded, for statistics and selection).
- **Stall rule** (win targets, until completion): *progress* is a new best chance (more than
  2 points above the best so far), a user capture or pawn move, or a shorter mate distance than
  the best Stockfish has shown. After **K = 8** user moves without progress the panel warns;
  after **2K = 16** the attempt fails (`stall`). (A defence completes at 10 moves, before 2K; a
  mate shown completes an attack, so the shorter-mate kind cannot occur before completion.)
  **Open: recommended** K = 8 and the 2-point tolerance.

Reasons recorded: success `chance`, `mate`, `held`, `game_end`; failure `mistake`, `hint`,
`stall`, `drawn`. A success's reason is how completion was first reached (or `game_end`).

## 10. The per-move pipeline, latency and threads

A turn after the user's move (`endgames/turn.py`, blocking, run on the session's worker thread):

1. In parallel: **judge** the position after the user's move (Stockfish, or the tablebase
   service) and **Maia `go`** on it (the opponent replies also after a failure, in the unrated
   continuation; a game-ending move needs no turn: the attempt decides it at once).
2. If the game goes on: **check** the sampled move (Stockfish); a veto → `go` again and check
   again (draw targets: ~3 vetoes in a third of games, spike §9.3).
3. Read the chance from the candidate line (§7); hand `TurnResult(ply, after_move, reply,
   position, judge_calls)` to the attempt (`reply` carries the move, its check, the chance, the
   vetoes and how it was chosen; `ply` is the turn's token within the attempt), which judges the
   move itself (`Attempt.apply`, or `judged` then `replied` for the batched offsets fitter).

Budget (spike §6, an AVX2 build, 2 threads, 150k nodes): judge ≈ 0.1–0.2 s ∥ Maia ≈ 30 ms, then
≈ 0.1–0.2 s per opponent check: **≈ 0.25–0.4 s typical, p90 ≤ 1 s** with vetoes; the reply is
shown after max(compute, `opponent_reply_delay_ms`). The attempt's start costs one check of the
start position (and, when the opponent moves first, a `go`). The SSE2 distro build at 1 thread
measured 0.3 s at 100k nodes, so slow machines stay usable at the default.

**Threads**: the session view owns one worker `QThread` (`ui/threads.py` pattern) that owns the
engine processes; only it calls them. Results reach widgets only through slots of QObjects (bound
methods; a lambda connected to a worker signal runs in the worker thread). Each turn carries the
attempt's token; a result for an older token is dropped. Leaving the session or closing the
window sends `stop`, closes the engines (killing them after 2 s) and quits the thread; the
board takes no input while a turn runs (premoves queue, as before). Engine failures mid-attempt
end the attempt **unrecorded** with an error panel (reason, "Engines…" to the settings, "Back"),
logged, never raised into the UI.

## 11. The user's rating (Glicko-2)

Derived from the `endgame_attempts` rows with `rated = 1`, in log order (SPEC §5.2, §16.1);
never stored. `endgames/rating.py`, pure:

- Start: **r = 1000, RD = 350, σ = 0.06**; system constant **τ = 0.5**.
- Each rated attempt is one rating period against one "opponent": the position at its stored
  `position_rating` with a fixed **position RD = 100**, score 1 (success) or 0 (failure).
- Idle time: before an attempt, φ² grows by σ² × the days since the previous rated attempt (from
  `ts_ms`, clamped at 0: a merged log need not be in time order); RD is capped at 350 and floored
  at 45. Unrated attempts neither count nor restart the idle time.
- The period update is Glickman's (2013) steps 2–8 unchanged, so step 6 also widens φ by the new
  σ once per attempt: with these parameters steady practice settles at RD ≈ 61, above the floor,
  which then only bounds the update in theory (WP 2c measured; kept as specified).
- Shown as a whole number; **provisional** (shown with "?") while RD > 110.
- The rating used to serve and condition an attempt: round(r) clamped to 600–2600.
- **Open: recommended** these parameters (τ, σ, position RD, idle growth, floor, provisional).
  Glicko absorbs a constant bias in the offsets but not one that differs by band (spike §9.6):
  storing each attempt's position rating and user rating lets the offsets be refit from real
  results later.

`history(attempts)` gives the rating after each rated attempt (and the rating it was played at);
`current(points, now_ms)` the latest, grown by the idle time up to now. A cache of the rating
history is in memory only (recomputed from the log after an append, erase,
restore or merge; ~10k attempts take milliseconds).

## 12. Selection

`endgames/picker.py`, pure (pool, attempt history, rng):

- **Modes** (all rated): **Normal / Hard / Harder** serve at the user's rating **+0 / +150 /
  +300** (expected success 50% / 30% / 15%). **Open: recommended** these offsets.
- **Fixed-rating practice**: the user picks a rating (600–2600, steps of 25); nothing is rated;
  that rating is used for selection, the opponent's OppoElo and the chance.
- **Target rating** T = rating + offset, clamped to the pool's range. Candidates are positions
  with |rating − T| ≤ 50, widening by 50 until one is eligible (a non-empty window always holds
  an eligible position, through the reuse rule below, so it widens only while empty).
- **No repeats**: a position id is served at most twice; the second time only after ≥ 30 local
  days *and* ≥ 200 of the user's attempts (**Open: recommended**), in an orientation the first
  did not use. When a window holds none of those, the least recently served position in it is
  reused (oldest first), in an orientation it has not used if one is left. Served = has an
  attempt row of any mode (a retry does not add a serving, but the 30 days and 200 attempts count
  from the position's latest row, a retry's included). Attempts left unrecorded do not count (§9).
- Among eligible positions: uniform (seeded), so the pool's win/draw mix shows through.
- Orientation: uniform over the four (or the three unused), seed: 32 random bits.
- Adaptive only: no Woodpecker cycles, no daily quota.

## 13. Events and migration 7

New append-only table `endgame_attempts` (SPEC §5.3), one row per decided attempt, written in
one transaction at the decision. It shares the log machinery of `events` (SPEC §16.1): `origin`,
`origin_seq` from the device's `next_seq` counter, `ord` as a hybrid clock over events, attempts
and tombstones; log order `(ord, origin, origin_seq)`. Triggers forbid UPDATE/DELETE outside the
deletions of SPEC §5.1. Columns:

| Column | |
|---|---|
| `origin`, `origin_seq`, `ord`, `ts_ms`, `utc_offset_s` | as `events`; `ts_ms` = the decision |
| `position_id` | 16 bytes (§4.2) |
| `target` | `win` / `draw` |
| `orientation` | 0–3 (§4.3) |
| `seed` | opponent seed, 0 – 2³² − 1 |
| `mode` | `normal`, `hard`, `harder`, `practice`, `retry` |
| `rated` | 0/1; 1 only with `normal`/`hard`/`harder` (the flag, not the mode, is what Glicko reads) |
| `outcome`, `reason` | `success` (`chance`/`mate`/`held`/`game_end`) or `failure` (`mistake`/`hint`/`stall`/`drawn`) |
| `position_rating` | the position's stored rating when served |
| `user_rating` | the rating the attempt was played at (conditioning) |
| `user_moves`, `duration_ms` | moves made before the decision; time from the first board shown |
| `threshold` | `endgames.threshold` at the time (50–99) |

Why a table of its own, not `events`: `events` rows require a set and a cycle (`set_id`,
`cycle` NOT NULL, store checks against `known_sets`, the save file's `set`/`c` always present,
runs derived from them); an attempt has neither. Tombstones already show the pattern: a second
table in the same log order.

**Migration 7**: drops `endgame_stats` (its aggregates cannot become attempts; the user decided
to drop them), creates `endgame_attempts` with its `UNIQUE (origin, origin_seq)`, the
`endgame_attempts_by_ord` index and the two triggers. Appended, never editing 1–6; the database
is backed up before it runs (SPEC §5.2). `SCHEMA_VERSION` becomes 7.

Deletions: **Erase data** deletes every attempt with the events (and writes `erase_all`); an
`erase_all` tombstone covers attempts with key < key(T); `delete_run` never touches attempts;
Restore/Undo replace the table. No per-attempt delete.

## 14. Save files: format 2

Changing the member list bumps `format` (SPEC §16.16); letting the log hold attempts bumps the
schema to 7. Writers write **format 2, schema 7**: member 5 is `endgame_attempts.jsonl.zst` (one
line per attempt in log order, keys = the column names, `o`/`s`/`ord`/`ts`/`off` as in events,
`position` as 32 hex digits) instead of `endgames.jsonl.zst`; `counts.endgame_attempts` replaces
`endgame_rows`; `max_seq` covers attempts. Readers accept **format 1 with schema 6** (its
`endgames.jsonl.zst` checked only as a member — size, digest, zstd frame, JSONL framing — and
ignored: old saves' endgame stats are dropped on import, as migration 7 drops them locally) and
**format 2 with schema ≥ 7**. An app before this change refuses format-2 files as *newer
format* ("update the app"). Merge: attempts are inserted by identity like events (skipped when a
stored tombstone covers them); restore replaces them; the copied-data check and `next_seq`
include them; the preview gains an "Endgame attempts" line (in the file, here; for a merge the
attempts it adds, and those a stored erase covers), a restore warns about this computer's
attempts the file lacks, and a merge's erase counts the attempts it deletes. A format-1 file's
`counts.endgame_rows` must equal the lines of its member 5 (the one check of its records). New
test vectors in SPEC §16.7.

## 15. Settings

`settings.json` (SPEC §9.1) gains two objects (flat, like `player_eval`):

```json
"engines": {"stockfish_path": null, "maia_path": null, "syzygy_path": null,
            "judge_threads": 2, "judge_hash_mb": 64, "judge_nodes": 150000},
"endgames": {"threshold": 85}
```

- `player_eval.engine_path` moves to `engines.stockfish_path` (read from the old key when the
  new one is missing; the next save writes the new key and drops the old). `engine_count`,
  `engine_threads`, `engine_depth`, `engine_multipv` stay in `player_eval` (the report pass and
  the analysis boards) and are edited on the Engines tab.
- `engines` is **device-local** (it describes this computer); `endgames` is synced.
- Tabs: General, Board, Moves, **Players** (was Evaluation: the player list and Downloads),
  **Engines** (Stockfish: path, status, AVX2 hint, *Analysis and reports* — engines, threads,
  depth — and *Rated endgames* — threads, hash, nodes; Maia-3: path, Browse…, status, install
  instructions; Syzygy: folder, tables found, Download/Cancel/progress), Data. The threshold is
  on the Moves tab under *Rated endgames* (70–95%, steps of 5). `SettingsTab.EVALUATION` becomes
  `PLAYERS`; "Manage players…" opens it.

## 16. UI

- **Endgame page** (`ui/endgame_view.py`): one **Rated endgames** card — the rating (with "?"
  while provisional and RD), a Normal / Hard / Harder segmented choice (kept per run) and
  **Play**; *Practice at a fixed rating*: a spin box and **Practice**; **Statistics**. Until both
  engines validate, the card shows what is missing and **Set up engines…** (opens the Engines
  tab); validation runs in a worker when the page shows (cached for the run, redone after the
  engine settings change).
- **Session view** (`ui/endgame_session_view.py`): board as before (orientation = the user's
  side), panel: back, mode ("Rated · Hard", "Practice · 1600", "Retry"), the task ("White to play
  and win" / "Black to play: hold the draw"), the position's rating, the **chance meter** (the
  user's chance with the threshold marked; "—" before the first reading), defence progress
  ("Held 4 of 10"), the stall warning, the status line (Your move / Thinking… / Mistake: that move
  gives up the win (+0.4) / Complete — press Next, or play on / Failed — keep playing unrated),
  Hint, Take back (after a failure), **Next** (from completion on, or after the decision), Retry
  this position, Open in analysis board. The result line names the outcome, its reason and the
  rating change ("Success: chance reached · 1032 (+18)"); Next moves on at once, so the line
  stays on the next position as "Last position: …". The view's worker is a `QThread` subclass
  that holds the worker object and its request signals until it ends (a dropped Python
  reference would destroy the worker before its queued close). A retry from the statistics
  returns there on back and on Next.
- **Statistics page** (`ui/endgame_stats_view.py`), all from attempt rows: current rating ± RD,
  peak, rated attempts and success rate; the **rating graph over time** (the rating after each
  local day's last rated attempt, a band of ± RD; `ui/charts.py` style); **attempts by mode**
  (attempts, successes, success %, average position rating; Normal, Hard, Harder, Practice,
  Retry); by target (win / draw); the last 50 attempts (date, mode, target, rating, outcome and
  reason, rating change) each with **Retry** (replays it, mode `retry`). "No endgames played yet"
  before any.
- Sidebar: "Endgame training" stays; no tablebase prompt.

## 17. Risks

- **Large gaps are extrapolation** (spike §9.6). Up to ~800 Elo of gap Lichess data backs the
  (R, O) value head; beyond, only simulations with Maia-5M as the user. An 800-rated human against
  a 2400 opponent may score differently; a band-dependent bias shows only in real results, hence
  `position_rating` and `user_rating` on every attempt for a later refit.
- **Model dependence**: 5M and 23M disagree by 400–960 Elo at large gaps. The pool is 5M-defined;
  the app verifies the checkpoint; a model change re-rates the pool (and old attempts keep the
  rating they had).
- **Packaging burden**: torch ≥ 1.1 GB, a git install (not on PyPI), the CPU index URL on Linux,
  a Hugging Face download. Users who cannot do this have no rated endgames (the rest works).
- **UCI gaps**: no version, no root WDL, no seed option (§5.1, §7): the chance depends on
  MultiPV covering the played move, replays need a process per seed.
- **Value head learned human outcomes** (resignations, flagging): it overstates converting wins
  by ~9 points; the mate/tablebase completion route and the offsets compensate.
- **Mistakes dominate difficulty** (~55% of attempts at r50 fail by a mistake, spike §9.3): the
  judge's thresholds and node budget matter more than anything else; a user's slow or weak
  Stockfish judges slightly differently from the build's 50k-node labels.
- **Gaming**: leaving before completion records nothing, so a user can dodge positions; it is
  their own training rating. The threshold setting also shifts difficulty (stored per attempt).
- **Sampling randomness**: retries play out differently (intended); reproducible only with the
  same moves and seed.
- **Spike limits**: one day of one month; offsets from 48 positions; all to be refit by WP 3b.

## 18. Open questions (recommendations built unless the user decides otherwise)

| # | Question | Recommended |
|---|---|---|
| 1 | Glicko-2 parameters | r 1000, RD 350, σ 0.06, τ 0.5, position RD 100, idle growth σ²/day, RD floor 45, provisional above 110 |
| 2 | Mode offsets | Normal +0, Hard +150, Harder +300 |
| 3 | Stall rule | K = 8 (warn), 2K = 16 (fail), new-best tolerance 2 points |
| 4 | Syzygy download | keep, in the Engines tab, full 3-4-5 set (~1 GB); since required by the endgame page (SPEC §12.14) |
| 5 | Bottom band | [600, 700) also serves users below 700; positions under 600 dropped |
| 6 | Repeats | second serving after ≥ 30 days and ≥ 200 attempts, new orientation |
| 7 | Maia seed | one process per attempt seed with a warm spare; ask upstream for a seed option |
| 8 | Checkpoint hash unverifiable (no stderr line) | accept with a logged warning |
| 9 | Threshold range on the Moves tab | 70–95%, default 85% |
| 10 | Judge defaults | 150k nodes, 2 threads, 64 MB hash |

## 19. Implementation plan

Each work package (WP) owns the files listed; a file appears under one WP only, so parallel
sessions don't collide. Shared edits are named: `resources/i18n/en.json` (each WP adds only its
own key namespace: `engines.*`/`settings.players.*` 2a, `endgames.*` 4) and SPEC/DESIGN (fix
text only in the sections of your WP). Every WP keeps the four checks green.

| WP | Scope | Owns |
|---|---|---|
| **2a** engines + settings tabs | `engines/` package; status checks; Players and Engines tabs; `engines`/`endgames` settings keys and the `engine_path` move; Syzygy folder + download button in the Engines tab (existing manifest for now); threshold control | `src/chess_trainer/engines/**`, `settings/model.py`, `settings/draft.py`, `settings/synced.py`, `ui/settings_dialog.py`, new `ui/settings_engines.py`, `ui/settings_players.py`, the readers of `engine_path` (`player_eval/{engine_pass,live_eval}.py`, `player_eval/missed_tactics/generate.py`, `ui/player_eval/new_report.py`, `ui/analysis/page.py`), `tests/engines/**` (incl. `fakes.py`), `tests/settings/**`, `tests/ui/test_settings_dialog.py`, `tests/ui/test_player_eval_settings_ui.py`, the store-reachability test in `tests/tablebase/test_store.py` |
| **2b** pool format + pipeline | `.wpend` 2 reader/writer, ids, orientations; mining, labelling, rating, selection, `--check`; offsets fitter; small test pool | `endgames/pool.py`, `scripts/build_endgame_pool.py`, `scripts/endgame_pool/**`, `scripts/fit_endgame_offsets.py`, `tests/endgame/test_pool*.py`, `tests/data/endgame_pool/**`, the pool check in `tests/test_content_sync.py`, `.gitignore` (`data/endgame_pool/`) |
| **2c** events, migration, Glicko, .wpsave | migration 7; `storage/endgame_attempts.py`; erase/tombstones/log order over attempts; `endgames/rating.py`; savefile format 2 (export, read, restore, merge, preview, vectors); removal of `storage/endgame_stats.py`, the endgame rows in `savefile/`, and the old stats' readers (`endgames/scoring.py`, `ui/endgame_stats_view.py`, the old page's score rings and the old session's recording, left inert until WP 4) | `storage/db.py`, `storage/events.py`, `storage/tombstones.py`, `storage/sync_meta.py`, `storage/endgame_attempts.py`, `storage/endgame_stats.py` (delete), `savefile/**`, `ui/save_dialogs.py`, `endgames/rating.py`, `endgames/scoring.py` (delete), `ui/endgame_stats_view.py` (delete), minimal edits in `ui/endgame_view.py` + `ui/endgame_session_view.py`, `tests/storage/**`, `tests/savefile/**`, `tests/endgame/test_rating.py`, `tests/endgame/test_scoring.py` (delete), `tests/ui/test_endgame_stats_view.py` (delete), `tests/ui/test_data_tab.py` |
| **3** session core + selection | judge, opponent, attempt, turn, picker, stats figures, demo script; against fakes and the small test pool | `endgames/{judge,opponent,attempt,turn,picker,stats}.py`, `scripts/rated_endgame_demo.py`, `tests/endgame/test_{judge,opponent,attempt,turn,picker,stats}.py` |
| **3b** full pool build | run the pipeline on pinned months, fit offsets, commit pool + intermediate + offsets + report | `scripts/endgame_pool/{inputs.json,candidates.jsonl.zst,offsets.json}`, `resources/endgames/pool.wpend` |
| **4** UI + removal | new endgame page, session view, statistics page; sidebar; tablebase manifest → full 3-4-5 set; delete the themed content: `scripts/endgames/`, `generate_endgames.py`, `select_tablebases.py`, `endgame_demo.py`, `resources/endgames/*.wpend` (v1) + `index.json`, `docs/endgame_catalog.md`, `endgames/{codec,library,overview,pick,selection,session}.py`, `tablebase/service.py`'s `best_defense`/`trickiest_try`, their tests and i18n keys | `ui/endgame_view.py`, `ui/endgame_session_view.py`, new `ui/endgame_stats_view.py`, `ui/sidebar.py`, the `MainWindow` wiring in `app.py`, `resources/tablebases/manifest.json`, `scripts/build_tablebase_manifest.py`, the deletions above, `tests/endgame/` (old files), `tests/tablebase/test_select_tablebases.py`, `tests/ui/test_endgame_*.py`, `en.json` `endgames.*` |
| **5** credits + checks | Lichess game DB, Maia-3, Stockfish in `THIRD_PARTY_NOTICES.md` and `about.py` (pool metadata credit; Maia and Stockfish as user-installed engines); CLAUDE.md commands/layout final; `pytest -m slow` and all four checks | `THIRD_PARTY_NOTICES.md`, `about.py`, `tests/test_about.py`, `CLAUDE.md` |

Order: 2a, 2b and 2c in parallel (disjoint files); 3 after 2a + 2b (+ 2c for the attempt
writer); 3b any time after 2b; 4 after 3 (+ 3b for the real pool; the small pool suffices to
build it); 5 last.
