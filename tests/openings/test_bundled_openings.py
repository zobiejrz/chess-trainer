"""The bundled openings (SPEC §14.2), read the way the app reads them, and their build script."""

import dataclasses
import uuid
from pathlib import Path

import pytest

import build_default_openings as builder
from chess_trainer.openings import (
    OpeningLibrary,
    check_opening,
    read_bundled_openings,
)
from chess_trainer.setfile import (
    SetFileError,
    compress,
    dumps,
    encode_payload,
    lines_digest,
    loads,
)
from chess_trainer.storage import EventStore, ProblemKind

ALIEN_GAMBIT = uuid.UUID("08d225b7-fe06-4a13-b906-3eea690d148c")
COUNTER_DAMIANO = uuid.UUID("9d540e09-ae3c-4202-b349-f07e77f67b30")
HALLOWEEN_GAMBIT = uuid.UUID("61d0fa8e-959a-4cef-afad-e3a76177abdb")
BUNDLED = [ALIEN_GAMBIT, COUNTER_DAMIANO, HALLOWEEN_GAMBIT]
"""In file-name order, the order they are read and listed in."""
PUBLISHED_LINES = {
    ALIEN_GAMBIT: (83, "f8260f1d566d4bc9faa1ec9045fdc0e9979058cdd983ce4e1df5005ee48c0bc9"),
    COUNTER_DAMIANO: (27, "1e38139f5959259d882f1497dbfabf08b1146b45e7ed386e07e62b941e428098"),
    HALLOWEEN_GAMBIT: (32, "884612e7ffc9f29fe9d62df4c46af4c90b5c803b34d278fcdf13fb6dc82d2a71"),
}
"""Line count and lines digest of each bundled opening when it was first bundled (§3.7):
progress is keyed by them, so a rebuild may append lines, never change these."""


def test_bundled_openings_are_valid_openings_with_a_licence() -> None:
    sets = [loads(data) for data in read_bundled_openings()]  # fully validates every line
    assert [pset.set_id for pset in sets] == BUNDLED
    for pset in sets:
        check_opening(pset)
        assert pset.metadata["license"] == "CC0-1.0"


def test_lines_are_the_published_ones() -> None:
    for data in read_bundled_openings():
        pset = loads(data)
        count, digest = PUBLISHED_LINES[pset.set_id]
        assert lines_digest(pset.puzzles[:count]).hex() == digest


def test_the_build_script_reproduces_the_bundled_files() -> None:
    assert len({o.set_id for o in builder.OPENINGS}) == len(builder.OPENINGS)
    bundled = set(read_bundled_openings())
    for opening in builder.OPENINGS:
        assert compress(encode_payload(builder.build(opening))) in bundled
    assert len(builder.OPENINGS) == len(bundled)
    assert builder.main(["--check"]) == 0


def test_the_library_lists_bundled_openings_first(tmp_path: Path, store: EventStore) -> None:
    folder = tmp_path / "openings"
    scan = OpeningLibrary(folder, store).scan()
    assert folder.is_dir() and scan.problems == ()
    assert [opening.set_id for opening in scan.openings] == BUNDLED
    assert [opening.name for opening in scan.openings] == [
        "Alien Gambit",
        "Counter Damiano Defense",
        "Halloween Gambit",
    ]
    for opening in scan.openings:
        assert opening.bundled and opening.entry.path is None
        assert store.known_set(opening.set_id) is not None


def test_a_user_file_with_a_bundled_id_is_a_duplicate(tmp_path: Path, store: EventStore) -> None:
    folder = tmp_path / "openings"
    folder.mkdir()
    (folder / "copy.wpset").write_bytes(read_bundled_openings()[0])
    scan = OpeningLibrary(folder, store).scan()
    assert [o.bundled for o in scan.openings] == [True] * len(BUNDLED)
    [problem] = scan.problems
    assert problem.kind is ProblemKind.DUPLICATE and "bundled set" in problem.message


def test_a_broken_bundled_opening_is_a_broken_install(tmp_path: Path, store: EventStore) -> None:
    pset = loads(read_bundled_openings()[0])
    not_an_opening = dumps(dataclasses.replace(pset, metadata={}))
    library = OpeningLibrary(tmp_path, store, bundled=lambda: (not_an_opening,))
    with pytest.raises(SetFileError, match="not an opening"):
        library.scan()
