# Rated endgames: Maia-3 spike

Research spike, 2026-11-06. **Follow-up: §9 (fixed-Elo sampling opponent) supersedes the rating, threshold and band advice of §2.5, §3.2–3.3 and §7.** It measures what the rated-endgames design (Maia-3 rates, Stockfish judges, positions mined from
Lichess) depends on, before DESIGN.md and the SPEC §12 rewrite. Nothing in `src/`, `tests/` or SPEC changed.

Machine: AMD Ryzen 5 5600 (6 cores / 12 threads), 30 GB RAM, Linux, no GPU. Stockfish 17.1 from the distro
(`/usr/games/stockfish`, **SSE2-only build**, 634 knps single-thread bench), Syzygy 3-4-5 from `data/syzygy`.
Scripts: `scripts/spikes/endgames/`, kept for reference until card 11 of the native-core refactor removed them with
python-chess (docs/native/DESIGN.md §4.2); the appendix still lists them, and git history has them. Data and the Maia
install: `~/.local/share/maia3-spike/`.

## Summary

| Question | Answer |
|---|---|
| Maia-3 on Linux CPU | Works. Needs a ~1.1 GB venv (CPU torch). 5M: ready in 0.9 s, 13–33 ms per `go` (MultiPV 1–20). 23M: ready in 1.0 s, 44–95 ms. |
| Pinning | The UCI `id` is just `Maia3` / `CSSLab`: **no version, no model name.** Pin by checkpoint (HF revision and sha256), not through UCI. |
| Elo input | **Continuous** (linear blend of two embeddings over 0–5000). +1 Elo moves P(win) by ~0.0001. |
| Usable Elo range | **600–2600** (training range). Above 2600 the outputs are extrapolation artifacts. Below 600 they still change but rest on sparse data. |
| WDL vs real games | **Well calibrated** at the players' real ratings: predicted vs actual expected score within 0.01–0.04 in every 200-pt bucket; reliability within ~3 pts per decile. |
| Rating signal strength | **Weak above ~1200.** With the opponent at R+100, f(R) moves only ~1–1.7 pts per 100 Elo at r50 1200–2400. 5M and 23M disagree on r50 by a median of **~540 Elo** above 1400. |
| WDL vs simulated attempts | **Large mismatch with the design as written.** At R = r50 the simulated attempt succeeds 20% (win targets) / 10% (draw targets), not 50%. 95% chance is reached in only 2–6% of attempts. |
| Calibration cost | In-process 5M: bisection to 10 Elo takes 9 calls, **58 ms/position** (single calls). A 121-point batched grid takes 426 ms/position. Plain UCI has no root WDL. |
| Mining funnel | 62% of games pass the header filters; 2.2 entry points per kept game after the clock filter (1.35 per game overall); 45% survive the Stockfish grey-zone filter. A month gives **≥100k candidates per 100-pt band in 600–2600**, but rated >2000 are draw targets only. |
| Per-move runtime | Maia `go` 31 ms + two Stockfish checks. Total **0.3 s** (100k nodes), **0.7 s** (300k), **2.0 s** (1M) on this SSE2 build, 1 thread. |

Three findings need decisions before DESIGN.md (details in §7):

1. **The rating, the opponent and the success rule don't agree.** WDL r50 predicts the outcome of a human game. The design's
   attempt differs in three ways: an argmax opponent, any mistake ends the attempt, and completion needs 95%. Each makes success
   much rarer.
2. **The 95% completion threshold is rarely reachable.** Maia's chance saturates: even won attempts that end in mate peak at a
   median of 0.88.
3. **Stock `maia3-uci` doesn't print the root WDL.** The chance reading has to come from the opponent's candidate lines
   (this works, see §1.4), or from a patched front end.

## 1. Maia-3 setup (Linux, CPU)

### 1.1 Install

Repo `github.com/CSSLab/maia3` at commit `1e13597` (2026-05-25), package `maia3 0.1.0` (pyproject: Python ≥ 3.10; deps
`torch`, `numpy`, `python-chess`, `huggingface-hub`). There is no PyPI release; users install from git.

```bash
git clone --depth 1 https://github.com/CSSLab/maia3.git
python3 -m venv maia3-venv     # this box lacks ensurepip: used --without-pip + bootstrapped pip
maia3-venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch   # torch 2.15.0+cpu
maia3-venv/bin/pip install ./maia3
maia3-venv/bin/maia3-cache --model 5m     # pre-download; the first run would download otherwise
```

- Installing took 28 s; the venv is **1.1 GB**. A plain `pip install torch` on Linux pulls the CUDA build (several GB),
  so the user instructions must give the CPU index URL. On macOS and Windows the default wheels are CPU builds.
- Executables: `maia3-uci`, `maia3-5m`, `maia3-23m`, `maia3-79m`, `maia3-cache`. Presets force `--temperature 0` (argmax).
- Useful flags: `--device cpu --no-use-amp`, `--local-files-only` (never touch the network), `--revision <hf sha>`,
  `--checkpoint-path`, `--use-uci-history`, `--multipv`, `--seed`.

### 1.2 Model files (pin these)

| Model | HF repo @ revision | File | Size | sha256 |
|---|---|---|---|---|
| 5M | `UofTCSSLab/Maia3-5M` @ `b6559de2398d7140b985f28fd2c19fb5e47ddabe` | `maia3-5m.pt` | 20,968,049 B | `ba14208b2992d85502f5fb501934abf6aaaeb355e9f3fdf90e326911f562524f` |
| 23M | `UofTCSSLab/Maia3-23M` @ `51a0145a8178046f7de23119160b136672deeb2b` | `maia3-23m.pt` | 91,799,307 B | `bce6cd1af5f0399ac7eed33fabb7a6a2ef6193662c2740f262bf93af7bfb3569` |

### 1.3 What the UCI front end really exposes

```
id name Maia3
id author CSSLab
option name Elo type spin default 1500 min 0 max 5000
option name SelfElo type spin default 1500 min 0 max 5000
option name OppoElo type spin default 1500 min 0 max 5000
option name Temperature type string default 0.0
option name TopP type string default 1.0
option name MultiPV type spin default 5 min 1 max 20
```

