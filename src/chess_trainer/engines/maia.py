"""Maia-3, the rated-endgames opponent: pinned launch, validation, `go`. See SPEC.md §12.5,
docs/endgames/DESIGN.md §5.1.

The app starts the user's `maia3-uci` itself with the pinned model flags and the attempt's seed,
so the model is the pinned one whatever the user's defaults. A process is *valid* when it
completes the UCI handshake with the options the opponent needs, answers `isready`, and the
checkpoint its stderr names has the pinned SHA-256 (hashed once per path and modification
time in a run). A checkpoint missing from the Hugging Face cache makes the process exit while
resolving it: `MODEL_NOT_CACHED`.

Boards in and moves out are the native core's, and so is the UCI client (`chesscore.engine`):
each `go` sends the board with its move stack.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.chesscore import engine as uci
from chess_trainer.engines import process
from chess_trainer.engines.types import (
    Candidate,
    EngineProblem,
    MaiaReply,
    ProblemKind,
)

_log = logging.getLogger(__name__)

MAIA_EXECUTABLE = "maia3-uci"
"""Looked up on `PATH` while `engines.maia_path` is `null`."""
MAIA_REPOSITORY = "https://github.com/CSSLab/maia3.git"
MAIA_MODEL = "5m"
MAIA_REVISION = "b6559de2398d7140b985f28fd2c19fb5e47ddabe"
"""The Hugging Face revision of the pinned checkpoint."""
MAIA_SHA256 = "ba14208b2992d85502f5fb501934abf6aaaeb355e9f3fdf90e326911f562524f"
"""SHA-256 of `maia3-5m.pt` at `MAIA_REVISION`."""
TORCH_CPU_INDEX = "https://download.pytorch.org/whl/cpu"

START_TIMEOUT_S = 30.0
"""The handshake and the model load (`isready`) together (§12.5)."""
GO_TIMEOUT_S = 10.0
"""One `go` (≈ 30 ms; DESIGN §10)."""
STDERR_GRACE_S = 0.5
"""How long to wait, after `readyok`, for the checkpoint line to arrive on stderr (§12.5)."""
MULTIPV = 10
TEMPERATURE = "1.0"
"""Maia-3 samples its policy (DESIGN §6); its `Temperature` is a string option."""
ELO_RANGE = (0, 3000)
"""`SelfElo` and `OppoElo` must cover it."""
ACCEPT_UNVERIFIED_CHECKPOINT = True
"""DESIGN §18 #8 (open, recommended): a process that names no checkpoint is accepted with a
logged warning, since the pinned flags still select the file."""

_LOADING = re.compile(r"loading Maia3 checkpoint (?P<path>.+)$")
_RESOLVING = "resolving Maia3 checkpoint"


def maia_command(executable: str, seed: int) -> list[str]:
    """The command line of every Maia-3 process (§12.5)."""
    return [
        executable,
        "--model",
        MAIA_MODEL,
        "--revision",
        MAIA_REVISION,
        "--local-files-only",
        "--device",
        "cpu",
        "--seed",
        str(seed),
    ]


def maia_threads(judge_threads: int, cpus: int | None = None) -> int:
    """Maia's `OMP_NUM_THREADS`: the CPUs Stockfish leaves, at least one (DESIGN §5.1)."""
    cpus = cpus if cpus is not None else (os.cpu_count() or 1)
    return max(1, cpus - judge_threads)


def option_problem(options: Mapping[str, uci.Option]) -> EngineProblem | None:
    """Whether the UCI options lack one the opponent needs (§12.5)."""
    for name in ("SelfElo", "OppoElo"):
        option = options.get(name)
        low, high = ELO_RANGE
        ok = (
            option is not None
            and option.type == "spin"
            and (option.min is None or option.min <= low)
            and (option.max is None or option.max >= high)
        )
        if not ok:
            return EngineProblem(ProblemKind.MISSING_OPTION, f"{name} (spin {low}-{high})")
    multipv = options.get("MultiPV")
    if multipv is None or multipv.type != "spin" or (multipv.max or 0) < MULTIPV:
        return EngineProblem(ProblemKind.MISSING_OPTION, f"MultiPV (up to {MULTIPV})")
    if options.get("Temperature") is None:
        return EngineProblem(ProblemKind.MISSING_OPTION, "Temperature")
    return None


