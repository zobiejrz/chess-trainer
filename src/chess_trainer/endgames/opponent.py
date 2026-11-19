"""The opponent of a rated endgame: Maia-3 sampling, vetoed by the judge, and the user's chance.
See SPEC.md §12.8; DESIGN §6, §7 of docs/endgames/DESIGN.md.

Maia-3 5M plays at SelfElo `OPPONENT_ELO`, OppoElo = the attempt's user rating, sampling its
policy. Each sampled move is checked; a move that gives the opponent's standing away (judge
`vetoed`) is replaced by another sample of the same position, and after `MAX_VETOES` vetoes by
the first candidate line (policy order) that is not vetoed, or failing all, the judge's best
move. `ReplySearch` is that loop as a state machine, so the app (`choose_reply`, one position at
a time) and the offsets fitter (batched, `scripts/endgame_pool/sim.py`) play the same rule.
"""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.endgames.judge import Check, PositionJudge, Standing, standing, vetoed
from chess_trainer.endgames.pool import Target
from chess_trainer.engines import EngineProblem, MaiaEngine, MaiaReply

OPPONENT_ELO = 2400
"""Maia's SelfElo for every user (DESIGN §3)."""
MAX_VETOES = 8


def chance_of(reply: MaiaReply, move: chesscore.Move, target: Target) -> int | None:
    """The user's chance in permille after the opponent's `move`, from that move's candidate
    line (§12.8): the line's WDL is the opponent's view, so the user's chance is its loss
    (win target) or draw + loss (draw target). None when `move` has no line."""
    line = reply.candidate(move)
    if line is None:
        return None
    _win, draw, loss = line.wdl
    return loss if target is Target.WIN else draw + loss


class Source(enum.Enum):
    """How the opponent's move was chosen."""

    SAMPLED = "sampled"
    CANDIDATE = "candidate"
    """The first candidate line not vetoed, after `MAX_VETOES` vetoes."""
    BEST = "best"
    """The judge's best move: every candidate was vetoed."""


@dataclass(frozen=True, slots=True)
class OpponentReply:
    """The opponent's move, its check (the user's view: the position the user now faces), the
    user's chance read from it (None without a line), and how it was found."""

    move: chesscore.Move
    check: Check
    chance: int | None
    vetoes: int
    source: Source


class ReplySearch:
    """The veto and resample loop of one opponent turn (DESIGN §6).

    Feed it `sample(move, candidates)` while `needs_sample`, and `checked(move, check)` for the
    move it `wants` (the check of the position after it, from the user's view), until `chosen`
    is set. A checked move that was not chosen was vetoed, so it is never checked twice."""

    def __init__(self, before: Check) -> None:
        """`before` is the check of the position the opponent moves in; its best move is the
        last resort."""
        self.standing: Standing = standing(before)
        self.vetoes = 0
        self.chosen: tuple[chesscore.Move, Check, Source] | None = None
        self._best = before.best
        self._checks: dict[chesscore.Move, Check] = {}
        self._candidates: tuple[chesscore.Move, ...] = ()
        self._pending: tuple[chesscore.Move, Source] | None = None

    @property
    def needs_sample(self) -> bool:
        return self.chosen is None and self._pending is None and self.vetoes < MAX_VETOES

    @property
    def wanted(self) -> chesscore.Move | None:
        """The move to check next, or None (a sample is needed, or the move is chosen)."""
        return None if self._pending is None else self._pending[0]

    def sample(self, move: chesscore.Move, candidates: Sequence[chesscore.Move]) -> None:
        """A sampled move and the candidate moves in policy order (the fallback's order)."""
        if not self.needs_sample:
            raise RuntimeError("no sample is needed")
        self._candidates = tuple(candidates)
        if move in self._checks:  # sampled again: vetoed again
            self.vetoes += 1
            self._advance()
        else:
            self._pending = (move, Source.SAMPLED)

    def checked(self, move: chesscore.Move, check: Check) -> None:
        if self._pending is None or self._pending[0] != move:
            raise RuntimeError(f"{move.uci()} was not asked for")
        source = self._pending[1]
        self._pending = None
        self._checks[move] = check
        if source is Source.BEST or not vetoed(self.standing, check):
            self.chosen = (move, check, source)
            return
        if source is Source.SAMPLED:
            self.vetoes += 1
        self._advance()

    def _advance(self) -> None:
        """After `MAX_VETOES` vetoes: the next candidate to check, else the best move."""
        if self.chosen is not None or self._pending is not None or self.vetoes < MAX_VETOES:
            return
        untried = next((m for m in self._candidates if m not in self._checks), None)
        if untried is not None:
            self._pending = (untried, Source.CANDIDATE)
        elif self._best is None:  # the judge named no move: the least bad one checked
            move, check = min(self._checks.items(), key=lambda item: item[1].score)
            self.chosen = (move, check, Source.BEST)
        elif self._best in self._checks:
            self.chosen = (self._best, self._checks[self._best], Source.BEST)
        else:
            self._pending = (self._best, Source.BEST)


def choose_reply(
    board: chesscore.Board,
    user: chesscore.Color,
    target: Target,
    before: Check,
    maia: MaiaEngine,
    judge: PositionJudge,
    first: MaiaReply | None = None,
) -> OpponentReply | EngineProblem:
    """The opponent's move in `board` (opponent to move; `before` is its check): sample with
    `maia` (`first` is a `go` already made on `board`), check with `judge`, veto, resample."""
    search = ReplySearch(before)
    reply, last = first, first
    while search.chosen is None:
        if search.needs_sample:
            if reply is None:
                found = maia.go(board)
                if isinstance(found, EngineProblem):
                    return found
                reply = found
            search.sample(reply.move, [c.move for c in reply.candidates])
            last, reply = reply, None
            continue
        move = search.wanted
        assert move is not None
        check = judge.check_move(board, move, user)
        if isinstance(check, EngineProblem):
            return check
        search.checked(move, check)
    move, check, source = search.chosen
    chance = None if last is None else chance_of(last, move, target)
    return OpponentReply(move, check, chance, search.vetoes, source)
