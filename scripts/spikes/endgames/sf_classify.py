"""Spike: short Stockfish search on mined entry points; drop grey-zone evaluations.

usage: python -I sf_classify.py <entries.jsonl> <out.jsonl> <nodes> [limit] [workers]

Mover's view: WIN if cp >= +WIN_CP or mate for the mover, LOSS if cp <= -WIN_CP or
mated, DRAW if |cp| <= DRAW_CP, otherwise grey (dropped). Stockfish 17.1, 1 thread,
16 MB hash, Syzygy 3-4-5 via SyzygyPath.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import sys
import time
from collections import Counter

import chess
import chess.engine

SYZYGY = "/home/benzobrist/Developer/chess-trainer/data/syzygy"
WIN_CP = 300
DRAW_CP = 50
_engine: chess.engine.SimpleEngine | None = None
_nodes = 0


def init(nodes: int) -> None:
    global _engine, _nodes
    _nodes = nodes
    _engine = chess.engine.SimpleEngine.popen_uci("stockfish")
    _engine.configure({"Threads": 1, "Hash": 16, "SyzygyPath": SYZYGY})


def classify(cp: int | None, mate: int | None) -> str:
    if mate is not None:
        return "win" if mate > 0 else "loss"
    assert cp is not None
    if cp >= WIN_CP:
        return "win"
    if cp <= -WIN_CP:
        return "loss"
    if abs(cp) <= DRAW_CP:
        return "draw"
    return "grey"


def work(row: dict) -> dict:
    assert _engine
    b = chess.Board(row["fen"])
    t = time.perf_counter()
    info = _engine.analyse(b, chess.engine.Limit(nodes=_nodes), game=object())
    row["sf_ms"] = 1000 * (time.perf_counter() - t)
    sc = info["score"].pov(b.turn)
    row["cp"] = sc.score()
    row["mate"] = sc.mate()
    row["sf_class"] = classify(row["cp"], row["mate"])
    row["sf_move"] = info["pv"][0].uci() if info.get("pv") else None
    return row


def main() -> None:
    src, dst, nodes = sys.argv[1], sys.argv[2], int(sys.argv[3])
    limit = int(sys.argv[4]) if len(sys.argv) > 4 else 10**12
    workers = int(sys.argv[5]) if len(sys.argv) > 5 else 10
    rows = []
    with open(src, encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i >= limit:
                break
            rows.append(json.loads(line))
    t0 = time.perf_counter()
    c: Counter[str] = Counter()
    ms = []
    with mp.Pool(workers, initializer=init, initargs=(nodes,)) as pool, open(dst, "w", encoding="utf-8") as f:
        for r in pool.imap(work, rows, chunksize=16):
            c[r["sf_class"]] += 1
            ms.append(r["sf_ms"])
            f.write(json.dumps(r) + "\n")
    dt = time.perf_counter() - t0
    ms.sort()
    print(dict(c), f"n={len(rows)}")
    print(f"{nodes} nodes: {len(rows) / dt:.0f} pos/s with {workers} workers; "
          f"median {ms[len(ms) // 2]:.1f} ms/pos per worker")


if __name__ == "__main__":
    main()
