"""The Pure Endgames cards and what makes a position fit one (SPEC §12.17).

Pure functions over `chesscore.Board`; the Syzygy probes go through a `Probe` (the real
`chesscore.syzygy.Tablebase`, or a fake in tests). A position fits a card when it has the card's
material, the trainee is to move, the game is not over, the card's pattern (Lucena, Philidor)
holds and the tablebase result is the card's task: a win (WDL 2, so winnable inside the 50-move
rule) for win cards, a draw for draw cards. A win card's position with the defender to move is
first answered with Syzygy's best defence (`best_defence`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from chess_trainer import chesscore
from chess_trainer.chesscore.syzygy import MoveEnd, RootProbe, calc_key
from chess_trainer.setfile.position import normalize_board

Task = Literal["win", "draw"]


class Probe(Protocol):
    def probe_wdl(self, board: chesscore.Board) -> int: ...

    def probe_root(self, board: chesscore.Board) -> RootProbe: ...


def relative_rank(square: chesscore.Square, color: chesscore.Color) -> int:
    """0 … 7: the square's rank as `color` counts them (its own back rank 0)."""
    rank = chesscore.square_rank(square)
    return rank if color == chesscore.WHITE else 7 - rank


def _only(board: chesscore.Board, piece_type: chesscore.PieceType, color: chesscore.Color) -> int:
    squares = list(board.pieces(piece_type, color))
    if len(squares) != 1:
        raise ValueError(f"expected one {chesscore.piece_name(piece_type)}: {board.fen()}")
    return squares[0]


def is_lucena(board: chesscore.Board, strong: chesscore.Color) -> bool:
    """KRPvKR, `strong` the side with the pawn, to move: the pawn on its 7th rank and not a rook
    pawn, its king on the promotion square, the defending king at least two files from the
    pawn and the attacking rook on a file between them (the king is cut off)."""
    if board.turn != strong:
        return False
    pawn = _only(board, chesscore.PAWN, strong)
    pawn_file = chesscore.square_file(pawn)
    if relative_rank(pawn, strong) != 6 or pawn_file in (0, 7):
        return False
    promotion = chesscore.square(pawn_file, 7 if strong == chesscore.WHITE else 0)
    if board.king(strong) != promotion:
        return False
    defender = board.king(not strong)
    assert defender is not None
    king_file = chesscore.square_file(defender)
    if abs(king_file - pawn_file) < 2:
        return False
    rook_file = chesscore.square_file(_only(board, chesscore.ROOK, strong))
    return min(king_file, pawn_file) < rook_file < max(king_file, pawn_file)


def is_philidor(board: chesscore.Board, strong: chesscore.Color) -> bool:
    """KRPvKR, `strong` the side with the pawn, the defender to move: the classic setup, the
    pawn on its 4th or 5th rank and the defending king on the pawn's file in front of it."""
    if board.turn == strong:
        return False
    pawn = _only(board, chesscore.PAWN, strong)
    pawn_rank = relative_rank(pawn, strong)
    if pawn_rank not in (3, 4):
        return False
    defender = board.king(not strong)
    assert defender is not None
    return chesscore.square_file(defender) == chesscore.square_file(pawn) and (
        relative_rank(defender, strong) > pawn_rank
    )


def is_vancura(board: chesscore.Board, strong: chesscore.Color) -> bool:
    """KRPvKR, `strong` the side with the pawn, the defender to move: the attacker's rook pawn on
    its 5th or 6th rank with the attacker's rook ahead of it on its file, and the defending rook
    on the pawn's rank, attacking it from the side (the Vancura defence)."""
    if board.turn == strong:
        return False
    pawn = _only(board, chesscore.PAWN, strong)
    pawn_file = chesscore.square_file(pawn)
    pawn_rank = relative_rank(pawn, strong)
    if pawn_file not in (0, 7) or pawn_rank not in (4, 5):
        return False
    rook = _only(board, chesscore.ROOK, strong)
    if chesscore.square_file(rook) != pawn_file or relative_rank(rook, strong) <= pawn_rank:
        return False
    defending_rook = _only(board, chesscore.ROOK, not strong)
    return chesscore.square_rank(defending_rook) == chesscore.square_rank(pawn)


Pattern = Callable[[chesscore.Board, chesscore.Color], bool]


@dataclass(frozen=True, slots=True)
class Card:
    id: str
    material: str
    """The Syzygy material key, the stronger side first (`KRPvKR`)."""
    task: Task
    trainee_strong: bool
    """Whether the trainee plays the stronger side (the first of `material`)."""
    pattern: Pattern | None = None


