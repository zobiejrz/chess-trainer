"""Sampling, judging and analysing endgame positions for one theme and role.

Pipeline per theme and role (SPEC.md §12.9): sample a placement satisfying the constraints,
require legality, require the target result for the task side and the theme's tablebase
signatures, reject trivial positions, find the optimal line to get its length and the move
budget, canonicalise and deduplicate.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass, field

import chess

from chess_puzzle_trainer.setfile import encode_position
from chess_puzzle_trainer.tablebase import MoveEval, Result, TablebaseService, Unsupported
from endgames.material import slots_of
from endgames.predicates import Placement, task_result
from endgames.template import EndgameTemplate, Goal, RoleSpec, Theme

MAX_LINE_PLIES = 400
MAX_SEARCH_MOVES = 30
SEARCH_NODE_CAP = 150

__all__ = [
    "Candidate",
    "GenerationError",
    "GeneratorConfig",
    "RoleResult",
    "Sampler",
    "build_board",
    "canonical",
    "generate_role",
    "is_playable",
    "judge",
    "optimal_length",
    "reaches_goal",
    "task_result",
    "verify_featured",
]


class GenerationError(RuntimeError):
    """A template cannot be generated; the message names it."""


@dataclass(frozen=True, slots=True)
class GeneratorConfig:
    pool_target: int = 80
    """Stop sampling a theme's role after this many accepted positions."""
    sample_cap: int = 1_000_000
    """... or after this many random placements."""
    max_positions: int = 100
    min_positions: int = 20
    min_per_role: int = 10


@dataclass(frozen=True, slots=True)
class Candidate:
    board: chess.Board
    theme: str
    role: str
    optimal_length: int
    budget: int  # 0: none
    key: bytes
    featured: bool = False
    hint_key: str | None = None


@dataclass(slots=True)
class RoleResult:
    """What sampling one theme's role found."""

    theme: str
    role: str
    candidates: list[Candidate] = field(default_factory=list)
    accepted: int = 0
    samples: int = 0
    legal: int = 0  # placements satisfying the constraints (legal, not yet judged)
    judged: int = 0  # ... that were new and went to the tablebase
    selected: int = 0

    @property
    def acceptance(self) -> float:
        """Share of the placements the constraints allow that the tablebases accept."""
        return self.accepted / self.judged if self.judged else 0.0

    def describe(self) -> str:
        return (
            f"{self.theme}/{self.role}: {self.accepted} accepted of {self.judged} "
            f"judged ({self.acceptance:.1%}); {self.legal} legal of {self.samples} sampled"
        )


class _FirstChoice(random.Random):
    """Opponent tie-breaks pick the first candidate, so optimal lengths are reproducible."""

    def choice(self, seq):  # type: ignore[no-untyped-def]
        return seq[0]


_FIRST = _FirstChoice()


# --- sampling ------------------------------------------------------------------------------


class Sampler:
    """Random placements of a theme's pieces for one task side."""

    def __init__(self, template: EndgameTemplate, theme: Theme, task: chess.Color) -> None:
        self._theme = theme
        self._task = task
        slots = slots_of(template.material)
        domains: dict[str, frozenset[chess.Square]] = {}
        for slot, piece in slots.items():
            allowed = frozenset(chess.SQUARES)
            if piece.piece_type == chess.PAWN:
                allowed = frozenset(s for s in allowed if 1 <= chess.square_rank(s) <= 6)
            domains[slot] = allowed
        for predicate in theme.constraints:
            for slot, squares in predicate.restrict.items():
                domains[slot] = domains[slot] & squares
        order = sorted(slots, key=lambda s: (len(domains[s]), s))
        self._order = order
        self._domains = {slot: tuple(sorted(domains[slot])) for slot in order}
        self._pieces = slots

    def sample(self, rng: random.Random) -> tuple[Placement, chess.Board] | None:
        """One placement passing the constraints and legal; None otherwise."""
        squares: dict[str, chess.Square] = {}
        taken: set[chess.Square] = set()
        for slot in self._order:
            free = [s for s in self._domains[slot] if s not in taken]
            if not free:
                return None
            squares[slot] = rng.choice(free)
            taken.add(squares[slot])
        if chess.square_distance(squares["wK"], squares["bK"]) < 2:
            return None
        placement = Placement(squares, rng.random() < 0.5, self._task)
        if not all(p.test(placement) for p in self._theme.constraints):
            return None
        board = build_board(placement, self._pieces)
        if not is_playable(board):
            return None
        return placement, board