- **No version or model in `id`**, and no `Threads`/`Hash` options. The only place the model shows is stderr:
  `loading Maia3 checkpoint …/models--UofTCSSLab--Maia3-5M/snapshots/<revision>/maia3-5m.pt`. Pinning options: (a) the app
  starts Maia with `--model 5m --revision <sha> --local-files-only`, so the user only points at the executable; (b) the app
  parses that stderr line and hashes the file. Either way the pool must record which model rated it, because ratings are
  model-specific (§2.4).
- `go` runs no search. It makes one forward pass for the policy, then one batched pass over the MultiPV candidates for the
  value. Each `info … multipv k score cp X wdl W D L pv <move>` line gives the WDL **after that candidate**. The model
  evaluates that position at (SelfElo = OppoElo, OppoElo = SelfElo) and the result is inverted back to the mover. `cp` is
  just W − L in permille. **The root position's WDL is computed but never printed.**
- The board encoding has pieces only (mirrored for Black): no castling, en passant, 50-move counter or repetition. History
  is the current position repeated unless `--use-uci-history` is set. Maia can't see the 50-move rule; the app must enforce
  it.
- The value head's training target is the outcome of Lichess **blitz** games (Jan 2023–Jul 2025), which includes
  resignations and flagging (paper §3.3 and §4.1). Clock information is used only to drop positions with < 30 s.

### 1.4 Getting the user's chance through stock UCI

The design's chance is P_target for the user at (SelfElo = R, OppoElo = R + 100) with the user to move. The opponent's own
call supplies it. The opponent runs `go` with SelfElo = R + 100 and OppoElo = R. Each candidate line's WDL is then the
position after that move (user to move) evaluated at exactly (R, R + 100), seen from the opponent's side. Inverting the line
of the move actually played gives the user's chance; I checked this against the in-process root value head and it matches
exactly. Over UCI the chosen move was inside MultiPV 10 in **134/134** opponent turns (§6). It can be missing only when the
veto rejects every listed candidate. There is no reading for the start position, which needs none: the pool rating says
~50%.

### 1.5 Latency (this machine, warm, median of 32 calls on endgame FENs)

| Model | Startup to `readyok` | `go` MultiPV 1 | MultiPV 5 | MultiPV 10 | MultiPV 20 | MultiPV 5, `OMP_NUM_THREADS=1` |
|---|---|---|---|---|---|---|
| 5M | 0.84–0.87 s | 12.9 ms | 19.1 ms | 25.5 ms | 32.6 ms | 46.7 ms |
| 23M | 0.98 s | – | 44 ms | – | 95 ms | 149 ms |

Torch uses all cores by default. Single-threaded it is 2.5–3× slower, which matters if Maia runs beside a busy Stockfish.
In-process batched evaluation (the build pipeline) costs ~3.5 ms per position-evaluation for 5M and ~9.4 ms for 23M.

## 2. Rating range

### 2.1 Continuity

`interpolate_elo` clamps to 0–5000 and blends two learned embeddings linearly, so Elo is fully continuous.
Measured on 400 positions, the mean |ΔP(win)| for +1 / +5 / +10 / +50 Elo at R = 1000 was 0.00014 / 0.00068 / 0.00135 /
0.0065. There are no buckets.

### 2.2 Sweep (400 random mined entry points, mover at SelfElo R, OppoElo R + 100)

Mean absolute change per 100-Elo step: P(win) 0.034 at 400, 0.016 at 1000, **0.007–0.009 from 1300 to 2500**, then 0.022 at
2700, 0.046 at 2800 and 0.082 at 2900–3000. Above ~2600 the mean P(win) collapses (0.41 at 2500 → 0.02 at 3600) while
P(not loss) climbs to 0.98. That is the model extrapolating past its data, not chess. The paper's training bins are
600–2600 with open-ended tails. Elo 0–600 still moves the outputs (0.014–0.034 per step), but that data is one sparse
open-ended bin.

The OppoElo effect alone (+100 at fixed SelfElo) is −0.05 P(win) at both 1000 and 2000. When both ratings rise together,
the SelfElo and OppoElo effects nearly cancel. That cancellation is why the design's f(R) = P(R vs R + 100) is so flat.

### 2.3 Shape of f(R) on usable positions (3,592 Stockfish-labelled win/draw targets)

- Monotone inside 600–2600 for **96.8%** of positions. f crosses 0.5 more than once inside 600–2600 for 6.0% (37% over
  0–3000, almost all outside the training range).
- Slope of f at r50, per 100 Elo (median): 0.063 (r50 < 400), 0.051 (400–800), 0.031 (800–1200), **0.017 (1200–1600),
  0.010 (1600–2000), 0.012 (2000–2400)**.
- Other definitions between R = 1000 and 2000 (median |Δ| over 400 positions): R vs R + 100: 0.098; R vs R: 0.094;
  **R vs a fixed 1500 opponent: 0.347**; the policy's mass on result-keeping moves: 0.013. Only a fixed-strength opponent
  gives a steep signal.
- r95 − r50: median 1,589 Elo (p10 895). Only 42% of positions reach f = 0.95 at any Elo up to 3000.

### 2.4 Model dependence (300 positions, r50 from 5M vs 23M)

Spearman ρ = 0.68. Median |r50(23M) − r50(5M)|: 80 (5M r50 600–1000), 195 (1000–1400), **543 (1400–2000), 542
(2000–2600)**; mean shift +31. Above ~1400 the rating comes as much from the model as from the position.

### 2.5 Band limits recommended

- **Hard limits 600–2600.** Drop positions with r50 ≥ 2600: a cluster of draw targets at 2600–2900 is an extrapolation
  artifact. Also drop positions whose f crosses 0.5 more than once inside 600–2600.
- **Bottom: one padded band "< 800"** holding r50 in 600–800, plus r50 < 600 if a floor band is wanted. 55% of usable
  positions have r50 < 600 (8% are ≥ 50% even at Elo 0): they are easy for everyone.
- **100-pt bands up to ~1400; 200-pt bands above.** At 1400+ a 100-pt step is below the model's resolution, and the
  ratings shift by hundreds of points between 5M and 23M.
- Pin one model (5M) and store its revision with the pool. Changing the model means re-rating the pool.

## 3. WDL quality

### 3.1 Maia's WDL at the players' real ratings vs the real game result

8,000 random mined entry points from 2026-10. Maia-5M ran at (mover Elo, opponent Elo) and was compared with the final result.

