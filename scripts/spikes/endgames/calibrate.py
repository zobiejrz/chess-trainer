"""Spike: WDL quality vs real games (item 3a), 50% / 95% Elo per position (items 2, 4, 5).

usage: python -I calibrate.py <sf_classified.jsonl> <model> <out.jsonl>

Target for the mover: 'win' -> P(win), 'draw' -> P(win) + P(draw) (holds at least a draw).
f(R) = P_target(SelfElo = R, OppoElo = R + 100), evaluated on R = 0..3000 step 25.
"""

from __future__ import annotations

import json
import math
import sys
import time
from collections import defaultdict

import chess

from maia_lib import Maia

GRID = list(range(0, 3001, 25))


def crossing(fs: list[float], level: float) -> tuple[float | None, int]:
    """First R where f crosses `level` upward (linear interpolation) and the number of crossings."""
    first = None
    n = 0
    for i in range(1, len(fs)):
        a, b = fs[i - 1], fs[i]
        if (a < level) != (b < level):
            n += 1
            if first is None and a < level <= b:
                first = GRID[i - 1] + (level - a) / (b - a) * (GRID[i] - GRID[i - 1])
    if fs[0] >= level:
        first = -1.0  # already above at the lowest Elo
    return first, n


def main() -> None:
    src, model, dst = sys.argv[1], sys.argv[2], sys.argv[3]
    rows = [json.loads(line) for line in open(src, encoding="utf-8")]
    m = Maia(model)
    boards = [chess.Board(r["fen"]) for r in rows]
    toks = [m.tokens(b) for b in boards]

    # --- 3a: WDL at the players' real ratings vs the game result ------------------------
    wdl, _ = m.evaluate(boards, [r["mover_elo"] for r in rows], [r["opp_elo"] for r in rows], tokens=toks)
    by = defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])  # n, E_pred, E_act, brier, ll, pw, aw
    rel = defaultdict(lambda: [0, 0.0, 0.0])
    for r, (w, d, l) in zip(rows, wdl):
        s = r["mover_score"]
        actual = (1.0 if s == 1 else 0.0, 1.0 if s == 0.5 else 0.0, 1.0 if s == 0 else 0.0)
        e = w + 0.5 * d
        bucket = min(max((r["mover_elo"] // 200) * 200, 600), 2600)
        for key in (bucket, "all"):
            x = by[key]
            x[0] += 1
            x[1] += e
            x[2] += s
            x[3] += sum((p - q) ** 2 for p, q in zip((w, d, l), actual))
            x[4] += -math.log(max(1e-6, (w, d, l)[actual.index(1.0)]))
            x[5] += w
            x[6] += actual[0]
        dec = min(int(w * 10), 9)
        rel[dec][0] += 1
        rel[dec][1] += w
        rel[dec][2] += actual[0]
    print("WDL at real ratings vs game result (all mined entries, incl. SF grey/loss)")
    print("bucket   n     E[pred] E[act]  P(win)pred P(win)act Brier  logloss")
    for k in sorted(by, key=lambda k: (k == "all", k)):
        n, ep, ea, br, ll, pw, aw = by[k]
        print(f"{str(k):6} {n:6d}  {ep / n:.3f}   {ea / n:.3f}   {pw / n:.3f}     {aw / n:.3f}    {br / n:.3f}  {ll / n:.3f}")
    print("reliability of P(win): decile  n  mean pred  actual")
    for k in sorted(rel):
        n, p, a = rel[k]
        print(f"  {k / 10:.1f}-{(k + 1) / 10:.1f} {n:6d}  {p / n:.3f}  {a / n:.3f}")
    # by SF class
    print("by Stockfish class: n, mean P(target) at real ratings, actual target rate")
    for cls in ("win", "draw", "loss"):
        sel = [(r, x) for r, x in zip(rows, wdl) if r["sf_class"] == cls]
        if not sel:
            continue
        if cls == "win":
            pt = [x[0] for _, x in sel]
            at = [r["mover_score"] == 1 for r, _ in sel]
        elif cls == "draw":
            pt = [x[0] + x[1] for _, x in sel]
            at = [r["mover_score"] >= 0.5 for r, _ in sel]
        else:
            pt = [x[2] for _, x in sel]
            at = [r["mover_score"] == 0 for r, _ in sel]
        print(f"  {cls:5} {len(sel):5d}  {sum(pt) / len(pt):.3f}  {sum(at) / len(at):.3f}")

    # --- 50% / 95% Elo per usable position --------------------------------------------
    usable = [i for i, r in enumerate(rows) if r["sf_class"] in ("win", "draw")]
    t0 = time.perf_counter()
    curves: dict[int, list[float]] = {i: [] for i in usable}
    ub = [boards[i] for i in usable]
    ut = [toks[i] for i in usable]
    for e in GRID:
        w, _ = m.evaluate(ub, [e] * len(ub), [e + 100] * len(ub), tokens=ut)
        for i, (pw, pd, _pl) in zip(usable, w):
            curves[i].append(pw if rows[i]["sf_class"] == "win" else pw + pd)
    dt = time.perf_counter() - t0
    print(f"\ngrid calibration: {len(usable)} positions x {len(GRID)} Elo points in {dt:.1f}s "
          f"= {1000 * dt / len(usable):.1f} ms/position (batched, 5 threads default)")
    with open(dst, "w", encoding="utf-8") as f:
        for i in usable:
            r = rows[i]
            r50, n50 = crossing(curves[i], 0.5)
            r95, n95 = crossing(curves[i], 0.95)
            r["curve"] = [round(x, 4) for x in curves[i]]
            r["r50"], r["n50"], r["r95"], r["n95"] = r50, n50, r95, n95
            f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