CARDS: tuple[Card, ...] = (
    Card("kqk", "KQvK", "win", True),
    Card("krk", "KRvK", "win", True),
    Card("kpk_win", "KPvK", "win", True),
    Card("kpk_draw", "KPvK", "draw", False),
    Card("kqkp", "KQvKP", "win", True),
    Card("krkp", "KRvKP", "win", True),
    Card("kbbk", "KBBvK", "win", True),
    Card("kbnk", "KBNvK", "win", True),
    Card("krrk", "KRRvK", "win", True),
    Card("kqrk", "KQRvK", "win", True),
    Card("kqkr", "KQvKR", "win", True),
    Card("lucena", "KRPvKR", "win", True, is_lucena),
    Card("philidor", "KRPvKR", "draw", False, is_philidor),
    Card("vancura", "KRPvKR", "draw", False, is_vancura),
)
"""In the order of the positions file (SPEC §12.17)."""

MATERIALS = frozenset(card.material for card in CARDS)
MAX_PIECES = max(len(material) - 1 for material in MATERIALS)
"""The most pieces of any card's material (`v` is not a piece)."""


def material(board: chesscore.Board) -> tuple[str, chesscore.Color] | None:
    """The board's material as a card's key and the colour of the stronger side, or None when no
    card has this material."""
    white, _, black = calc_key(board).partition("v")
    if f"{white}v{black}" in MATERIALS:
        return f"{white}v{black}", chesscore.WHITE
    if f"{black}v{white}" in MATERIALS:
        return f"{black}v{white}", chesscore.BLACK
    return None


def best_defence(board: chesscore.Board, tb: Probe) -> chesscore.Move | None:
    """Syzygy's best reply for the side to move: the move with the best root DTZ for it (a win
    soonest, else a draw, else the loss furthest away), ties broken by the smallest UCI. None
    when there is no legal move."""

    def rank(dtz: int) -> tuple[int, int]:
        if dtz > 0:
            return (0, dtz)
        if dtz == 0:
            return (1, 0)
        return (2, dtz)  # more negative: the loss is further away

    moves = tb.probe_root(board).moves
    if not moves:
        return None
    best = min(moves, key=lambda m: (rank(m.dtz), m.move.uci()))
    return best.move


@dataclass(frozen=True, slots=True)
class Candidate:
    """A position that fits `card`. `fen` is normalised (clocks reset, SPEC §3.5); `ply` counts
    the plies from the source's start to the position before `reply`, Syzygy's defence when one
    was played (then the position is the one after it)."""

    card: str
    fen: str
    epd: str
    source: str
    ply: int
    reply: str | None
    dtz: int
    """The trainee's absolute DTZ (0 for draw cards)."""
    mate_in_one: bool
    bucket: int


def _fits(card: Card, board: chesscore.Board, strong: chesscore.Color, tb: Probe) -> bool:
    trainee = strong if card.trainee_strong else not strong
    if board.turn != trainee or board.is_game_over():
        return False
    if card.pattern is not None and not card.pattern(board, strong):
        return False
    return tb.probe_wdl(board) == (2 if card.task == "win" else 0)


def bucket(card: Card, board: chesscore.Board, dtz: int) -> int:
    """The selection bucket (SPEC §12.17): with a pawn, the pawn's rank as its owner counts
    (DTZ only counts to the next pawn move there); without, the DTZ band."""
    if "P" not in card.material:
        return sum(dtz > edge for edge in DTZ_EDGES)
    pawn = next(iter(board.pieces(chesscore.PAWN, chesscore.WHITE)), None)
    if pawn is not None:
        return relative_rank(pawn, chesscore.WHITE)
    return relative_rank(_only(board, chesscore.PAWN, chesscore.BLACK), chesscore.BLACK)


DTZ_EDGES = (4, 10, 20, 34)
"""Upper ends (plies) of the win cards' DTZ buckets; the last bucket is open."""


def classify(
    board: chesscore.Board, tb: Probe, source: str, ply: int, cards: frozenset[str] | None = None
) -> list[Candidate]:
    """The candidates `board` gives, one per card it fits (of `cards`, if given). `board` must
    not have castling rights (any position with a card's material has none)."""
    found = material(board)
    if found is None:
        return []
    key, strong = found
    out: list[Candidate] = []
    for card in CARDS:
        if card.material != key or (cards is not None and card.id not in cards):
            continue
        position = normalize_board(board)
        reply: chesscore.Move | None = None
        trainee = strong if card.trainee_strong else not strong
        if position.turn != trainee:
            if card.task != "win" or position.is_game_over():
                continue
            reply = best_defence(position, tb)
            if reply is None:
                continue
            position.push(reply)
            position = normalize_board(position)
            if material(position) != found:
                continue  # the defence captured or promoted: another ending
        if not _fits(card, position, strong, tb):
            continue
        root = tb.probe_root(position)
        dtz = abs(root.dtz) if card.task == "win" else 0
        out.append(
            Candidate(
                card=card.id,
                fen=position.fen(),
                epd=position.epd(),
                source=source,
                ply=ply,
                reply=reply.uci() if reply is not None else None,
                dtz=dtz,
                mate_in_one=any(move.end == MoveEnd.CHECKMATE for move in root.moves),
                bucket=bucket(card, position, dtz),
            )
        )
    return out
