"""Spike: summaries of calibration (bands) and simulation output.

usage: python -I analyse.py bands <calibrated.jsonl> <sf_classified.jsonl> <entries_total> <scale>
       python -I analyse.py sim <sim.jsonl>
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict


def bands(cal: str, sfc: str, total_entries: int, scale: float) -> None:
    rows = [json.loads(line) for line in open(cal, encoding="utf-8")]
    n_sf = sum(1 for _ in open(sfc, encoding="utf-8"))
    frac = len(rows) / n_sf  # usable share among SF-classified sample entries
    print(f"usable (win/draw) {len(rows)}/{n_sf} = {frac:.3f}")
    per_entry_month = total_entries * scale
    for first_only in (False, True):
        sel = [r for r in rows if not first_only or r["n_entry"] == 0]
        label = "first entry per game" if first_only else "all entries"
        c: Counter[str] = Counter()
        multi = sum(1 for r in sel if r["n50"] > 1)
        for r in sel:
            x = r["r50"]
            if x is None:
                c["never"] += 1
            elif x < 0:
                c["<0 (above 50% at 0)"] += 1
            else:
                c[str(int(x // 100) * 100)] += 1
        print(f"\n50% Elo histogram ({label}, n={len(sel)}, multi-crossing {multi / len(sel):.1%})")
        # month estimate: each sample row stands for total_entries/n_sf entries of the sample
        w = total_entries / n_sf * scale
        if first_only:
            print("  (first-entry counts scaled the same way: they are a subset of the sampled rows)")
        for k in sorted(c, key=lambda k: (not k[0].isdigit(), int(k) if k.isdigit() else 0)):
            print(f"  {k:>22}: {c[k]:5d}  ~{c[k] * w:9.0f} per month  "
                  f"(win {sum(1 for r in sel if band(r) == k and r['sf_class'] == 'win')}, "
                  f"draw {sum(1 for r in sel if band(r) == k and r['sf_class'] == 'draw')})")
    _ = per_entry_month
    # 95% vs 50% gap
    gaps = [r["r95"] - r["r50"] for r in rows if r["r50"] and r["r50"] > 0 and r["r95"] and r["r95"] > 0]
    if gaps:
        gaps.sort()
        print(f"\nr95 - r50: median {statistics.median(gaps):.0f}, p10 {gaps[len(gaps) // 10]:.0f}, "
              f"p90 {gaps[9 * len(gaps) // 10]:.0f}; reached 95% by 3000: "
              f"{sum(1 for r in rows if r['r95'] and r['r95'] > 0) / len(rows):.1%}")
    # slope at r50: change of f per 100 Elo
    sl = []
    for r in rows:
        x = r["r50"]
        if x and 100 <= x <= 2900:
            i = int(x // 25)
            cv = r["curve"]
            sl.append((cv[min(i + 2, len(cv) - 1)] - cv[max(i - 2, 0)]) / (100 / 100))
    if sl:
        sl.sort()
        print(f"slope of f at r50 (per 100 Elo): median {statistics.median(sl):.3f}, p10 {sl[len(sl) // 10]:.3f}")
    by_band = defaultdict(list)
    for r in rows:
        x = r["r50"]
        if x and 100 <= x <= 2900:
            i = int(x // 25)
            cv = r["curve"]
            by_band[int(x // 400) * 400].append(cv[min(i + 2, len(cv) - 1)] - cv[max(i - 2, 0)])
    for k in sorted(by_band):
        v = sorted(by_band[k])
        print(f"  r50 {k}-{k + 399}: n={len(v)} median slope/100 Elo {statistics.median(v):.3f}")


def band(r: dict) -> str:
    x = r["r50"]
    if x is None:
        return "never"
    if x < 0:
        return "<0 (above 50% at 0)"
    return str(int(x // 100) * 100)


def sim(path: str) -> None:
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    grp = defaultdict(list)
    for r in rows:
        off = round((r["R"] - r["r50"]) / 100) * 100
        grp[(r["variant"], r["target"], off)].append(r)
    print("variant target  R-r50   n   success  reached95  success|reached95  mistake  reasons")
    for k in sorted(grp):
        g = grp[k]
        n = len(g)
        s = sum(1 for r in g if r["success"]) / n
        reached = [r for r in g if r["reached95"] is not None]
        sr = sum(1 for r in reached if r["success"]) / len(reached) if reached else float("nan")
        mis = sum(1 for r in g if r["reason"] == "mistake") / n
        reasons = Counter(r["reason"] for r in g).most_common(4)
        print(f"  {k[0]}     {k[1]:5}  {k[2]:+5d}  {n:4d}   {s:.3f}    {len(reached) / n:.3f}      "
              f"{sr:.3f}          {mis:.3f}   {reasons}")
    # A, design criterion: success = reached 95% before any mistake
    print("\nA, design criterion (95% reached before a mistake) vs Maia's f(R) at the start")
    for tgt in ("win", "draw"):
        for off in (-200, 0, 200):
            g = grp.get(("A", tgt, off), [])
            if not g:
                continue
            crit = sum(1 for r in g if r["reached95"] is not None) / len(g)
            f0 = statistics.mean(r["chances"][0] for r in g if r["chances"])
            print(f"  {tgt:5} {off:+5d}: f(R) at start {f0:.3f}  reached-95 rate {crit:.3f}  "
                  f"play-out success {sum(1 for r in g if r['success']) / len(g):.3f}")
    # B: Maia vs Maia, sampled, no rules: compare with f(R)
    print("\nB (both sample, no veto, no mistake rule): play-out success vs f(R)")
    for tgt in ("win", "draw"):
        for off in (-200, 0, 200):
            g = grp.get(("B", tgt, off), [])
            if not g:
                continue
            f0 = statistics.mean(r["chances"][0] for r in g if r["chances"])
            print(f"  {tgt:5} {off:+5d}: f(R) {f0:.3f}  success {sum(1 for r in g if r['success']) / len(g):.3f}")
    vet = [r["vetoes"] for r in rows if r["variant"] == "A" and r["target"] == "draw"]
    if vet:
        print(f"\nA draw targets: vetoes per game mean {statistics.mean(vet):.2f}, games with >=1 veto "
              f"{sum(1 for v in vet if v) / len(vet):.1%}")
    pl = [r["plies"] for r in rows if r["variant"] == "A"]
    print(f"A plies: median {statistics.median(pl)}, p90 {sorted(pl)[9 * len(pl) // 10]}")
    r95p = [r["reached95"] for r in rows if r["variant"] == "A" and r["reached95"] is not None]
    if r95p:
        print(f"A ply when 95% first reached: median {statistics.median(r95p)}, p90 {sorted(r95p)[9 * len(r95p) // 10]}")


if __name__ == "__main__":
    if sys.argv[1] == "bands":
        bands(sys.argv[2], sys.argv[3], int(sys.argv[4]), float(sys.argv[5]))
    else:
        sim(sys.argv[2])
