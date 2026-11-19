"""One turn's engine work in a rated endgame, and the engines of a session. See SPEC.md §12.5,
§12.15; DESIGN §5.1, §10 of docs/endgames/DESIGN.md.

`run_turn` is blocking and Qt-free: given a `TurnRequest` (a board copy with its move stack) and
the engines, it checks the position after the user's move while Maia's `go` runs on it in
parallel, then chooses the opponent's reply (veto and resample) and reads the user's chance.
The session view runs it on its worker thread, which owns the engines (WP 4).

`SessionEngines` holds the engines of one session: the Stockfish judge (one process), the
optional tablebase service, and the Maia-3 processes. Maia has no seed option, so each attempt
plays against a process started with the attempt's seed (≈ 0.9 s); `prepare(seed)` starts the
next one in the background (the *warm spare*) once the current outcome is decided, and
`begin(seed, user_rating)` takes it (or starts one when the seeds differ, e.g. for a retry).
"""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from chess_trainer import chesscore
from chess_trainer.endgames.judge import Check, PositionJudge
from chess_trainer.endgames.opponent import OPPONENT_ELO, OpponentReply, choose_reply
from chess_trainer.endgames.pool import Target
from chess_trainer.engines import (
    EngineProblem,
    Judge,
    MaiaEngine,
    MaiaLauncher,
    MaiaReply,
    ProblemKind,
)
from chess_trainer.tablebase.service import TablebaseService

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, eq=False)
class TurnRequest:
    """The engine work an attempt needs: the position after the user's move (or, `start`, the
    start position), with its move stack. The board is the worker's own copy."""

    board: chesscore.Board
    user: chesscore.Color
    target: Target
    start: bool = False

    @property
    def ply(self) -> int:
        """The plies played before this request: the turn's token within the attempt."""
        return len(self.board.move_stack)


@dataclass(frozen=True, slots=True)
class TurnResult:
    """What a turn found (`attempt.Attempt.apply` takes it).

    `after_move` is the check after the user's move (None for the start); `reply` the
    opponent's move, if it was the opponent's turn; `position` the check of the position the
    user now faces (the reply's, or the start position's)."""

    ply: int
    after_move: Check | None
    reply: OpponentReply | None
    position: Check
    judge_calls: int = 0


def run_turn(
    request: TurnRequest,
    judge: PositionJudge,
    maia: MaiaEngine,
    executor: ThreadPoolExecutor | None = None,
) -> TurnResult | EngineProblem:
    """The turn of `request` (blocking). With an `executor`, Maia's first `go` runs there while
    the judge checks the position; otherwise one after the other."""
    board, user = request.board, request.user
    calls = judge.calls
    opponent_to_move = board.turn != user
    pending: Future[MaiaReply | EngineProblem] | None = None
    if opponent_to_move and executor is not None:
        pending = executor.submit(maia.go, board.copy())
    checked = judge.check(board, user)
    first = _result(pending)
    if isinstance(checked, EngineProblem):
        return checked
    if isinstance(first, EngineProblem):
        return first
    after_move = None if request.start else checked
    if not opponent_to_move:
        return TurnResult(request.ply, after_move, None, checked, judge.calls - calls)
    reply = choose_reply(board, user, request.target, checked, maia, judge, first)
    if isinstance(reply, EngineProblem):
        return reply
    return TurnResult(request.ply, after_move, reply, reply.check, judge.calls - calls)


def _result(
    pending: Future[MaiaReply | EngineProblem] | None,
) -> MaiaReply | EngineProblem | None:
    if pending is None:
        return None
    try:
        return pending.result()
    except Exception as exc:  # the engine wrappers return problems; this is a last guard
        log.exception("Maia go failed")
        return EngineProblem(ProblemKind.CRASHED, str(exc))


@dataclass
class _Spare:
    seed: int
    started: Future[MaiaEngine | EngineProblem] = field(repr=False)


class SessionEngines:
    """The engines of one session, used from one thread (the session's worker): `begin` an
    attempt, then `turn` for each request. `close` stops every process. No method raises for
    an engine failure; after a problem the attempt ends unrecorded (§12.15) and the caller
    closes the session's engines."""

    def __init__(
        self,
        judge: Judge,
        launcher: MaiaLauncher,
        tables: TablebaseService | None = None,
        *,
        opponent_elo: int = OPPONENT_ELO,
    ) -> None:
        self.judge = PositionJudge(judge, tables)
        self.launcher = launcher
        self.opponent_elo = opponent_elo
        self._go = ThreadPoolExecutor(max_workers=1, thread_name_prefix="endgame-maia")
        self._starts = ThreadPoolExecutor(max_workers=1, thread_name_prefix="endgame-spare")
        self._maia: MaiaEngine | None = None
        self._spare: _Spare | None = None
        self._closed = False

    def prepare(self, seed: int) -> None:
        """Start the next attempt's Maia process in the background (the warm spare)."""
        if self._closed or (self._spare is not None and self._spare.seed == seed):
            return
        self._drop_spare()
        self._spare = _Spare(seed, self._starts.submit(self.launcher.start, seed))

    def begin(self, seed: int, user_rating: int) -> EngineProblem | None:
        """Make a Maia process with `seed` current (the spare, if it has that seed), configured
        at SelfElo = the opponent's Elo, OppoElo = `user_rating`. The previous one is closed."""
        if self._closed:
            return EngineProblem(ProblemKind.CRASHED, "the session's engines are closed")
        self._close_current()
        spare, self._spare = self._spare, None
        if spare is not None and spare.seed == seed:
            started = _started(spare.started)
        else:
            if spare is not None:
                _close_started(spare.started)
            started = self.launcher.start(seed)
        if isinstance(started, EngineProblem):
            return started
        problem = started.configure(self.opponent_elo, user_rating)
        if problem is not None:
            started.close()
            return problem
        self._maia = started
        return None

    def turn(self, request: TurnRequest) -> TurnResult | EngineProblem:
        """Run `request` against the current attempt's process."""
        if self._maia is None:
            return EngineProblem(ProblemKind.CRASHED, "no attempt has begun")
        found = run_turn(request, self.judge, self._maia, self._go)
        if isinstance(found, EngineProblem):
            self._close_current()  # after a timeout or crash the process is unusable
        return found

    def close(self) -> None:
        """Stop every process (each is killed if it does not quit in time); never fails. A
        spare still starting is closed when it is up, without waiting for it."""
        if self._closed:
            return
        self._closed = True
        self._close_current()
        self._drop_spare()
        self.judge.engine.close()
        self._go.shutdown(wait=False, cancel_futures=True)
        self._starts.shutdown(wait=False, cancel_futures=True)

    def _close_current(self) -> None:
        if self._maia is not None:
            self._maia.close()
            self._maia = None

    def _drop_spare(self) -> None:
        if self._spare is not None:
            _close_started(self._spare.started)
            self._spare = None


def _started(started: Future[MaiaEngine | EngineProblem]) -> MaiaEngine | EngineProblem:
    try:
        return started.result()
    except Exception as exc:  # launchers return problems; this is a last guard
        log.exception("starting Maia failed")
        return EngineProblem(ProblemKind.CRASHED, str(exc))


def _close_started(started: Future[MaiaEngine | EngineProblem]) -> None:
    """Close a background start's process once it is up (without waiting for it here)."""

    def close(done: Future[MaiaEngine | EngineProblem]) -> None:
        if done.cancelled():
            return
        engine = _started(done)
        if not isinstance(engine, EngineProblem):
            engine.close()

    started.add_done_callback(close)
