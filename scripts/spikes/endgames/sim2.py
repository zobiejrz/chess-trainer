"""Spike §9: attempts against a FIXED-Elo sampling opponent.

usage:
  python -I sim2.py cal   <fix.jsonl> <out.jsonl> <O> [n_pos] [games]
  python -I sim2.py rules <fix.jsonl> <out.jsonl> <O> [n_pos] [games] [user_cond] [opp_cond]

User: Maia-5M sampling its policy (temperature 1) at SelfElo R and OppoElo O ("gap") or R
("peer"). Opponent: Maia-5M at SelfElo O sampling its policy, OppoElo R ("R") or O ("O");
for draw targets, moves that lift the user to >= +150 cp are vetoed and resampled.
Stockfish 50k nodes + Syzygy.

cal: R in {400, 700, ..., O}; play-out without a mistake rule (cap 160 plies; at the cap
  Stockfish adjudicates: win >= +300, draw >= -50). Conditions: gap/R, peer/R, gap/O.
rules: R in r50_O + {-200, 0, +200}; records every user turn's chance (value head at the
  user's conditioning), mistakes (win target: user < +100 cp; draw target: <= -300 cp,
  Stockfish scores include tablebase results), the first user move after which Stockfish
  shows a mate or tablebase win for the user (>= 19000 cp), and plays on to the end.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import random
import sys
import time
from dataclasses import dataclass, field

import chess

from maia_lib import Maia
from sim import SF, sf_eval, sf_init

CAP = 160
VETO = 150


@dataclass
class G:
    pos: int
    R: int
    cond: str
    target: str
    user: bool
    board: chess.Board
    uo: int
    os_: int
    oo: int
    done: bool = False
    success: bool | None = None
    reason: str = ""
    chances: list[float] = field(default_factory=list)
    mistake_k: int | None = None
    route2_k: int | None = None
    n_user: int = 0
    plies: int = 0
    vetoes: int = 0


def finish(g: G) -> None:
    o = g.board.outcome(claim_draw=True)
    if o is None and g.plies < CAP:
        return
    g.done = True
    if o is None:
        g.reason = "cap"
        g.success = None  # adjudicated later
        return
    g.reason = o.termination.name.lower()
    g.success = (o.winner is None and g.target == "draw") or o.winner == g.user


def pick(pol: dict[chess.Move, float], rng: random.Random) -> list[chess.Move]:
    """Policy-sampled order without replacement."""
    return sorted(pol, key=lambda mv: rng.random() ** (1 / max(pol[mv], 1e-12)), reverse=True)


def main() -> None:
    mode, src, dst, O = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
    n_pos = int(sys.argv[5]) if len(sys.argv) > 5 else 40
    n_games = int(sys.argv[6]) if len(sys.argv) > 6 else 6
    rows = [json.loads(line) for line in open(src, encoding="utf-8")]
    key = f"r50_{O}"
    rng = random.Random(9)
    if mode == "cal":
        cand = [r for r in rows if r.get(key) is not None and 400 <= r[key] <= 2400]
        sel = (rng.sample([r for r in cand if r["target"] == "win"], n_pos // 2)
               + rng.sample([r for r in cand if r["target"] == "draw"], n_pos // 2))
        conds = [("gap", "R"), ("peer", "R"), ("gap", "O")]
        rs = lambda r: list(range(400, O + 1, 300))  # noqa: E731
    else:
        uc = sys.argv[7] if len(sys.argv) > 7 else "gap"
        oc = sys.argv[8] if len(sys.argv) > 8 else "R"
        conds = [(uc, oc)]
        sel = []
        for tgt in ("win", "draw"):
            per_band: dict[int, list[dict]] = {}
            for r in rows:
                x = r.get(key)
                if r["target"] == tgt and x is not None and 600 <= x < 2600 and r[f"n50_{O}"] == 1:
                    per_band.setdefault(int(x // 200), []).append(r)
            pool = []
            for b in sorted(per_band):
                pool += rng.sample(per_band[b], min(3, len(per_band[b])))
            sel += rng.sample(pool, min(n_pos // 2, len(pool)))
        rs = lambda r: [int(min(2800, max(400, round(r[key] + d)))) for d in (-200, 0, 200)]  # noqa: E731
    games: list[G] = []
    for pi, r in enumerate(sel):
        for R in rs(r):
            for uc, oc in conds:
                for _ in range(n_games):
                    b = chess.Board(r["fen"])
                    games.append(G(pi, R, f"{uc}/{oc}", r["target"], b.turn, b,
                                   uo=O if uc == "gap" else R, os_=O, oo=R if oc == "R" else O))
    print(f"{mode}: {len(sel)} positions, {len(games)} games", flush=True)
    m = Maia("5m")
    t0 = time.perf_counter()
    with mp.Pool(10, initializer=sf_init, initargs=(50000,)) as pool:
        sf = SF(pool)
        while True:
            live = [g for g in games if not g.done]
            if not live:
                break
            ut = [g for g in live if g.board.turn == g.user]
            ot = [g for g in live if g.board.turn != g.user]
            if ut:
                w, pols = m.evaluate([g.board for g in ut], [g.R for g in ut], [g.uo for g in ut], True)
                after = []
                for g, (pw, pd, _), pol in zip(ut, w, pols):
                    g.chances.append(round(pw if g.target == "win" else pw + pd, 4))
                    g.board.push(pick(pol, rng)[0])
                    g.plies += 1
                    g.n_user += 1
                    if mode == "rules":
                        after.append(g)
                if after:
                    cps = sf.many([g.board.fen() for g in after])
                    for g, cp in zip(after, cps):
                        ucp = cp if g.user else -cp
                        k = g.n_user - 1
                        bad = ucp < 100 if g.target == "win" else ucp <= -300
                        if bad:
                            g.mistake_k = k
                            g.done, g.success, g.reason = True, False, "mistake"
                        elif g.target == "win" and ucp >= 19000 and g.route2_k is None:
                            g.route2_k = k
                for g in ut:
                    if not g.done:
                        finish(g)
            if ot:
                _, pols = m.evaluate([g.board for g in ot], [g.os_ for g in ot], [g.oo for g in ot], True)
                pending = []
                for g, pol in zip(ot, pols):
                    order = pick(pol, rng)
                    if g.target == "win":
                        g.board.push(order[0])
                    else:
                        pending.append((g, order))
                k = 0
                while pending:
                    fens = []
                    for g, order in pending:
                        b2 = g.board.copy(stack=False)
                        b2.push(order[k])
                        fens.append(b2.fen())
                    cps = sf.many(fens)
                    nxt = []
                    for (g, order), cp in zip(pending, cps):
                        ucp = cp if g.user else -cp
                        if ucp < VETO or k == len(order) - 1:
                            g.board.push(order[k])
                        else:
                            g.vetoes += 1
                            nxt.append((g, order))
                    pending = nxt
                    k += 1
                for g in ot:
                    g.plies += 1
                    finish(g)
        capped = [g for g in games if g.reason == "cap"]
        if capped:
            cps = sf.many([g.board.fen() for g in capped])
            for g, cp in zip(capped, cps):
                ucp = cp if g.user else -cp
                g.success = ucp >= 300 if g.target == "win" else ucp >= -50
    print(f"done in {time.perf_counter() - t0:.0f}s, sf calls {sf.calls}", flush=True)
    with open(dst, "w", encoding="utf-8") as f:
        for g in games:
            r = sel[g.pos]
            f.write(json.dumps({
                "pos": g.pos, "r50": r[key], "R": g.R, "O": O, "cond": g.cond, "target": g.target,
                "success": g.success, "reason": g.reason, "chances": g.chances, "mistake_k": g.mistake_k,
                "route2_k": g.route2_k, "n_user": g.n_user, "plies": g.plies, "vetoes": g.vetoes,
                "pieces": chess.popcount(chess.Board(r["fen"]).occupied),
            }) + "\n")


if __name__ == "__main__":
    main()
