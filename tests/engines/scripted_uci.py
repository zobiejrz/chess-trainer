"""A scripted UCI engine for the UCI client's tests: never a real engine (native DESIGN §5.5 H22).

Run as `python scripted_uci.py SCRIPT [--transcript FOLDER] [--pidfile FILE]`. `SCRIPT` is a
JSON file mapping a command (the first word of a line received: `uci`, `isready`, `go`, `stop`,
`quit`, …, or `start` for what to do before reading anything) to what the engine does in reply:
a list of steps, or for `go` a list of such lists, taken one per `go` (the last one repeated).
A step is a line to print on stdout, or one of:

- `@err TEXT`: print TEXT on stderr;
- `@exit CODE`: exit at once with CODE;
- `@sleep SECONDS`: sleep;
- `@wait stop`: go on reading lines (answering `isready`, recording the rest) until `stop`
  arrives, then carry on with the next step; `quit` meanwhile exits;
- `@huge N`: print a line of N `x` characters;
- `@bytes HEX`: write these bytes as they are (no newline added);
- `@cwd`, `@env NAME`: print `info string ` and the working folder, or the variable's value;
- `@ignore_term`: ignore SIGTERM from now on (POSIX), so only a kill ends the process.

Without an entry, `uci` answers `id name Scripted`, `uciok`; `isready` answers `readyok`;
`quit` exits 0; anything else is ignored. With `--transcript FOLDER` the conversation is written
as `tests/engines/fake_uci.py` writes it (`> ` received, `< ` stdout, `! ` stderr); with
`--pidfile FILE` the process writes its pid there first.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from typing import Any

DEFAULTS: dict[str, list[str]] = {
    "uci": ["id name Scripted", "uciok"],
    "isready": ["readyok"],
    "quit": ["@exit 0"],
}


def transcript_file() -> str | None:
    argv = sys.argv
    if "--transcript" not in argv:
        return None
    folder = argv[argv.index("--transcript") + 1]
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


def out(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def received() -> str | None:
    raw = sys.stdin.buffer.readline()
    if not raw:
        record(">", "(eof)")
        return None
    line = raw.decode("utf-8", "replace").rstrip("\r\n")
    record(">", line)
    return line


def run(steps: list[str]) -> None:
    for step in steps:
        word, _, rest = step.partition(" ")
        if word == "@err":
            record("!", rest)
            sys.stderr.write(rest + "\n")
            sys.stderr.flush()
        elif word == "@exit":
            sys.exit(int(rest))
        elif word == "@sleep":
            time.sleep(float(rest))
        elif word == "@wait":
            while (line := received()) is not None and line.strip() != rest:
                if line.strip() == "quit":
                    sys.exit(0)
                if line.strip() == "isready":
                    say("readyok")
            if line is None:
                sys.exit(0)
        elif word == "@huge":
            record("<", f"({rest} x)")
            out(b"x" * int(rest) + b"\n")
        elif word == "@bytes":
            record("<", f"(bytes {rest})")
            out(bytes.fromhex(rest))
        elif word == "@cwd":
            say(f"info string {os.getcwd()}")
        elif word == "@env":
            say(f"info string {os.environ.get(rest, '(unset)')}")
        elif word == "@ignore_term":
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        else:
            say(step)


def say(line: str) -> None:
    record("<", line)
    out(line.encode("utf-8") + b"\n")


def main() -> None:
    if "--pidfile" in sys.argv:
        with open(sys.argv[sys.argv.index("--pidfile") + 1], "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    with open(sys.argv[1], encoding="utf-8") as f:
        script: dict[str, Any] = json.load(f)
    searches: list[list[str]] = script.get("go", [[]])
    taken = 0
    run(script.get("start", []))
    while (line := received()) is not None:
        word = line.split(" ", 1)[0].strip()
        if word == "go":
            run(searches[min(taken, len(searches) - 1)])
            taken += 1
        elif word in script or word in DEFAULTS:
            run(script.get(word, DEFAULTS.get(word, [])))


if __name__ == "__main__":
    main()