_hashes: dict[tuple[str, int, int], str] = {}
_hashes_lock = threading.Lock()


def checkpoint_sha256(path: Path) -> str:
    """The file's SHA-256, computed once per path, size and modification time in a run."""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _hashes_lock:
        known = _hashes.get(key)
    if known is not None:
        return known
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    value = digest.hexdigest()
    with _hashes_lock:
        _hashes[key] = value
    return value


def named_checkpoint(stderr: Sequence[str]) -> Path | None:
    """The checkpoint a Maia-3 process said it loads, if it said so."""
    for line in stderr:
        found = _LOADING.search(line.strip())
        if found:
            return Path(found.group("path").strip())
    return None


def _settled_stderr(started: process.EngineProcess) -> list[str]:
    """The stderr lines once the checkpoint line has arrived, or after `STDERR_GRACE_S`.
    Maia-3 writes it before `readyok`, but stdout and stderr are read by separate threads, so
    `readyok` can be seen first."""
    deadline = time.monotonic() + STDERR_GRACE_S
    while True:
        stderr = list(started.stderr)
        if named_checkpoint(stderr) is not None or time.monotonic() >= deadline:
            return stderr
        time.sleep(0.01)


def checkpoint_problem(stderr: Sequence[str]) -> tuple[EngineProblem | None, Path | None]:
    """Whether the checkpoint named on stderr is the pinned one; with the checkpoint (`None`:
    unnamed, accepted unverified as `ACCEPT_UNVERIFIED_CHECKPOINT` says)."""
    checkpoint = named_checkpoint(stderr)
    if checkpoint is None:
        if ACCEPT_UNVERIFIED_CHECKPOINT:
            _log.warning("Maia-3 named no checkpoint; its model cannot be verified")
            return None, None
        return EngineProblem(ProblemKind.WRONG_MODEL, "no checkpoint named"), None
    try:
        digest = checkpoint_sha256(checkpoint)
    except OSError as exc:
        return EngineProblem(ProblemKind.WRONG_MODEL, f"{checkpoint}: {exc}"), checkpoint
    if digest != MAIA_SHA256:
        return EngineProblem(ProblemKind.WRONG_MODEL, f"{checkpoint}: sha256 {digest}"), checkpoint
    return None, checkpoint


def install_commands(system: str) -> tuple[str, ...]:
    """The install steps of §12.5 as shell commands for `system` (`sys.platform`)."""
    windows = system == "win32"
    venv = r"maia3-env\Scripts" if windows else "maia3-env/bin"
    sep = "\\" if windows else "/"
    python = "py -3.12" if windows else "python3"
    commands = [
        f"git clone {MAIA_REPOSITORY}",
        f"{python} -m venv maia3-env",
    ]
    if system.startswith("linux"):
        commands.append(f"{venv}/pip install --index-url {TORCH_CPU_INDEX} torch")
    commands += [
        f"{venv}{sep}pip install .{sep}maia3",
        f"{venv}{sep}maia3-cache --model {MAIA_MODEL} --revision {MAIA_REVISION}",
    ]
    return tuple(commands)


def install_target(system: str) -> str:
    """The executable to point the app at, relative to where the steps ran."""
    return r"maia3-env\Scripts\maia3-uci.exe" if system == "win32" else "maia3-env/bin/maia3-uci"


@dataclass(frozen=True, slots=True)
class MaiaCheck:
    """What validating a process found."""

    checkpoint: Path | None
    """The checkpoint it loaded; `None` when it named none (unverified)."""

    @property
    def verified(self) -> bool:
        return self.checkpoint is not None


