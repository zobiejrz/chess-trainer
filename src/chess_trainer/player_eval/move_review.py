"""The analysis board's move review: every move's class from the positions' evals. SPEC.md
§13.12 (Move review).

Works on what the board's evaluation knows (`positions.PositionEval`: a White-relative score
and the engine's best move per position), so a game read from the analysis cache is reviewed
as one just searched, and nothing is searched again. The classes are chess.com's names; how a
move earns one is this module's approximation (chess.com's rules are not published):

- *best*, *excellent*, *good*, *inaccuracy*, *mistake*, *blunder*: by the mover's win% lost
  (§13.10's thresholds); the engine's own best move is always at least *best*.
- *brilliant*: a *best* move that sacrifices material (the opponent can win at least two
  pawns' worth by exchanging, net of what the move took), while the mover was not already
  far ahead and is not losing after it.
- *great*: a *best* move that seizes the chance the opponent's mistake or blunder gave (the
  mover's outcome — losing, equal, winning, mating — is better than before that error), when
  that was not obvious: not the only legal move, not checkmate, not simply taking material.
- *miss*: a move worse than *good* that throws such a chance away (the outcome it reaches is
  worse than the one the opponent's error gave).

Each move also gets §13.10's accuracy (from the win% it lost) and a weight, the volatility of
White's win% around it; `game_accuracies` blends a side's moves per phase of the game (the
report's phases, §13.9) and over the whole game as lichess's game accuracy does: the mean of
the weighted mean and the harmonic mean, so that a calm game's one blunder still counts.

With one of the user's openings chosen as the book (`player_eval.book`), `apply_book` counts
the moves in it as *book* with accuracy 100: all the player's, and the opponent's that are no
error (an opponent's inaccuracy, mistake, miss or blunder in the book keeps its class and
accuracy). The engine's class (`kind`) stays as it is for the move text, the graph and arrows.

Nothing here imports Qt.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from chess_trainer import chesscore
from chess_trainer.player_eval.live_eval import mate_in
from chess_trainer.player_eval.positions import PositionEval
from chess_trainer.player_eval.stats.move_quality import (
    BOOK_ACCURACY,
    CLASSIFICATION_THRESHOLDS,
    centipawns_to_win_percent,
    move_accuracy,
)


class MoveKind(StrEnum):
    """A move's class, best first (the table's rows). The engine never gives *book*: only
    `apply_book` counts a move as one."""

    BRILLIANT = "brilliant"
    GREAT = "great"
    BEST = "best"
    EXCELLENT = "excellent"
    GOOD = "good"
    BOOK = "book"
    INACCURACY = "inaccuracy"
    MISTAKE = "mistake"
    MISS = "miss"
    BLUNDER = "blunder"


class Phase(StrEnum):
    """A part of the game, then the whole game (the accuracy table's rows)."""

    OPENING = "opening"
    MIDDLEGAME = "middlegame"
    ENDGAME = "endgame"
    OVERALL = "overall"


ERRORS = frozenset({MoveKind.INACCURACY, MoveKind.MISTAKE, MoveKind.MISS, MoveKind.BLUNDER})
"""The classes whose position shows the better move (and the punishing reply) on the board."""

LOSING_BELOW = 30.0
"""The mover's win% under which they are losing."""
WINNING_ABOVE = 70.0
"""The mover's win% over which they are winning."""
FAR_AHEAD = 90.0
"""No brilliant move from a position the mover wins this clearly."""
OPPORTUNITY_LOSS = 10.0
"""The win% the opponent's previous move must have lost (a mistake or a blunder) to give the
mover a chance (*great* / *miss*)."""
WINDOW_DIVISOR = 10
MIN_WINDOW = 2
MAX_WINDOW = 8
"""A move's volatility window: the game's plies / `WINDOW_DIVISOR` positions, clamped."""
MIN_WEIGHT = 0.5
MAX_WEIGHT = 12.0
"""A move's weight is the window's standard deviation of White's win%, clamped."""
HARMONIC_FLOOR = 1.0
"""Accuracies below this count as it in the harmonic mean (no division by zero)."""
SACRIFICE_PAWNS = 2
"""Material, in pawns, a move must give up to be a sacrifice (a minor piece for a pawn, the
exchange)."""

PIECE_VALUES = {
    chesscore.PAWN: 1,
    chesscore.KNIGHT: 3,
    chesscore.BISHOP: 3,
    chesscore.ROOK: 5,
    chesscore.QUEEN: 9,
    chesscore.KING: 0,
}
"""Exchange values; the king is never won (only legal captures are played out)."""


@dataclass(frozen=True, slots=True)
class MoveReview:
    """One ply's class and the engine's moves around it."""

    ply: int
    """1 for White's first move."""
    color: chesscore.Color
    kind: MoveKind
    best_uci: str | None
    """The engine's best move instead (in the position before the ply); `None` if unknown."""
    reply_uci: str | None
    """The engine's best answer to the move played (in the position after it); `None` if
    unknown or the game is over."""
    accuracy: float
    """The move's accuracy, 0..100, from the win% it lost (§13.10)."""
    weight: float
    """The move's weight in the game's accuracy (`volatility_weights`)."""
    book: bool = False
    """Counted as a book move (`apply_book`)."""

    @property
    def counted_kind(self) -> MoveKind:
        """The class the table counts: *book* for a book move, else the engine's."""
        return MoveKind.BOOK if self.book else self.kind

    @property
    def counted_accuracy(self) -> float:
        """The accuracy the game's accuracy uses: 100 for a book move."""
        return BOOK_ACCURACY if self.book else self.accuracy


@dataclass(frozen=True, slots=True)
class ReviewCounts:
    """How many of each class each side played."""

    white: dict[MoveKind, int]
    black: dict[MoveKind, int]

    def of(self, color: chesscore.Color) -> dict[MoveKind, int]:
        return self.white if color == chesscore.WHITE else self.black


@dataclass(frozen=True, slots=True)
class Accuracies:
    """Each side's accuracy (0..100) per phase and over the game; `None` where the side made
    no move."""

    white: dict[Phase, float | None]
    black: dict[Phase, float | None]

    def of(self, color: chesscore.Color) -> dict[Phase, float | None]:
        return self.white if color == chesscore.WHITE else self.black


def review_game(
    moves: Sequence[chesscore.Move], evals: Sequence[PositionEval]
) -> tuple[MoveReview, ...]:
    """Every ply's review; `evals` has one entry per position (the start and after each ply)."""
    if len(evals) != len(moves) + 1:
        raise ValueError(f"{len(evals)} evals for {len(moves)} plies")
    reviews = []
    weights = volatility_weights(evals)
    board = chesscore.Board()
    for index, move in enumerate(moves):
        ply = index + 1
        color = board.turn
        kind = _classify(board, move, ply, evals)
        reply = evals[ply].best_uci
        loss = mover_win_percent(evals[index].white_cp, color) - mover_win_percent(
            evals[ply].white_cp, color
        )
        accuracy = move_accuracy(loss)
        reviews.append(
            MoveReview(ply, color, kind, evals[index].best_uci, reply, accuracy, weights[index])
        )
        board.push(move)
    return tuple(reviews)


def apply_book(
    reviews: Sequence[MoveReview], book_plies: int, player: chesscore.Color
) -> tuple[MoveReview, ...]:
    """`reviews` with the first `book_plies` counted as book: the player's moves, and the
    opponent's that the engine does not call an error."""
    return tuple(
        replace(review, book=True)
        if review.ply <= book_plies and (review.color == player or review.kind not in ERRORS)
        else review
        for review in reviews
    )


def count_reviews(reviews: Sequence[MoveReview]) -> ReviewCounts:
    """Each side's moves by `counted_kind`."""
    white = dict.fromkeys(MoveKind, 0)
    black = dict.fromkeys(MoveKind, 0)
    for review in reviews:
        (white if review.color == chesscore.WHITE else black)[review.counted_kind] += 1
    return ReviewCounts(white, black)


def phase_of(ply: int, opening_end_ply: int, middlegame_end_ply: int) -> Phase:
    """The phase of `ply`: the opening to `opening_end_ply`, the middlegame to
    `middlegame_end_ply`, the endgame after it (§13.9's bounds)."""
    if ply <= opening_end_ply:
        return Phase.OPENING
    if ply <= middlegame_end_ply:
        return Phase.MIDDLEGAME
    return Phase.ENDGAME


def volatility_weights(evals: Sequence[PositionEval]) -> list[float]:
    """Each ply's weight: the standard deviation of White's win% over a window of positions
    ending just after it (the first plies share the first window), clamped to
    `MIN_WEIGHT`..`MAX_WEIGHT` (lichess's game accuracy)."""
    percents = [centipawns_to_win_percent(e.white_cp) for e in evals]
    plies = len(percents) - 1
    size = min(max(plies // WINDOW_DIVISOR, MIN_WINDOW), MAX_WINDOW, len(percents))
    weights = []
    for index in range(plies):
        start = max(index - (size - 2), 0)
        window = percents[start : start + size]
        mean = sum(window) / len(window)
        deviation = math.sqrt(sum((x - mean) ** 2 for x in window) / len(window))
        weights.append(min(max(deviation, MIN_WEIGHT), MAX_WEIGHT))
    return weights


def blended_accuracy(reviews: Sequence[MoveReview]) -> float | None:
    """The moves' accuracy (`counted_accuracy`) as lichess's game accuracy: the mean of their
    weighted mean and their harmonic mean; `None` without moves."""
    if not reviews:
        return None
    total = sum(r.weight for r in reviews)
    weighted = sum(r.counted_accuracy * r.weight for r in reviews) / total
    harmonic = len(reviews) / sum(1 / max(r.counted_accuracy, HARMONIC_FLOOR) for r in reviews)
    return (weighted + harmonic) / 2


def game_accuracies(
    reviews: Sequence[MoveReview], opening_end_ply: int, middlegame_end_ply: int
) -> Accuracies:
    """Each side's `blended_accuracy` per phase (`phase_of`) and over all its moves."""
    moves: dict[chesscore.Color, dict[Phase, list[MoveReview]]] = {
        color: {phase: [] for phase in Phase} for color in chesscore.COLORS
    }
    for review in reviews:
        phase = phase_of(review.ply, opening_end_ply, middlegame_end_ply)
        moves[review.color][phase].append(review)
        moves[review.color][Phase.OVERALL].append(review)

    def blended(color: chesscore.Color) -> dict[Phase, float | None]:
        return {phase: blended_accuracy(of) for phase, of in moves[color].items()}

    return Accuracies(blended(chesscore.WHITE), blended(chesscore.BLACK))


# --- one move ----------------------------------------------------------------------------------


def _classify(
    board: chesscore.Board, move: chesscore.Move, ply: int, evals: Sequence[PositionEval]
) -> MoveKind:
    color = board.turn

    def win(index: int) -> float:
        return mover_win_percent(evals[index].white_cp, color)

    def outcome(index: int) -> int:
        return outcome_band(evals[index].white_cp, color)

    before, after = win(ply - 1), win(ply)
    loss = max(before - after, 0.0)
    best = evals[ply - 1].best_uci == move.uci() or loss <= CLASSIFICATION_THRESHOLDS[0][0]
    # the chance the opponent's previous move gave: what it lost, and the outcome it changed
    chance = (
        ply >= 2
        and win(ply - 1) - win(ply - 2) > OPPORTUNITY_LOSS
        and outcome(ply - 1) > outcome(ply - 2)
    )
    if best:
        if before < FAR_AHEAD and after >= LOSING_BELOW and sacrificed(board, move):
            return MoveKind.BRILLIANT
        if chance and outcome(ply) > outcome(ply - 2) and not _obvious(board, move):
            return MoveKind.GREAT
        return MoveKind.BEST
    kind = _by_loss(loss)
    if chance and kind in ERRORS and outcome(ply) < outcome(ply - 1):
        return MoveKind.MISS
    return kind


def _by_loss(loss: float) -> MoveKind:
    for threshold, name in CLASSIFICATION_THRESHOLDS:
        if loss <= threshold:
            return MoveKind(name)
    return MoveKind.BLUNDER


def mover_win_percent(white_cp: int, color: chesscore.Color) -> float:
    """`color`'s winning chances, 0..100."""
    return centipawns_to_win_percent(white_cp if color == chesscore.WHITE else -white_cp)


def outcome_band(white_cp: int, color: chesscore.Color) -> int:
    """`color`'s outcome: -2 being mated, -1 losing, 0 equal, 1 winning, 2 mating."""
    mate = mate_in(white_cp)
    if mate is not None:
        mates = (white_cp > 0) == (color == chesscore.WHITE)
        return 2 if mates else -2
    percent = mover_win_percent(white_cp, color)
    if percent < LOSING_BELOW:
        return -1
    if percent > WINNING_ABOVE:
        return 1
    return 0


def _obvious(board: chesscore.Board, move: chesscore.Move) -> bool:
    """The only legal move, checkmate, or a capture that wins material outright."""
    if board.legal_moves.count() == 1:
        return True
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return True
    return captured_value(board, move) - exchange_gain(after, move.to_square) > 0


# --- material ----------------------------------------------------------------------------------


def captured_value(board: chesscore.Board, move: chesscore.Move) -> int:
    """What `move` takes, a promotion's gain included."""
    value = 0
    if board.is_en_passant(move):
        value = PIECE_VALUES[chesscore.PAWN]
    else:
        captured = board.piece_type_at(move.to_square)
        if captured is not None:
            value = PIECE_VALUES[captured]
    if move.promotion is not None:
        value += PIECE_VALUES[move.promotion] - PIECE_VALUES[chesscore.PAWN]
    return value


def exchange_gain(board: chesscore.Board, square: chesscore.Square) -> int:
    """What the side to move wins by exchanging on `square` with legal captures, least valuable
    attacker first, either side free to stop (0: no capture worth making)."""
    target = board.piece_type_at(square)
    if target is None or target == chesscore.KING:
        return 0
    captures = [
        m
        for m in board.generate_legal_captures(to_mask=chesscore.BB_SQUARES[square])
        if m.promotion in (None, chesscore.QUEEN)
    ]
    if not captures:
        return 0
    capture = min(captures, key=lambda m: _attacker_order(board, m))
    board.push(capture)
    try:
        gain = PIECE_VALUES[target] - exchange_gain(board, square)
    finally:
        board.pop()
    if capture.promotion is not None:
        gain += PIECE_VALUES[chesscore.QUEEN] - PIECE_VALUES[chesscore.PAWN]
    return max(gain, 0)


def _attacker_order(board: chesscore.Board, move: chesscore.Move) -> int:
    piece = board.piece_type_at(move.from_square)
    return 100 if piece == chesscore.KING else PIECE_VALUES[piece or chesscore.PAWN]


def sacrificed(board: chesscore.Board, move: chesscore.Move) -> bool:
    """Whether `move` gives up material: after it the opponent wins at least
    `SACRIFICE_PAWNS` more by exchanging on one of the mover's pieces (not pawns) than the
    move took."""
    mover = board.turn
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return False
    exposed = 0
    for piece_type in (chesscore.KNIGHT, chesscore.BISHOP, chesscore.ROOK, chesscore.QUEEN):
        for square in after.pieces(piece_type, mover):
            exposed = max(exposed, exchange_gain(after, square))
    return exposed - captured_value(board, move) >= SACRIFICE_PAWNS
