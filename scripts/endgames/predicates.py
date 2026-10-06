"""Placement predicates: the fixed vocabulary template constraints are written in.

A constraint is a JSON object `{"name": "pawn_on_rank", "min": 2, "max": 4}`; `build_predicate`
validates its parameters against the template's piece slots (`material.slots_of`) and returns
a `Predicate`. Predicates see a `Placement`: slot → square plus the side to move and the
*task side* (the side the user plays). Ranks are counted from the owner's side, 1-8, except in
`rank_diff` (White's view). Unary predicates also narrow the squares a slot is sampled from
(`restrict`). *Signature* predicates (`TablebasePredicate`) need the tablebases and run after
the placement is legal and has the target result: "the result flips with the side to move",
"only k moves keep the result".
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import chess

from chess_puzzle_trainer.tablebase import MoveEval, Result, TablebaseService, Unsupported


class PredicateError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Placement:
    squares: Mapping[str, chess.Square]
    turn: chess.Color
    task: chess.Color


@dataclass(frozen=True, slots=True)
class Predicate:
    name: str
    test: Callable[[Placement], bool]
    restrict: Mapping[str, frozenset[chess.Square]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TablebasePredicate:
    """A condition on the position's tablebase facts; `task` is the side the user plays."""

    name: str
    check: Callable[[chess.Board, TablebaseService, chess.Color], bool]


Slots = Mapping[str, chess.Piece]
Factory = Callable[[str, Mapping[str, Any], Slots], Predicate | TablebasePredicate]

_OPS: dict[str, Callable[[int, int], bool]] = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">=": lambda a, b: a >= b,
    ">": lambda a, b: a > b,
}


def relative_rank(color: chess.Color, square: chess.Square) -> int:
    """1-8, counted from `color`'s own back rank."""
    rank = chess.square_rank(square)
    return rank + 1 if color == chess.WHITE else 8 - rank


# --- parameter helpers ---------------------------------------------------------------------


class _Params:
    def __init__(self, name: str, params: Mapping[str, Any], slots: Slots) -> None:
        self.name = name
        self.params = params
        self.slots = slots
        self.used: set[str] = set()

    def _get(self, key: str, default: Any) -> Any:
        self.used.add(key)
        if key in self.params:
            return self.params[key]
        if default is _REQUIRED:
            raise PredicateError(f"{self.name}: missing parameter {key!r}")
        return default

    def choice(self, key: str, choices: tuple[str, ...], default: Any = None) -> str:
        value = self._get(key, _REQUIRED if default is None else default)
        if value not in choices:
            raise PredicateError(f"{self.name}: {key} must be one of {choices}, not {value!r}")
        return str(value)

    def integer(self, key: str, low: int, high: int, default: Any = None) -> int:
        value = self._get(key, _REQUIRED if default is None else default)
        if type(value) is not int or not low <= value <= high:
            raise PredicateError(f"{self.name}: {key} must be an integer in {low}..{high}")
        return value

    def boolean(self, key: str, default: bool) -> bool:
        value = self._get(key, default)
        if type(value) is not bool:
            raise PredicateError(f"{self.name}: {key} must be true or false")
        return value

    def slot(self, key: str, piece_type: chess.PieceType | None = None, default: Any = None) -> str:
        value = self._get(key, _REQUIRED if default is None else default)
        piece = self.slots.get(value) if isinstance(value, str) else None
        if piece is None:
            raise PredicateError(
                f"{self.name}: {key}={value!r} is not a piece of the material "
                f"(one of {sorted(self.slots)}; twins are numbered, e.g. wB1)"
            )
        if piece_type is not None and piece.piece_type != piece_type:
            raise PredicateError(
                f"{self.name}: {key}={value!r} must be a {chess.piece_name(piece_type)}"
            )
        return str(value)

    def side_slot(self, side: str, letter: str, piece_type: chess.PieceType) -> str:
        """The only piece of `piece_type` of `side` (`white` / `black`)."""
        name = f"{'w' if side == 'white' else 'b'}{letter}"
        piece = self.slots.get(name)
        if piece is None or piece.piece_type != piece_type:
            raise PredicateError(
                f"{self.name}: {side} has no single {chess.piece_name(piece_type)}"
            )
        return name

    def files(self, key: str) -> frozenset[int]:
        """A string of file letters, e.g. `"bdeg"`."""
        value = self._get(key, _REQUIRED)
        if not isinstance(value, str) or not value or set(value) - set("abcdefgh"):
            raise PredicateError(f"{self.name}: {key} must be file letters such as 'bdeg'")
        return frozenset(ord(c) - ord("a") for c in value)

    def int_list(self, key: str, low: int, high: int) -> tuple[int, ...]:
        value = self._get(key, _REQUIRED)
        ok = (
            isinstance(value, list)
            and value
            and all(type(v) is int and low <= v <= high for v in value)
        )
        if not ok:
            raise PredicateError(f"{self.name}: {key} must be a list of integers in {low}..{high}")
        return tuple(value)

    def sub_specs(self, key: str) -> list[Mapping[str, Any]]:
        value = self._get(key, _REQUIRED)
        if not isinstance(value, list) or not value or not all(isinstance(v, dict) for v in value):
            raise PredicateError(f"{self.name}: {key} must be a non-empty list of constraints")
        return value

    def finish(self) -> None:
        extra = set(self.params) - self.used - {"name"}
        if extra:
            raise PredicateError(f"{self.name}: unknown parameters {sorted(extra)}")


