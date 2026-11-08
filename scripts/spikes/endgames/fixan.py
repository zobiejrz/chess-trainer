"""Spike §9 analysis.

usage: python -I fixan.py curves <fix.jsonl> <O,O,..> <scale>
       python -I fixan.py cal <sim2_cal.jsonl>
       python -I fixan.py rules <sim2_rules.jsonl> [N,N,..]
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict

STEP = 50


def slope_at(cv: list[float], x: float) -> float:
    i = int(x // STEP)
    return cv[min(i + 1, len(cv) - 1)] - cv[max(i - 1, 0)]  # change over 100 Elo


def curves(path: str, olist: list[int], scale: float) -> None:
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    sub = [r for r in rows if r["sub"]]
    print(f"usable {len(rows)}, subsample {len(sub)}")
    for O in olist:
        sel = rows if O == olist[0] else sub
        k = f"r50_{O}"
        multi = sum(1 for r in sel if r[f"n50_{O}"] > 1) / len(sel)
        below = sum(1 for r in sel if r[k] is not None and r[k] < 0) / len(sel)
        never = sum(1 for r in sel if r[k] is None) / len(sel)
        print(f"\nO={O} (n={len(sel)}): multi-crossing {multi:.1%}, >=50% at Elo 0: {below:.1%}, "
              f"never 50% by 3000: {never:.1%}")
        bands = defaultdict(list)
        for r in sel:
            x = r[k]
            if x is not None and 0 <= x <= 2950:
                bands[int(x // 400) * 400].append(slope_at(r[f"c{O}"], x))
        for b in sorted(bands):
            v = sorted(bands[b])
            print(f"  r50 {b}-{b + 399}: n={len(v)}  median slope/100 Elo {statistics.median(v):.3f}  p10 {v[len(v) // 10]:.3f}")
    # histogram for the first O, full set
    O = olist[0]
    k = f"r50_{O}"
    w = scale
    print(f"\nBand histogram, O={O}, all usable (per month = count x {w:.0f})")
    c: Counter = Counter()
    for r in rows:
        x = r[k]
        lab = "never" if x is None else "<0" if x < 0 else (str(int(x // 100) * 100) if x < 3000 else ">=3000")
        c[(lab, r["target"])] += 1
    labs = sorted({a for a, _ in c}, key=lambda s: (not s[0].isdigit(), int(s) if s.isdigit() else 0))
    for lab in labs:
        nw, nd = c[(lab, "win")], c[(lab, "draw")]
        print(f"  {lab:>7}: {nw + nd:5d}  ~{(nw + nd) * w:9.0f}/month  win {nw:4d}  draw {nd:4d}")


def cal(path: str) -> None:
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    grp = defaultdict(list)
    for r in rows:
        grp[(r["cond"], r["target"], r["O"] - r["R"])].append(r)
    print("cond      target  gap    n   pred(start)  play-out success   diff")
    tot = defaultdict(lambda: [0, 0.0])
    for k in sorted(grp):
        g = grp[k]
        p = statistics.mean(r["chances"][0] for r in g)
        s = sum(1 for r in g if r["success"]) / len(g)
        tot[k[0]][0] += 1
        tot[k[0]][1] += abs(p - s)
        print(f"  {k[0]:7} {k[1]:5} {k[2]:5d} {len(g):4d}   {p:.3f}        {s:.3f}          {s - p:+.3f}")
    for c, (n, a) in tot.items():
        print(f"  {c}: mean |pred - actual| over cells {a / n:.3f}")


def rules(path: str, ns: list[int]) -> None:
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    TH = 0.85

    def outcome(r: dict, N: int) -> tuple[bool, str]:
        t_mis = 2 * r["mistake_k"] + 1 if r["mistake_k"] is not None else 10**9
        times = []
        for k, c in enumerate(r["chances"]):
            if c >= TH:
                times.append((2 * k, "chance"))
                break
        if r["target"] == "win" and r["route2_k"] is not None:
            times.append((2 * r["route2_k"] + 1, "mate/TB"))
        if r["target"] == "draw":
            held = r["n_user"] - (1 if r["mistake_k"] is not None else 0)
            if held >= N:
                times.append((2 * (N - 1) + 1, f"held {N}"))
        times = [t for t in times if t[0] < t_mis]
        if times:
            return True, min(times)[1]
        if r["reason"] != "mistake" and r["success"]:
            return True, "game end"
        return False, "mistake" if r["reason"] == "mistake" else "no completion"

    for N in ns:
        print(f"\n=== draw goal: hold N = {N} user moves ===")
        grp = defaultdict(list)
        for r in rows:
            off = round((r["R"] - r["r50"]) / 100) * 100
            grp[(r["target"], off)].append(r)
        offsets_needed = {}
        for tgt in ("win", "draw"):
            pts = []
            for off in (-200, 0, 200):
                g = grp.get((tgt, off), [])
                if not g:
                    continue
                res = [outcome(r, N) for r in g]
                s = sum(1 for ok, _ in res if ok) / len(g)
                pts.append((off, s))
                routes = Counter(why for ok, why in res if ok)
                fails = Counter(why for ok, why in res if not ok)
                reach = [r for r in g if any(c >= TH for c in r["chances"][: (r["mistake_k"] + 1) if r["mistake_k"] is not None else None])]
                conv = sum(1 for r in reach if r["success"] and r["reason"] != "mistake") / len(reach) if reach else float("nan")
                print(f"  {tgt:4} {off:+5d}: n={len(g)} success {s:.3f}  reach 0.85 {len(reach) / len(g):.2f} -> converts {conv:.2f}  "
                      f"completed by {dict(routes)}  failed {dict(fails)}")
            # interpolate offset for 50%
            need = None
            for (o1, s1), (o2, s2) in zip(pts, pts[1:]):
                if (s1 - 0.5) * (s2 - 0.5) <= 0 and s2 != s1:
                    need = o1 + (0.5 - s1) / (s2 - s1) * (o2 - o1)
            if need is None and len(pts) >= 2:
                (o1, s1), (o2, s2) = pts[0], pts[-1]
                if s2 != s1:
                    need = o1 + (0.5 - s1) / (s2 - s1) * (o2 - o1)
                    need = round(need)
                    print(f"  {tgt}: 50% outside the tested range; linear extrapolation {need:+d}")
                    continue
            offsets_needed[tgt] = need
            if need is not None:
                print(f"  {tgt}: offset for 50% success = {need:+.0f} Elo")
    # band split of the offset at N = ns[0]
    N = ns[0]
    print(f"\nsuccess at R = r50 by r50 band (N = {N})")
    bb = defaultdict(list)
    for r in rows:
        if round((r["R"] - r["r50"]) / 100) == 0:
            bb[(r["target"], int(r["r50"] // 600) * 600)].append(outcome(r, N)[0])
    for k in sorted(bb):
        v = bb[k]
        print(f"  {k[0]:4} r50 {k[1]}-{k[1] + 599}: n={len(v)} success {sum(v) / len(v):.2f}")
    pl = [r["n_user"] for r in rows]
    print(f"user moves per attempt (play-out): median {statistics.median(pl)}, p90 {sorted(pl)[9 * len(pl) // 10]}")
    vet = [r["vetoes"] for r in rows if r["target"] == "draw"]
    print(f"draw targets: vetoes/game {statistics.mean(vet):.2f}, games with a veto {sum(1 for v in vet if v) / len(vet):.1%}")


if __name__ == "__main__":
    if sys.argv[1] == "curves":
        curves(sys.argv[2], [int(x) for x in sys.argv[3].split(",")], float(sys.argv[4]))
    elif sys.argv[1] == "cal":
        cal(sys.argv[2])
    else:
        rules(sys.argv[2], [int(x) for x in sys.argv[3].split(",")] if len(sys.argv) > 3 else [10, 15, 20, 30])
