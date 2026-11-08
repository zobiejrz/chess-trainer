"""Spike §9: r50 against a fixed O, 5M vs 23M, by band.

usage: python -I models_cmp_fixed.py <fix.jsonl> <O,O,..> [n]
"""

from __future__ import annotations

import json
import random
import statistics
import sys

from fixedcal import crossing, curves
from maia_lib import Maia


def main() -> None:
    rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
    olist = [int(x) for x in sys.argv[2].split(",")]
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 400
    m = Maia("23m")
    for O in olist:
        k = f"r50_{O}"
        random.seed(13)
        sel = random.sample([r for r in rows if r.get(k) is not None and 400 <= r[k] <= 2600], n)
        cv = curves(m, sel, O)
        pairs = []
        for r, c in zip(sel, cv):
            x, _ = crossing(c, 0.5)
            if x is not None and x >= 0:
                pairs.append((r[k], x))
        d = [b - a for a, b in pairs]
        ad = sorted(abs(x) for x in d)

        def rk(v: list[float]) -> list[int]:
            o = sorted(range(len(v)), key=lambda i: v[i])
            out = [0] * len(v)
            for j, i in enumerate(o):
                out[i] = j
            return out

        rho = statistics.correlation(rk([p[0] for p in pairs]), rk([p[1] for p in pairs]))
        print(f"O={O}: n={len(pairs)} mean d {statistics.mean(d):+.0f}, median |d| {statistics.median(ad):.0f}, "
              f"p90 {ad[9 * len(ad) // 10]:.0f}, Spearman {rho:.3f}", flush=True)
        for lo, hi in ((400, 800), (800, 1200), (1200, 1600), (1600, 2000), (2000, 2600)):
            dd = sorted(abs(b - a) for a, b in pairs if lo <= a < hi)
            sd = [b - a for a, b in pairs if lo <= a < hi]
            if dd:
                print(f"  5M r50 {lo}-{hi}: n={len(dd)} median |d| {statistics.median(dd):.0f}, mean d {statistics.mean(sd):+.0f}")


if __name__ == "__main__":
    main()
