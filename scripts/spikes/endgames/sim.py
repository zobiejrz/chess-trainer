"""Spike: simulated attempts vs Maia's WDL (item 3b).

usage: python -I sim.py <calibrated.jsonl> <out.jsonl> [n_pos] [games] [nodes]

For a sample of calibrated positions, plays games from each position at
R in {r50 - 200, r50, r50 + 200} (clamped to 600..2600):

  A (the design): user = Maia-5M at (R, R+100), sampling its policy (temperature 1);
    opponent = Maia at (R+100, R), argmax over moves Stockfish says keep the result
    (vetoed: moves that let the user's class rise above the target). A user move that
    Stockfish says loses the target result ends the attempt as a failure. Records the
    ply where Maia's chance for the user (root WDL at (R, R+100)) first reaches 0.95,
    and the play-out result (cap 160 plies: win target fails, draw target succeeds).
  C: as A but without the mistake rule (isolates the opponent policy).
  D / E: as A / C, but the opponent samples Maia's policy (vetoed moves resampled).
  B (Maia's WDL world): both sides sample Maia's policy, no veto, no mistake rule,
    play out (cap 160 plies, then Stockfish class adjudicates).

Stockfish: 50k nodes, Syzygy; class thresholds with hysteresis (mistake if a win
target drops below +150 cp, or a draw target below -150 cp).
"""

from __future__ import annotations

import json
import multiprocessing as mp
import random
import sys
import time
from dataclasses import dataclass, field

import chess
import chess.engine
import torch

from maia_lib import Maia

SYZYGY = "/home/benzobrist/Developer/chess-trainer/data/syzygy"
HYST = 150
CAP = 160
VARIANTS: tuple[str, ...] = ("A", "B")
_eng: chess.engine.SimpleEngine | None = None
_nodes = 50000


def sf_init(nodes: int) -> None:
    global _eng, _nodes
    _nodes = nodes
    _eng = chess.engine.SimpleEngine.popen_uci("stockfish")
    _eng.configure({"Threads": 1, "Hash": 16, "SyzygyPath": SYZYGY})


def sf_eval(fen: str) -> int:
    """Score in cp for WHITE (mate -> +-100000)."""
    assert _eng
    b = chess.Board(fen)
    if b.is_game_over(claim_draw=False):
        o = b.outcome()
        assert o
        return 0 if o.winner is None else (100000 if o.winner else -100000)
    info = _eng.analyse(b, chess.engine.Limit(nodes=_nodes), game=object())
    return info["score"].white().score(mate_score=100000)


@dataclass
class Game:
    pos: int
    R: int
    variant: str
    target: str
    user: bool  # colour
    board: chess.Board
    done: bool = False
    success: bool | None = None
    reason: str = ""
    reached95: int | None = None
    chances: list[float] = field(default_factory=list)
    plies: int = 0
    vetoes: int = 0


class SF:
    def __init__(self, pool: mp.pool.Pool) -> None:
        self.pool = pool
        self.cache: dict[str, int] = {}
        self.calls = 0

    def many(self, fens: list[str]) -> list[int]:
        keys = [" ".join(f.split()[:4]) for f in fens]
        todo = sorted({k: f for k, f in zip(keys, fens) if k not in self.cache}.items())
        if todo:
            self.calls += len(todo)
            for (k, _), v in zip(todo, self.pool.map(sf_eval, [f for _, f in todo], chunksize=4)):
                self.cache[k] = v
        return [self.cache[k] for k in keys]


def kept(target: str, user_cp: int) -> bool:
    return user_cp >= HYST if target == "win" else user_cp >= -HYST


def sample(pol: dict[chess.Move, float], rng: random.Random) -> chess.Move:
    moves = list(pol)
    return rng.choices(moves, weights=[pol[m] for m in moves])[0]


def finish(g: Game) -> None:
    b = g.board
    o = b.outcome(claim_draw=True)
    if o is None and g.plies < CAP:
        return
    g.done = True
    if o is None:
        g.reason = "cap"
        g.success = g.target == "draw"
        return
    g.reason = o.termination.name.lower()
    if o.winner is None:
        g.success = g.target == "draw"
    else:
        g.success = o.winner == g.user


