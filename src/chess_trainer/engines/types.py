"""The engines' interfaces and value types, Qt-free. See SPEC.md §12.5, docs/endgames/DESIGN.md
§5.4.

Core code takes the Protocols; the real classes (`maia.MaiaProcess`, `stockfish.StockfishJudge`)
wrap python-chess's engine client (native DESIGN §9.3, B12, until card 10). Boards and moves are
the native core's. Nothing here raises for an engine failure: every failure is an
`EngineProblem` value, returned in place of the result.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from chess_trainer import chesscore
from chess_trainer.tablebase.service import Result


class ProblemKind(StrEnum):
    """Why an engine cannot be used (§12.5)."""

    NOT_FOUND = "not_found"
    """No such file (or, unconfigured, none of that name on `PATH`)."""
    NOT_EXECUTABLE = "not_executable"
    """The file cannot be started."""
    NOT_UCI = "not_uci"
    """It started but never completed the UCI handshake."""
    MISSING_OPTION = "missing_option"
    """A UCI option the app needs is absent or has the wrong range."""
    MODEL_NOT_CACHED = "model_not_cached"
    """Maia-3's pinned checkpoint is not in the Hugging Face cache (`maia3-cache` fetches it)."""
    WRONG_MODEL = "wrong_model"
    """Maia-3 loaded a checkpoint whose SHA-256 is not the pinned one."""
    CRASHED = "crashed"
    """The process exited, or answered nonsense, while in use."""
    TIMEOUT = "timeout"
    """No answer in time."""


@dataclass(frozen=True, slots=True)
class EngineProblem:
    """An engine failure, with a technical detail for the log and the settings' status line."""

    kind: ProblemKind
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Candidate:
    """One of Maia-3's candidate moves (a MultiPV line)."""

    move: chesscore.Move
    wdl: tuple[int, int, int]
    """Win, draw, loss in permille after the move, from the view of the side that moves."""


@dataclass(frozen=True, slots=True)
class MaiaReply:
    """One `go`: the sampled move and the candidate lines in policy order (DESIGN §5.1, §7)."""

    move: chesscore.Move
    candidates: tuple[Candidate, ...]

    def candidate(self, move: chesscore.Move) -> Candidate | None:
        """The candidate line of `move`, if it is among them."""
        return next((c for c in self.candidates if c.move == move), None)


@dataclass(frozen=True, slots=True)
class Evaluation:
    """A position's evaluation from the side to move's view (DESIGN §5.4)."""

    cp: int | None = None
    """Centipawns; `None` with a mate score or a tablebase result."""
    mate: int | None = None
    """Moves to mate: positive for the side to move, negative against it."""
    tb: Result | None = None
    """The exact result; only the tablebase service sets it, never Stockfish."""
    best: chesscore.Move | None = None


class MaiaEngine(Protocol):
    """A running Maia-3 process, started with one seed (DESIGN §5.1)."""

    def configure(self, self_elo: int, oppo_elo: int) -> EngineProblem | None:
        """Set `Temperature` 1.0, `SelfElo` and `OppoElo` (once per attempt)."""
        ...

    def go(self, board: chesscore.Board) -> MaiaReply | EngineProblem:
        """The sampled move and the candidate lines for the side to move of `board`."""
        ...

    def close(self) -> None:
        """Stop the process (killed if it does not quit in time); never fails."""
        ...


class MaiaLauncher(Protocol):
    """Starts validated Maia-3 processes with the pinned flags."""

    def start(self, seed: int) -> MaiaEngine | EngineProblem: ...


class Judge(Protocol):
    """The Stockfish judge of rated endgames (DESIGN §5.2)."""

    def evaluate(self, board: chesscore.Board) -> Evaluation | EngineProblem:
        """One check of `board` within the node budget."""
        ...

    def close(self) -> None: ...
