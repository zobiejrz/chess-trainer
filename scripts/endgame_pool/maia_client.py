"""The project side of the Maia steps: start `maia_worker.py` under Maia-3's own Python.

The project's .venv never imports torch or maia3. The Maia Python is `--maia-python`, else
`$MAIA3_PYTHON`, else the research spike's environment `~/.local/share/maia3-spike/venv` when it
exists. Its Hugging Face cache is `$HF_HOME` if set, else the spike's `.../maia3-spike/hf` when it
exists, else Hugging Face's default; the worker never downloads (`--local-files-only`) and refuses
a checkpoint whose SHA-256 is not the pinned one (DESIGN §3 "Model pinning").
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from endgame_pool.common import MAIA_MODEL, MAIA_REVISION, MAIA_SHA256, OPPONENT_ELO

SPIKE_ROOT = Path.home() / ".local" / "share" / "maia3-spike"
WORKER = Path(__file__).resolve().parent / "maia_worker.py"

WDL = tuple[float, float, float]
"""Win, draw, loss probabilities for the side to move."""
Policy = dict[str, float]
"""Legal moves (UCI) → probability."""


class MaiaError(RuntimeError):
    """The Maia worker could not start or failed a request."""


class Evaluator(Protocol):
    """Maia's value head for the side to move at (SelfElo, OppoElo)."""

    def wdl(self, fens: Sequence[str], self_elos: Sequence[int]) -> list[WDL]:
        """WDL of each position at SelfElo = `self_elos[i]`, OppoElo = the opponent's 2400."""
        ...


def default_python() -> Path | None:
    if env := os.environ.get("MAIA3_PYTHON"):
        return Path(env)
    for name in ("bin/python", "Scripts/python.exe"):
        candidate = SPIKE_ROOT / "venv" / name
        if candidate.is_file():
            return candidate
    return None


class MaiaWorker:
    """One worker process; requests are batched and answered in order."""

    def __init__(self, python: Path, threads: int = 0) -> None:
        env = dict(os.environ)
        if "HF_HOME" not in env and (SPIKE_ROOT / "hf").is_dir():
            env["HF_HOME"] = str(SPIKE_ROOT / "hf")
        if threads:
            env["OMP_NUM_THREADS"] = str(threads)
        command = [str(python), "-I", str(WORKER), "--model", MAIA_MODEL]
        command += ["--revision", MAIA_REVISION, "--sha256", MAIA_SHA256]
        command += ["--threads", str(threads)]
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=env,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            raise MaiaError(f"cannot start {python}: {exc}") from None
        hello = self._read()
        if "ready" not in hello:
            self.close()
            raise MaiaError(f"Maia worker failed to start: {hello.get('error', hello)}")
        self.info: dict[str, str] = hello["ready"]

    def _read(self) -> dict[str, Any]:
        assert self._process.stdout is not None
        line = self._process.stdout.readline()
        if not line:
            raise MaiaError(f"Maia worker exited (status {self._process.poll()})")
        reply: dict[str, Any] = json.loads(line)
        return reply

    def _request(
        self, op: str, fens: Sequence[str], self_elos: Sequence[int], oppo_elos: Sequence[int]
    ) -> dict[str, Any]:
        assert self._process.stdin is not None
        request = {"op": op, "fens": list(fens), "self": list(self_elos), "oppo": list(oppo_elos)}
        self._process.stdin.write(json.dumps(request, separators=(",", ":")) + "\n")
        self._process.stdin.flush()
        reply = self._read()
        if "error" in reply:
            raise MaiaError(f"Maia worker: {reply['error']}")
        return reply

    def wdl(self, fens: Sequence[str], self_elos: Sequence[int]) -> list[WDL]:
        return self.wdl_at(fens, self_elos, [OPPONENT_ELO] * len(fens))

    def wdl_at(
        self, fens: Sequence[str], self_elos: Sequence[int], oppo_elos: Sequence[int]
    ) -> list[WDL]:
        if not fens:
            return []
        reply = self._request("wdl", fens, self_elos, oppo_elos)
        return [(w, d, loss) for w, d, loss in reply["wdl"]]

    def policy(
        self, fens: Sequence[str], self_elos: Sequence[int], oppo_elos: Sequence[int]
    ) -> list[tuple[WDL, Policy]]:
        if not fens:
            return []
        reply = self._request("policy", fens, self_elos, oppo_elos)
        return [
            ((w, d, loss), {uci: p for uci, p in moves})
            for (w, d, loss), moves in zip(reply["wdl"], reply["policy"], strict=True)
        ]

    def close(self) -> None:
        if self._process.stdin is not None:
            self._process.stdin.close()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
