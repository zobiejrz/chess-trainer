"""Spike: Elo sensitivity of candidate rating signals on usable positions.

usage: python -I flat.py <calibrated.jsonl> [n] [nodes]

Compares, between R = 1000 and R = 2000 (and 600 -> 1400, 1400 -> 2200):
  wdl_gap100 : P_target(self R, oppo R + 100)   (the design's definition)
  wdl_equal  : P_target(self R, oppo R)
  wdl_fixed  : P_target(self R, oppo 1500)
  safe_mass  : Maia's policy mass at (R, R + 100) on moves Stockfish says keep the target
               (1 - per-move mistake probability)
Also: crossings of 0.5 inside 600..2600 only.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import random
import statistics
import sys

import chess

from maia_lib import Maia
from sim import HYST, sf_eval, sf_init


def main() -> None:
    rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 400
    nodes = int(sys.argv[3]) if len(sys.argv) > 3 else 50000
    grid = list(range(0, 3001, 25))
    lo, hi = grid.index(600), grid.index(2600)
    inside = 0
    for r in rows:
        cv = r["curve"][lo : hi + 1]
        inside += sum((a < 0.5) != (b < 0.5) for a, b in zip(cv, cv[1:])) > 1
    print(f"multi-crossing of 0.5 inside 600..2600: {inside / len(rows):.1%} of {len(rows)}")
    mono = 0
    for r in rows:
        cv = r["curve"][lo : hi + 1]
        mono += all(b >= a - 0.01 for a, b in zip(cv, cv[1:]))
    print(f"monotone (no drop > 1 pt per 25 Elo) inside 600..2600: {mono / len(rows):.1%}")
    random.seed(5)
    sel = random.sample(rows, n)
    boards = [chess.Board(r["fen"]) for r in sel]
    m = Maia("5m")
    toks = [m.tokens(b) for b in boards]

    def pt(r: dict, w: tuple[float, float, float]) -> float:
        return w[0] if r["sf_class"] == "win" else w[0] + w[1]

    def f(se: int, oe: int) -> list[float]:
        w, _ = m.evaluate(boards, [se] * n, [oe] * n, tokens=toks)
        return [pt(r, x) for r, x in zip(sel, w)]

    # safe-move mask per position via Stockfish on every legal move
    jobs = []
    for i, b in enumerate(boards):
        for mv in b.legal_moves:
            b2 = b.copy(stack=False)
            b2.push(mv)
            jobs.append((i, mv, b2.fen()))
    with mp.Pool(10, initializer=sf_init, initargs=(nodes,)) as pool:
        cps = pool.map(sf_eval, [j[2] for j in jobs], chunksize=8)
    safe: list[set[chess.Move]] = [set() for _ in boards]
    for (i, mv, _), cp in zip(jobs, cps):
        ucp = cp if boards[i].turn == chess.WHITE else -cp
        ok = ucp >= HYST if sel[i]["sf_class"] == "win" else ucp >= -HYST
        if ok:
            safe[i].add(mv)
    print(f"legal moves checked: {len(jobs)}; mean safe share of legal moves "
          f"{statistics.mean(len(s) / b.legal_moves.count() for s, b in zip(safe, boards)):.2f}")

    def sm(R: int) -> list[float]:
        _, pols = m.evaluate(boards, [R] * n, [R + 100] * n, want_policy=True, tokens=toks)
        return [sum(p for mv, p in pol.items() if mv in s) for pol, s in zip(pols, safe)]

    for a, b in ((600, 1400), (1000, 2000), (1400, 2200)):
        out = {
            "wdl_gap100": (f(a, a + 100), f(b, b + 100)),
            "wdl_equal": (f(a, a), f(b, b)),
            "wdl_fixed1500": (f(a, 1500), f(b, 1500)),
            "safe_mass": (sm(a), sm(b)),
        }
        print(f"\nR {a} -> {b}:  signal: mean value at a, at b, median and p90 of |delta|, share delta > +0.05")
        for k, (x, y) in out.items():
            d = sorted(abs(q - p) for p, q in zip(x, y))
            up = sum(1 for p, q in zip(x, y) if q - p > 0.05) / n
            print(f"  {k:14} {statistics.mean(x):.3f} {statistics.mean(y):.3f}  "
                  f"{statistics.median(d):.3f} {d[int(0.9 * n)]:.3f}  {up:.2f}")
        # mistake-prob ratio
        x, y = out["safe_mass"]
        mx = statistics.mean(1 - v for v in x)
        my = statistics.mean(1 - v for v in y)
        print(f"  per-move mistake probability: {mx:.3f} -> {my:.3f}")


if __name__ == "__main__":
    main()
