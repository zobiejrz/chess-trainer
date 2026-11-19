"""One rated-endgame attempt: the pure state machine. See SPEC.md §12.10; DESIGN §9 of
docs/endgames/DESIGN.md.

`Attempt` holds the game and every rule of an attempt; it makes no engine call. The session
asks it for `TurnRequest`s (`start`, `play`), runs them on its worker (`turn.SessionEngines`)
and feeds the `TurnResult`s back (`apply`). It decides the outcome once — on Next, at the game's
end, or on a failure (mistake, hint, stall) — and `record()` then hands out the
`storage.AttemptResult` to append, once. Leaving before completion records nothing; leaving
after completion records the success. After a failure play goes on unrated, with take-backs.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Callable
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.endgames.judge import (
    Check,
    GameEnd,
    chance_reached,
    game_end,
    is_mistake,
    reaches_target,
)
from chess_trainer.endgames.opponent import OpponentReply
from chess_trainer.endgames.pool import Pool, Target
from chess_trainer.endgames.turn import TurnRequest, TurnResult
from chess_trainer.storage.endgame_attempts import AttemptResult, EndgameAttempt, Mode, Outcome
from chess_trainer.storage.endgame_attempts import Reason as Reason
from chess_trainer.storage.endgame_attempts import Target as StoredTarget
from chess_trainer.tablebase.service import Result

DEFAULT_THRESHOLD = 85
"""`endgames.threshold`'s default, in percent (§9.1)."""
HOLD_MOVES = 10
"""A defence completes after this many user moves without a mistake."""
STALL_WARN = 8
"""Open (DESIGN §18 #3): win targets warn after K user moves without progress ..."""
STALL_FAIL = 2 * STALL_WARN
"""... and fail after 2K."""
STALL_TOLERANCE = 20
"""A new best chance counts as progress only when it beats the best by more than this
(permille: 2 points)."""


def stored_target(target: Target) -> StoredTarget:
    return StoredTarget.WIN if target is Target.WIN else StoredTarget.DRAW


def pool_target(target: StoredTarget) -> Target:
    return Target.WIN if target is StoredTarget.WIN else Target.DRAW


@dataclass(frozen=True, slots=True, eq=False)
class Serving:
    """A position as served for one attempt (§12.12): the board in its orientation, the side and
    result the user plays for, the opponent's seed, the mode and the ratings."""

    position_id: bytes
    board: chesscore.Board
    """As served (oriented, no move stack); never changed: `Attempt` plays on a copy."""
    target: Target
    user_color: chesscore.Color
    orientation: int
    seed: int
    mode: Mode
    position_rating: int
    user_rating: int
    """The rating played at: the opponent's OppoElo and the chance's SelfElo (§12.11)."""
    threshold: int = DEFAULT_THRESHOLD

    @property
    def rated(self) -> bool:
        return self.mode.rated

    @classmethod
    def from_pool(
        cls,
        pool: Pool,
        index: int,
        *,
        orientation: int,
        seed: int,
        mode: Mode,
        user_rating: int,
        threshold: int = DEFAULT_THRESHOLD,
    ) -> Serving:
        """Record `index` of `pool` in `orientation` (raises `PoolFileError` for a bad record)."""
        position = pool.position(index)
        return cls(
            position.position_id,
            position.oriented(orientation),
            position.task.target,
            position.user_color(orientation),
            orientation,
            seed,
            mode,
            position.rating,
            user_rating,
            threshold,
        )

    @classmethod
    def retry_of(
        cls, pool: Pool, attempt: EndgameAttempt, threshold: int = DEFAULT_THRESHOLD
    ) -> Serving | None:
        """A retry of a recorded attempt (§12.10, §12.16): its position, orientation, seed and
        user rating, mode `retry`; None when the pool no longer holds the position."""
        index = pool.index_of(attempt.position_id)
        if index is None:
            return None
        return cls.from_pool(
            pool,
            index,
            orientation=attempt.orientation,
            seed=attempt.seed,
            mode=Mode.RETRY,
            user_rating=attempt.user_rating,
            threshold=threshold,
        )

    def retry(self, threshold: int | None = None) -> Serving:
        """Retry this position (§12.10): the same position, orientation and seed, mode `retry`."""
        return dataclasses.replace(
            self, mode=Mode.RETRY, threshold=self.threshold if threshold is None else threshold
        )


