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

COUNTER_DAMIANO = uuid.UUID("9d540e09-ae3c-4202-b349-f07e77f67b30")
PUBLISHED_LINES = {
    COUNTER_DAMIANO: (27, "1e38139f5959259d882f1497dbfabf08b1146b45e7ed386e07e62b941e428098"),
}
"""Line count and lines digest of each bundled opening when it was first bundled (§3.7):
progress is keyed by them, so a rebuild may append lines, never change these."""


def test_bundled_openings_are_valid_openings_with_a_licence() -> None:
    sets = [loads(data) for data in read_bundled_openings()]  # fully validates every line
    assert [pset.set_id for pset in sets] == [COUNTER_DAMIANO]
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
    [bundled] = scan.openings
    assert bundled.set_id == COUNTER_DAMIANO and bundled.name == "Counter Damiano Defense"
    assert bundled.bundled and bundled.entry.path is None
    assert store.known_set(COUNTER_DAMIANO) is not None


def test_a_user_file_with_a_bundled_id_is_a_duplicate(tmp_path: Path, store: EventStore) -> None:
    folder = tmp_path / "openings"
    folder.mkdir()
    (folder / "copy.wpset").write_bytes(read_bundled_openings()[0])
    scan = OpeningLibrary(folder, store).scan()
    assert [o.bundled for o in scan.openings] == [True]
    [problem] = scan.problems
    assert problem.kind is ProblemKind.DUPLICATE and "bundled set" in problem.message


def test_a_broken_bundled_opening_is_a_broken_install(tmp_path: Path, store: EventStore) -> None:
    pset = loads(read_bundled_openings()[0])
    not_an_opening = dumps(dataclasses.replace(pset, metadata={}))
    library = OpeningLibrary(tmp_path, store, bundled=lambda: (not_an_opening,))
    with pytest.raises(SetFileError, match="not an opening"):
        library.scan()