| Mover Elo | n | E[score] predicted | actual | P(win) predicted | actual | Brier (3-class) |
|---|---|---|---|---|---|---|
| 600–799 | 94 | 0.446 | 0.431 | 0.361 | 0.340 | 0.421 |
| 800–999 | 369 | 0.469 | 0.427 | 0.399 | 0.358 | 0.406 |
| 1000–1199 | 776 | 0.510 | 0.490 | 0.455 | 0.445 | 0.390 |
| 1200–1399 | 1215 | 0.483 | 0.460 | 0.433 | 0.412 | 0.409 |
| 1400–1599 | 1535 | 0.486 | 0.482 | 0.437 | 0.433 | 0.407 |
| 1600–1799 | 1745 | 0.516 | 0.502 | 0.465 | 0.449 | 0.412 |
| 1800–1999 | 1346 | 0.530 | 0.512 | 0.479 | 0.460 | 0.416 |
| 2000–2199 | 668 | 0.534 | 0.522 | 0.479 | 0.469 | 0.427 |
| 2200–2399 | 187 | 0.553 | 0.564 | 0.487 | 0.492 | 0.486 |
| 2400+ | 65 | 0.61–0.67 | 0.59–0.64 | | | |
| all | 8000 | 0.507 | 0.492 | 0.454 | 0.440 | 0.412 (log-loss 0.712) |

Reliability of P(win) by decile (predicted → actual): 0.055→0.047, 0.148→0.120, 0.251→0.223, 0.351→0.335,
0.449→0.423, 0.548→0.536, 0.649→0.640, 0.751→0.744, 0.851→0.851, 0.946→0.951. Maia is slightly optimistic for the
mover (+1.5 pts), most at 800–1000 (+4 pts). By Stockfish class, mean predicted vs actual target rate: win 0.793 vs 0.816;
draw (P not loss) 0.612 vs 0.622. **As a predictor of human game outcomes the WDL is good.**

### 3.2 Simulated attempts vs WDL

40 positions (20 win, 20 draw targets) with r50 in 800–2300 (win targets cluster at 800–1060; few rated higher exist).
R ∈ {r50 − 200, r50, r50 + 200}, 10 games each, so 200 games per cell. The user is Maia-5M at (R, R + 100) sampling its
policy (temperature 1, i.e. human-like move frequencies). The opponent plays at (R + 100, R). The Stockfish judge searches
50k nodes with Syzygy. A user move is a mistake if the user's eval drops below +150 cp (win target) or −150 cp (draw
target). The opponent veto removes moves that push the user above +150 cp in a draw target; in a win target there is
nothing to veto. Cap 160 plies.

Variants: **A** = the design (argmax opponent with veto, mistake = failure). **B** = Maia vs Maia, both sampling, no veto,
no mistake rule (what the WDL models). **C** = A without the mistake rule. **D** = A with a *sampling* opponent (vetoed
moves resampled). **E** = D without the mistake rule.

Success rate of a full play-out (target result reached; for A/D, also no mistake):

| Target | R − r50 | f(R) | B | E | C | D | **A (design)** |
|---|---|---|---|---|---|---|---|
| win | −200 | 0.40 | 0.32 | 0.27 | 0.10 | 0.24 | **0.08** |
| win | 0 | 0.50 | 0.41 | 0.40 | 0.15 | 0.40 | **0.20** |
| win | +200 | 0.60 | 0.51 | 0.45 | 0.27 | 0.41 | **0.24** |
| draw | −200 | 0.48 | 0.57 | 0.35 | 0.21 | 0.10 | **0.09** |
| draw | 0 | 0.50 | 0.54 | 0.43 | 0.29 | 0.09 | **0.10** |
| draw | +200 | 0.53 | 0.56 | 0.41 | 0.26 | 0.14 | **0.11** |

Reading the shifts (± ~0.05 sampling noise per cell, more because games cluster by position):

- **WDL → actual play-out (B):** draws match (0.54 vs 0.50). Wins come out 9 pts low: the 50% point sits ~+200 Elo above
  r50. Humans resign or flag lost positions; Maia has to mate, and stalemates/insufficient material cost 20–35% of B's
  win-target games.
- **The never-concede veto itself (B → E):** nothing for wins (by construction). About −11 pts for draws: a sampling
  opponent no longer throws away its winning chances.
- **Argmax vs sampling opponent (E → C):** the largest single effect, −25 pts for wins and −14 for draws. An argmax Maia
  plays far above "a human at R + 100".
- **The mistake rule (E → D, C → A):** small for wins (a mistake in a won endgame usually costs the result anyway). For
  draws it is −30 pts: 86–91% of draw attempts contain a move that drops below −150 cp somewhere in a long defence.
- **Net (A):** at R = r50 the design's attempt succeeds 20% (wins) and 10% (draws). Within ±200 Elo it never reaches 50%:
  for wins the 50% point is > +400 Elo above r50 (extrapolated), and for draws success is flat in R.
- Rank correlation between r50 and A's success at R = r50 across positions: 0.13 for wins (narrow r50 range) and 0.91 for
  draws. A draw position with a high r50 is *easier* under the design rules for a player at that rating than a low-r50
  one: the per-move mistake probability halves from 600 to 1400.

The judge is not the cause. Per-move labels at 50k vs 1M nodes disagree on 0.7% of 1,614 legal moves. Maia's
policy-weighted per-move mistake probability at r50 is 13.7% at 1M nodes (11.2% with a looser −250/+50 cp rule): 14.3%
for win targets, 10.7% for draws. Mistakes happen at a median user move of 6; 13% come on the first move.

### 3.3 The 95% threshold (simulation, all R pooled; "reach" = share of attempts at R = r50 that reach the threshold before
ending; "conv" = share of those that then finish with the target result)

| Target, variant | ≥ 0.80 reach / conv | ≥ 0.85 | ≥ 0.90 | ≥ 0.95 |
|---|---|---|---|---|
| win, A | 0.21 / 0.59 | 0.12 / 0.67 | 0.07 / 0.75 | **0.02** / 0.95 |
| draw, A | 0.11 / 0.56 | 0.09 / 0.68 | 0.07 / 0.76 | **0.06** / 0.76 |
| win, D | 0.39 / 0.68 | 0.28 / 0.74 | 0.15 / 0.77 | 0.04 / 0.96 |
| draw, D | 0.10 / 0.69 | 0.09 / 0.81 | 0.08 / 0.90 | 0.07 / 0.98 |
| win, B | 0.46 / 0.70 | 0.34 / 0.75 | 0.16 / 0.81 | 0.04 / 0.94 |
| draw, B | 0.47 / 0.88 | 0.43 / 0.92 | 0.40 / 0.94 | 0.35 / 0.98 |

