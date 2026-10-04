"""The bundled default set (SPEC §4.2, §10.4), read the way the app reads it."""

from importlib import resources

import pytest

from chess_puzzle_trainer.setbuild.curate import alternative_mate
from chess_puzzle_trainer.setfile import PuzzleSet, loads


@pytest.fixture(scope="module")
def default_set() -> PuzzleSet:
    data = (
        resources.files("chess_puzzle_trainer.resources") / "sets" / "default.wpset"
    ).read_bytes()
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


def test_strict_solving_is_fair(default_set: PuzzleSet) -> None:
    assert [i for i, p in enumerate(default_set.puzzles) if alternative_mate(p)] == []
