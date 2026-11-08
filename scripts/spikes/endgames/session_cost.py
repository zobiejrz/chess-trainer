"""Spike: per-move runtime cost of a session over UCI (item 6).

usage: python -I session_cost.py <calibrated.jsonl> [n_pos] [plies] [sf_nodes] [multipv]

Per user move: (1) Stockfish check of the user's move; (2) the opponent's Maia call
(SelfElo = R + 100, OppoElo = R, MultiPV k), whose candidate lines carry the WDL of the
position after each candidate from the user's side at (R, R + 100) -- i.e. the chance
reading -- and (3) Stockfish checks of the opponent's candidates in policy order until
one keeps the result. The user side is played by a second Maia process (not timed).
"""

from __future__ import annotations

import json
import os
import random
import statistics
import sys
import time

import chess
import chess.engine

MAIA = os.path.expanduser("~/.local/share/maia3-spike/venv/bin/maia3-5m")
SYZYGY = "/home/benzobrist/Developer/chess-trainer/data/syzygy"
HYST = 150


def main() -> None:
    src = sys.argv[1]
    n_pos = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    plies = int(sys.argv[3]) if len(sys.argv) > 3 else 20
    nodes = int(sys.argv[4]) if len(sys.argv) > 4 else 300000
    multipv = int(sys.argv[5]) if len(sys.argv) > 5 else 10
    rows = [json.loads(line) for line in open(src, encoding="utf-8")]
    rows = [r for r in rows if r["r50"] is not None and 800 <= r["r50"] <= 2300]
    rng = random.Random(3)
    sel = rng.sample(rows, n_pos)
    env = dict(os.environ, HF_HOME=os.path.expanduser("~/.local/share/maia3-spike/hf"))
    args = [MAIA, "--device", "cpu", "--no-use-amp", "--local-files-only"]
    t = time.perf_counter()
    opp = chess.engine.SimpleEngine.popen_uci(args, env=env)
    t_maia = time.perf_counter() - t
    user = chess.engine.SimpleEngine.popen_uci(args, env=env)
    user.configure({"Temperature": "1.0"})
    t = time.perf_counter()
    sf = chess.engine.SimpleEngine.popen_uci("stockfish")
    sf.configure({"Threads": 1, "Hash": 64, "SyzygyPath": SYZYGY})
    sf.ping()
    t_sf = time.perf_counter() - t
    print(f"startup: maia3-5m {t_maia:.2f}s (incl. model load on first isready), stockfish {t_sf:.2f}s")
    t_user_chk, t_maia_go, t_opp_chk, n_opp_chk, totals = [], [], [], [], []
    wdl_found = wdl_missing = 0
    for r in sel:
        b = chess.Board(r["fen"])
        R = int(round(r["r50"]))
        target = r["sf_class"]
        me = b.turn
        user.configure({"SelfElo": R, "OppoElo": R + 100})
        opp.configure({"SelfElo": R + 100, "OppoElo": R})
        for _ in range(plies // 2):
            if b.is_game_over(claim_draw=True):
                break
            mv = user.play(b, chess.engine.Limit(depth=1)).move
            assert mv
            b.push(mv)
            t0 = time.perf_counter()
            info = sf.analyse(b, chess.engine.Limit(nodes=nodes))
            t1 = time.perf_counter()
            t_user_chk.append(t1 - t0)
            if b.is_game_over(claim_draw=True):
                break
            lines = opp.analyse(b, chess.engine.Limit(depth=1), multipv=multipv)
            t2 = time.perf_counter()
            t_maia_go.append(t2 - t1)
            checks = 0
            chosen = None
            for ln in lines:
                cand = ln["pv"][0]
                b2 = b.copy(stack=False)
                b2.push(cand)
                checks += 1
                if target == "win":
                    chosen = ln  # user already winning: nothing to give away (one check kept for timing)
                sc = sf.analyse(b2, chess.engine.Limit(nodes=nodes))["score"].pov(me).score(mate_score=100000)
                if target == "win" or sc < HYST:
                    chosen = ln
                    break
            t3 = time.perf_counter()
            t_opp_chk.append(t3 - t2)
            n_opp_chk.append(checks)
            if chosen is None:
                # no candidate kept the result: the app would fall back to Stockfish's move
                mv2 = sf.play(b, chess.engine.Limit(nodes=nodes)).move
                wdl_missing += 1
            else:
                mv2 = chosen["pv"][0]
                wdl_found += 1
            totals.append(t3 - t0)
            b.push(mv2)

    def s(xs: list[float]) -> str:
        xs = sorted(xs)
        return f"median {1000 * statistics.median(xs):.0f} ms, p90 {1000 * xs[int(0.9 * len(xs))]:.0f} ms"

    print(f"SF nodes={nodes}, Maia MultiPV={multipv}, {len(totals)} opponent turns")
    print(f"  user-move check: {s(t_user_chk)}")
    print(f"  opponent Maia go: {s(t_maia_go)}")
    print(f"  opponent checks: {s(t_opp_chk)}; checks/turn mean {statistics.mean(n_opp_chk):.2f} max {max(n_opp_chk)}")
    print(f"  total per move: {s(totals)}")
    print(f"  chance reading available from the chosen candidate: {wdl_found}/{wdl_found + wdl_missing}")
    for e in (opp, user, sf):
        e.quit()


if __name__ == "__main__":
    main()