In won attempts that ended in checkmate, Maia's chance peaked at a median of **0.876** (p25 0.82). For win targets, the
value head at (R, R + 100) rarely gives ≥ 0.95 before the mate itself. Reaching 95% is reliable (conversion 0.94–0.98)
but rare. When reached, it is first reached at a median ply of 42 (p90 76).

## 4. Calibration cost (finding a position's 50% Elo)

- **In-process, 5M, single calls, bisection over 0–3000 to 10 Elo:** 9.0 calls per position, 6.5 ms per call, **58 ms per
  position**. Batching across positions gets close to the batched cost of ~3.5 ms per evaluation (≈ 32 ms per position).
- 121-point grid, batched: 426 ms/position for 5M and 1,132 ms for 23M. That is needed only to check monotonicity; a
  coarse 9-point grid plus bisection covers it.
- **Over stock UCI:** there's no root WDL (§1.3). Calibration has to import the `maia3` package in-process, as the spike
  does, or patch the front end. This is a build-time-only cost; the app never calibrates.
- Pool scale: ~2.6M usable positions to fill the rare bands (§5.4) × 58 ms ≈ **42 CPU-hours** single-stream, or ~23 h
  batched on this 6-core box.

## 5. Mining funnel (first 300 MB of `lichess_db_standard_rated_2026-10.pgn.zst`)

The sample is 971,647 games, all from 2026-10-01: 1.02% of the month's 95,395,628 games, so the month scale is ×98.2. The
file is 30.98 GB and was streamed with an HTTP range request; nothing else was downloaded.

### 5.1 Method

