"""The bundled default set (SPEC §4.2, §10.4), read the way the app reads it."""

from importlib import resources

import pytest

from chess_trainer.setbuild.curate import alternative_mate
from chess_trainer.setfile import PuzzleSet, lines_digest, loads

PUBLISHED_LINES = "d3dd6dea9abc7d3551a942ec2fc5669ca334642dca83cef4cd739f9c3ee58ba2"
"""The lines digest of set b7f24997-… since its first release (§3.7): progress is keyed by it,
so a rebuild may change the header, ratings and themes, never this."""


@pytest.fixture(scope="module")
def default_set() -> PuzzleSet:
    data = (resources.files("chess_trainer.resources") / "sets" / "default.wpset").read_bytes()
    return loads(data)  # fully validates: every line replays legally


def test_tiers(default_set: PuzzleSet) -> None:
    assert default_set.tiers == ("Easy", "Intermediate", "Advanced")
    sizes = [0, 0, 0]
    for section in default_set.sections:
        sizes[section.tier_index] += section.count
    assert sizes == [222, 762, 144]
    tier_order = [section.tier_index for section in default_set.sections]
    assert tier_order == sorted(tier_order)


def test_licence_metadata(default_set: PuzzleSet) -> None:
    assert default_set.metadata["license"] == "CC0-1.0"
    assert default_set.metadata["source"] == "https://database.lichess.org/#puzzles"


def test_lines_are_the_published_ones(default_set: PuzzleSet) -> None:
    assert str(default_set.set_id) == "b7f24997-55f4-4e72-ba0c-07779105f719"
    assert lines_digest(default_set.puzzles).hex() == PUBLISHED_LINES


def test_ratings_and_themes(default_set: PuzzleSet) -> None:
    bands = {"Easy": (1200, 1600), "Intermediate": (1600, 2000), "Advanced": (2000, 2400)}
    start = 0
    for tier_index, tier in enumerate(default_set.tiers):
        count = sum(s.count for s in default_set.sections if s.tier_index == tier_index)
        ratings = [p.rating for p in default_set.puzzles[start : start + count]]
        low, high = bands[tier]
        assert all(r is not None and low <= r < high for r in ratings), tier
        assert ratings == sorted(ratings, key=lambda r: r or 0), tier  # ascending in a tier
        start += count
    assert all(puzzle.themes for puzzle in default_set.puzzles)


def test_strict_solving_is_fair(default_set: PuzzleSet) -> None:
    assert [i for i, p in enumerate(default_set.puzzles) if alternative_mate(p)] == []