def main() -> None:
    src, dst = sys.argv[1], sys.argv[2]
    n_pos = int(sys.argv[3]) if len(sys.argv) > 3 else 40
    n_games = int(sys.argv[4]) if len(sys.argv) > 4 else 12
    nodes = int(sys.argv[5]) if len(sys.argv) > 5 else 50000
    global VARIANTS
    VARIANTS = tuple(sys.argv[6].split(",")) if len(sys.argv) > 6 else ("A", "B")
    rows = [json.loads(line) for line in open(src, encoding="utf-8")]
    cand = [r for r in rows if r["r50"] is not None and 800 <= r["r50"] <= 2300 and r["n50"] == 1]
    rng = random.Random(7)
    wins = [r for r in cand if r["sf_class"] == "win"]
    draws = [r for r in cand if r["sf_class"] == "draw"]
    sel = rng.sample(wins, min(n_pos // 2, len(wins))) + rng.sample(draws, min(n_pos // 2, len(draws)))
    m = Maia("5m")
    torch.manual_seed(0)
    games: list[Game] = []
    for pi, r in enumerate(sel):
        for off in (-200, 0, 200):
            R = int(min(2600, max(600, round(r["r50"] + off))))
            for variant in VARIANTS:
                for _ in range(n_games):
                    b = chess.Board(r["fen"])
                    games.append(Game(pi, R, variant, r["sf_class"], b.turn, b))
    t0 = time.perf_counter()
    with mp.Pool(10, initializer=sf_init, initargs=(nodes,)) as pool:
        sf = SF(pool)
        step = 0
        while True:
            live = [g for g in games if not g.done]
            if not live:
                break
            step += 1
            ut = [g for g in live if g.board.turn == g.user]
            ot = [g for g in live if g.board.turn != g.user]
            # user moves (both variants): sample Maia at (R, R+100); record chance
            if ut:
                w, pols = m.evaluate([g.board for g in ut], [g.R for g in ut], [g.R + 100 for g in ut], True)
                after: list[tuple[Game, str]] = []
                for g, (pw, pd, _), pol in zip(ut, w, pols):
                    ch = pw if g.target == "win" else pw + pd
                    g.chances.append(round(ch, 4))
                    if ch >= 0.95 and g.reached95 is None:
                        g.reached95 = g.plies
                    mv = sample(pol, rng)
                    g.board.push(mv)
                    g.plies += 1
                    if g.variant in ("A", "D"):
                        after.append((g, g.board.fen()))
                if after:
                    cps = sf.many([f for _, f in after])
                    for (g, _), cp in zip(after, cps):
                        ucp = cp if g.user else -cp
                        if not kept(g.target, ucp):
                            g.done, g.success, g.reason = True, False, "mistake"
                for g in ut:
                    if not g.done:
                        finish(g)
            # opponent moves
            if ot:
                _, pols = m.evaluate([g.board for g in ot], [g.R + 100 for g in ot], [g.R for g in ot], True)
                need_check: list[tuple[Game, list[chess.Move]]] = []
                for g, pol in zip(ot, pols):
                    if g.variant == "B":
                        g.board.push(sample(pol, rng))
                    else:
                        if g.variant in ("D", "E"):
                            # sampled order without replacement (Efraimidis-Spirakis keys)
                            order = sorted(pol, key=lambda mv: rng.random() ** (1 / max(pol[mv], 1e-9)), reverse=True)
                        else:
                            order = sorted(pol, key=pol.get, reverse=True)
                        if g.target == "win":
                            g.board.push(order[0])  # user already winning: nothing to give away
                        else:
                            need_check.append((g, order))
                # veto loop for draw targets: check candidates in policy order
                k = 0
                pending = need_check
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
                        if ucp < HYST or k == len(order) - 1:
                            g.board.push(order[k])
                        else:
                            g.vetoes += 1
                            nxt.append((g, order))
                    pending = nxt
                    k += 1
                for g in ot:
                    g.plies += 1
                    finish(g)
            if step % 10 == 0:
                print(f"step {step}: live {len(live)}, sf calls {sf.calls}, {time.perf_counter() - t0:.0f}s", flush=True)
        # B cap adjudication by SF class
        capped = [g for g in games if g.variant in ("B", "C", "E") and g.reason == "cap"]
        if capped:
            cps = sf.many([g.board.fen() for g in capped])
            for g, cp in zip(capped, cps):
                ucp = cp if g.user else -cp
                g.success = ucp >= 300 if g.target == "win" else ucp >= -50
    print(f"done in {time.perf_counter() - t0:.0f}s, sf calls {sf.calls}")
    with open(dst, "w", encoding="utf-8") as f:
        for g in games:
            r = sel[g.pos]
            f.write(json.dumps({
                "pos": g.pos, "fen": r["fen"], "r50": r["r50"], "r95": r["r95"],
                "curve": r["curve"], "R": g.R, "variant": g.variant, "target": g.target,
                "success": g.success, "reason": g.reason, "reached95": g.reached95,
                "plies": g.plies, "vetoes": g.vetoes, "chances": g.chances,
            }) + "\n")


if __name__ == "__main__":
    main()
