import platform
import uuid
from pathlib import Path

import chess

from chess_trainer.about import (
    ENGINES,
    LIBRARIES,
    UNKNOWN_LICENSE,
    asset_credits,
    external_credits,
    library_credits,
)
from chess_trainer.endgames import pool as endgame_pool
from chess_trainer.openings import read_bundled_openings
from chess_trainer.pieceset import bundled_piece_set
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, loads, normalize_board
from chess_trainer.storage.library import read_bundled_sets


def test_asset_credits_come_from_the_assets_metadata() -> None:
    default, endgames = (loads(data) for data in read_bundled_sets())
    credits = asset_credits([default, endgames], [bundled_piece_set()])
    puzzles, hard, pieces, sounds, chime, icon, eco = credits
    assert puzzles.name == f"Puzzles: {default.name}"
    assert puzzles.detail == f"{len(default.puzzles):,} puzzles"
    assert hard.name == "Puzzles: Hard Endgames Set" and hard.detail == "1,000 puzzles"
    for credit in (puzzles, hard):
        assert credit.license == "CC0-1.0"
        assert credit.sources == ("https://database.lichess.org/#puzzles",)
    assert pieces.name == "Pieces: Cburnett" and pieces.detail == "Bundled piece set"
    assert pieces.license.startswith("BSD-3-Clause")
    assert sounds.license == "CC0-1.0" and sounds.author is not None and len(sounds.sources) == 2
    assert chime.name == "Daily-goal chime" and chime.license == "CC0-1.0"
    assert icon.license == "CC0-1.0"
    assert eco.name == "Opening names" and eco.license == "CC0-1.0" and len(eco.sources) == 1


def test_bundled_openings_are_credited_from_their_metadata() -> None:
    default = loads(read_bundled_sets()[0])
    openings = [loads(data) for data in read_bundled_openings()]
    puzzles, *credited, pieces = asset_credits([default], [bundled_piece_set()], openings)[:5]
    assert [credit.name for credit in credited] == [
        "Opening: Alien Gambit",
        "Opening: Counter Damiano Defense",
        "Opening: Halloween Gambit",
    ]
    for credit, opening in zip(credited, openings, strict=True):
        assert credit.detail == f"{len(opening.puzzles)} lines"
        assert credit.license == "CC0-1.0" and credit.author is None and credit.sources == ()
    assert puzzles.name.startswith("Puzzles: ") and pieces.name.startswith("Pieces: ")


SMALL_POOL = Path(__file__).resolve().parent / "data" / "endgame_pool" / "small.wpend"


def test_the_endgame_pool_is_credited_from_its_metadata() -> None:
    pool = endgame_pool.read_pool(SMALL_POOL)
    default = loads(read_bundled_sets()[0])
    puzzles, credit, pieces = asset_credits([default], [bundled_piece_set()], pool=pool)[:3]
    assert credit.name == "Rated endgame positions"
    assert credit.detail == f"{len(pool):,} positions from Lichess games"
    assert credit.license == pool.metadata["license"] == "CC0-1.0"
    # the metadata's source is a citation; its URL is what the dialog links
    assert "https://database.lichess.org/" in pool.metadata["source"]
    assert credit.sources == ("https://database.lichess.org/",)
    assert puzzles.name.startswith("Puzzles: ") and pieces.name.startswith("Pieces: ")


def _pool(metadata: dict[str, str]) -> endgame_pool.Pool:
    data = endgame_pool.dumps(metadata, [], band_floor=600, band_width=100, band_count=1)
    return endgame_pool.loads(data)


def test_a_pool_without_licence_or_url_metadata() -> None:
    [bare] = asset_credits([], [], pool=_pool({}))[:1]
    assert bare.license == UNKNOWN_LICENSE and bare.sources == ()
    assert bare.detail == "0 positions from Lichess games"
    [cited] = asset_credits([], [], pool=_pool({"source": "a citation"}))[:1]
    assert cited.sources == ("a citation",)


def test_external_credits_name_the_engines_and_the_tablebases() -> None:
    stockfish, maia, syzygy = external_credits()
    assert [stockfish.name, maia.name] == [engine.name for engine in ENGINES]
    assert stockfish.name == "Stockfish" and stockfish.license == "GPL-3.0-or-later"
    assert maia.name == "Maia-3" and maia.license == "AGPL-3.0-only"
    assert maia.sources == ("https://github.com/CSSLab/maia3",)
    assert syzygy.name == "Syzygy tablebases" and syzygy.license == UNKNOWN_LICENSE
    assert syzygy.sources == ("https://tablebase.lichess.ovh",)
    assert all(credit.detail and credit.author for credit in (stockfish, maia, syzygy))


def test_set_without_licence_metadata() -> None:
    puzzle = Puzzle(
        normalize_board(chess.Board()), chess.Move.from_uci("e2e4"), (chess.Move.from_uci("e7e5"),)
    )
    pset = PuzzleSet(uuid.uuid4(), "Bare", ("All",), (Section("All", 0, 1),), (puzzle,))
    [puzzles, _sounds, _chime, _icon, _eco] = asset_credits([pset], [])
    assert puzzles.license == UNKNOWN_LICENSE
    assert puzzles.author is None and puzzles.sources == ()


def test_library_credits_have_versions_and_licences() -> None:
    credits = library_credits()
    assert [c.name for c in credits] == [lib.name for lib in LIBRARIES]
    python, *rest = credits
    assert python.detail == platform.python_version()
    chess_credit = next(c for c in credits if c.name == "python-chess")
    assert chess_credit.detail == chess.__version__
    assert chess_credit.license == "GPL-3.0-or-later"
    assert all(c.license and c.sources for c in rest)
