"""Import PGN games with `FEN` headers, including Lichess study exports. See SPEC.md §10.2.

The core's bulk PGN reader reads each file (`chesscore.pgn.read_mainlines`: headers, starting
position and main line only, many games per native call).
"""

from __future__ import annotations

import enum
from collections.abc import Iterator
from typing import TextIO

from chess_trainer import chesscore
from chess_trainer.chesscore import pgn
from chess_trainer.setbuild.retro import NoSetupMoveError, synthesize_setup
from chess_trainer.setbuild.source import (
    ConversionError,
    ImportResult,
    SourcePuzzle,
    checked,
    nfc,
)
from chess_trainer.setfile import Puzzle, SetFileError, normalize_board


class SetupMode(enum.StrEnum):
    """How the game's mainline maps onto setup move + solution."""

    AUTO = "auto"
    """`Orientation` header if present, else mainline parity (even → first-move)."""
    FIRST_MOVE = "first-move"
    """The first mainline move is the opponent's setup move."""
    SYNTHESIZE = "synthesize"
    """The FEN is the position to solve; a setup move is synthesised (`retro`)."""


def _orientation(game: pgn.MainlineGame) -> chesscore.Color | None:
    value = game.headers.get("Orientation", "").strip().lower()
    return {"white": chesscore.WHITE, "black": chesscore.BLACK}.get(value)


def puzzle_from_game(
    game: pgn.MainlineGame, ref: str, mode: SetupMode = SetupMode.AUTO
) -> tuple[Puzzle, bool]:
    """Convert one game; returns the puzzle and whether its setup move is synthetic."""
    headers = game.headers
    if headers.is_chess960() or not headers.is_supported_variant():
        # The reader plays these as standard chess (its errors would be about that), where they
        # are another game: refused before their errors are looked at (native DESIGN §12.9).
        raise ConversionError(ref, "only standard chess is supported")
    if game.errors:
        raise ConversionError(ref, f"PGN error: {game.errors[0]}")
    if "FEN" not in headers:
        raise ConversionError(ref, "no FEN header")
    try:
        board = game.board()
    except ValueError as exc:
        raise ConversionError(ref, f"bad FEN or variant: {exc}") from None
    moves = list(game.moves)
    if not moves:
        raise ConversionError(ref, "no moves")

    if mode is SetupMode.AUTO:
        user = _orientation(game)
        first_move = board.turn != user if user is not None else len(moves) % 2 == 0
    else:
        first_move = mode is SetupMode.FIRST_MOVE

    if first_move:
        if len(moves) < 2:
            raise ConversionError(ref, "need a setup move and a solution")
        position, setup_move, solution = normalize_board(board), moves[0], moves[1:]
    else:
        try:
            position, setup_move = synthesize_setup(normalize_board(board))
        except (NoSetupMoveError, SetFileError) as exc:
            raise ConversionError(ref, str(exc)) from None
        solution = moves
    if len(solution) % 2 == 0:
        raise ConversionError(
            ref, f"solution has {len(solution)} plies; it must end with the solver's move"
        )
    return checked(Puzzle(position, setup_move, tuple(solution)), ref), not first_move


def read_pgn(
    stream: TextIO, source: str, group: str, mode: SetupMode = SetupMode.AUTO
) -> Iterator[ImportResult]:
    """Yield one result per game, in file order. Only the mainline is used.

    Lichess study exports group by their `StudyName` header instead of `group`.
    """
    for number, game in enumerate(pgn.read_mainlines(stream), start=1):
        ref = f"{source} game {number}"
        if chapter := game.headers.get("ChapterName"):
            ref += f" ({chapter})"
        try:
            puzzle, synthetic = puzzle_from_game(game, ref, mode)
        except ConversionError as exc:
            yield exc
            continue
        game_group = nfc(game.headers.get("StudyName") or group)
        yield SourcePuzzle(puzzle, ref, game_group, synthetic_setup=synthetic)
