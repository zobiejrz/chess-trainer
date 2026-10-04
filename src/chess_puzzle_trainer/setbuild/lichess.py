"""Import rows of the Lichess puzzle database CSV. See SPEC.md §10.1."""

from __future__ import annotations

import csv
import itertools
from collections.abc import Iterator, Sequence
from typing import TextIO

import chess

from chess_puzzle_trainer.setbuild.source import (
    ConversionError,
    ImportResult,
    SourcePuzzle,
    checked,
)
from chess_puzzle_trainer.setfile import Puzzle, normalize_board

# Column order of https://database.lichess.org/#puzzles, used when the file has no header.
LICHESS_COLUMNS = (
    "PuzzleId",
    "FEN",
    "Moves",
    "Rating",
    "RatingDeviation",
    "Popularity",
    "NbPlays",
    "Themes",
    "GameUrl",
    "OpeningTags",
)


def puzzle_from_lichess(fen: str, moves: str, ref: str) -> Puzzle:
    """Build a puzzle from a Lichess `FEN` (pre-setup) and `Moves` (setup move, solution)."""
    try:
        board = chess.Board(fen)
    except ValueError as exc:
        raise ConversionError(ref, f"bad FEN {fen!r}: {exc}") from None
    position = normalize_board(board)
    ucis = moves.split()
    if len(ucis) < 2:
        raise ConversionError(ref, f"need a setup move and a solution: {moves!r}")
    line = []
    for uci in ucis:
        try:
            move = board.parse_uci(uci)
        except ValueError as exc:
            raise ConversionError(ref, f"bad move {uci!r} in {board.fen()}: {exc}") from None
        board.push(move)
        line.append(move)
    return checked(Puzzle(position, line[0], tuple(line[1:])), ref)


def split_header(rows: Iterator[list[str]]) -> tuple[dict[str, int], Iterator[list[str]]]:
    """Column indices and data rows; without a header row, the DB's column order is assumed.

    The column map is empty if there are no rows at all.
    """
    first = next(rows, None)
    if first is None:
        return {}, rows
    if "FEN" in first and "Moves" in first:
        header: Sequence[str] = first
    else:
        header, rows = LICHESS_COLUMNS, itertools.chain([first], rows)
    return {name: i for i, name in enumerate(header)}, rows


def read_lichess_csv(stream: TextIO, source: str, group: str) -> Iterator[ImportResult]:
    """Yield one result per data row, in file order. A header row is optional."""
    reader = csv.reader(stream)
    column, rows = split_header(reader)
    if not column:
        return
    fen_col, moves_col = column["FEN"], column["Moves"]
    id_col, rating_col = column.get("PuzzleId"), column.get("Rating")

    for row in rows:
        if not row:
            continue
        ref = f"{source}:{reader.line_num}"
        if id_col is not None and id_col < len(row):
            ref += f" ({row[id_col]})"
        try:
            if max(fen_col, moves_col) >= len(row):
                raise ConversionError(ref, "missing FEN or Moves column")
            rating = None
            if rating_col is not None and rating_col < len(row) and row[rating_col]:
                try:
                    rating = int(row[rating_col])
                except ValueError:
                    raise ConversionError(ref, f"bad rating {row[rating_col]!r}") from None
            puzzle = puzzle_from_lichess(row[fen_col], row[moves_col], ref)
        except ConversionError as exc:
            yield exc
            continue
        yield SourcePuzzle(puzzle, ref, group, rating)
