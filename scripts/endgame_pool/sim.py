"""Simulated attempts for fitting the rating offsets (SPEC §12.7 step 5, DESIGN §3; spike §9.3).

The user is Maia-3 5M sampling its policy at (SelfElo R, OppoElo 2400); the opponent is Maia-3
5M sampling at (SelfElo 2400, OppoElo R). The rules are the app's own: `endgames.attempt.Attempt`
decides each attempt, `endgames.opponent.ReplySearch` vetoes and resamples the opponent's moves,
`endgames.judge.PositionJudge` checks positions (Stockfish, exact with the tablebase service for
≤ 5 pieces) in worker processes. The simulated user presses Next as soon as it is offered after
completion, so completion is success. Attempts run in lockstep so every Maia step is one batch.

Two things differ from the app because the build-time worker has its own interface. The user's
chance is the user's root value at (R, O), which equals the opponent's candidate line of the move
played (DESIGN §7); after the judge's-best-move fallback a move outside the top 10 still has no
reading. And the judge sees a position without its move stack (repetitions inside Stockfish's
search are not seen; the game's own repetition rule is applied as in the app).
"""

from __future__ import annotations

import dataclasses
import multiprocessing
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from chess_trainer import chesscore
from chess_trainer.endgames.attempt import DEFAULT_THRESHOLD, Serving
from chess_trainer.endgames.attempt import Attempt as Rules
from chess_trainer.endgames.judge import Check, PositionJudge, game_end, terminal_check
from chess_trainer.endgames.opponent import OPPONENT_ELO, OpponentReply, ReplySearch, Source
from chess_trainer.endgames.pool import Target
from chess_trainer.endgames.turn import TurnRequest
from chess_trainer.engines import EngineProblem
from chess_trainer.engines.maia import MULTIPV
from chess_trainer.engines.stockfish import DEFAULT_JUDGE_NODES, JudgeConfig, start_judge
from chess_trainer.storage.endgame_attempts import Mode, Reason
from chess_trainer.tablebase import TablebaseService
from endgame_pool.maia_client import WDL, Policy

JUDGE_NODES = DEFAULT_JUDGE_NODES
"""The app's default `engines.judge_nodes` (DESIGN §5.2, §18 #10)."""
JUDGE_HASH_MB = 64
PERMILLE = 1000

Job = tuple[str, chesscore.Color]
"""A position to check (FEN) and the user's colour."""

_judge: PositionJudge | None = None


def _init(path: str, syzygy: str | None, nodes: int) -> None:
    global _judge
    tables = Path(syzygy) if syzygy else None
    engine = start_judge(path, JudgeConfig(1, JUDGE_HASH_MB, nodes, tables))
    if isinstance(engine, EngineProblem):
        raise RuntimeError(f"cannot start {path}: {engine.kind}: {engine.detail}")
    _judge = PositionJudge(engine, TablebaseService(tables) if tables is not None else None)


def _check(job: Job) -> Check:
    assert _judge is not None
    fen, user = job
    found = _judge.check(chesscore.Board(fen), user)
    if isinstance(found, EngineProblem):
        raise RuntimeError(f"judge failed on {fen}: {found.kind}: {found.detail}")
    return found


class Checker(Protocol):
    def checks(self, jobs: Sequence[Job]) -> list[Check]: ...


class Policies(Protocol):
    """Maia's root value and policy per position (`MaiaWorker`)."""

    def policy(
        self, fens: Sequence[str], self_elos: Sequence[int], oppo_elos: Sequence[int]
    ) -> list[tuple[WDL, Policy]]: ...


class JudgePool:
    """`jobs` single-threaded judges checking positions in parallel (a `Checker`)."""

    def __init__(self, path: str, syzygy: Path | None, jobs: int, nodes: int) -> None:
        tables = str(syzygy) if syzygy is not None and any(syzygy.glob("*.rtbw")) else None
        self._pool = multiprocessing.Pool(jobs, initializer=_init, initargs=(path, tables, nodes))
        self.calls = 0

    def checks(self, jobs: Sequence[Job]) -> list[Check]:
        self.calls += len(jobs)
        return self._pool.map(_check, jobs, chunksize=4) if jobs else []

    def close(self) -> None:
        self._pool.terminate()
        self._pool.join()


@dataclass(eq=False)
class Attempt:
    """One simulated attempt at `board` (the user to move) for `target`, the user rated
    `rating`; `rng` drives both sides' sampling."""

    position: int
    target: Target
    rating: int
    board: chesscore.Board
    rng: random.Random
    rules: Rules | None = None
    timed_out: bool = False
    request: TurnRequest | None = None
    after: Check | None = None
    """The check after the user's pending move: the opponent's standing."""
    policy: Policy = field(default_factory=dict)
    candidates: tuple[chesscore.Move, ...] = ()
    search: ReplySearch | None = None
    reply: OpponentReply | None = None
    """The opponent's chosen move, waiting for the user's chance."""

    @property
    def game(self) -> Rules:
        assert self.rules is not None
        return self.rules

    @property
    def done(self) -> bool:
        return self.timed_out or (self.rules is not None and self.rules.decision is not None)

    @property
    def success(self) -> bool | None:
        if self.timed_out:
            return False
        decision = None if self.rules is None else self.rules.decision
        return None if decision is None else decision.success

    @property
    def reason(self) -> Reason | None:
        if self.timed_out:
            return Reason.STALL
        decision = None if self.rules is None else self.rules.decision
        return None if decision is None else decision.reason


