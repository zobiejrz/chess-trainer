"""Missed tactics, step 3: the engine's solution line for one candidate. SPEC.md §13.16.

The user's moves must be unique (the second-best move clearly worse), because solving accepts
only the encoded line (§7); the opponent's replies are the engine's best. The line stops once
the tactic has paid off — checkmate, material won that survives the immediate recaptures, a
winning advantage kept to the end of the forced moves, or (defending) a lost position held —
and always ends on a user move. Searches are to a fixed depth (and at most a fixed node count)
on a one-thread engine with a fixed hash size, after `ucinewgame`, so the same cache and engine
give the same puzzles.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

import chess
import chess.engine

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_from_native, move_to_native
from chess_trainer.player_eval.cache.analysis_store import MATE_SCORE_CP
from chess_trainer.player_eval.http import FetchCancelled
from chess_trainer.player_eval.live_eval import MATE_THRESHOLD
from chess_trainer.player_eval.missed_tactics.candidates import Candidate
from chess_trainer.player_eval.move_review import (
    LOSING_BELOW,
    PIECE_VALUES,
    WINNING_ABOVE,
    exchange_gain,
)
from chess_trainer.player_eval.stats.move_quality import centipawns_to_win_percent
from chess_trainer.setfile import Puzzle, normalize_board

SHALLOW_DEPTH = 8
"""The first, cheap uniqueness check of the first move (capped at the report's depth); only
the candidates that pass it are searched to the full depth."""
SHALLOW_UNIQUE_GAP = 15.0
"""The win% gap the shallow check asks for: looser than `UNIQUE_WIN_GAP`, since a shot can
look less forcing at a low depth; the full-depth check decides."""
UNIQUE_WIN_GAP = 25.0
"""A user move is unique if the second-best move's win% is at least this much lower..."""
MATE_SLOWER_BY = 1
"""...or, when the best move mates, the second-best mates at least this many moves later (or
not at all)."""
MAX_USER_MOVES = 6
"""A line not resolved after this many user moves is dropped."""
MATERIAL_GAIN = 2
"""Pawns of material the user must have won since before the setup move, net of the
opponent's best immediate recaptures, for the line to stop on material."""
ADVANTAGE_WIN = WINNING_ABOVE
"""When the forced moves end (the user's next move is not unique, or `MAX_USER_MOVES` are
played) with the user's win% still above this, the line is kept, ending on the last forced
user move."""
HASH_MB = 16
"""Each engine's hash table (MB), the same for every run."""
MAX_NODES = 20_000_000
"""Each search also stops after this many nodes (about 20 s on one thread), which bounds the
rare search that takes minutes at a deep report depth; deterministic on one thread."""


class PuzzleKind(StrEnum):
    """How a line resolved."""

    MATE = "mate"
    MATERIAL = "material"
    ADVANTAGE = "advantage"
    DEFENCE = "defence"


class PuzzleEngine(Protocol):
    """What line extraction needs of `chess.engine.SimpleEngine` (tests use a stub). `game`
    changes per candidate, which makes python-chess send `ucinewgame`. It takes python-chess
    boards until card 10 (`Searcher.search` converts, native DESIGN §9.3 B13)."""

    def configure(self, options: Mapping[str, Any]) -> None: ...

    def analyse(
        self,
        board: chess.Board,
        limit: chess.engine.Limit,
        *,
        multipv: int,
        game: object = None,
    ) -> Any: ...

    def quit(self) -> None: ...


@dataclass(frozen=True, slots=True)
class SearchLine:
    move: chesscore.Move
    score: int
    """For the side to move: centipawns, a mate in n as `MATE_SCORE_CP - n`, being mated in n
    as `-(MATE_SCORE_CP - n)`."""


@dataclass(frozen=True, slots=True)
class ExtractedPuzzle:
    candidate: Candidate
    puzzle: Puzzle
    kind: PuzzleKind


class Searcher:
    """One engine's searches for one candidate: fixed depth, a fresh game, cancellation
    checked before each search."""

    def __init__(
        self, engine: PuzzleEngine, depth: int, cancel: threading.Event | None = None
    ) -> None:
        self.engine = engine
        self.depth = depth
        self.cancel = cancel
        self.game: object = object()
        self.searches = 0

    def new_game(self) -> None:
        self.game = object()

    def search(
        self, board: chesscore.Board, multipv: int, depth: int | None = None
    ) -> list[SearchLine]:
        """`board` with its move stack (the engine sees the moves that led to it)."""
        if self.cancel is not None and self.cancel.is_set():
            raise FetchCancelled
        self.searches += 1
        limit = chess.engine.Limit(depth=depth or self.depth, nodes=MAX_NODES)
        position = board_from_native(board)  # bridge: removed by card 10
        result = self.engine.analyse(position, limit, multipv=multipv, game=self.game)
        infos = [result] if isinstance(result, Mapping) else list(result)
        lines = []
        for info in infos:
            pv = info.get("pv")
            score = info.get("score")
            if pv and score is not None:
                move = move_to_native(pv[0])  # bridge: removed by card 10
                lines.append(SearchLine(move, int(score.relative.score(mate_score=MATE_SCORE_CP))))
        if not lines:
            raise chess.engine.EngineError(f"no move for {board.fen()}")
        return lines


def mate_moves(score: int) -> int | None:
    """Moves to mate for the side to move if `score` says it mates, else `None`."""
    return MATE_SCORE_CP - score if score >= MATE_THRESHOLD else None


def win_percent(score: int) -> float:
    return centipawns_to_win_percent(score)


def is_unique(lines: Sequence[SearchLine], gap: float | None = None) -> bool:
    """Whether the best move is clearly better than the second (a single legal move is): by
    `gap` win% points (default `UNIQUE_WIN_GAP`), or a mate `MATE_SLOWER_BY` moves faster."""
    if len(lines) < 2:
        return True
    best, second = lines[0].score, lines[1].score
    mate = mate_moves(best)
    if mate is not None:
        other = mate_moves(second)
        return other is None or other >= mate + MATE_SLOWER_BY
    return win_percent(best) - win_percent(second) >= (UNIQUE_WIN_GAP if gap is None else gap)


def material(board: chesscore.Board, color: chesscore.Color) -> int:
    """`color`'s material minus the opponent's, in pawns."""
    return sum(
        value * (len(board.pieces(piece, color)) - len(board.pieces(piece, not color)))
        for piece, value in PIECE_VALUES.items()
    )


def net_gain(start: chesscore.Board, board: chesscore.Board, color: chesscore.Color) -> int:
    """What `color` has won since `start` (in pawns), less the most the opponent (to move in
    `board`) can take back at once by exchanging on one of `color`'s pieces. From before the
    setup move, so taking back what the setup move took wins nothing."""
    gained = material(board, color) - material(start, color)
    exposed = max(
        (
            exchange_gain(board, square)
            for piece in PIECE_VALUES
            if piece != chesscore.KING
            for square in board.pieces(piece, color)
        ),
        default=0,
    )
    return gained - exposed


def is_drawn(board: chesscore.Board) -> bool:
    return board.is_stalemate() or board.is_insufficient_material() or board.is_repetition(3)


def is_plain_recapture(candidate: Candidate, line: Sequence[chesscore.Move]) -> bool:
    """A one-move line that takes back on the square where the setup move just captured —
    unless the move played took back there too (with another piece): then which piece takes
    back is the point."""
    if len(line) != 1 or not candidate.position.is_capture(candidate.setup_move):
        return False
    square = candidate.setup_move.to_square
    return line[0].to_square == square and candidate.played.to_square != square


def extract_puzzle(searcher: Searcher, candidate: Candidate) -> ExtractedPuzzle | None:
    """The candidate's puzzle, or `None` when it makes no fair puzzle: the first move is the
    only legal one or not unique, the forced moves end (a later user move not unique, or
    `MAX_USER_MOVES` played) before the tactic paid off and without the advantage kept, or the
    whole line is one plain recapture. Raises `FetchCancelled` if `searcher.cancel` is set."""
    searcher.new_game()
    start = candidate.puzzle_board()
    color = start.turn
    if start.legal_moves.count() < 2:
        return None
    shallow = min(SHALLOW_DEPTH, searcher.depth)
    if shallow < searcher.depth and not is_unique(
        searcher.search(start, 2, shallow), SHALLOW_UNIQUE_GAP
    ):
        return None
    first = searcher.search(start, 2)
    if len(first) < 2 or not is_unique(first):
        return None
    mate = mate_moves(first[0].score)
    mating = mate is not None and mate <= MAX_USER_MOVES
    defending = (
        win_percent(first[0].score) >= LOSING_BELOW
        and not mating
        and win_percent(first[1].score) < LOSING_BELOW
        and win_percent(first[0].score) <= 100 - LOSING_BELOW
    )

    board = start.copy()
    line: list[chesscore.Move] = []
    lines = first
    kind: PuzzleKind | None = None
    for user_move in range(MAX_USER_MOVES):
        if user_move > 0:
            lines = searcher.search(board, 2)
            if not is_unique(lines):
                # the forced part is over: a defence that holds, or an advantage kept, ends
                # on the last user move
                held = win_percent(lines[0].score)
                if defending and held >= LOSING_BELOW:
                    kind = PuzzleKind.DEFENCE
                    line.pop()
                elif not defending and held > ADVANTAGE_WIN:
                    kind = PuzzleKind.ADVANTAGE
                    line.pop()
                break
        move = lines[0].move
        board.push(move)
        line.append(move)
        if board.is_checkmate():
            kind = PuzzleKind.MATE
            break
        if board.is_game_over() or is_drawn(board):
            kind = PuzzleKind.DEFENCE if defending else None
            break
        if not mating and net_gain(candidate.position, board, color) >= MATERIAL_GAIN:
            kind = PuzzleKind.MATERIAL
            break
        reply = searcher.search(board, 1)[0].move
        board.push(reply)
        line.append(reply)
        if defending and is_drawn(board):  # e.g. stalemate after a forced capture
            kind = PuzzleKind.DEFENCE
            line.pop()
            break
        if board.is_game_over():
            break
    else:
        # `MAX_USER_MOVES` forced moves without a payoff: kept if the advantage held
        if not defending and win_percent(lines[0].score) > ADVANTAGE_WIN:
            kind = PuzzleKind.ADVANTAGE
            line.pop()
    if kind is None or (kind is not PuzzleKind.MATE and is_plain_recapture(candidate, line)):
        return None
    puzzle = Puzzle(normalize_board(candidate.position), candidate.setup_move, tuple(line))
    return ExtractedPuzzle(candidate, puzzle, kind)