_REQUIRED = object()


def _color(slot: str) -> chess.Color:
    return chess.WHITE if slot[0] == "w" else chess.BLACK


# --- shared helpers ------------------------------------------------------------------------


def _expect[T](value: T | Unsupported, what: str) -> T:
    if isinstance(value, Unsupported):
        raise PredicateError(f"{what}: {value.reason.value} {value.detail}".strip())
    return value


def task_result(tb: TablebaseService, board: chess.Board, task: chess.Color) -> Result:
    """The result for the task side, whoever is to move."""
    result = _expect(tb.result(board), board.fen())
    return result if board.turn == task else result.opposite


def _restricted(name: str, slot: str, allowed: frozenset[chess.Square]) -> Predicate:
    return Predicate(name, lambda pl: pl.squares[slot] in allowed, {slot: allowed})


def _squares_where(test: Callable[[chess.Square], bool]) -> frozenset[chess.Square]:
    return frozenset(sq for sq in chess.SQUARES if test(sq))


def _promotion_square(pawn_color: chess.Color, square: chess.Square) -> chess.Square:
    return chess.square(chess.square_file(square), 7 if pawn_color == chess.WHITE else 0)


def _light(square: chess.Square) -> bool:
    return bool(chess.BB_LIGHT_SQUARES & chess.BB_SQUARES[square])


# --- unary predicates (they also narrow the sampling domain) -------------------------------