- Header filter: `Event` starts with "Rated"; `TimeControl` base + 40 × inc ≥ 180 s (Lichess's blitz-or-slower estimate);
  correspondence dropped (no clock); both Elos 600–2800; result decided; Termination Normal or Time forfeit.
- Endgame: majors + minors (both sides, kings and pawns excluded) ≤ 6, as in the Lichess Divider. No piece-count limit, so
  the mean is ~15 pieces.
- Entry point: after a capture inside the endgame, the first position where the side to move isn't in check and the game's
  next move isn't a capture. The mover needs ≥ 30 s on the clock. Every capture can produce one entry point.
- Stockfish 50k nodes, 1 thread, Syzygy, mover's view: **win** if ≥ +300 cp or mating; **loss** if ≤ −300 or mated;
  **draw** if |cp| ≤ 50; otherwise grey (dropped). Labels at 50k nodes agree with 1M nodes on 98.8% of kept positions
  (0.1% flip class, 1.1% turn grey). On 56 positions with ≤ 5 pieces the labels matched the tablebases exactly. 200k nodes
  agree on 99.2%.
- Target: a win label gives target win (attack). A draw label gives target draw (hold). A loss label is unusable as is
  (the user would play the losing side). It could serve the other colour if the opponent moved first; not counted below.

### 5.2 Funnel

| Stage | Count (sample) | Share | Per month (×98.2) |
|---|---|---|---|
| Games | 971,647 | 100% | 95.4M |
| Header filters kept (bullet −36.9%, others −1%) | 604,504 | 62.2% | 59.4M |
| Reach the endgame | 375,302 | 62% of kept | 36.9M |
| Entry points | 1,560,886 | 4.2 per game reaching the endgame | 153M |
| After the ≥ 30 s clock filter (−15.9%) | 1,312,284 | from 331,929 games, 3.95 per game | 129M |
| Unique positions | 99.9% of entries | | |
| Stockfish class (8,000 random) | win 29.7%, draw 15.2%, loss 34.5%, grey 20.6% | **usable 44.9%** | ~58M |
| Speed of entries | blitz 70%, rapid 29%, classical 1% | | |

### 5.3 Where the usable positions land (r50 from Maia-5M; 3,592 usable of the 8,000 sample; per month = count × 16,108)

| r50 band | sample | ≈ per month | win / draw |
|---|---|---|---|
| < 0 (≥ 50% even at Elo 0) | 304 | 4.9M | 11 / 293 |
| 0–599 | 1,661 | 26.8M | mostly win |
| 600–699 | 327 | 5.3M | 289 / 38 |
| 700–799 | 267 | 4.3M | 228 / 39 |
| 800–899 | 190 | 3.1M | 156 / 34 |
| 900–999 | 122 | 2.0M | 100 / 22 |
| 1000–1099 | 90 | 1.4M | 73 / 17 |
| 1100–1199 | 46 | 740k | 38 / 8 |
| 1200–1299 | 29 | 470k | 25 / 4 |
| 1300–1399 | 29 | 470k | 21 / 8 |
| 1400–1499 | 32 | 515k | 26 / 6 |
| 1500–1599 | 20 | 320k | 15 / 5 |
| 1600–1699 | 17 | 275k | 10 / 7 |
| 1700–1799 | 18 | 290k | 7 / 11 |
| 1800–1899 | 7 | 113k | 2 / 5 |
| 1900–1999 | 8 | 129k | 4 / 4 |
| 2000–2099 | 12 | 193k | 1 / 11 |
| 2100–2199 | 14 | 226k | 3 / 11 |
| 2200–2299 | 16 | 258k | 2 / 14 |
| 2300–2399 | 20 | 322k | 0 / 20 |
| 2400–2499 | 14 | 226k | 0 / 14 |
| 2500–2599 | 19 | 306k | 0 / 19 |
| ≥ 2600 (artifact) | 240 | 3.9M | 0 / 240 |
| no crossing ≤ 3000 | 90 | 1.4M | 78 / 12 |

- **Every 100-pt band in 600–2600 gets ≥ ~100k candidates from one month**, about 20× the 5k target. Counts above 1700
  rest on 7–20 sample positions (±25–40%).
- Correlated positions: entries average 3.95 per game. Keeping only the first entry per game cuts bands ~2–10×
  (1800–2000: ~30k per 100-pt band per month), which is still enough. **Cap at 1–2 entries per game** rather than first-only.
- **Skew:** 55% of usable positions have r50 < 600. **Win targets with r50 > 2000 are almost absent (6 of 3,592); bands
  above 2200 hold draw targets only.** Lower the +300 cp win threshold, or mine harder material, if high-rated attacking
  positions are wanted.

### 5.4 Throughput and full-month cost (this machine)

- Parse and mine: **8,467 games/s** on 10 processes (python-chess). A month takes ~3.1 h of CPU. Download of the 31 GB
  file ran at ~0.6–1 MB/s from here; streaming without storing it works.
- Stockfish classify, 50k nodes: **72 positions/s** on 10 workers (SSE2 build; an AVX2 build is typically 2–3× faster).
  Classifying every entry of a month (129M) is out of reach (~3 weeks), so subsample. To fill the rarest band (≈ 0.09% of
  entries) to 5k takes ~5.7M entries → 22 h of Stockfish, then ~2.6M Maia calibrations (§4). Cheaper ordering: a Maia
  screen first (2 batched evaluations ≈ 7 ms; keep only positions with f(1500) < 0.5 for either target), then Stockfish
  only on those, and stop sampling a band once it has its 5k.

## 6. Per-move runtime cost in a session (over UCI)

15 calibrated positions × up to 10 user moves (134 opponent turns). The user side is a second Maia process (not timed).
Maia-5M opponent at MultiPV 10. Stockfish SSE2 build, 1 thread, 64 MB hash, Syzygy.

| Stockfish budget | User-move check | Opponent Maia `go` | Opponent checks | **Total per move** |
|---|---|---|---|---|
| 100k nodes | 140 ms (p90 183) | 31 ms (p90 37) | 137 ms | **304 ms** (p90 388) |
| 300k nodes | 394 ms (p90 527) | 31 ms | 344 ms | **735 ms** (p90 1,048) |
| 1M nodes | 1,144 ms (p90 1,650) | 31 ms | 986 ms | **2,021 ms** (p90 3,287) |

- The WDL reading is free: it comes from the opponent's `go` (§1.4) and was available on 134/134 turns.
- Opponent checks per turn: 1.00 here (no veto fired). In the simulation, draw targets had ≥ 1 veto in 26% of games, a
  mean of 1.85 per game. Each veto adds one Stockfish check.
- The judge doesn't need 1M nodes (§3.2: 50k vs 1M disagree on 0.7% of moves). **Recommend ~100–200k nodes with Threads ≥ 2
  on an AVX2 build: ≈ 0.1–0.2 s per move,** plus about 30 ms of Maia. With ≤ 5 pieces, Syzygy makes the check exact and
  near-instant.

## 7. Recommendations

1. **Band limits:** 600–2600; a padded "< 800" bottom band; 100-pt bands to 1400, then 200-pt bands; drop r50 ≥ 2600 and
   curves with more than one crossing in range. Pin Maia-5M (revision and sha256 in §1.2) and store it with the pool.
2. **Make the rating and the attempt measure the same thing.** At R = r50 the attempt currently succeeds 10–20%. The
   levers, in order of size:
   - **Have the opponent sample Maia's policy** (temperature 1; vetoed moves resampled) instead of argmax. It still never
     concedes the result. Win targets go from 0.20 to 0.40 at r50, matching Maia vs Maia (B). This is an implementation
     detail of "plays Maia's move"; decide it explicitly.
   - **Draw targets vs the mistake rule:** with any −150 cp drop failing, draw attempts succeed ~10% whatever the rating.
     Options: a looser draw judge (e.g. only a clear loss: ≤ −300 cp at the deeper search, or a tablebase loss), a short
     "hold N moves" goal, or rating draw positions by simulation.
   - **Correct r50 for the remaining gap:** with a sampling opponent, wins sit at ~0.40 at r50 and reach 50% at about
     **+200 to +300 Elo**. Either shift the stored rating of win targets by ~+250, or calibrate a per-target offset by
     simulation on a subsample (one attempt simulation ≈ 0.2–0.4 s on 10 cores). Glicko absorbs a constant offset but not
     one that differs by target type or level (§3.2: the draw-target correlation).
3. **Completion threshold:** **95% is the wrong default.** Even mated-out wins peak at a median chance of 0.88, and only
   2–6% of attempts at r50 ever show 95%. With a sampling opponent (D), **0.85** is reached ~7× more often than 0.95 for win targets
   (0.28 vs 0.04 at r50), but barely more for draw targets (0.09 vs 0.07), where the mistake rule ends attempts first.
   After reaching 0.85, the play-out still converts 74% (wins) / 81% (draws). If a high bar matters, add a second completion route: a
   Stockfish mate score or tablebase win for the user (attack), or N moves held (defence).
4. **Root WDL:** use the opponent's candidate lines (§1.4) with MultiPV ≥ 10. Ask CSSLab upstream for an `info string`
   root WDL line, which would also make Maia-only calibration over UCI possible.
5. **Mining:** the funnel above with ≤ 2 entries per game, a Maia pre-screen before Stockfish, and Stockfish 50k nodes
   for labels. One month is plenty for 600–2200. Above 2200 every band will be draw-only unless the win criteria change.

## 8. Risks found

- **Model dependence of ratings** above ~1400 (median 540 Elo between 5M and 23M). A Maia update re-rates the pool. Users
  must run exactly the pinned checkpoint, and UCI can't prove which one they run.
- **Packaging burden:** the user installs torch (≥ 1.1 GB, CPU index URL on Linux), git-installs maia3 (not on PyPI) and
  downloads a checkpoint from Hugging Face. AGPL-3.0 is fine as a separate UCI process.
- **No root WDL / no version in UCI** (§1.3–1.4).
- **The value head learned human outcomes** (resignations, flagging). It overstates "can actually mate" by ~9 pts for win
  targets.
- **Maia ignores the 50-move rule and repetition** (no counters in the encoding; history off by default). The app must
  enforce them, and Maia's chance can't see an approaching 50-move draw.
- **Few hard attacking positions:** win targets nearly all rate below 1500. Users above ~2000 would get defence-only work.
- **Spike limits:** one day of one month; 200 simulated games per cell from only 20 positions per target type; the user
  model is Maia sampling, a proxy for a person; Stockfish was the slow distro build. Running the official AVX2 binary was
  blocked by the session's permission policy, so its speed isn't measured here.

## 9. Fixed opponent (follow-up round, 2026-11-06)

This round re-measures the design after the decisions taken on §7:
- **Opponent:** Maia-3 5M at a **fixed** Elo O. It samples its policy (temperature 1), and vetoed moves (ones that give
  away its result) are resampled.
- **Rating:** r50 = the user Elo R with a 50% chance of the target result against O. A per-target / per-band offset is
  fitted by simulation.
- **Draw mistake rule:** loosened to a move into a clear loss.
- **Completion:** chance ≥ 0.85, or a second route.
- **Win label:** +200 cp.

Same data as before: the 8,000 Stockfish-scored entry points of §5, relabelled from their stored 50k-node scores. Win is
≥ +200 cp or mate, draw |cp| ≤ 50, loss ≤ −200. That leaves 3,926 usable (2,709 win, 1,217 draw), against 3,592 before.
f_O(R) = P_target at (SelfElo R, OppoElo O) on a 50-Elo grid.

**Short answer: use O = 2400.** The user side's Maia is conditioned on OppoElo = O. Positions are rated with the value
head plus a simulated offset. Draw targets complete after **N = 10** user moves held. Under these rules, an attempt at
R = r50 succeeds **45% (win) / 44% (draw)**, against 20% / 10% for the §3.2 design. The offsets that bring it to 50% are
small: **about +50 Elo for win targets and +100 for draw targets.** 100-pt bands are now fine across 600–2600.

### 9.1 Steepness against a fixed opponent

Median slope of f at r50, per 100 Elo, by r50 band. O = 2200 and 2400 use all 3,926 positions; O = 2000 uses a 1,500
subsample. Compared with the old R vs R + 100 definition (§2.3):

| r50 band | old (R vs R+100) | O = 2000 | O = 2200 | **O = 2400** |
|---|---|---|---|---|
| 0–399 | 0.063 | 0.142 | 0.166 | 0.160 |
| 400–799 | 0.051 | 0.062 | 0.109 | 0.131 |
| 800–1199 | 0.031 | 0.031 | 0.033 | 0.060 |
| 1200–1599 | 0.017 | 0.028 | 0.021 | 0.027 |
| 1600–1999 | 0.010 | 0.074 | 0.072 | 0.054 |
| 2000–2399 | 0.012 | 0.084 | 0.086 | 0.089 |
| 2400–2799 | (artifact) | 0.033 (n=3) | 0.076 (n=21) | 0.104 (n=212) |

- f is **5–9× steeper** than before in the upper bands (r50 1600+) and 2–3× steeper in the lower ones. The exception is a
  valley about 600–1200 Elo below O (r50 1200–1599 for O = 2200 and 2400). There the slope is 0.02–0.03, barely above
  the old one.
- Curves cross 0.5 more than once for 2.4% of positions (O = 2400), 3.4% (2200) and 4.9% (2000).
- The **top of the scale is about O + 200**. Positions where the user needs to be *stronger* than O for 50% are rare,
  because the label already gives the user an edge. 42% of positions pile up just below O (2000–2399 for O = 2400). These
  are mostly complex, many-piece endgames that play as "about even if you're about as strong as the opponent".

5M vs 23M r50 under a fixed O (as in §2.4; 400-position sample each):

| 5M r50 band | O = 2200: median \|d\| (mean d) | O = 2400: median \|d\| (mean d) |
|---|---|---|
| 400–800 | 404 (+9) | 560 (−192) |
| 800–1200 | 763 (+161) | 658 (−88) |
| 1200–1600 | 388 (+36) | 960 (−390) |
| 1600–2000 | 93 (−119) | 166 (−327) |
| 2000–2600 | **42** (−28) | **67** (−122) |
| all | 101; Spearman 0.835 | 133; Spearman 0.790 |

The disagreement has flipped. Near O the models agree closely; old high-band disagreement was median 540, now 42–67. At
gaps of 800+ Elo they disagree by 400–960 Elo. This is the out-of-distribution problem in another form: the two value
heads extrapolate large gaps differently. The ratings of the lower bands are 5M-defined, so 5M must be pinned (§9.5).

### 9.2 The value head at large gaps

**Real games** (`gapcal.py`; mined entry points stratified by gap = opponent − mover, up to 2,500 per bucket). Expected
score: actual vs predicted at (mover, opponent) and at the peer conditioning (mover, mover):

| gap | n | actual | Maia (R, O) | Maia (R, R) |
|---|---|---|---|---|
| ≤ −800 | 1,062 | 0.886 | 0.927 | 0.790 |
| −800…−500 | 2,500 | 0.852 | 0.876 | 0.744 |
| −500…−300 | 2,500 | 0.731 | 0.782 | 0.652 |
| −300…−100 | 2,500 | 0.610 | 0.640 | 0.570 |
| ±100 | 2,500 | 0.475 | 0.508 | 0.508 |
| 100…300 | 2,500 | 0.361 | 0.373 | 0.446 |
| 300…500 | 2,500 | 0.260 | 0.230 | 0.374 |
| 500…800 | 2,500 | 0.144 | 0.151 | 0.304 |
| ≥ 800 | 1,247 | 0.088 | 0.102 | 0.293 |

Up to the gaps Lichess produces (~800+), the **(R, O) conditioning stays calibrated within 0.05**, and its Brier score is
lower in every bucket. The peer conditioning ignores the opponent and misses by up to 0.2.

**Simulated play-outs to 1,800 Elo gaps** (`sim2.py cal`; O = 2200, R = 400…2200 in steps of 300; 20 win + 20 draw
positions; 6 games per position, R and condition, so 120 games per cell; full play-out, no mistake rule; cap 160 plies
then Stockfish adjudication). Three conditionings: user (R, O) with opponent (O, R); user (R, O) with opponent (O, O);
user (R, R) with opponent (O, R). Each compares the predicted chance at the same conditioning with the play-out success.

| Gap O − R | win: pred (R,O) | win: actual (R,O)/(O,R) | draw: pred (R,O) | draw: actual (R,O)/(O,R) | win: pred (R,R) | win: actual | draw: pred (R,R) | draw: actual |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.81 | 0.59 | 0.69 | 0.54 | 0.81 | 0.68 | 0.69 | 0.56 |
| 300 | 0.63 | 0.62 | 0.48 | 0.53 | 0.77 | 0.66 | 0.66 | 0.54 |
| 600 | 0.52 | 0.46 | 0.38 | 0.38 | 0.72 | 0.52 | 0.63 | 0.42 |
| 900 | 0.50 | 0.37 | 0.38 | 0.28 | 0.69 | 0.40 | 0.63 | 0.43 |
| 1200 | 0.46 | 0.33 | 0.36 | 0.35 | 0.65 | 0.35 | 0.64 | 0.35 |
| 1500 | 0.38 | 0.18 | 0.28 | 0.25 | 0.58 | 0.18 | 0.66 | 0.28 |
| 1800 | 0.17 | 0.13 | 0.18 | 0.20 | 0.47 | 0.08 | 0.64 | 0.20 |

Mean |predicted − actual| over the 14 cells: **(R, O) user with (O, R) opponent 0.083**, (R, O) with (O, O) 0.099,
**(R, R) peer 0.258**.

- **Condition the user side on OppoElo = O.** The peer conditioning predicts nearly the same chance at every gap (its value
  head never sees how strong O is) and overstates success by up to 0.44.
- With (R, O), **draw targets are calibrated at every gap ≥ 300** (within ±0.1; at gap 0 the prediction is 0.15 high). **Win targets are overpredicted** by 0.06–0.26
  at gaps of 600–1500. Above ~800 Elo of gap the value head is optimistic about converting a win against a much stronger
  defender, as feared. Even at gap 0 the full play-out falls short (the resignation effect of §3.2).
- The opponent's own OppoElo (R or O) makes no measurable difference (±0.045 noise per cell). Configure the opponent as
  **SelfElo = O, OppoElo = R** anyway: its MultiPV candidate lines then carry the user's chance at exactly (R, O) for free
  (§1.4).

**How to rate and how to read the chance in play:**
- **Rating:** r50 from the value head at (R, O), which is cheap (~3.5 ms per evaluation batched; bisection ≈ 60 ms per
  position). Add the **simulation-fitted offset per target and band**. The value head gets the order and slope right but
  not the level at large gaps, and 5M/23M disagree there (§9.1). Simulating every position isn't needed (§9.3 shows the
  offsets are small and fairly even). The fitting cost is ~0.45 s per simulated attempt on 10 cores: ±0.05 per band and
  target needs ~1,200 attempts, ≈ 6 h for 20 bands × 2 targets.
