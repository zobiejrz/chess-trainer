"""A set's About: metadata rows and technical details (SPEC §8, §14.10)."""

import hashlib
import os
import uuid
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    decompress,
    dumps,
    lines_digest,
    normalize_board,
)
from chess_trainer.storage import EventStore, SetEntry, SetLibrary
from chess_trainer.storage.set_info import DEFINED_KEYS, SectionInfo, general_info, set_info

BUILT_IN_ID = uuid.UUID("de4a0175-0000-4000-8000-000000000000")
USER_ID = uuid.UUID("05e70001-0000-4000-8000-000000000001")
PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    (chesscore.Move.from_uci("e7e5"),),
)
RATED = Puzzle(PUZZLE.position, PUZZLE.setup_move, PUZZLE.solution, rating=1500)


def puzzle_set(
    set_id: uuid.UUID, metadata: dict[str, str], puzzles: tuple[Puzzle, ...] = (PUZZLE,) * 3
) -> PuzzleSet:
    return PuzzleSet(
        set_id,
        "Tactics",
        ("Easy", "Hard"),
        (Section("Warm-up", 0, 1), Section("Main", 1, len(puzzles) - 1)),
        puzzles,
        metadata,
    )


def test_general_shows_every_defined_key_and_the_other_keys(
    tmp_path: Path, store: EventStore
) -> None:
    metadata = {
        "source": "chessreps.com",
        "description": "A long description\nover two lines",
        "event": "Club night",
        "opening.side": "white",  # shown elsewhere: never a custom key
        "opening.fen": chesscore.STARTING_FEN,
        "a.key": "first",
    }
    data = dumps(puzzle_set(USER_ID, metadata))
    (tmp_path / "sets").mkdir()
    (tmp_path / "sets" / "tactics.wpset").write_bytes(data)
    entry = SetLibrary(tmp_path / "sets", store, bundled=None).scan().sets[0]

    general = set_info(entry, store.first_seen_ms).general
    assert general.name == "Tactics"
    assert [key for key, _ in general.defined] == list(DEFINED_KEYS)
    assert general.value("source") == "chessreps.com"
    assert general.value("description") == "A long description\nover two lines"
    assert general.value("author") is None and general.value("license") is None
    assert general.value("created") is None
    assert general.sections == (SectionInfo("Warm-up", "Easy", 1), SectionInfo("Main", "Hard", 2))
    assert general.custom == (("a.key", "first"), ("event", "Club night"))


def test_technical_of_a_user_file(tmp_path: Path, store: EventStore, clock: ManualClock) -> None:
    sets = tmp_path / "sets"
    sets.mkdir()
    path = sets / "tactics.wpset"
    data = dumps(puzzle_set(USER_ID, {}, (RATED, PUZZLE, PUZZLE)))
    path.write_bytes(data)
    os.utime(path, ns=(1_700_000_000_123_000_000, 1_700_000_000_123_000_000))
    library = SetLibrary(sets, store, bundled=None)
    entry = library.scan().sets[0]

    tech = set_info(entry, library.first_seen_ms).technical
    assert tech.set_id == USER_ID and not tech.bundled
    assert tech.version == "1.1"  # a rated puzzle
    assert tech.path == path and tech.size == len(data)
    assert tech.modified_ms == 1_700_000_000_123
    assert tech.first_seen_ms == clock.now().ts_ms == store.first_seen_ms(USER_ID)
    assert tech.content_digest == hashlib.sha256(decompress(data)).hexdigest()
    assert tech.lines_digest == lines_digest(entry.puzzle_set.puzzles).hex()
    assert len(tech.content_digest) == len(tech.lines_digest) == 64

    path.unlink()  # gone after the scan: the details are unknown, never an error
    tech = set_info(entry, library.first_seen_ms).technical
    assert tech.size is None and tech.modified_ms is None


def test_technical_of_a_built_in_set(tmp_path: Path, store: EventStore) -> None:
    data = dumps(puzzle_set(BUILT_IN_ID, {"license": "CC0-1.0"}))
    library = SetLibrary(tmp_path / "sets", store, bundled=lambda: (data,))
    entry = library.scan().sets[0]

    info = set_info(entry, library.first_seen_ms)
    assert info.general.value("license") == "CC0-1.0"
    tech = info.technical
    assert tech.bundled and tech.path is None
    assert tech.size == len(data) and tech.modified_ms is None
    assert tech.version == "1.0"
    assert tech.first_seen_ms is not None


def test_first_seen_of_a_set_never_loaded(store: EventStore) -> None:
    assert store.first_seen_ms(uuid.UUID(int=7)) is None


def test_themes_is_never_a_custom_key() -> None:
    """In a 1.0 file `themes` is an ordinary key (§3.3), but it is derived: left out."""
    pset = puzzle_set(USER_ID, {"themes": "fork pin", "event": "Club night"})
    general = general_info(SetEntry(pset, bytes(32), None))
    assert general.custom == (("event", "Club night"),)
