"""Spike: mine endgame entry points from (the start of) a Lichess monthly PGN.

usage: python -I mine.py <pgn.zst> <out.jsonl> [max_games]

Header filter: rated standard, both ratings 600-2800, blitz or slower by Lichess's
estimate (base + 40 * inc >= 180 s; correspondence excluded: no clock), result known,
termination Normal or Time forfeit.
Endgame: majors + minors (both sides, kings and pawns excluded) <= 6 (Lichess Divider).
Entry point: after a capture inside the endgame, the first position where the side to
move is not in check and the game's next move is not a capture (exchange over), with
>= 30 s on the mover's clock. Every capture in the endgame can give one entry point.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import re
import subprocess
import sys
import time
from collections import Counter

import chess

HDR = re.compile(r'^\[(\w+) "(.*)"\]$')
TOKEN = re.compile(r"\{[^}]*\}|\d+\.(?:\.\.)?|\S+")
CLK = re.compile(r"\[%clk (\d+):(\d+):(\d+)\]")
RESULTS = {"1-0", "0-1", "1/2-1/2", "*"}


def header_ok(h: dict[str, str], stats: Counter[str]) -> bool:
    stats["games"] += 1
    if not h.get("Event", "").startswith("Rated"):
        stats["drop_unrated"] += 1
        return False
    tc = h.get("TimeControl", "-")
    if tc == "-":
        stats["drop_correspondence"] += 1
        return False
    base, _, inc = tc.partition("+")
    if int(base) + 40 * int(inc or 0) < 180:
        stats["drop_bullet"] += 1
        return False
    try:
        we, be = int(h["WhiteElo"]), int(h["BlackElo"])
    except (KeyError, ValueError):
        stats["drop_noelo"] += 1
        return False
    if not (600 <= we <= 2800 and 600 <= be <= 2800):
        stats["drop_elo_range"] += 1
        return False
    if h.get("Result") not in ("1-0", "0-1", "1/2-1/2"):
        stats["drop_result"] += 1
        return False
    if h.get("Termination") not in ("Normal", "Time forfeit"):
        stats["drop_termination"] += 1
        return False
    stats["kept_header"] += 1
    return True


def majors_minors(b: chess.Board) -> int:
    return chess.popcount(b.occupied & ~b.kings & ~b.pawns)


def mine_game(h: dict[str, str], movetext: str, stats: Counter[str]) -> list[dict]:
    sans: list[str] = []
    clks: list[int | None] = []
    for tok in TOKEN.findall(movetext):
        if tok[0] == "{":
            m = CLK.search(tok)
            if m and clks:
                clks[-1] = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        elif tok[0].isdigit() and tok.endswith("."):
            continue
        elif tok in RESULTS:
            break
        else:
            sans.append(tok.rstrip("?!"))
            clks.append(None)
    b = chess.Board()
    moves: list[chess.Move] = []
    try:
        for s in sans:
            mv = b.parse_san(s)
            moves.append(mv)
            b.push(mv)
    except ValueError:
        stats["drop_bad_san"] += 1
        return []
    # replay, looking for entry points
    b = chess.Board()
    out = []
    pending = False  # a capture happened in the endgame; waiting for quiet
    in_eg = False
    res = h["Result"]
    tc = h["TimeControl"]
    gid = h.get("Site", "").rsplit("/", 1)[-1]
    for ply, mv in enumerate(moves):
        is_cap = b.is_capture(mv)
        b.push(mv)
        if not in_eg and majors_minors(b) <= 6:
            in_eg = True
            stats["games_reach_endgame"] += 1
        if not in_eg:
            continue
        if is_cap:
            pending = True
        nxt = ply + 1
        if pending and nxt < len(moves) and not b.is_check() and not b.is_capture(moves[nxt]):
            pending = False
            stats["entries"] += 1
            # mover's clock: after their previous move (ply - 1)
            clk = clks[ply - 1] if ply >= 1 else None
            opp_clk = clks[ply]
            if clk is None or clk < 30:
                stats["drop_clock"] += 1
                continue
            mover_white = b.turn == chess.WHITE
            score = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}[res]
            out.append(
                {
                    "fen": b.fen(),
                    "gid": gid,
                    "ply": nxt,
                    "mover_elo": int(h["WhiteElo"] if mover_white else h["BlackElo"]),
                    "opp_elo": int(h["BlackElo"] if mover_white else h["WhiteElo"]),
                    "mover_score": score if mover_white else 1.0 - score,
                    "tc": tc,
                    "term": h["Termination"],
                    "clk": clk,
                    "opp_clk": opp_clk,
                    "plies_left": len(moves) - nxt,
                    "n_entry": sum(1 for _ in ()),
                    "pieces": chess.popcount(b.occupied),
                }
            )
    return out


def worker(chunk: list[tuple[list[str], str]]) -> tuple[list[dict], Counter[str]]:
    stats: Counter[str] = Counter()
    out: list[dict] = []
    for hdr_lines, movetext in chunk:
        h = {}
        for line in hdr_lines:
            m = HDR.match(line)
            if m:
                h[m[1]] = m[2]
        if header_ok(h, stats):
            es = mine_game(h, movetext, stats)
            for i, e in enumerate(es):
                e["n_entry"] = i
            out.extend(es)
            if es:
                stats["games_with_entry"] += 1
    return out, stats


def read_games(path: str, max_games: int):
    p = subprocess.Popen(["zstd", "-dc", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert p.stdout
    hdr: list[str] = []
    n = 0
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\n")
        if line.startswith("["):
            hdr.append(line)
        elif line.startswith("1.") or (line and hdr and not line.startswith("[")):
            if hdr:
                yield hdr, line
                n += 1
                hdr = []
                if n >= max_games:
                    break
    p.kill()


def main() -> None:
    src, dst = sys.argv[1], sys.argv[2]
    max_games = int(sys.argv[3]) if len(sys.argv) > 3 else 10**12
    t0 = time.perf_counter()
    stats: Counter[str] = Counter()
    chunk: list = []
    chunks = []

    def gen():
        nonlocal chunk
        for g in read_games(src, max_games):
            chunk.append(g)
            if len(chunk) == 2000:
                yield chunk
                chunk = []
        if chunk:
            yield chunk

    n_out = 0
    with mp.Pool(10) as pool, open(dst, "w", encoding="utf-8") as f:
        for es, st in pool.imap_unordered(worker, gen()):
            stats.update(st)
            for e in es:
                f.write(json.dumps(e) + "\n")
            n_out += len(es)
    dt = time.perf_counter() - t0
    stats["kept_entries"] = n_out
    print(json.dumps(dict(stats), indent=1))
    print(f"elapsed {dt:.1f}s, {stats['games'] / dt:.0f} games/s")


if __name__ == "__main__":
    main()