def _serving(attempt: Attempt) -> Serving:
    return Serving(
        bytes(16),
        attempt.board,
        attempt.target,
        attempt.board.turn,
        0,
        0,
        Mode.PRACTICE,
        attempt.rating,
        attempt.rating,
        DEFAULT_THRESHOLD,
    )


def _no_clock() -> int:
    return 0


def _sample(policy: Policy, rng: random.Random) -> chesscore.Move:
    moves = sorted(policy)
    return chesscore.Move.from_uci(rng.choices(moves, weights=[policy[m] for m in moves])[0])


def _top(policy: Policy) -> tuple[chesscore.Move, ...]:
    """The candidate lines' moves: the top `MULTIPV` of the policy, in policy order."""
    ordered = sorted(policy, key=lambda m: (-policy[m], m))
    return tuple(chesscore.Move.from_uci(m) for m in ordered[:MULTIPV])


def _chance(wdl: WDL, target: Target) -> int:
    win, draw, _ = wdl
    return round((win if target is Target.WIN else win + draw) * PERMILLE)


def _press_next(attempt: Attempt) -> None:
    """The simulated user presses Next as soon as it is offered (after completion)."""
    game = attempt.game
    if game.decision is None and game.completed is not None:
        game.next()


def run_attempts(
    attempts: list[Attempt], maia: Policies, judge: Checker, max_plies: int = 300
) -> None:
    """Play every attempt to its decision (or `max_plies` user moves, recorded as a stall)."""
    starts: list[TurnRequest] = []
    for attempt in attempts:
        attempt.rules = Rules(_serving(attempt), _no_clock)
        starts.append(attempt.game.start())
    checks = judge.checks([(r.board.fen(), r.user) for r in starts])
    for attempt, check in zip(attempts, checks, strict=True):
        attempt.game.replied(None, check)
    for _ in range(max_plies):
        live = [a for a in attempts if not a.done]
        if not live:
            return
        moved = _user_turn(live, maia)
        _judge_moves(moved, judge)
        _opponent_turn([a for a in moved if not a.done], maia, judge)
    for attempt in attempts:
        if not attempt.done:
            attempt.timed_out = True


def _user_turn(attempts: list[Attempt], maia: Policies) -> list[Attempt]:
    """The opponent's waiting replies get their chance; then each user moves (or presses
    Next). Returns the attempts with a move to judge."""
    boards = []
    for attempt in attempts:
        board = attempt.game.board
        if attempt.reply is not None:
            board.push(attempt.reply.move)
        boards.append(board)
    replies = maia.policy(
        [b.fen() for b in boards], [a.rating for a in attempts], [OPPONENT_ELO] * len(attempts)
    )
    moved: list[Attempt] = []
    for attempt, (wdl, policy) in zip(attempts, replies, strict=True):
        reply = attempt.reply
        if reply is not None:
            listed = reply.source is not Source.BEST or reply.move in attempt.candidates
            chance = _chance(wdl, attempt.target) if listed else None
            attempt.game.replied(dataclasses.replace(reply, chance=chance), reply.check)
            attempt.reply = None
        _press_next(attempt)
        if attempt.done:
            continue
        attempt.request = attempt.game.play(_sample(policy, attempt.rng))
        if attempt.request is not None:  # None: the move ended the game
            moved.append(attempt)
    return moved


def _judge_moves(attempts: list[Attempt], judge: Checker) -> None:
    jobs: list[Job] = []
    for attempt in attempts:
        assert attempt.request is not None
        jobs.append((attempt.request.board.fen(), attempt.request.user))
    for attempt, check in zip(attempts, judge.checks(jobs), strict=True):
        attempt.after = check
        attempt.game.judged(check)


def _opponent_turn(attempts: list[Attempt], maia: Policies, judge: Checker) -> None:
    """Each opponent's move: sampled, checked, vetoed and resampled (`ReplySearch`)."""
    if not attempts:
        return
    requests = [a.request for a in attempts]
    fens = [r.board.fen() for r in requests if r is not None]
    replies = maia.policy(fens, [OPPONENT_ELO] * len(fens), [a.rating for a in attempts])
    for attempt, (_wdl, policy) in zip(attempts, replies, strict=True):
        assert attempt.after is not None
        attempt.policy, attempt.candidates = policy, _top(policy)
        attempt.search = ReplySearch(attempt.after)
    pending = list(attempts)
    while pending:
        batched: list[tuple[Attempt, chesscore.Move, Job]] = []
        for attempt in pending:
            search, request = attempt.search, attempt.request
            assert search is not None and request is not None
            while search.needs_sample:
                search.sample(_sample(attempt.policy, attempt.rng), attempt.candidates)
            move = search.wanted
            if move is None:
                continue
            board = request.board.copy()
            board.push(move)
            end = game_end(board, request.user)
            if end is not None:
                search.checked(move, terminal_check(end))
            else:
                batched.append((attempt, move, (board.fen(), request.user)))
        unique = list(dict.fromkeys(job for _, _, job in batched))
        found = dict(zip(unique, judge.checks(unique), strict=True))
        for attempt, move, job in batched:
            assert attempt.search is not None
            attempt.search.checked(move, found[job])
        pending = [a for a in pending if a.search is not None and a.search.chosen is None]
    for attempt in attempts:
        assert attempt.search is not None and attempt.search.chosen is not None
        move, check, source = attempt.search.chosen
        reply = OpponentReply(move, check, None, attempt.search.vetoes, source)
        board = attempt.game.board
        board.push(move)
        if game_end(board, attempt.game.user_color) is not None:
            attempt.game.replied(reply, check)  # no chance is needed: the game decides
        else:
            attempt.reply = reply