def _side_to_move(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    side = p.choice("side", ("task", "opponent", "white", "black"), default="task")
    p.finish()

    def test(placement: Placement) -> bool:
        wanted = {
            "task": placement.task,
            "opponent": not placement.task,
            "white": chess.WHITE,
            "black": chess.BLACK,
        }[side]
        return placement.turn == wanted

    return Predicate(name, test)


def _rank_window(p: _Params, low_limit: int, high_limit: int) -> tuple[int, int]:
    if "rank" in p.params:
        low = high = p.integer("rank", low_limit, high_limit)
    else:
        low = p.integer("min", low_limit, high_limit)
        high = p.integer("max", low, high_limit)
    return low, high


def _pawn_on_rank(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    slot = p.slot("piece", chess.PAWN, default="wP")
    low, high = _rank_window(p, 2, 7)
    p.finish()
    color = _color(slot)
    return _restricted(
        name, slot, _squares_where(lambda sq: low <= relative_rank(color, sq) <= high)
    )


def _piece_on_rank(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """Any piece on ranks `min`..`max` (or `rank`) counted from its owner's side."""
    p = _Params(name, params, slots)
    slot = p.slot("piece")
    low, high = _rank_window(p, 1, 8)
    p.finish()
    color = _color(slot)
    return _restricted(
        name, slot, _squares_where(lambda sq: low <= relative_rank(color, sq) <= high)
    )


def _pawn_file(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """`kind`: `rook` (a/h), `not_rook`, `outside` (a, b, g, h); or `files`: letters."""
    p = _Params(name, params, slots)
    slot = p.slot("piece", chess.PAWN, default="wP")
    if "files" in params:
        files = p.files("files")
    else:
        kind = p.choice("kind", ("rook", "not_rook", "outside"))
        files = {
            "rook": frozenset({0, 7}),
            "not_rook": frozenset(range(1, 7)),
            "outside": frozenset({0, 1, 6, 7}),
        }[kind]
    p.finish()
    return _restricted(name, slot, _squares_where(lambda sq: chess.square_file(sq) in files))


def _piece_on_file(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    slot = p.slot("piece")
    files = p.files("files")
    p.finish()
    return _restricted(name, slot, _squares_where(lambda sq: chess.square_file(sq) in files))


def _on_edge(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    slot = p.slot("piece")
    edge = p.boolean("edge", True)
    p.finish()

    def on_edge(sq: chess.Square) -> bool:
        return chess.square_file(sq) in (0, 7) or chess.square_rank(sq) in (0, 7)

    return _restricted(name, slot, _squares_where(lambda sq: on_edge(sq) == edge))


def _near_corner(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """The piece is within `n` king moves of a corner."""
    p = _Params(name, params, slots)
    slot = p.slot("piece")
    n = p.integer("n", 0, 3)
    p.finish()
    corners = (chess.A1, chess.H1, chess.A8, chess.H8)
    return _restricted(
        name,
        slot,
        _squares_where(lambda sq: min(chess.square_distance(sq, c) for c in corners) <= n),
    )


def _rook_on_rank(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    slot = p.side_slot(p.choice("side", ("white", "black")), "R", chess.ROOK)
    rank = p.integer("rank", 1, 8)
    p.finish()
    color = _color(slot)
    return _restricted(name, slot, _squares_where(lambda sq: relative_rank(color, sq) == rank))


# --- relations between pieces --------------------------------------------------------------


def _compare(p: _Params, low: int, high: int) -> tuple[Callable[[int, int], bool], int]:
    op = p.choice("op", tuple(_OPS))
    return _OPS[op], p.integer("n", low, high)


def _king_distance(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """King-move distance between two pieces (any slots): `op` compares it with `n`."""
    p = _Params(name, params, slots)
    a, b = p.slot("a"), p.slot("b")
    compare, n = _compare(p, 0, 7)
    p.finish()
    return Predicate(
        name, lambda pl: compare(chess.square_distance(pl.squares[a], pl.squares[b]), n)
    )


def _file_distance(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    a, b = p.slot("a"), p.slot("b")
    compare, n = _compare(p, 0, 7)
    p.finish()

    def test(pl: Placement) -> bool:
        return compare(abs(chess.square_file(pl.squares[a]) - chess.square_file(pl.squares[b])), n)

    return Predicate(name, test)


def _rank_distance(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    a, b = p.slot("a"), p.slot("b")
    compare, n = _compare(p, 0, 7)
    p.finish()

    def test(pl: Placement) -> bool:
        return compare(abs(chess.square_rank(pl.squares[a]) - chess.square_rank(pl.squares[b])), n)

    return Predicate(name, test)


def _rank_diff(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """Rank of `a` minus rank of `b` in White's view: positive when `a` is higher up the board."""
    p = _Params(name, params, slots)
    a, b = p.slot("a"), p.slot("b")
    compare, n = _compare(p, -7, 7)
    p.finish()

    def test(pl: Placement) -> bool:
        return compare(chess.square_rank(pl.squares[a]) - chess.square_rank(pl.squares[b]), n)

    return Predicate(name, test)


def _closer(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """`a` is strictly nearer to `b` than `c` is to `d` (king-move distance)."""
    p = _Params(name, params, slots)
    a, b, c, d = p.slot("a"), p.slot("b"), p.slot("c"), p.slot("d")
    p.finish()

    def test(pl: Placement) -> bool:
        sq = pl.squares
        return chess.square_distance(sq[a], sq[b]) < chess.square_distance(sq[c], sq[d])

    return Predicate(name, test)


def _promotion_distance(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """King-move distance from `piece` to the promotion square of `pawn`."""
    p = _Params(name, params, slots)
    piece = p.slot("piece")
    pawn = p.slot("pawn", chess.PAWN)
    compare, n = _compare(p, 0, 7)
    p.finish()
    color = _color(pawn)

    def test(pl: Placement) -> bool:
        target = _promotion_square(color, pl.squares[pawn])
        return compare(chess.square_distance(pl.squares[piece], target), n)

    return Predicate(name, test)


def _kings_facing(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """The kings on one line with `gaps` empty squares between (1: direct opposition)."""
    p = _Params(name, params, slots)
    axis = p.choice("axis", ("file", "rank", "diagonal", "file_or_rank"))
    gaps = p.int_list("gaps", 0, 6)
    p.finish()
    return _facing(name, axis, gaps)


def _facing(name: str, axis: str, gaps: tuple[int, ...]) -> Predicate:
    def test(pl: Placement) -> bool:
        a, b = pl.squares["wK"], pl.squares["bK"]
        dx = abs(chess.square_file(a) - chess.square_file(b))
        dy = abs(chess.square_rank(a) - chess.square_rank(b))
        if axis in ("file", "file_or_rank") and dx == 0 and dy - 1 in gaps:
            return True
        if axis in ("rank", "file_or_rank") and dy == 0 and dx - 1 in gaps:
            return True
        return axis == "diagonal" and dx == dy and dx - 1 in gaps

    return Predicate(name, test)


def _kings_in_opposition(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """Kings facing each other with an odd number of squares between: one (direct) or 3-5."""
    p = _Params(name, params, slots)
    distant = p.boolean("distant", False)
    axis = p.choice("axis", ("file", "rank", "file_or_rank"), default="file")
    p.finish()
    return _facing(name, axis, (3, 5) if distant else (1,))


def _king_in_square_of_pawn(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """The rule of the square: can the king still catch the pawn (counting who moves first)?"""
    p = _Params(name, params, slots)
    pawn = p.slot("pawn", chess.PAWN, default="wP")
    king = p.slot("king", chess.KING, default="bK")
    inside = p.boolean("inside", True)
    p.finish()
    pawn_color, king_color = _color(pawn), _color(king)

    def test(pl: Placement) -> bool:
        square = pl.squares[pawn]
        steps = 7 - (relative_rank(pawn_color, square) - 1)
        if relative_rank(pawn_color, square) == 2:
            steps -= 1  # the double step
        target = _promotion_square(pawn_color, square)
        reach = steps if pl.turn == king_color else steps - 1
        return (chess.square_distance(pl.squares[king], target) <= reach) == inside

    return Predicate(name, test)


def _defending_king_cut_off(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """The rook's file lies strictly between the king's and the pawn's, `files` or more away."""
    p = _Params(name, params, slots)
    king = p.slot("king", chess.KING, default="bK")
    pawn = p.slot("pawn", chess.PAWN, default="wP")
    by = p.slot("by", chess.ROOK, default="wR")
    files = p.integer("files", 1, 7, default=1)
    p.finish()

    def test(pl: Placement) -> bool:
        k, pw, r = (chess.square_file(pl.squares[s]) for s in (king, pawn, by))
        return min(k, pw) < r < max(k, pw) and abs(k - r) >= files

    return Predicate(name, test)


# --- bishops, pawns -------------------------------------------------------------------------


def _bishop_colors(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    a = p.slot("a", chess.BISHOP)
    b = p.slot("b", chess.BISHOP)
    relation = p.choice("relation", ("same", "opposite"))
    p.finish()
    if a == b:
        raise PredicateError(f"{name}: a and b are the same bishop")
    return Predicate(
        name,
        lambda pl: (_light(pl.squares[a]) == _light(pl.squares[b])) == (relation == "same"),
    )


def _square_colors(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """Two pieces (any) stand on squares of the same or of opposite colours."""
    p = _Params(name, params, slots)
    a, b = p.slot("a"), p.slot("b")
    relation = p.choice("relation", ("same", "opposite"))
    p.finish()
    return Predicate(
        name,
        lambda pl: (_light(pl.squares[a]) == _light(pl.squares[b])) == (relation == "same"),
    )


def _bishop_color_vs_promotion(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """The bishop's squares are of the same / the opposite colour as the pawn's queening square."""
    p = _Params(name, params, slots)
    bishop = p.slot("bishop", chess.BISHOP)
    pawn = p.slot("pawn", chess.PAWN)
    relation = p.choice("relation", ("same", "opposite"))
    p.finish()
    color = _color(pawn)

    def test(pl: Placement) -> bool:
        target = _promotion_square(color, pl.squares[pawn])
        return (_light(pl.squares[bishop]) == _light(target)) == (relation == "same")

    return Predicate(name, test)


def _pawns_same_file(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """Doubled pawns: `front` stands higher up the board (White's view) than `rear`."""
    p = _Params(name, params, slots)
    front = p.slot("front", chess.PAWN)
    rear = p.slot("rear", chess.PAWN)
    p.finish()

    def test(pl: Placement) -> bool:
        a, b = pl.squares[front], pl.squares[rear]
        return chess.square_file(a) == chess.square_file(b) and chess.square_rank(
            a
        ) > chess.square_rank(b)

    return Predicate(name, test)


def _pawns_blocked(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """A white and a black pawn face each other on one file, directly adjacent."""
    p = _Params(name, params, slots)
    white = p.slot("white", chess.PAWN, default="wP")
    black = p.slot("black", chess.PAWN, default="bP")
    p.finish()

    def test(pl: Placement) -> bool:
        w, b = pl.squares[white], pl.squares[black]
        return chess.square_file(w) == chess.square_file(b) and b - w == 8

    return Predicate(name, test)


def _piece_in_front_of_pawn(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    """`piece` stands on the square directly in front of `pawn` (its blockade or its way)."""
    p = _Params(name, params, slots)
    piece = p.slot("piece")
    pawn = p.slot("pawn", chess.PAWN)
    p.finish()
    step = 8 if _color(pawn) == chess.WHITE else -8
    return Predicate(name, lambda pl: pl.squares[piece] - pl.squares[pawn] == step)


# --- combinators ---------------------------------------------------------------------------


def _combinator(name: str, params: Mapping[str, Any], slots: Slots) -> Predicate:
    p = _Params(name, params, slots)
    subs = [build_predicate(spec, slots) for spec in p.sub_specs("of")]
    p.finish()
    plain = [s for s in subs if isinstance(s, Predicate)]
    if len(plain) != len(subs):
        raise PredicateError(f"{name}: tablebase signatures cannot be combined")
    if name == "any_of":
        return Predicate(name, lambda pl: any(s.test(pl) for s in plain))
    return Predicate(name, lambda pl: not any(s.test(pl) for s in plain))


# --- tablebase signatures ------------------------------------------------------------------


def _count_window(p: _Params) -> tuple[int, int]:
    low = p.integer("min", 0, 250, default=0)
    return low, p.integer("max", low, 250, default=250)


def _evaluations(board: chess.Board, tb: TablebaseService) -> list[MoveEval]:
    return _expect(tb.classify_moves(board), board.fen())


def _result_flips(name: str, params: Mapping[str, Any], slots: Slots) -> TablebasePredicate:
    """Mutual zugzwang: the user's result is different with the other side to move."""
    _Params(name, params, slots).finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        other = board.copy(stack=False)
        other.turn = not board.turn
        other.ep_square = None
        if not other.is_valid():
            return False
        return task_result(tb, board, task) != task_result(tb, other, task)

    return TablebasePredicate(name, check)


def _preserving_moves(name: str, params: Mapping[str, Any], slots: Slots) -> TablebasePredicate:
    """The user (to move) has between `min` and `max` moves that keep the best result."""
    p = _Params(name, params, slots)
    low, high = _count_window(p)
    p.finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        evaluations = _evaluations(board, tb)
        best = max(e.result for e in evaluations)
        return low <= sum(1 for e in evaluations if e.result is best) <= high

    return TablebasePredicate(name, check)


def _result_moves(name: str, params: Mapping[str, Any], slots: Slots) -> TablebasePredicate:
    """The user (to move) has between `min` and `max` legal moves with a given result."""
    p = _Params(name, params, slots)
    wanted = {"win": Result.WIN, "draw": Result.DRAW, "loss": Result.LOSS}[
        p.choice("result", ("win", "draw", "loss"))
    ]
    low, high = _count_window(p)
    p.finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        return low <= sum(1 for e in _evaluations(board, tb) if e.result is wanted) <= high

    return TablebasePredicate(name, check)


def _kings_opposed(board: chess.Board) -> bool:
    """Direct, distant or diagonal opposition: the kings an even distance apart on one line."""
    a, b = board.king(chess.WHITE), board.king(chess.BLACK)
    if a is None or b is None:
        return False
    dx = abs(chess.square_file(a) - chess.square_file(b))
    dy = abs(chess.square_rank(a) - chess.square_rank(b))
    distance = max(dx, dy)
    return distance >= 2 and distance % 2 == 0 and (dx == 0 or dy == 0 or dx == dy)


def _opposition_is_a_mistake(
    name: str, params: Mapping[str, Any], slots: Slots
) -> TablebasePredicate:
    """Every move taking the opposition (direct, distant, diagonal) throws the result away."""
    _Params(name, params, slots).finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        evaluations = _evaluations(board, tb)
        best = max(e.result for e in evaluations)
        taking = []
        for e in evaluations:
            board.push(e.move)
            try:
                if _kings_opposed(board):
                    taking.append(e)
            finally:
                board.pop()
        return bool(taking) and all(e.result < best for e in taking)

    return TablebasePredicate(name, check)


_PIECE_NAMES = {
    "king": chess.KING,
    "queen": chess.QUEEN,
    "rook": chess.ROOK,
    "bishop": chess.BISHOP,
    "knight": chess.KNIGHT,
    "pawn": chess.PAWN,
}


def _best_moves(evaluations: list[MoveEval]) -> list[MoveEval]:
    if not evaluations:
        return []
    best = max(e.result for e in evaluations)
    return [e for e in evaluations if e.result is best]


def _preserving_moves_by(name: str, params: Mapping[str, Any], slots: Slots) -> TablebasePredicate:
    """Every move that keeps the best result is made by one of the listed kinds of piece, e.g.
    only king moves win (a pawn tempo move would not)."""
    p = _Params(name, params, slots)
    kinds = p._get("pieces", _REQUIRED)
    if not isinstance(kinds, list) or not kinds or set(kinds) - set(_PIECE_NAMES):
        raise PredicateError(f"{name}: pieces must be a list from {sorted(_PIECE_NAMES)}")
    allowed = {_PIECE_NAMES[k] for k in kinds}
    p.finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        return all(
            board.piece_type_at(e.move.from_square) in allowed
            for e in _best_moves(_evaluations(board, tb))
        )

    return TablebasePredicate(name, check)


def _kings_in_direct_opposition(board: chess.Board) -> bool:
    a, b = board.king(chess.WHITE), board.king(chess.BLACK)
    if a is None or b is None:
        return False
    dx = abs(chess.square_file(a) - chess.square_file(b))
    dy = abs(chess.square_rank(a) - chess.square_rank(b))
    return (dx, dy) in ((0, 2), (2, 0))


def _kings_even_apart(board: chess.Board) -> bool:
    """The kings an even distance apart (an odd number of squares between), aligned or not."""
    a, b = board.king(chess.WHITE), board.king(chess.BLACK)
    if a is None or b is None:
        return False
    distance = chess.square_distance(a, b)
    return distance >= 2 and distance % 2 == 0


def _preserving_moves_take_opposition(
    name: str, params: Mapping[str, Any], slots: Slots
) -> TablebasePredicate:
    """Every move that keeps the best result is a king move that takes the opposition
    (`kind`: `direct`; `any` of direct, distant and diagonal; or `parity`, the kings an even
    distance apart whether aligned or not): a pawn tempo move would not."""
    p = _Params(name, params, slots)
    kind = p.choice("kind", ("direct", "any", "parity"))
    p.finish()
    opposed = {
        "direct": _kings_in_direct_opposition,
        "any": _kings_opposed,
        "parity": _kings_even_apart,
    }[kind]

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        for e in _best_moves(_evaluations(board, tb)):
            if board.piece_type_at(e.move.from_square) != chess.KING:
                return False
            board.push(e.move)
            try:
                if not opposed(board):
                    return False
            finally:
                board.pop()
        return True

    return TablebasePredicate(name, check)


def _preserving_moves_diagonal_king(
    name: str, params: Mapping[str, Any], slots: Slots
) -> TablebasePredicate:
    """Every move that keeps the best result is a diagonal king step: the king serves two
    purposes at once, as in the Réti manoeuvre."""
    _Params(name, params, slots).finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        saving = _best_moves(_evaluations(board, tb))
        return bool(saving) and all(
            board.piece_type_at(e.move.from_square) == chess.KING
            and chess.square_file(e.move.from_square) != chess.square_file(e.move.to_square)
            and chess.square_rank(e.move.from_square) != chess.square_rank(e.move.to_square)
            for e in saving
        )

    return TablebasePredicate(name, check)


def _straight_approach_fails(
    name: str, params: Mapping[str, Any], slots: Slots
) -> TablebasePredicate:
    """Outflanking: the kings share a rank, and every king move straight along it towards the
    enemy king (there is at least one) loses the result, so the king must step around."""
    _Params(name, params, slots).finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        mine, theirs = board.king(task), board.king(not task)
        if mine is None or theirs is None:
            return False
        if chess.square_rank(mine) != chess.square_rank(theirs):
            return False
        evaluations = _evaluations(board, tb)
        best = max(e.result for e in evaluations)
        gap = chess.square_distance(mine, theirs)
        straight = [
            e
            for e in evaluations
            if e.move.from_square == mine
            and chess.square_rank(e.move.to_square) == chess.square_rank(mine)
            and chess.square_distance(e.move.to_square, theirs) < gap
        ]
        return bool(straight) and all(e.result < best for e in straight)

    return TablebasePredicate(name, check)


def _triangulation(name: str, params: Mapping[str, Any], slots: Slots) -> TablebasePredicate:
    """A king triangle: the user can lose a tempo, three king moves (keeping the result) that
    bring the position back with the opponent to move, the opponent resisting longest."""
    _Params(name, params, slots).finish()

    def check(board: chess.Board, tb: TablebaseService, task: chess.Color) -> bool:
        if board.turn != task:
            return False
        work = board.copy(stack=False)
        back = board.copy(stack=False)
        back.turn = not board.turn
        target = back._transposition_key()

        def mine(depth: int) -> bool:
            for e in _best_moves(_evaluations(work, tb)):
                if work.piece_type_at(e.move.from_square) != chess.KING:
                    continue
                work.push(e.move)
                try:
                    if depth == 2:
                        if work._transposition_key() == target:
                            return True
                    elif theirs(depth):
                        return True
                finally:
                    work.pop()
            return False

        def theirs(depth: int) -> bool:
            evaluations = _evaluations(work, tb)
            if not evaluations:
                return False
            longest = _best_moves(evaluations)
            slowest = min(e.dtz for e in longest)
            for e in longest:
                if e.dtz != slowest:
                    continue
                work.push(e.move)
                try:
                    if mine(depth + 1):
                        return True
                finally:
                    work.pop()
            return False

        return mine(0)

    return TablebasePredicate(name, check)


PREDICATES: dict[str, Factory] = {
    "side_to_move": _side_to_move,
    "pawn_on_rank": _pawn_on_rank,
    "piece_on_rank": _piece_on_rank,
    "pawn_file": _pawn_file,
    "piece_on_file": _piece_on_file,
    "on_edge": _on_edge,
    "near_corner": _near_corner,
    "rook_on_rank": _rook_on_rank,
    "king_distance": _king_distance,
    "file_distance": _file_distance,
    "rank_distance": _rank_distance,
    "rank_diff": _rank_diff,
    "closer": _closer,
    "promotion_distance": _promotion_distance,
    "kings_facing": _kings_facing,
    "kings_in_opposition": _kings_in_opposition,
    "king_in_square_of_pawn": _king_in_square_of_pawn,
    "defending_king_cut_off": _defending_king_cut_off,
    "bishop_colors": _bishop_colors,
    "square_colors": _square_colors,
    "bishop_color_vs_promotion": _bishop_color_vs_promotion,
    "pawns_same_file": _pawns_same_file,
    "pawns_blocked": _pawns_blocked,
    "piece_in_front_of_pawn": _piece_in_front_of_pawn,
    "any_of": _combinator,
    "none_of": _combinator,
    "result_flips_with_side_to_move": _result_flips,
    "preserving_moves": _preserving_moves,
    "result_moves": _result_moves,
    "opposition_is_a_mistake": _opposition_is_a_mistake,
    "preserving_moves_by": _preserving_moves_by,
    "preserving_moves_take_opposition": _preserving_moves_take_opposition,
    "preserving_moves_diagonal_king": _preserving_moves_diagonal_king,
    "straight_approach_fails": _straight_approach_fails,
    "triangulation": _triangulation,
}


def build_predicate(spec: Mapping[str, Any], slots: Slots) -> Predicate | TablebasePredicate:
    name = spec.get("name")
    factory = PREDICATES.get(name) if isinstance(name, str) else None
    if factory is None:
        raise PredicateError(f"unknown predicate {name!r} (known: {sorted(PREDICATES)})")
    assert isinstance(name, str)
    return factory(name, spec, slots)
