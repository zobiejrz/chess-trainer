"""Spike: how noisy is the 'move keeps the result' judge? (supports items 3b and 6)

usage: python -I judge_noise.py <calibrated.jsonl> [n_pos]

For a sample of usable positions, every legal move is judged at 50k and 1M nodes with
the sim's hysteresis rule, plus a looser rule (win target: < +50 cp; draw target:
< -250 cp) at 1M. Reports disagreement and Maia's policy-weighted per-move mistake
probability at R = r50 under each judge.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import random
import statistics
import sys

import chess
import chess.engine

from maia_lib import Maia

SYZYGY = "/home/benzobrist/Developer/chess-trainer/data/syzygy"
_eng: dict[int, chess.engine.SimpleEngine] = {}


def init() -> None:
    e = chess.engine.SimpleEngine.popen_uci("stockfish")
    e.configure({"Threads": 1, "Hash": 32, "SyzygyPath": SYZYGY})
    _eng[0] = e


def ev(job: tuple[str, int]) -> int:
    fen, nodes = job
    b = chess.Board(fen)
    if b.is_game_over():
        o = b.outcome()
        assert o
        return 0 if o.winner is None else (100000 if o.winner else -100000)
    info = _eng[0].analyse(b, chess.engine.Limit(nodes=nodes), game=object())
    return info["score"].white().score(mate_score=100000)


def main() -> None:
    rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    random.seed(21)
    sel = random.sample([r for r in rows if r["r50"] is not None and 600 <= r["r50"] <= 2600], n)
    jobs, meta = [], []
    for i, r in enumerate(sel):
        b = chess.Board(r["fen"])
        for mv in b.legal_moves:
            b2 = b.copy(stack=False)
            b2.push(mv)
            meta.append((i, mv))
            jobs.append(b2.fen())
    with mp.Pool(10, initializer=init) as pool:
        lo = pool.map(ev, [(f, 50000) for f in jobs], chunksize=4)
        hi = pool.map(ev, [(f, 1000000) for f in jobs], chunksize=4)
    judges = {"hyst150@50k": {}, "hyst150@1M": {}, "loose@1M": {}}
    for (i, mv), a, c in zip(meta, lo, hi):
        r = sel[i]
        white = chess.Board(r["fen"]).turn == chess.WHITE
        ua, uc = (a, c) if white else (-a, -c)
        win = r["sf_class"] == "win"
        judges["hyst150@50k"][(i, mv)] = ua < 150 if win else ua < -150
        judges["hyst150@1M"][(i, mv)] = uc < 150 if win else uc < -150
        judges["loose@1M"][(i, mv)] = uc < 50 if win else uc < -250
    keys = list(judges["hyst150@1M"])
    dis = sum(judges["hyst150@50k"][k] != judges["hyst150@1M"][k] for k in keys) / len(keys)
    print(f"{n} positions, {len(keys)} legal moves; 50k vs 1M disagreement (hyst150): {dis:.1%}")
    m = Maia("5m")
    boards = [chess.Board(r["fen"]) for r in sel]
    _, pols = m.evaluate(boards, [int(r["r50"]) for r in sel], [int(r["r50"]) + 100 for r in sel], True)
    for name, j in judges.items():
        pm = [sum(p for mv, p in pol.items() if j[(i, mv)]) for i, pol in enumerate(pols)]
        bad_share = sum(j.values()) / len(keys)
        print(f"  {name:12}: share of legal moves judged mistakes {bad_share:.2f}; "
              f"policy-weighted mistake prob at r50: mean {statistics.mean(pm):.3f}, median {statistics.median(pm):.3f}")
    # by target
    for tgt in ("win", "draw"):
        idx = [i for i, r in enumerate(sel) if r["sf_class"] == tgt]
        for name in ("hyst150@1M", "loose@1M"):
            j = judges[name]
            pm = [sum(p for mv, p in pols[i].items() if j[(i, mv)]) for i in idx]
            print(f"  {tgt:4} {name:12}: n={len(idx)} mean mistake prob/move {statistics.mean(pm):.3f}")


if __name__ == "__main__":
    main()
