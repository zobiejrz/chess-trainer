"""Spike: Maia-3 UCI startup and per-call latency (run with the maia3 venv's python)."""

import os
import statistics
import subprocess
import sys
import time

MAIA = os.path.expanduser("~/.local/share/maia3-spike/venv/bin")
FENS = [
    "8/5k2/8/3K4/3P4/8/8/8 w - - 0 1",
    "8/8/4k3/8/2R5/8/r3PK2/8 w - - 0 1",
    "6k1/5pp1/7p/8/8/6PP/5PK1/8 w - - 0 40",
    "8/2p2k2/1p3p2/p1p2P2/P1P3P1/1P6/5K2/8 b - - 0 45",
    "2r3k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 30",
    "8/8/1p1k4/1P6/2PK4/8/8/8 w - - 0 50",
    "8/5pk1/6p1/8/4B3/6P1/5PK1/3b4 w - - 0 40",
    "4k3/R7/4K3/4P3/8/8/8/r7 w - - 0 60",
]


def main() -> None:
    model = sys.argv[1] if len(sys.argv) > 1 else "5m"
    multipv = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    env = dict(os.environ, HF_HOME=os.path.expanduser("~/.local/share/maia3-spike/hf"))
    t0 = time.perf_counter()
    p = subprocess.Popen(
        [f"{MAIA}/maia3-{model}", "--device", "cpu", "--no-use-amp", "--local-files-only",
         "--multipv", str(multipv)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    assert p.stdin and p.stdout

    def send(s: str) -> None:
        p.stdin.write(s + "\n")
        p.stdin.flush()

    def until(tok: str) -> list[str]:
        out = []
        while True:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError("engine died: " + (p.stderr.read() if p.stderr else ""))
            out.append(line.rstrip())
            if line.startswith(tok):
                return out

    send("uci")
    uci_lines = until("uciok")
    t_uci = time.perf_counter() - t0
    send("isready")
    until("readyok")
    t_ready = time.perf_counter() - t0
    print("\n".join(uci_lines))
    print(f"model={model} multipv={multipv} uciok={t_uci:.2f}s readyok={t_ready:.2f}s")
    send(f"setoption name SelfElo value 1500")
    send(f"setoption name OppoElo value 1600")
    times = []
    for rep in range(5):
        for fen in FENS:
            send(f"position fen {fen}")
            t = time.perf_counter()
            send("go")
            out = until("bestmove")
            times.append(time.perf_counter() - t)
            if rep == 0 and fen == FENS[0]:
                print("\n".join(out))
    times = times[len(FENS):]  # drop first round (warm-up)
    times.sort()
    print(
        f"go latency ms: median={1000 * statistics.median(times):.1f} "
        f"p90={1000 * times[int(0.9 * len(times))]:.1f} max={1000 * times[-1]:.1f}"
    )
    send("quit")
    p.wait()


if __name__ == "__main__":
    main()