class MaiaProcess:
    """A validated Maia-3 process (`MaiaEngine`); only one thread may call it."""

    def __init__(self, engine: process.EngineProcess, check: MaiaCheck) -> None:
        self._engine = engine
        self.check = check

    def configure(self, self_elo: int, oppo_elo: int) -> EngineProblem | None:
        options: dict[str, str | int] = {
            "Temperature": TEMPERATURE,
            "SelfElo": self_elo,
            "OppoElo": oppo_elo,
        }
        try:
            self._engine.engine.configure(options, timeout=GO_TIMEOUT_S)
        except Exception as exc:
            return self._engine.problem(exc, "configuring")
        return None

    def go(self, board: chesscore.Board) -> MaiaReply | EngineProblem:
        deadline = time.monotonic() + GO_TIMEOUT_S
        try:
            analysis = self._engine.engine.analysis(
                board, uci.Limit(depth=1), multipv=MULTIPV, timeout=GO_TIMEOUT_S
            )
            best = analysis.wait(max(0.0, deadline - time.monotonic()))
            lines = analysis.multipv
        except Exception as exc:
            return self._engine.problem(exc, "searching")
        if best.move is None:
            return EngineProblem(ProblemKind.CRASHED, f"no move in {board.fen()}")
        return MaiaReply(best.move, candidates(lines))

    def close(self) -> None:
        self._engine.close()


def candidates(lines: Sequence[uci.InfoDict]) -> tuple[Candidate, ...]:
    """The candidate lines with a move and a WDL, in MultiPV order."""
    found = []
    for info in sorted(lines, key=lambda i: i.get("multipv", 1)):
        pv, wdl = info.get("pv"), info.get("wdl")
        if not pv or wdl is None:
            continue
        relative = wdl.relative
        found.append(Candidate(pv[0], (relative.wins, relative.draws, relative.losses)))
    return tuple(found)


class MaiaProcessLauncher:
    """Starts Maia-3 processes with the pinned flags (`MaiaLauncher`).

    `prefix` goes before the executable (tests run a fake engine script with the Python
    interpreter); `cpus` overrides the CPU count for `OMP_NUM_THREADS`.
    """

    def __init__(
        self,
        executable: str,
        *,
        judge_threads: int,
        prefix: Sequence[str] = (),
        cpus: int | None = None,
        timeout: float = START_TIMEOUT_S,
    ) -> None:
        self.executable = executable
        self.judge_threads = judge_threads
        self._prefix = tuple(prefix)
        self._cpus = cpus
        self._timeout = timeout

    def start(self, seed: int) -> MaiaProcess | EngineProblem:
        env = {
            **os.environ,
            "OMP_NUM_THREADS": str(maia_threads(self.judge_threads, self._cpus)),
        }
        deadline = time.monotonic() + self._timeout
        command = [*self._prefix, *maia_command(self.executable, seed)]
        started = process.start(command, self._timeout, env)
        if isinstance(started, EngineProblem):
            return started
        problem = option_problem(started.options)
        if problem is None:
            problem = self._load(started, max(0.1, deadline - time.monotonic()))
        if problem is not None:
            started.close()
            return problem
        problem, checkpoint = checkpoint_problem(_settled_stderr(started))
        if problem is not None:
            started.close()
            return problem
        return MaiaProcess(started, MaiaCheck(checkpoint))

    @staticmethod
    def _load(started: process.EngineProcess, timeout: float) -> EngineProblem | None:
        """`isready`: Maia-3 loads its checkpoint now."""
        try:
            started.engine.ping(timeout=timeout)
        except uci.EngineTerminatedError:
            stderr = list(started.stderr)
            if any(_RESOLVING in line for line in stderr) and named_checkpoint(stderr) is None:
                return EngineProblem(ProblemKind.MODEL_NOT_CACHED, process.last_line(stderr))
            return EngineProblem(
                ProblemKind.CRASHED, f"exited while loading: {process.last_line(stderr)}"
            )
        except Exception as exc:
            return started.problem(exc, "loading the model")
        return None
