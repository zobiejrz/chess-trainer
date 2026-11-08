"""Spike: r50 stability across models (5M vs 23M) and timing of a bisection calibration.

usage: python -I models_cmp.py <calibrated.jsonl> [n]
"""

from __future__ import annotations

import json
import random
import statistics
import sys
import time

import chess

from calibrate import crossing
from maia_lib import Maia

GRID = list(range(0, 3001, 25))


def target(r: dict, w: tuple[float, float, float]) -> float:
    return w[0] if r["sf_class"] == "win" else w[0] + w[1]


def main() -> None:
    rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    random.seed(11)
    sel = random.sample([r for r in rows if r["r50"] is not None and 600 <= r["r50"] <= 2600], n)
    boards = [chess.Board(r["fen"]) for r in sel]
    m = Maia("23m")
    toks = [m.tokens(b) for b in boards]
    curves: list[list[float]] = [[] for _ in sel]
    t0 = time.perf_counter()
    for e in GRID:
        w, _ = m.evaluate(boards, [e] * n, [e + 100] * n, tokens=toks)
        for c, r, x in zip(curves, sel, w):
            c.append(target(r, x))
    dt = time.perf_counter() - t0
    print(f"23M grid: {1000 * dt / n:.0f} ms/position for {len(GRID)} points (batched)")
    d = []
    pairs = []
    for r, c in zip(sel, curves):
        r50, _ = crossing(c, 0.5)
        if r50 is not None and r50 >= 0:
            d.append(r50 - r["r50"])
            pairs.append((r["r50"], r50))
    ad = sorted(abs(x) for x in d)
    print(f"r50(23M) - r50(5M): n={len(d)} mean {statistics.mean(d):+.0f}, median |d| {statistics.median(ad):.0f}, "
          f"p75 {ad[3 * len(ad) // 4]:.0f}, p90 {ad[9 * len(ad) // 10]:.0f}; "
          f"23M has no crossing in 0..3000 for {n - len(d)}")
    # rank correlation
    def ranks(v: list[float]) -> list[float]:
        o = sorted(range(len(v)), key=lambda i: v[i])
        rk = [0.0] * len(v)
        for k, i in enumerate(o):
            rk[i] = k
        return rk

    a, b = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
    print(f"Spearman rho(5M, 23M) on r50: {statistics.correlation(a, b):.3f}")
    for lo, hi in ((600, 1000), (1000, 1400), (1400, 2000), (2000, 2600)):
        dd = sorted(abs(y - x) for x, y in pairs if lo <= x < hi)
        if dd:
            print(f"  5M r50 {lo}-{hi}: n={len(dd)}, median |d| {statistics.median(dd):.0f}")

    # bisection cost with single (unbatched) calls, 5M
    m5 = Maia("5m")
    t0 = time.perf_counter()
    calls = 0
    for r, b in list(zip(sel, boards))[:100]:
        lo, hi = 0, 3000
        tok = [m5.tokens(b)]
        while hi - lo > 10:
            mid = (lo + hi) // 2
            w, _ = m5.evaluate([b], [mid], [mid + 100], tokens=tok)
            calls += 1
            if target(r, w[0]) < 0.5:
                lo = mid
            else:
                hi = mid
    dt = time.perf_counter() - t0
    print(f"5M bisection to 10 Elo, single calls: {calls / 100:.1f} calls/position, "
          f"{1000 * dt / 100:.0f} ms/position, {1000 * dt / calls:.1f} ms/call")


if __name__ == "__main__":
    main()
