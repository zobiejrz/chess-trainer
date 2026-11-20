"""A fake UCI engine for the engine wrappers' tests: never a real engine (SPEC.md §12.5).

Run as `python fake_uci.py [flags]`. The environment chooses the behaviour:

- `FAKE_UCI`: comma-separated words. `maia` or `stockfish` (default) picks the dialect; faults:
  `exit_at_start`, `silent`, `no_selfelo`, `small_multipv`, `no_temperature`, `not_cached`,
  `no_checkpoint_line`, `crash_on_go`, `hang_on_go`, `crash_on_ready`, `no_avx2`, `neon`,
  `old_compiler`, `mate`. Extras for the engine transcripts (native DESIGN §5.5 H22), none of
  which changes the default behaviour: `hold` keeps `go infinite`'s `bestmove` until `stop`
  (or `quit`); `lines` makes the Stockfish dialect answer one `info` per `MultiPV` line (the
  sorted legal moves in turn, each with its reply as a two-move `pv`, scores 10 cp apart),
  and for `go infinite` at depths 1 and 2; `varied` gives each position its own score (from a
  CRC of its FEN; one in eleven a mate), so that move classes vary.
- `FAKE_UCI_CHECKPOINT`: the checkpoint Maia names on stderr when it loads.
- `FAKE_UCI_LOG`: a file to which one JSON line per event is appended (the command line and
  `OMP_NUM_THREADS` at start, every `setoption` and `go`).
- `FAKE_UCI_TRANSCRIPT` (or the argument `--transcript FOLDER`): a folder in which each process
  writes its whole conversation, in order, to the next free `NN.txt` (`01.txt`, `02.txt`, … in
  the order the processes started): `> line` for every line received, `< line` for every line
  sent on stdout, `! line` on stderr, and `> (eof)` when the input ends without `quit`.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
import zlib

from chess_trainer import chesscore

MODE = set(filter(None, os.environ.get("FAKE_UCI", "stockfish").split(",")))
MAIA = "maia" in MODE
LOG = os.environ.get("FAKE_UCI_LOG")


def log(**event: object) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")


def transcript_folder() -> str | None:
    argv = sys.argv
    if "--transcript" in argv:
        return argv[argv.index("--transcript") + 1]
    return os.environ.get("FAKE_UCI_TRANSCRIPT")


def transcript_file() -> str | None:
    """This process's transcript: the next free `NN.txt` in the folder, taken atomically."""
    folder = transcript_folder()
    if not folder:
        return None
    for number in range(1, 1000):
        path = os.path.join(folder, f"{number:02d}.txt")
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            continue
        return path
    raise RuntimeError(f"no free transcript name in {folder}")


TRANSCRIPT = transcript_file()


def record(direction: str, line: str) -> None:
    if TRANSCRIPT:
        with open(TRANSCRIPT, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"{direction} {line}\n")


def say(line: str) -> None:
    record("<", line)
    print(line, flush=True)


def err(line: str) -> None:
    record("!", line)
    print(line, file=sys.stderr, flush=True)


def seed() -> int:
    argv = sys.argv
    return int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 0


def uci() -> None:
    if MAIA:
        say("id name Maia3")
        say("id author CSSLab")
        if "no_selfelo" not in MODE:
            say("option name SelfElo type spin default 1500 min 0 max 5000")
        say("option name OppoElo type spin default 1500 min 0 max 5000")
        if "no_temperature" not in MODE:
            say("option name Temperature type string default 0.0")
        top = 5 if "small_multipv" in MODE else 20
        say(f"option name MultiPV type spin default 5 min 1 max {top}")
    else:
        say("id name Fakefish 17")
        say("id author Tests")
        say("option name Threads type spin default 1 min 1 max 1024")
        say("option name Hash type spin default 16 min 1 max 33554432")
        say("option name SyzygyPath type string default <empty>")
        say("option name MultiPV type spin default 1 min 1 max 256")
    say("uciok")


def ready() -> None:
    if MAIA:
        if "crash_on_ready" in MODE:
            err("Segmentation fault")
            sys.exit(139)
        if "not_cached" in MODE:
            err("resolving Maia3 checkpoint for Maia3 5M")
            err("Traceback (most recent call last):")
            err("maia3.model_registry.ModelResolutionError: Could not download 'maia3-5m.pt'")
            sys.exit(1)
        if "no_checkpoint_line" not in MODE:
            err("resolving Maia3 checkpoint for Maia3 5M")
            err(f"loading Maia3 checkpoint {os.environ.get('FAKE_UCI_CHECKPOINT', '/nowhere')}")
            err("Maia3 ready")
    say("readyok")