def build_board(placement: Placement, pieces: dict[str, chess.Piece]) -> chess.Board:
    board = chess.Board(None)
    for slot, square in placement.squares.items():
        board.set_piece_at(square, pieces[slot])
    board.turn = placement.turn
    return board


def is_playable(board: chess.Board) -> bool:
    """Legal (kings apart, side not to move not in check, no pawn on rank 1/8), not over."""
    return board.is_valid() and any(True for _ in board.generate_legal_moves())


# --- canonical form ------------------------------------------------------------------------


def canonical(board: chess.Board) -> tuple[chess.Board, bytes]:
    """The representative of a position and its horizontal flip: the smaller encoding."""
    plain = board.copy(stack=False)
    flipped = plain.transform(chess.flip_horizontal)
    a, b = encode_position(plain), encode_position(flipped)
    return (plain, a) if a <= b else (flipped, b)


# --- judging -------------------------------------------------------------------------------


def _expect[T](value: T | Unsupported, what: str) -> T:
    if isinstance(value, Unsupported):
        raise GenerationError(f"{what}: {value.reason.value} {value.detail}".strip())
    return value


def reaches_goal(goal: Goal, board: chess.Board, move: chess.Move) -> bool:
    """Does the user's `move` complete the goal? (`board` is restored.)"""
    if goal.kind == "promote":
        return move.promotion == goal.piece
    if goal.kind == "hold":
        return False
    board.push(move)
    try:
        if goal.kind == "mate":
            return board.is_checkmate()
        assert goal.material is not None
        return goal.material.matches(board)
    finally:
        board.pop()


def _best_preserving(evaluations: Sequence[MoveEval]) -> list[MoveEval]:
    best = max(e.result for e in evaluations)
    return [e for e in evaluations if e.result is best]


def _is_trivial(board: chess.Board, finishing: Sequence[MoveEval]) -> bool:
    return any(board.is_capture(e.move) or e.move.promotion for e in finishing)


def optimal_length(
    tb: TablebaseService, board: chess.Board, role: RoleSpec
) -> tuple[int, bool] | None:
    """The user's moves to complete the goal under optimal play, and whether the first one
    already completes it by a capture or promotion (a trivial position).

    A winning user plays the result-preserving move with the smallest DTZ (a goal-completing
    one wins outright) and the opponent defends as in SPEC §12.7. None: that line never
    completes the goal (e.g. the fastest win mates without winning the rook), so no budget
    exists. A defending user (target draw, e.g. catching a pawn) has no single line, so the
    shortest goal-completing line against the opponent's best resistance is searched.
    """
    if role.target_result is not Result.WIN:
        return _search_length(tb, board, role)
    work = board.copy(stack=False)
    moves = 0
    for _ in range(MAX_LINE_PLIES):
        if work.is_game_over():
            return None
        if work.turn == role.task_side:
            evaluations = _expect(tb.classify_moves(work), work.fen())
            preserving = _best_preserving(evaluations)
            finishing = [e for e in preserving if reaches_goal(role.goal, work, e.move)]
            moves += 1
            if finishing:
                return moves, moves == 1 and _is_trivial(work, finishing)
            work.push(min(preserving, key=lambda e: e.dtz).move)
        else:
            reply = _expect(tb.best_defense(work, _FIRST), work.fen())
            if reply is None:
                return None
            work.push(reply.move)
    return None


