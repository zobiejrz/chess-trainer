import io

import pytest

from chess_trainer import chesscore
from chess_trainer.setbuild.lichess import puzzle_from_lichess, read_lichess_csv
from chess_trainer.setbuild.source import ConversionError, ImportResult, SourcePuzzle

HEADER = (
    "PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,"
    "OpeningTags,DailyDate"
)
# Self-made rows in the Lichess DB format: FEN is the pre-setup position, Moves starts
# with the opponent's setup move.
ROWS = [
    "t0001,4k3/8/8/8/8/8/8/4K2R b K - 0 1,e8d8 e1g1 d8e8 f1f8,1200,75,90,100,castling,,,",
    "t0002,r3k3/8/8/8/8/8/8/4K3 w q - 3 40,e1d1 e8c8,1650,75,90,100,short mate castling,,,",
    "t0003,4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1,d7d5 e5d6,1900,75,90,100,enPassant,,,",
    "t0004,4k3/8/8/8/5p2/8/4P3/4K3 w - - 0 1,e2e4 f4e3,2300,75,90,100,enPassant,,,",
    "t0005,8/8/8/8/k6K/8/1p6/2N5 w - - 0 1,h4h5 b2c1r,2600,75,90,100,promotion,,,",
]


def _results(text: str) -> list[ImportResult]:
    return list(read_lichess_csv(io.StringIO(text), "p.csv", "p"))


def test_reads_rows_with_header() -> None:
    results = _results("\n".join([HEADER, *ROWS]) + "\n")
    assert all(isinstance(r, SourcePuzzle) for r in results)
    items = [r for r in results if isinstance(r, SourcePuzzle)]
    assert [item.puzzle.rating for item in items] == [1200, 1650, 1900, 2300, 2600]
    assert items[0].puzzle.themes == ("castling",)
    assert items[1].puzzle.themes == ("castling", "mate", "short")  # sorted
    assert items[0].ref == "p.csv:2 (t0001)"
    assert items[0].group == "p"
    first = items[0].puzzle
    assert first.setup_move == chesscore.Move.from_uci("e8d8")
    assert [m.uci() for m in first.solution] == ["e1g1", "d8e8", "f1f8"]
    assert first.user_side == chesscore.WHITE
    assert items[1].puzzle.user_side == chesscore.BLACK
    assert items[4].puzzle.solution[0].promotion == chesscore.ROOK


def test_reads_rows_without_header() -> None:
    results = _results("\n".join(ROWS))
    assert len(results) == 5
    assert all(isinstance(r, SourcePuzzle) for r in results)
    assert results[0].ref == "p.csv:1 (t0001)"


def test_normalizes_clocks() -> None:
    result = _results(ROWS[1])[0]
    assert isinstance(result, SourcePuzzle)
    assert result.puzzle.position.fullmove_number == 1
    assert result.puzzle.position.halfmove_clock == 0


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("x1,not a fen,e2e4 e7e5,1500", "bad FEN"),
        (f"x2,{chesscore.STARTING_FEN},e2e4,1500", "setup move and a solution"),
        (f"x3,{chesscore.STARTING_FEN},e2e4 e7e5 g1f3,1500", "odd number"),
        (f"x4,{chesscore.STARTING_FEN},e2e4 e7e4,1500", "bad move"),
        (f"x5,{chesscore.STARTING_FEN},e2e4 zz,1500", "bad move"),
        (f"x6,{chesscore.STARTING_FEN},e2e4 e7e5,hard", "bad rating"),
        ("x7", "missing"),
    ],
)
def test_bad_rows_are_reported_and_skipped(row: str, message: str) -> None:
    results = _results("\n".join([HEADER, row, ROWS[0]]))
    error, good = results
    assert isinstance(error, ConversionError)
    assert message in error.message
    assert error.ref.startswith("p.csv:2")
    assert isinstance(good, SourcePuzzle)


def test_blank_lines_are_ignored() -> None:
    assert len(_results(f"{HEADER}\n\n{ROWS[0]}\n\n")) == 1


def test_castling_given_as_king_takes_rook() -> None:
    puzzle = puzzle_from_lichess("4k3/8/8/8/8/8/8/4K2R b K - 0 1", "e8d8 e1h1", "ref")
    assert puzzle.solution == (chesscore.Move.from_uci("e1g1"),)