def compiler() -> None:
    if "old_compiler" in MODE:
        say("Unknown command: 'compiler'. Type help for more information.")
    elif "neon" in MODE:
        say("Compiled by                : clang++ 15.0.0 on Apple")
        say("Compilation settings       : 64bit NEON_DOTPROD POPCNT")
    else:
        settings = "64bit SSE41 SSSE3 SSE2 POPCNT" if "no_avx2" in MODE else "64bit AVX2 POPCNT"
        say("Compiled by                : g++ (GNUC) 13.2.0 on Linux")
        say(f"Compilation settings       : {settings}")


def position(line: str) -> chesscore.Board:
    words = line.split()
    if words[1] == "startpos":
        board, rest = chesscore.Board(), words[2:]
    else:
        end = words.index("moves") if "moves" in words else len(words)
        board, rest = chesscore.Board(" ".join(words[2:end])), words[end:]
    for uci_move in rest[1:]:
        board.push_uci(uci_move)
    return board


def score_of(board: chesscore.Board, rank: int) -> str:
    """The `score` of line `rank`: 37 cp, or (`varied`) the position's own, 10 cp per rank
    lower."""
    if "mate" in MODE:
        return "mate -3"
    if "varied" not in MODE:
        return f"cp {37 - 10 * (rank - 1)}"
    crc = zlib.crc32(board.epd().encode("ascii"))
    if crc % 11 == 0 and rank == 1:
        return f"mate {1 + crc % 3}"
    return f"cp {crc % 501 - 250 - 10 * (rank - 1)}"


def reply_to(board: chesscore.Board, move: chesscore.Move) -> str:
    """`move` and the first of the opponent's sorted replies, as a `pv`."""
    board.push(move)
    replies = sorted(board.legal_moves, key=lambda m: m.uci())
    board.pop()
    return f"{move.uci()} {replies[0].uci()}" if replies else move.uci()


def go(board: chesscore.Board, line: str, multipv: int, rng: random.Random) -> None:
    log(go=line, fen=board.fen())
    if "crash_on_go" in MODE:
        err("RuntimeError: out of memory")
        sys.exit(1)
    if "hang_on_go" in MODE:
        time.sleep(60)
    moves = sorted(board.legal_moves, key=lambda m: m.uci())
    infinite = "infinite" in line.split()
    if "lines" in MODE and not MAIA:
        for depth in (1, 2) if infinite else (1,):
            for rank, move in enumerate(moves[:multipv], start=1):
                say(
                    f"info depth {depth} seldepth {depth + 2} multipv {rank} "
                    f"score {score_of(board, rank)} nodes {1000 * depth} "
                    f"pv {reply_to(board, move)}"
                )
        finish(moves[0] if moves else None, infinite)
        return
    if MAIA:
        lines = moves[:multipv]
        for rank, move in enumerate(lines, start=1):
            win, draw = 100 * rank % 1000, 50
            say(
                f"info depth 1 multipv {rank} score cp {10 * rank} "
                f"wdl {win} {draw} {1000 - win - draw} pv {move.uci()}"
            )
        best = rng.choice(lines) if lines else None
    else:
        score = score_of(board, 1)
        best = moves[0] if moves else None
        pv = f" pv {best.uci()}" if best else ""
        say(f"info depth 5 seldepth 7 multipv 1 score {score} nodes 1000{pv}")
    finish(best, infinite)


HELD: list[str] = []
"""The `bestmove` line `hold` keeps until `stop`, if any."""


def finish(best: chesscore.Move | None, infinite: bool) -> None:
    line = f"bestmove {best.uci() if best else '0000'}"
    if infinite and "hold" in MODE:
        HELD[:] = [line]
    else:
        say(line)


def main() -> None:
    log(argv=sys.argv[1:], omp=os.environ.get("OMP_NUM_THREADS"))
    if "exit_at_start" in MODE:
        err("ModuleNotFoundError: No module named 'torch'")
        sys.exit(1)
    board = chesscore.Board()
    multipv = 1
    rng = random.Random(seed())
    for raw in sys.stdin:
        record(">", raw.rstrip("\r\n"))
        line = raw.strip()
        if not line or "silent" in MODE:
            continue
        if line == "uci":
            uci()
        elif line == "isready":
            ready()
        elif line == "compiler":
            compiler()
        elif line.startswith("setoption"):
            words = line.split()
            name = words[2]
            value = " ".join(words[4:]) if "value" in words else ""
            log(setoption=name, value=value)
            if name == "MultiPV":
                multipv = int(value)
        elif line.startswith("position"):
            board = position(line)
        elif line.startswith("go"):
            go(board, line, multipv, rng)
        elif line == "stop" and HELD:
            say(HELD.pop())
        elif line == "quit":
            return
    record(">", "(eof)")


if __name__ == "__main__":
    main()