- **In-play chance:** the value head at (R, O), read from the opponent's candidate lines. Its optimism for wins at large
  gaps is acceptable because the threshold is followed by a high conversion rate (§9.3).

### 9.3 Success under the new rules

`sim2.py rules`, O = 2400. 48 positions (24 win, 24 draw) stratified across r50 bands 600–2600 (≤ 3 per 200-pt band and
target, single 0.5-crossing). R = r50 − 200 / r50 / r50 + 200, 10 attempts each, so 240 per cell.
- **User:** Maia-5M sampling at (R, O).
- **Opponent:** Maia-5M sampling at (O, O), with the veto at +150 cp for draw targets.
- **Judge:** Stockfish 50k nodes + Syzygy.
- **Mistakes:** win target when the user drops below +100 cp (the +200 label's hysteresis, kept at half the label);
  draw target only at ≤ −300 cp (tablebase losses included).
- **Completion:** the first of: chance ≥ 0.85 at a user turn; *win:* Stockfish mate or tablebase win for the user after
  the user's move (≥ 19,000 cp); *draw:* N user moves held; or the game ending with the target result. A mistake before
  completion is a failure.

The attempt was played to the end to measure what happens after the threshold.

| Target | R − r50 | **success** | reaches 0.85 | then converts | completed by | failed by |
|---|---|---|---|---|---|---|
| win | −200 | 0.41 | 0.24 | 0.79 | mate/TB 55, chance 44 | mistake 139, no completion 2 |
| win | 0 | **0.45** | 0.34 | 0.70 | chance 59, mate/TB 50 | mistake 129, none 2 |
| win | +200 | 0.65 | 0.57 | 0.70 | chance 107, mate/TB 49 | mistake 82, none 2 |
| draw (N=10) | −200 | 0.42 | 0.09 | 0.86 | held 74, game end 21, chance 6 | mistake 139 |
| draw (N=10) | 0 | **0.44** | 0.12 | 0.93 | held 75, game end 19, chance 12 | mistake 134 |
| draw (N=10) | +200 | 0.56 | 0.27 | 0.66 | held 83, chance 32, game end 20 | mistake 105 |

**Offsets to 50%** (linear between the measured points): **win +47 Elo**. Draw: **+97 (N = 10)**, +171 (N = 15), about
+280 (N = 20, extrapolated) and about +310 (N = 30, extrapolated). At R = r50, draw success is 0.44 / 0.35 / 0.30 / 0.26
for N = 10 / 15 / 20 / 30.

- **Pick N = 10 user moves held** for the defence goal. Held-N completes 71% of successful draw attempts at r50. Longer
  holds mostly measure stamina: going from 10 to 15 moves costs 9 pts of success at r50, and each further 5 moves
  costs ~2–5 pts.
- **The second routes matter:** for win targets the mate/tablebase route completes ~46% of successes at r50. The chance
  reaches 0.85 in only 34% of attempts at r50, and conversion after 0.85 is 0.70–0.79 (wins) and 0.66–0.93 (draws).
- Success at R = r50 by r50 band (N = 10): win 0.42 (600–1199), 0.41 (1200–1799), 0.47 (1800–2399), 0.65 (2400+, 20
  attempts). Draw 0.39, 0.42, 0.53, 0.40. That is roughly even (each cell rests on 2–8 positions): per-band offsets
  within about ±100 Elo of the per-target ones.
- Mistakes are still the main way to fail: ~55% of attempts at r50. Mistake judging and its threshold matter more than
  anything else for difficulty.
- Draw targets: the sampling opponent hits the veto in 31% of games, 3.1 vetoes per game. Each veto costs one extra
  Stockfish check (§6).

### 9.4 Positions per band with O = 2400 and the +200 cp win label

All 3,926 usable positions, r50 against O = 2400. Per month = count × 16,108 (§5.3 scale).

| r50 band | count | ≈ per month | win / draw |
|---|---|---|---|
| < 600 | 556 | 9.0M | 538 / 18 |
| 600–699 | 240 | 3.9M | 231 / 9 |
| 700–799 | 254 | 4.1M | 240 / 14 |
| 800–899 | 197 | 3.2M | 174 / 23 |
| 900–999 | 138 | 2.2M | 111 / 27 |
| 1000–1099 | 110 | 1.8M | 83 / 27 |
| 1100–1199 | 93 | 1.5M | 67 / 26 |
| 1200–1299 | 86 | 1.4M | 69 / 17 |
| 1300–1399 | 72 | 1.2M | 55 / 17 |
| 1400–1499 | 43 | 690k | 30 / 13 |
| 1500–1599 | 29 | 470k | 19 / 10 |
| 1600–1699 | 26 | 420k | 18 / 8 |
| 1700–1799 | 30 | 480k | 24 / 6 |
| 1800–1899 | 44 | 710k | 35 / 9 |
| 1900–1999 | 132 | 2.1M | 102 / 30 |
| 2000–2099 | 311 | 5.0M | 216 / 95 |
| 2100–2199 | 423 | 6.8M | 260 / 163 |
| 2200–2299 | 455 | 7.3M | 202 / 253 |
| 2300–2399 | 462 | 7.4M | 142 / 320 |
| 2400–2499 | 157 | 2.5M | 53 / 104 |
| 2500–2599 | 39 | 630k | 19 / 20 |
| ≥ 2600 | 21 | 340k | 13 / 8 |
| never ≤ 3000 | 8 | 130k | 8 / 0 |

- **Every 100-pt band from 600 to 2600 has ≥ ~420k candidates a month**, 80× the 5k target. With one entry per game (up
  to a 10× cut, §5.3) it is still ≥ ~40k. The thinnest bands are the 1500–1800 valley and 2500–2599.
- **Win targets now appear in every band**: 30–70% of each band above 2000, and 19 of 39 at 2500–2599. With +200 cp and
  a fixed opponent the high bands are no longer defence-only.
- **Band widths: 100-pt bands are fine across 600–2600.** The slope is ≥ 0.05 per 100 Elo outside the 1200–1800 valley
  and 0.03 inside it, against 0.01–0.02 before. Near O the models agree within ~70 Elo. At the low end the 5M/23M
  disagreement is large, so those ratings are 5M-specific; that doesn't argue for wider bands as long as the model is
  pinned. Keep a padded bottom band (< 700) and cap the top at 2600: r50 ≥ 2600 is thin and above the training range.

### 9.5 Recommendations (changes to §7)

1. **O = 2400.** The scale tops out at about O + 200, so 2400 is the lowest O that fills bands up to 2600. O = 2200 tops
   out at ~2400; 2000 at ~2200. A higher O would put the opponent itself in the sparse top bin of Maia's training data,
   and widen every user's gap further into the region where the value head is optimistic (§9.2).
2. **Conditioning:** user side (policy for simulation, value for chance and rating) at **SelfElo R, OppoElo O**. Opponent
   at **SelfElo O, OppoElo R** with MultiPV ≥ 10, so the chance comes from its candidate lines. Never use the peer
   conditioning.
3. **Rating = value-head r50 at (R, O) + a simulated offset per target and band.** Starting values: **+50 (win), +100
   (draw)**, then refit per band on ~1,200 attempts each (≈ 6 h). Replaces §7.2.
4. **Completion:** chance ≥ 0.85; or a Stockfish mate / tablebase win for the user (attack); or **10 user moves held**
   (defence). Replaces §7.3.
5. **Bands:** 100-pt bands over 600–2600 with a padded bottom band; drop r50 ≥ 2600 and multi-crossing curves. Replaces
   the 200-pt advice of §2.5 and §7.1.
6. **Pin Maia-5M**, now for the lower bands: at gaps ≥ 800 the 5M and 23M ratings differ by 400–960 Elo.
7. **Mining** is unchanged (§7.5), except the win label is +200 cp. Usable share rises from 44.9% to 49.1%.

### 9.6 Risks and limits of this round

- **Large gaps are extrapolation.** Lichess data reaches gaps of ~800+ and is calibrated there. Beyond that only
  simulation backs the ratings, and the user model in those simulations is Maia-5M itself. For a real 800-rated human
  facing a 2400 opponent, nothing here proves the 5M ratings right; the 23M disagreement shows the uncertainty. Glicko
  absorbs a consistent bias, but a band-dependent one only shows up in real users' results. Log per-attempt outcomes with
  the position's rating at the time (already planned) so the offsets can be refit from real data later.
- **A sampling opponent is random:** the same position can play out differently on a retry. That is intended
  (human-like), but replays aren't reproducible unless the seed is stored.
- **Noise:** the offsets rest on 48 positions (240 attempts per cell; position clustering makes the error larger than
  binomial). They are starting values, not final numbers.
- The gap-calibration simulation used O = 2200 and the rules simulation used O = 2400; the conclusions about conditioning
  don't depend on O.

## Appendix: scripts (`scripts/spikes/endgames/`, run with `~/.local/share/maia3-spike/venv/bin/python`)

Removed from the repository in card 11 (they used python-chess); the results above stay.

| Script | Purpose |
|---|---|
| `uci_bench.py <5m\|23m> [multipv]` | UCI options, startup and `go` latency |
| `maia_lib.py` | in-process batched Maia: root WDL and policy |
| `sweep.py <entries> <model>` | Elo sweep, continuity, OppoElo effect |
| `mine.py <pgn.zst> <out>` | header filter, endgame entry points |
| `sf_classify.py <in> <out> <nodes>` | Stockfish labels, grey-zone drop |
| `calibrate.py <sf.jsonl> <model> <out>` | WDL vs game results; f(R) curves, r50/r95 |
| `analyse.py bands\|sim …` | band histogram, simulation tables |
| `flat.py`, `models_cmp.py`, `judge_noise.py` | signal strength, 5M vs 23M plus bisection cost, judge noise |
| `sim.py <cal> <out> [n] [games] [nodes] [variants]` | attempt simulation, variants A–E |
| `session_cost.py <cal> [n] [plies] [nodes] [multipv]` | per-move cost over UCI |
| `fixedcal.py <sf.jsonl> <model> <out> <O,..>` | §9: +200 cp relabel, f(R) against fixed O |
| `models_cmp_fixed.py <fix> <O,..>` | §9: 5M vs 23M r50 against fixed O |
| `gapcal.py <entries>` | §9: value head vs real games by rating gap |
| `sim2.py cal\|rules …` | §9: fixed sampling opponent: gap calibration, new-rules attempts |
| `fixan.py curves\|cal\|rules …` | §9 tables |
