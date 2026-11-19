"""Engine fakes for every endgame test: tests never run a real engine (SPEC.md §12.5,
docs/endgames/DESIGN.md §5.4). Importable as `fakes` from any test (pytest's `pythonpath`).

- `FakeMaia` (`MaiaEngine`): scripted candidates per position, a seeded sampler over them.
- `FakeMaiaLauncher` (`MaiaLauncher`): starts `FakeMaia`s with the script, records the seeds.
- `FakeJudge` (`Judge`): evaluations from a function or a table.

Positions are keyed by FEN: a script or table key is a full FEN or an EPD (the FEN without the
move counters), matched in that order. Each fake can be told to fail (`problem`), and records
its calls.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from chess_trainer import chesscore
from chess_trainer.engines import Candidate, EngineProblem, Evaluation, MaiaReply, ProblemKind

DRAW_WDL = (0, 1000, 0)
"""The WDL of an unscripted candidate."""
LEVEL = Evaluation(cp=0)
"""`FakeJudge`'s default evaluation."""


@dataclass(frozen=True, slots=True)
class Scripted:
    """A position's candidates in policy order, with the sampler's weights (`None`: equal)."""

    candidates: tuple[Candidate, ...]
    weights: tuple[float, ...] | None = None

    def __post_init__(self) -> None:
        if self.weights is not None and len(self.weights) != len(self.candidates):
            raise ValueError("one weight per candidate")


def scripted(*lines: tuple[str, tuple[int, int, int]], weights: Sequence[float] = ()) -> Scripted:
    """`scripted(("e2e4", (400, 300, 300)), ("d2d4", (350, 300, 350)), weights=[3, 1])`."""
    candidates = tuple(Candidate(chesscore.Move.from_uci(uci), wdl) for uci, wdl in lines)
    return Scripted(candidates, tuple(weights) if weights else None)


def lookup[T](table: Mapping[str, T], board: chesscore.Board) -> T | None:
    """`table`'s entry for `board`: by full FEN, else by EPD."""
    found = table.get(board.fen())
    return found if found is not None else table.get(board.epd())


def unscripted(board: chesscore.Board) -> Scripted:
    """Every legal move, sorted by UCI, each a draw."""
    moves = sorted(board.legal_moves, key=lambda m: m.uci())
    return Scripted(tuple(Candidate(m, DRAW_WDL) for m in moves))


class FakeMaia:
    """A `MaiaEngine`: `go` samples one of the position's scripted candidates."""

    def __init__(
        self,
        script: Mapping[str, Scripted] | None = None,
        *,
        seed: int = 0,
        fallback: Callable[[chesscore.Board], Scripted] = unscripted,
        problem: EngineProblem | None = None,
        fail_after: int | None = None,
    ) -> None:
        """`problem` is returned by every call (from the `fail_after`-th `go` on, if given)."""
        self.script = dict(script or {})
        self.seed = seed
        self._rng = random.Random(seed)
        self._fallback = fallback
        self.problem = problem
        self.fail_after = fail_after
        self.configured: list[tuple[int, int]] = []
        self.positions: list[str] = []
        self.closed = False

    def configure(self, self_elo: int, oppo_elo: int) -> EngineProblem | None:
        if self.problem is not None and self.fail_after is None:
            return self.problem
        self.configured.append((self_elo, oppo_elo))
        return None

    def go(self, board: chesscore.Board) -> MaiaReply | EngineProblem:
        if self.closed:
            return EngineProblem(ProblemKind.CRASHED, "closed")
        failing = self.fail_after is None or len(self.positions) >= self.fail_after
        self.positions.append(board.fen())
        if self.problem is not None and failing:
            return self.problem
        entry = lookup(self.script, board) or self._fallback(board)
        if not entry.candidates:
            return EngineProblem(ProblemKind.CRASHED, f"no move in {board.fen()}")
        weights = entry.weights or (1.0,) * len(entry.candidates)
        played = self._rng.choices(entry.candidates, weights=weights)[0]
        return MaiaReply(played.move, entry.candidates)

    def close(self) -> None:
        self.closed = True


@dataclass
class FakeMaiaLauncher:
    """A `MaiaLauncher` of `FakeMaia`s sharing one script; `problem` makes `start` fail."""

    script: Mapping[str, Scripted] = field(default_factory=dict)
    problem: EngineProblem | None = None
    seeds: list[int] = field(default_factory=list)
    started: list[FakeMaia] = field(default_factory=list)

    def start(self, seed: int) -> FakeMaia | EngineProblem:
        self.seeds.append(seed)
        if self.problem is not None:
            return self.problem
        engine = FakeMaia(self.script, seed=seed)
        self.started.append(engine)
        return engine


class FakeJudge:
    """A `Judge` from a function of the board, or a table by FEN (`default` elsewhere)."""

    def __init__(
        self,
        evaluate: Callable[[chesscore.Board], Evaluation] | Mapping[str, Evaluation] | None = None,
        *,
        default: Evaluation = LEVEL,
        problem: EngineProblem | None = None,
        fail_after: int | None = None,
    ) -> None:
        self._evaluate = evaluate
        self.default = default
        self.problem = problem
        self.fail_after = fail_after
        self.positions: list[str] = []
        self.closed = False

    def evaluate(self, board: chesscore.Board) -> Evaluation | EngineProblem:
        failing = self.fail_after is None or len(self.positions) >= self.fail_after
        self.positions.append(board.fen())
        if self.problem is not None and failing:
            return self.problem
        if self.closed:
            return EngineProblem(ProblemKind.CRASHED, "closed")
        if callable(self._evaluate):
            return self._evaluate(board)
        if self._evaluate is not None:
            found = lookup(self._evaluate, board)
            if found is not None:
                return found
        return self.default

    def close(self) -> None:
        self.closed = True
