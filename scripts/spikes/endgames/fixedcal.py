"""Spike §9: f(R) against a FIXED opponent Elo O; +200 cp win label.

usage: python -I fixedcal.py <sf_classified.jsonl> <model> <out.jsonl> <O,O,...> [n_sub] [seed]

Relabels with WIN >= +200 cp (or mate), DRAW |cp| <= 50, LOSS <= -200, grey otherwise (from
the stored 50k-node scores). For each usable position and each O: f_O(R) = P_target at
(SelfElo R, OppoElo O), R = 0..3000 step 50. The first O runs on every usable position,
the others on a random subsample of n_sub.
"""

from __future__ import annotations

import json
import random
import sys
import time

import chess

from maia_lib import Maia

GRID = list(range(0, 3001, 50))


def relabel(r: dict) -> str:
    if r["mate"] is not None:
        return "win" if r["mate"] > 0 else "loss"
    cp = r["cp"]
    if cp >= 200:
        return "win"
    if cp <= -200:
        return "loss"
    if abs(cp) <= 50:
        return "draw"
    return "grey"


def crossing(fs: list[float], level: float) -> tuple[float | None, int]:
    first, n = None, 0
    for i in range(1, len(fs)):
        a, b = fs[i - 1], fs[i]
        if (a < level) != (b < level):
            n += 1
            if first is None and a < level <= b:
                first = GRID[i - 1] + (level - a) / (b - a) * (GRID[i] - GRID[i - 1])
    if fs[0] >= level:
        first = -1.0
    return first, n


def curves(m: Maia, rows: list[dict], O: int) -> list[list[float]]:
    boards = [chess.Board(r["fen"]) for r in rows]
    toks = [m.tokens(b) for b in boards]
    out: list[list[float]] = [[] for _ in rows]
    for e in GRID:
        for s in range(0, len(rows), 1024):
            w, _ = m.evaluate(boards[s:s + 1024], [e] * len(boards[s:s + 1024]), [O] * len(boards[s:s + 1024]),
                              tokens=toks[s:s + 1024])
            for i, (pw, pd, _pl) in enumerate(w, start=s):
                out[i].append(pw if rows[i]["target"] == "win" else pw + pd)
    return out


def main() -> None:
    src, model, dst, olist = sys.argv[1], sys.argv[2], sys.argv[3], [int(x) for x in sys.argv[4].split(",")]
    n_sub = int(sys.argv[5]) if len(sys.argv) > 5 else 1500
    seed = int(sys.argv[6]) if len(sys.argv) > 6 else 2
    rows = [json.loads(line) for line in open(src, encoding="utf-8")]
    for r in rows:
        r["target"] = relabel(r)
    usable = [r for r in rows if r["target"] in ("win", "draw")]
    print(f"relabelled (+200): usable {len(usable)}/{len(rows)}; "
          f"win {sum(r['target'] == 'win' for r in usable)}, draw {sum(r['target'] == 'draw' for r in usable)}")
    random.seed(seed)
    sub_idx = set(random.sample(range(len(usable)), min(n_sub, len(usable))))
    m = Maia(model)
    for k, O in enumerate(olist):
        sel = [i for i in range(len(usable)) if k == 0 or i in sub_idx]
        t0 = time.perf_counter()
        cv = curves(m, [usable[i] for i in sel], O)
        print(f"O={O}: {len(sel)} positions in {time.perf_counter() - t0:.0f}s", flush=True)
        for i, c in zip(sel, cv):
            r50, n50 = crossing(c, 0.5)
            usable[i][f"c{O}"] = [round(x, 4) for x in c]
            usable[i][f"r50_{O}"] = r50
            usable[i][f"n50_{O}"] = n50
    with open(dst, "w", encoding="utf-8") as f:
        for i, r in enumerate(usable):
            r["sub"] = i in sub_idx
            f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
