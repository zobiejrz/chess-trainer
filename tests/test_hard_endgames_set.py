"""The bundled Hard Endgames Set (SPEC §4.2, §10.5), read the way the app reads it."""

from importlib import resources

import pytest

from chess_trainer import chesscore
from chess_trainer.setbuild.curate import alternative_mate
from chess_trainer.setbuild.endgame_mix import family, material
from chess_trainer.setfile import PuzzleSet, lines_digest, loads

PUBLISHED_LINES = "a45acc5e1d6761d5b989b018774551b9bcfbf435380ea9a0052ccde7ebdb2191"
"""The lines digest of set fed59f48-… since its first release (§3.7): progress is keyed by it,
so a rebuild may change the header, ratings and themes, never this."""


@pytest.fixture(scope="module")
def endgame_set() -> PuzzleSet:
    data = resources.files("chess_trainer.resources") / "sets" / "hard_endgames.wpset"
    return loads(data.read_bytes())  # fully validates: every line replays legally


def test_header(endgame_set: PuzzleSet) -> None:
    assert endgame_set.name == "Hard Endgames Set"
    assert endgame_set.tiers == ("Endgames",)
    assert [s.count for s in endgame_set.sections] == [50] * 20
    assert endgame_set.metadata["license"] == "CC0-1.0"
    assert endgame_set.metadata["source"] == "https://database.lichess.org/#puzzles"


def test_lines_are_the_published_ones(endgame_set: PuzzleSet) -> None:
    assert str(endgame_set.set_id) == "fed59f48-70a0-40cc-8d1c-03ee2f2b17a8"
    assert lines_digest(endgame_set.puzzles).hex() == PUBLISHED_LINES


def test_puzzles_are_hard_endgames(endgame_set: PuzzleSet) -> None:
    ratings = [p.rating for p in endgame_set.puzzles]
    assert all(r is not None and 2400 <= r < 2800 for r in ratings)
    assert ratings == sorted(ratings, key=lambda r: r or 0)
    for puzzle in endgame_set.puzzles:
        assert "endgame" in puzzle.themes
        assert len(puzzle.solution) <= 9
        assert family(*material(puzzle.puzzle_board())) is not None


def test_family_quotas(endgame_set: PuzzleSet) -> None:
    counts: dict[str, int] = {}
    for puzzle in endgame_set.puzzles:
        fam = family(*material(puzzle.puzzle_board()))
        assert fam is not None
        counts[fam] = counts.get(fam, 0) + 1
    assert counts == {
        "rook": 150,
        "pawn": 120,
        "bishop": 70,
        "knight": 70,
        "queen": 70,
        "rook + same minor": 70,
        "rook v minor": 120,
        "extra piece / exchange": 100,
        "knight v bishop": 80,
        "queen v other pieces": 80,
        "rook + minor, B v N": 70,
    }


def test_strict_solving_is_fair(endgame_set: PuzzleSet) -> None:
    assert [i for i, p in enumerate(endgame_set.puzzles) if alternative_mate(p)] == []


def test_positions_are_unique(endgame_set: PuzzleSet) -> None:
    boards = [puzzle.puzzle_board() for puzzle in endgame_set.puzzles]
    assert len({chesscore.Board.epd(board) for board in boards}) == len(boards)
