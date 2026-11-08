"""Spike: how Maia-3 outputs change with Elo (SPIKE item 2).

usage: python -I sweep.py <entries.jsonl> <model> [n_positions] [step]

For a fixed random sample of mined entry points, evaluates the mover at SelfElo = R,
OppoElo = R + 100 for R in 0..3600, and reports per step the mean absolute change of
P(win), P(not loss), the policy's total-variation distance to the previous step, the
top-move change rate, and the share of positions where P(win) is non-monotone.
Also checks continuity: R and R + 1..10 inside one step.
"""

from __future__ import annotations

import json
import random
import sys
import time

import chess

from maia_lib import Maia


def main() -> None:
    path, model = sys.argv[1], sys.argv[2]
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 400
    step = int(sys.argv[4]) if len(sys.argv) > 4 else 100
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    random.seed(1)
    sample = random.sample(rows, n)
    boards = [chess.Board(r["fen"]) for r in sample]
    m = Maia(model)
    toks = [m.tokens(b) for b in boards]
    elos = list(range(0, 3601, step))
    res = {}
    t0 = time.perf_counter()
    for e in elos:
        w, p = m.evaluate(boards, [e] * n, [e + 100] * n, want_policy=True, tokens=toks)
        res[e] = (w, p)
    dt = time.perf_counter() - t0
    print(f"{len(elos)} x {n} evals in {dt:.1f}s ({1000 * dt / (len(elos) * n):.2f} ms/pos batched)")
    print(" R    P(win) P(nl)  d|Pwin| d|Pnl|  TV(pol) top-chg")
    prev = None
    for e in elos:
        w, p = res[e]
        pw = sum(x[0] for x in w) / n
        pnl = sum(1 - x[2] for x in w) / n
        if prev is None:
            print(f"{e:5d} {pw:.3f}  {pnl:.3f}")
        else:
            pw0, p0 = prev
            dw = sum(abs(a[0] - b[0]) for a, b in zip(w, pw0)) / n
            dnl = sum(abs(a[2] - b[2]) for a, b in zip(w, pw0)) / n
            tv = sum(0.5 * sum(abs(pa.get(k, 0) - pb.get(k, 0)) for k in pa) for pa, pb in zip(p, p0)) / n
            top = sum(max(pa, key=pa.get) != max(pb, key=pb.get) for pa, pb in zip(p, p0) if pa) / n
            print(f"{e:5d} {pw:.3f}  {pnl:.3f}  {dw:.4f}  {dnl:.4f}  {tv:.4f}  {top:.3f}")
        prev = (w, p)
    # monotonicity of P(win) and P(not loss) over 400..2800
    rng = [e for e in elos if 400 <= e <= 2800]
    nm_w = nm_nl = 0
    for i in range(n):
        ws = [res[e][0][i][0] for e in rng]
        nls = [1 - res[e][0][i][2] for e in rng]
        nm_w += any(b < a - 0.02 for a, b in zip(ws, ws[1:]))
        nm_nl += any(b < a - 0.02 for a, b in zip(nls, nls[1:]))
    print(f"non-monotone (drop > 2 pts between steps, 400-2800): P(win) {nm_w / n:.2%}, P(not loss) {nm_nl / n:.2%}")
    # continuity inside a step
    for base in (1000, 2000):
        w0, _ = m.evaluate(boards, [base] * n, [base + 100] * n, tokens=toks)
        for d in (1, 5, 10, 50):
            w1, _ = m.evaluate(boards, [base + d] * n, [base + d + 100] * n, tokens=toks)
            dw = sum(abs(a[0] - b[0]) for a, b in zip(w0, w1)) / n
            print(f"continuity R={base} +{d}: mean |dPwin| = {dw:.5f}")
    # effect of OppoElo alone
    for base in (1000, 2000):
        w0, _ = m.evaluate(boards, [base] * n, [base] * n, tokens=toks)
        for d in (100, 200, 400):
            w1, _ = m.evaluate(boards, [base] * n, [base + d] * n, tokens=toks)
            dw = sum(a[0] - b[0] for a, b in zip(w0, w1)) / n
            dl = sum(b[2] - a[2] for a, b in zip(w0, w1)) / n
            print(f"OppoElo R={base} +{d}: mean dPwin = {-dw:+.4f}, dPloss = {dl:+.4f}")


if __name__ == "__main__":
    main()