@dataclass(frozen=True, slots=True)
class Decision:
    """The attempt's decided outcome; `user_moves` and `duration_ms` up to the decision."""

    outcome: Outcome
    reason: Reason
    user_moves: int
    duration_ms: int

    @property
    def success(self) -> bool:
        return self.outcome is Outcome.SUCCESS


class Phase(enum.Enum):
    STARTING = "starting"
    """The start request has not been applied yet."""
    THINKING = "thinking"
    """A turn is running: the board takes no move."""
    USER_TO_MOVE = "user_to_move"
    GAME_OVER = "game_over"


class AttemptError(RuntimeError):
    """A call the attempt's state does not allow (a programming error of the caller)."""


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """The state before a user move, restored by a take-back."""

    ply: int
    before: Check | None
    chance: int | None


class Attempt:
    """One attempt at `serving` (§12.10). `clock_ms` gives monotonic milliseconds: the attempt
    starts when it is built (the first board shown) and times its decision with it."""

    def __init__(self, serving: Serving, clock_ms: Callable[[], int]) -> None:
        self.serving = serving
        self._clock = clock_ms
        self._started_ms = clock_ms()
        self._board = serving.board.copy(stack=False)
        self._pending: TurnRequest | None = None
        self._judged = False
        self._started = False
        self._before: Check | None = None
        self._chance: int | None = None
        self._best_chance: int | None = None
        self._user_moves = 0
        self._since_progress = 0
        self._progress_move = False
        self._completed: Reason | None = None
        self._decision: Decision | None = None
        self._recorded = False
        self._abandoned = False
        self._game_end: GameEnd | None = None
        self._last_mistake = False
        self._snapshots: list[_Snapshot] = []

    # --- state -------------------------------------------------------------------------------

    @property
    def board(self) -> chesscore.Board:
        """A copy of the game (with its moves since the start)."""
        return self._board.copy()

    @property
    def user_color(self) -> chesscore.Color:
        return self.serving.user_color

    @property
    def target(self) -> Target:
        return self.serving.target

    @property
    def phase(self) -> Phase:
        if not self._started:
            return Phase.STARTING
        if self._pending is not None:
            return Phase.THINKING
        if self._game_end is not None:
            return Phase.GAME_OVER
        return Phase.USER_TO_MOVE

    @property
    def check(self) -> Check | None:
        """The check of the position the user faces (the *before* check of their next move)."""
        return self._before

    @property
    def chance(self) -> int | None:
        """The user's latest chance in permille (§12.8); None before the first reading."""
        return self._chance

    @property
    def user_moves(self) -> int:
        return self._user_moves

    @property
    def held(self) -> int:
        """A draw target's user moves held, up to `HOLD_MOVES` ("Held n of 10")."""
        return min(HOLD_MOVES, self._user_moves)

    @property
    def stall_warning(self) -> bool:
        """A win target before completion, `STALL_WARN` or more moves without progress."""
        return (
            self.target is Target.WIN
            and self._decision is None
            and self._completed is None
            and self._since_progress >= STALL_WARN
        )

    @property
    def moves_without_progress(self) -> int:
        return self._since_progress

    @property
    def completed(self) -> Reason | None:
        """How completion was first reached (`chance`, `mate`, `held`), or None."""
        return self._completed

    @property
    def decision(self) -> Decision | None:
        return self._decision

    @property
    def failed(self) -> bool:
        return self._decision is not None and not self._decision.success

    @property
    def game_end(self) -> GameEnd | None:
        return self._game_end

    @property
    def last_move_mistake(self) -> bool:
        """Whether the user's last judged move was a mistake (also in unrated play)."""
        return self._last_mistake

    @property
    def can_next(self) -> bool:
        """Next is offered from completion on, and after the decision (§12.10); not while the
        judgement of a move made after completion is pending."""
        return self._decision is not None or (self._completed is not None and self._pending is None)

    @property
    def can_take_back(self) -> bool:
        """After a failure, with a user move to take back, while no turn runs."""
        return self.failed and self._pending is None and bool(self._snapshots)

    # --- the turns -----------------------------------------------------------------------------

    def start(self) -> TurnRequest:
        """The start request: the start position's check (and the opponent's move, when it
        moves first)."""
        if self._started or self._pending is not None:
            raise AttemptError("the attempt has started")
        self._pending = TurnRequest(self._board.copy(), self.user_color, self.target, start=True)
        return self._pending

    def play(self, move: chesscore.Move) -> TurnRequest | None:
        """The user plays `move`: the request for the turn, or None when the move ends the game
        (then decided at once)."""
        if self.phase is not Phase.USER_TO_MOVE or self._board.turn != self.user_color:
            raise AttemptError(f"not the user's move ({self.phase.value})")
        if not self._board.is_legal(move):
            raise AttemptError(f"illegal move {move.uci()}")
        self._snapshots.append(_Snapshot(len(self._board.move_stack), self._before, self._chance))
        self._progress_move = self._board.is_capture(move) or (
            self._board.piece_type_at(move.from_square) == chesscore.PAWN
        )
        self._board.push(move)
        if self._decision is None:
            self._user_moves += 1
        end = game_end(self._board, self.user_color)
        if end is not None:
            self._end_game(end)
            return None
        self._pending = TurnRequest(self._board.copy(), self.user_color, self.target)
        return self._pending

    def apply(self, result: TurnResult) -> None:
        """Take the result of the pending request: `judged` (for a user move), then `replied`."""
        pending = self._pending
        if pending is None or result.ply != pending.ply:
            raise AttemptError("no such turn is pending")
        if not pending.start:
            if result.after_move is None:
                raise AttemptError("a user move's turn without its check")
            self.judged(result.after_move)
        self.replied(result.reply, result.position)

    def judged(self, after: Check) -> None:
        """The first half of a user move's turn: the check after the move (a mistake fails; a
        mate shown or the tenth move held completes). For callers that learn the reply later
        (the offsets fitter); the session calls `apply`."""
        pending, before = self._pending, self._before
        if pending is None or pending.start or self._judged or before is None:
            raise AttemptError("no user move awaits its check")
        self._judged = True
        self._last_mistake = is_mistake(self.target, before, after)
        if self._decision is not None:
            return
        if self._last_mistake:
            self._decide(Outcome.FAILURE, Reason.MISTAKE)
        elif self._completed is None:
            if self.target is Target.WIN and after.shows_win:
                self._completed = Reason.MATE
            elif self.target is Target.DRAW and self._user_moves >= HOLD_MOVES:
                self._completed = Reason.HELD

    def replied(self, reply: OpponentReply | None, position: Check) -> None:
        """The second half of a turn: the opponent's reply (None when the user is to move: the
        start) and the check of the position the user now faces. Ends the pending turn."""
        pending = self._pending
        if pending is None or not (pending.start or self._judged):
            raise AttemptError("no turn awaits its reply")
        self._pending = None
        self._judged = False
        if pending.start:
            self._started = True
        reading: int | None = None
        if reply is not None:
            self._board.push(reply.move)
            if not pending.start:  # no reading before the user's first move (§12.8)
                reading = reply.chance
        self._before = position
        if reading is not None:
            self._chance = reading
        end = game_end(self._board, self.user_color)
        if end is not None:
            self._end_game(end)
            return
        if self._decision is not None or pending.start:
            return
        reached = reading is not None and chance_reached(reading, self.serving.threshold)
        if self._completed is None and reached:
            self._completed = Reason.CHANCE
        if self._completed is None and self.target is Target.WIN:
            self._stall(reading)

    def _stall(self, reading: int | None) -> None:
        """The stall rule (win targets, before completion). Progress is a capture or pawn move,
        or a chance more than `STALL_TOLERANCE` above the best so far (the first reading
        included). A shorter mate shown is progress too, but a mate shown completes an attack,
        so it never reaches here."""
        progress = self._progress_move
        if reading is not None:
            if self._best_chance is None or reading > self._best_chance + STALL_TOLERANCE:
                progress = True
            self._best_chance = max(reading, self._best_chance or 0)
        self._since_progress = 0 if progress else self._since_progress + 1
        if self._since_progress >= STALL_FAIL:
            self._decide(Outcome.FAILURE, Reason.STALL)

    def _end_game(self, end: GameEnd) -> None:
        """The game is over: success iff the target result (§12.9), unless decided already. A
        lost game (the user mated) fails as a mistake."""
        self._game_end = end
        if self._decision is not None:
            return
        if reaches_target(self.target, end.result):
            self._decide(Outcome.SUCCESS, self._completed or Reason.GAME_END)
        elif end.result is Result.DRAW:
            self._decide(Outcome.FAILURE, Reason.DRAWN)
        else:
            self._decide(Outcome.FAILURE, Reason.MISTAKE)

    def _decide(self, outcome: Outcome, reason: Reason) -> None:
        duration = max(0, self._clock() - self._started_ms)
        self._decision = Decision(outcome, reason, self._user_moves, duration)

    # --- the user's other actions ----------------------------------------------------------------

    def hint(self) -> chesscore.Move | None:
        """The judge's best move in the position the user faces (level 1 shows its piece, level
        2 the move). Before the decision the first hint fails the attempt (§12.10). None while
        no hint can be given (no check yet, a turn running, the game over)."""
        if self.phase is not Phase.USER_TO_MOVE or self._before is None:
            return None
        best = self._before.best
        if best is None:
            return None
        if self._decision is None:
            self._decide(Outcome.FAILURE, Reason.HINT)
        return best

    def next(self) -> bool:
        """The user presses Next: decides the success when completed and undecided. False when
        Next is not offered."""
        if not self.can_next:
            return False
        if self._decision is None:
            assert self._completed is not None
            self._decide(Outcome.SUCCESS, self._completed)
        return True

    def leave(self) -> None:
        """The user leaves the attempt (back, another page, quitting): after completion that
        records the success, before it nothing."""
        if self._decision is None and self._completed is not None:
            self._decide(Outcome.SUCCESS, self._completed)

    def abandon(self) -> None:
        """An engine failed: the attempt ends unrecorded (§12.15)."""
        self._abandoned = True
        self._pending = None
        self._judged = False

    def take_back(self) -> bool:
        """After a failure, take back the user's last move and the reply that followed it."""
        if not self.failed or self._pending is not None or not self._snapshots:
            return False
        snapshot = self._snapshots.pop()
        for _ in range(len(self._board.move_stack) - snapshot.ply):
            self._board.pop()
        self._before, self._chance = snapshot.before, snapshot.chance
        self._game_end = None
        self._last_mistake = False
        return True

    # --- the record --------------------------------------------------------------------------

    def record(self) -> AttemptResult | None:
        """The attempt's row, the first time it is asked for after the decision; None before,
        afterwards, and for an abandoned attempt."""
        decision = self._decision
        if decision is None or self._recorded or self._abandoned:
            return None
        self._recorded = True
        serving = self.serving
        return AttemptResult(
            position_id=serving.position_id,
            target=stored_target(serving.target),
            orientation=serving.orientation,
            seed=serving.seed,
            mode=serving.mode,
            outcome=decision.outcome,
            reason=decision.reason,
            position_rating=serving.position_rating,
            user_rating=serving.user_rating,
            user_moves=decision.user_moves,
            duration_ms=decision.duration_ms,
            threshold=serving.threshold,
        )