def _search_length(
    tb: TablebaseService, board: chess.Board, role: RoleSpec
) -> tuple[int, bool] | None:
    """Breadth-first over the user's result-preserving moves. The opponent plays the cheap
    `best_defense` (its best result, fastest) rather than `trickiest_try`, which costs one
    tablebase call per candidate. Bounded: positions whose goal is out of reach are rejected."""

    def opponent_reply(work: chess.Board) -> chess.Board | None:
        reply = _expect(tb.best_defense(work, _FIRST), work.fen())
        if reply is None:
            return None
        after = work.copy(stack=False)
        after.push(reply.move)
        return after

    start = board.copy(stack=False)
    if start.turn != role.task_side:
        reply_board = opponent_reply(start)
        if reply_board is None:
            return None
        start = reply_board
    frontier = [start]
    seen = {start._transposition_key()}
    nodes = 0
    for moves in range(1, MAX_SEARCH_MOVES + 1):
        following: list[chess.Board] = []
        for node in frontier:
            if node.is_game_over():
                continue
            nodes += 1
            if nodes > SEARCH_NODE_CAP:
                return None
            preserving = _best_preserving(_expect(tb.classify_moves(node), node.fen()))
            finishing = [e for e in preserving if reaches_goal(role.goal, node, e.move)]
            if finishing:
                return moves, moves == 1 and _is_trivial(node, finishing)
            for e in preserving:
                child = node.copy(stack=False)
                child.push(e.move)
                if child.is_game_over():
                    continue
                after = opponent_reply(child)
                if after is None:
                    continue
                key = after._transposition_key()
                if key not in seen:
                    seen.add(key)
                    following.append(after)
        if not following:
            return None
        frontier = following
    return None


def judge(
    tb: TablebaseService, theme: Theme, role: RoleSpec, board: chess.Board
) -> tuple[int, int] | None:
    """`(optimal_length, budget)` of a non-trivial position with the target result that has
    the theme's signatures, else None.

    A hold goal's length is its move count; goals without a budget have 0.
    """
    if task_result(tb, board, role.task_side) is not role.target_result:
        return None
    if any(not signature.check(board, tb, role.task_side) for signature in theme.signatures):
        return None
    if role.goal.kind == "hold":
        if board.is_insufficient_material():
            return None
        if board.turn == role.task_side:
            evaluations = _expect(tb.classify_moves(board), board.fen())
            if all(e.result is role.target_result for e in evaluations):
                return None  # nothing to get wrong
        return role.goal.moves, 0
    line = optimal_length(tb, board, role)
    if line is None:
        return None
    length, immediate = line
    if immediate or length < theme.min_optimal_moves:
        return None
    if theme.max_optimal_moves is not None and length > theme.max_optimal_moves:
        return None
    return length, (role.budget(length) if role.has_budget else 0)


# --- generation ----------------------------------------------------------------------------


def generate_role(
    template: EndgameTemplate,
    theme: Theme,
    role: RoleSpec,
    tb: TablebaseService,
    rng: random.Random,
    config: GeneratorConfig,
    seen: set[bytes],
) -> RoleResult:
    """Sample until the pool is full or the cap is hit; `seen` dedupes across the template."""
    sampler = Sampler(template, theme, role.task_side)
    result = RoleResult(theme.id, role.role)
    while len(result.candidates) < config.pool_target and result.samples < config.sample_cap:
        result.samples += 1
        sampled = sampler.sample(rng)
        if sampled is None:
            continue
        result.legal += 1
        board, key = canonical(sampled[1])
        if key in seen:
            continue
        seen.add(key)
        result.judged += 1
        judged = judge(tb, theme, role, board)
        if judged is not None:
            result.accepted += 1
            result.candidates.append(
                Candidate(board, theme.id, role.role, judged[0], judged[1], key)
            )
    return result


def verify_featured(
    tb: TablebaseService, template: EndgameTemplate, seen: set[bytes]
) -> list[Candidate]:
    """The hand-picked positions, canonicalised and verified; a bad one fails the template."""
    verified = []
    for theme in template.themes:
        for featured in theme.featured:
            board, key = canonical(chess.Board(featured.fen))
            if not is_playable(board):
                raise GenerationError(f"{theme.id}: featured {featured.fen} is not playable")
            for role in theme.roles:
                if featured.role not in (None, role.role):
                    continue
                judged = judge(tb, theme, role, board)
                if judged is not None:
                    break
            else:
                raise GenerationError(
                    f"{theme.id}: featured {featured.fen} has no role whose target result "
                    "holds (or it is trivial)"
                )
            if key in seen:
                raise GenerationError(f"{theme.id}: featured {featured.fen} is listed twice")
            seen.add(key)
            verified.append(
                Candidate(
                    board, theme.id, role.role, judged[0], judged[1], key, True, featured.hint_key
                )
            )
    return verified
