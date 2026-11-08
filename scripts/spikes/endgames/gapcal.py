"""Spike §9: is Maia's value head calibrated at large rating gaps? Real Lichess games.

usage: python -I gapcal.py <entries.jsonl> [per_bucket]

Stratified sample of mined entry points by gap = opp_elo - mover_elo. Compares the mover's
expected score and P(win) from Maia at (mover, opp) and at the peer conditioning
(mover, mover) with the game result.
"""

from __future__ import annotations

import json
import random
import sys
from collections import defaultdict

import chess

from maia_lib import Maia

BUCKETS = [(-3000, -800), (-800, -500), (-500, -300), (-300, -100), (-100, 100), (100, 300), (300, 500),
           (500, 800), (800, 3000)]


def bucket(g: int) -> tuple[int, int] | None:
    for lo, hi in BUCKETS:
        if lo <= g < hi:
            return (lo, hi)
    return None


def main() -> None:
    per = int(sys.argv[2]) if len(sys.argv) > 2 else 2500
    pools: dict[tuple[int, int], list[dict]] = defaultdict(list)
    random.seed(4)
    with open(sys.argv[1], encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            b = bucket(r["opp_elo"] - r["mover_elo"])
            if b is None:
                continue
            p = pools[b]
            # reservoir sample per bucket
            p.append(r) if len(p) < per else (p.__setitem__(random.randrange(len(p)), r) if random.random() < 0.02 else None)
    m = Maia("5m")
    print("gap(opp-mover)    n     actual E  | (mover,opp): E   P(win) act P(win) Brier | (mover,mover): E  P(win) Brier")
    for b in BUCKETS:
        rows = pools.get(b, [])
        if not rows:
            continue
        boards = [chess.Board(r["fen"]) for r in rows]
        res = {}
        for name, oe in (("gap", [r["opp_elo"] for r in rows]), ("peer", [r["mover_elo"] for r in rows])):
            w, _ = m.evaluate(boards, [r["mover_elo"] for r in rows], oe)
            e = sum(x[0] + 0.5 * x[1] for x in w) / len(w)
            pw = sum(x[0] for x in w) / len(w)
            br = 0.0
            for r, x in zip(rows, w):
                s = r["mover_score"]
                a = (float(s == 1), float(s == 0.5), float(s == 0))
                br += sum((p - q) ** 2 for p, q in zip(x, a))
            res[name] = (e, pw, br / len(w))
        act = sum(r["mover_score"] for r in rows) / len(rows)
        aw = sum(r["mover_score"] == 1 for r in rows) / len(rows)
        g, p = res["gap"], res["peer"]
        print(f"{str(b):16} {len(rows):5d}  {act:.3f}    |  {g[0]:.3f}  {g[1]:.3f}  {aw:.3f}  {g[2]:.3f} |  "
              f"{p[0]:.3f}  {p[1]:.3f}  {p[2]:.3f}")


if __name__ == "__main__":
    main()
