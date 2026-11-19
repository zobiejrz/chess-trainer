import shutil
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    SetFileError,
    codec,
    decode_payload,
    dumps,
    normalize_board,
)
from chess_trainer.storage import (
    DigestMismatchError,
    DuplicateSetError,
    EventStore,
    ProblemKind,
    ProtectedSetError,
    SetLibrary,
    SetLibraryError,
    SetNameError,
    SetNameProblem,
    queries,
    set_file_name,
)
from chess_trainer.storage.library import MAX_SET_NAME_LENGTH

DEFAULT_ID = uuid.UUID("de4a0175-0000-4000-8000-000000000000")
USER_ID = uuid.UUID("05e70001-0000-4000-8000-000000000001")
OTHER_ID = uuid.UUID("05e70002-0000-4000-8000-000000000002")

PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    (chesscore.Move.from_uci("e7e5"),),
)


OTHER_PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("d2d4"),
    (chesscore.Move.from_uci("d7d5"),),
)


def wpset(set_id: uuid.UUID, name: str = "Set", count: int = 2, puzzle: Puzzle = PUZZLE) -> bytes:
    return dumps(PuzzleSet(set_id, name, ("All",), (Section("All", 0, count),), (puzzle,) * count))


@pytest.fixture
def sets_dir(tmp_path: Path) -> Path:
    return tmp_path / "data" / "sets"


@pytest.fixture
def library(sets_dir: Path, store: EventStore) -> SetLibrary:
    return SetLibrary(sets_dir, store, bundled=lambda: (wpset(DEFAULT_ID, "Default", 3),))


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TrashSpy:
    """Stands in for `QFile.moveToTrash`."""

    def __init__(self, bin_dir: Path) -> None:
        self.bin_dir = bin_dir
        self.trashed: list[Path] = []

    def __call__(self, path: Path) -> None:
        self.bin_dir.mkdir(exist_ok=True)
        shutil.move(path, self.bin_dir / path.name)
        self.trashed.append(path)


# --- scanning ------------------------------------------------------------------------------


def test_default_set_only(library: SetLibrary, sets_dir: Path, store: EventStore) -> None:
    scan = library.scan()
    assert sets_dir.is_dir()  # created on demand
    assert [e.set_id for e in scan.sets] == [DEFAULT_ID]
    assert scan.default.bundled and scan.default.path is None
    assert scan.default.name == "Default"
    assert scan.problems == ()
    known = store.known_set(DEFAULT_ID)
    assert known is not None
    assert (known.name, known.puzzle_count, known.digest) == ("Default", 3, scan.default.digest)


def test_real_bundled_sets(sets_dir: Path, store: EventStore) -> None:
    scan = SetLibrary(sets_dir, store).scan()
    default, endgames = scan.sets
    assert scan.default is default and default.bundled and endgames.bundled
    assert len(default.puzzle_set.puzzles) == 1128
    assert store.require_set(default.set_id).puzzle_count == 1128
    assert (endgames.name, len(endgames.puzzle_set.puzzles)) == ("Hard Endgames Set", 1000)
    assert store.require_set(endgames.set_id).puzzle_count == 1000


def test_user_sets(library: SetLibrary, sets_dir: Path, store: EventStore) -> None:
    write(sets_dir / "b.wpset", wpset(USER_ID, "Bee"))
    write(sets_dir / "A.WPSET", wpset(OTHER_ID, "Ay", 5))  # extension case doesn't matter
    write(sets_dir / "notes.txt", b"ignored")
    write(sets_dir / ".hidden.wpset", b"ignored too")
    (sets_dir / "folder.wpset").mkdir()
    scan = library.scan()
    assert [(e.name, e.path) for e in scan.sets] == [
        ("Default", None),
        ("Ay", sets_dir / "A.WPSET"),
        ("Bee", sets_dir / "b.wpset"),
    ]
    assert scan.problems == ()
    assert scan.get(OTHER_ID) is scan.sets[1]
    assert scan.get(uuid.uuid4()) is None
    assert store.require_set(OTHER_ID).puzzle_count == 5


def test_invalid_files_are_listed(library: SetLibrary, sets_dir: Path) -> None:
    write(sets_dir / "broken.wpset", b"not zstd")
    write(sets_dir / "good.wpset", wpset(USER_ID))
    scan = library.scan()
    assert [e.set_id for e in scan.sets] == [DEFAULT_ID, USER_ID]
    (problem,) = scan.problems
    assert (problem.path, problem.kind, problem.set_id) == (
        sets_dir / "broken.wpset",
        ProblemKind.INVALID,
        None,
    )
    assert "zstd" in problem.message


def test_bundled_set_wins_id_collision(library: SetLibrary, sets_dir: Path) -> None:
    write(sets_dir / "copy.wpset", wpset(DEFAULT_ID, "Default", 3))
    scan = library.scan()
    assert [e.path for e in scan.sets] == [None]
    (problem,) = scan.problems
    assert problem.kind is ProblemKind.DUPLICATE
    assert problem.set_id == DEFAULT_ID
    assert "bundled set" in problem.message


def test_first_file_name_wins_id_collision(library: SetLibrary, sets_dir: Path) -> None:
    write(sets_dir / "b.wpset", wpset(USER_ID))
    write(sets_dir / "a.wpset", wpset(USER_ID))
    scan = library.scan()
    assert [e.path for e in scan.sets] == [None, sets_dir / "a.wpset"]
    (problem,) = scan.problems
    assert (problem.path, problem.kind) == (sets_dir / "b.wpset", ProblemKind.DUPLICATE)
    assert "a.wpset" in problem.message


def test_changed_lines_are_refused(library: SetLibrary, sets_dir: Path) -> None:
    write(sets_dir / "set.wpset", wpset(USER_ID, "Original"))
    library.scan()
    write(sets_dir / "set.wpset", wpset(USER_ID, "Original", puzzle=OTHER_PUZZLE))
    scan = library.scan()
    assert [e.set_id for e in scan.sets] == [DEFAULT_ID]
    (problem,) = scan.problems
    assert (problem.kind, problem.set_id) == (ProblemKind.CHANGED, USER_ID)


def test_a_new_header_over_the_same_lines_is_the_same_set(
    library: SetLibrary, sets_dir: Path, store: EventStore
) -> None:
    """§3.7: a rebuilt file that only renames the set keeps its id and its history."""
    write(sets_dir / "set.wpset", wpset(USER_ID, "Original"))
    library.scan()
    first = store.known_set(USER_ID)
    write(sets_dir / "set.wpset", wpset(USER_ID, "Renamed"))
    scan = library.scan()
    assert scan.problems == ()
    entry = scan.get(USER_ID)
    assert entry is not None and entry.name == "Renamed"
    known = store.known_set(USER_ID)
    assert first is not None and known is not None
    assert (known.name, known.first_seen_ms) == ("Renamed", first.first_seen_ms)
    assert known.digest == entry.digest != first.digest
    assert known.lines_digest == first.lines_digest is not None


def test_appended_lines_need_allow_append(
    sets_dir: Path, store: EventStore, tmp_path: Path
) -> None:
    """Only the openings library lets a set grow under its id (§3.7, §14.2)."""
    write(sets_dir / "set.wpset", wpset(USER_ID, count=2))
    SetLibrary(sets_dir, store, bundled=None).scan()
    write(sets_dir / "set.wpset", wpset(USER_ID, count=3))
    (problem,) = SetLibrary(sets_dir, store, bundled=None).scan().problems
    assert problem.kind is ProblemKind.CHANGED
    scan = SetLibrary(sets_dir, store, bundled=None, allow_append=True).scan()
    assert scan.problems == () and len(scan.sets[0].puzzle_set.puzzles) == 3
    known = store.known_set(USER_ID)
    assert known is not None and known.puzzle_count == 3
    write(sets_dir / "set.wpset", wpset(USER_ID, count=2))  # the older version: refused
    (problem,) = SetLibrary(sets_dir, store, bundled=None, allow_append=True).scan().problems
    assert problem.kind is ProblemKind.CHANGED


def test_changed_file_does_not_win_collision(
    library: SetLibrary, sets_dir: Path, store: EventStore
) -> None:
    original = wpset(USER_ID, "Original")
    write(sets_dir / "z.wpset", original)
    library.scan()
    write(sets_dir / "a.wpset", wpset(USER_ID, "Edited", puzzle=OTHER_PUZZLE))
    scan = library.scan()
    assert [e.path for e in scan.sets] == [None, sets_dir / "z.wpset"]
    assert [(p.path.name, p.kind) for p in scan.problems] == [("a.wpset", ProblemKind.CHANGED)]


def test_changed_bundled_set_is_an_error(sets_dir: Path, store: EventStore) -> None:
    SetLibrary(sets_dir, store, bundled=lambda: (wpset(DEFAULT_ID, "Default"),)).scan()
    library = SetLibrary(
        sets_dir, store, bundled=lambda: (wpset(DEFAULT_ID, "Default", puzzle=OTHER_PUZZLE),)
    )
    with pytest.raises(DigestMismatchError):
        library.scan()


def test_rescan_sees_changes(library: SetLibrary, sets_dir: Path) -> None:
    path = write(sets_dir / "set.wpset", wpset(USER_ID))
    assert len(library.scan().sets) == 2
    write(path, b"garbage")
    scan = library.scan()
    assert len(scan.sets) == 1
    assert scan.problems[0].kind is ProblemKind.INVALID
    path.unlink()
    assert library.scan().problems == ()
    write(path, wpset(USER_ID))
    assert len(library.scan().sets) == 2


# --- add -----------------------------------------------------------------------------------


def test_add(library: SetLibrary, sets_dir: Path, tmp_path: Path, store: EventStore) -> None:
    source = write(tmp_path / "downloads" / "tactics.wpset", wpset(USER_ID, "Tactics"))
    entry = library.add(source)
    assert entry.path == sets_dir / "tactics.wpset"
    assert entry.path.read_bytes() == source.read_bytes()
    assert source.exists()  # copied, not moved
    assert (entry.set_id, entry.name, entry.bundled) == (USER_ID, "Tactics", False)
    assert library.scan().get(USER_ID) == entry
    assert store.known_set(USER_ID) is not None
    assert sorted(p.name for p in sets_dir.iterdir()) == ["tactics.wpset"]  # no temp files


def test_add_picks_a_free_name(library: SetLibrary, sets_dir: Path, tmp_path: Path) -> None:
    write(sets_dir / "Tactics.wpset", wpset(OTHER_ID))
    write(sets_dir / "tactics (2).wpset", b"broken")
    source = write(tmp_path / "tactics.WPSET", wpset(USER_ID))
    assert library.add(source).path == sets_dir / "tactics (3).wpset"


@pytest.mark.parametrize(
    ("source_name", "stored_name"),
    [
        ("puzzles.bin", "puzzles.bin.wpset"),
        (".secret.wpset", "secret.wpset"),
        (".wpset", "set.wpset"),
    ],
)
def test_add_normalises_the_name(
    library: SetLibrary, sets_dir: Path, tmp_path: Path, source_name: str, stored_name: str
) -> None:
    source = write(tmp_path / source_name, wpset(USER_ID))
    entry = library.add(source)
    assert entry.path == sets_dir / stored_name
    assert library.scan().get(USER_ID) == entry


def test_add_rejects_invalid_files(library: SetLibrary, sets_dir: Path, tmp_path: Path) -> None:
    library.scan()
    source = write(tmp_path / "bad.wpset", wpset(USER_ID)[:-1])
    with pytest.raises(SetFileError):
        library.add(source)
    assert list(sets_dir.iterdir()) == []


def test_add_rejects_sets_already_present(
    library: SetLibrary, sets_dir: Path, tmp_path: Path
) -> None:
    write(sets_dir / "mine.wpset", wpset(USER_ID))
    with pytest.raises(DuplicateSetError, match=r"mine\.wpset"):
        library.add(write(tmp_path / "again.wpset", wpset(USER_ID)))
    with pytest.raises(DuplicateSetError, match="bundled set"):
        library.add(write(tmp_path / "default.wpset", wpset(DEFAULT_ID, "Default", 3)))
    assert [p.name for p in sets_dir.iterdir()] == ["mine.wpset"]


def test_add_rejects_changed_content(
    library: SetLibrary, sets_dir: Path, tmp_path: Path, store: EventStore
) -> None:
    store.register_set(USER_ID, b"\x07" * 32, "Seen before", 2)
    with pytest.raises(DigestMismatchError):
        library.add(write(tmp_path / "x.wpset", wpset(USER_ID)))
    assert list(sets_dir.iterdir()) == []


# --- remove --------------------------------------------------------------------------------


def test_remove(library: SetLibrary, sets_dir: Path, tmp_path: Path) -> None:
    entry = library.add(write(tmp_path / "x.wpset", wpset(USER_ID)))
    trash = TrashSpy(tmp_path / "trash")
    library.remove(entry, trash)
    assert trash.trashed == [sets_dir / "x.wpset"]
    assert library.scan().get(USER_ID) is None


def test_remove_problem_file(library: SetLibrary, sets_dir: Path, tmp_path: Path) -> None:
    write(sets_dir / "broken.wpset", b"junk")
    (problem,) = library.scan().problems
    library.remove(problem, TrashSpy(tmp_path / "trash"))
    assert library.scan().problems == ()


def test_default_set_is_protected(library: SetLibrary, tmp_path: Path) -> None:
    trash = TrashSpy(tmp_path / "trash")
    with pytest.raises(ProtectedSetError):
        library.remove(library.scan().default, trash)
    assert trash.trashed == []


def test_history_survives_removal(library: SetLibrary, tmp_path: Path, store: EventStore) -> None:
    source = write(tmp_path / "x.wpset", wpset(USER_ID))
    entry = library.add(source)
    store.record_cycle_started(USER_ID, 1, {"kind": "halving"})
    shown = store.record_puzzle_shown(USER_ID, 0)
    store.record_move(shown.id, 0, "e7e5", True, solves=True)
    library.remove(entry, TrashSpy(tmp_path / "trash"))

    library.add(source)
    progress = queries.cycle_progress(store, USER_ID)
    assert (progress.cycle, progress.solved, progress.next_index) == (1, 1, 1)


def test_unexpected_decoder_errors_make_the_file_invalid(
    library: SetLibrary, sets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decoder bug on one damaged file must not stop the scan (§4.2)."""
    library.scan()  # the bundled set decodes normally

    def flaky_decode(payload: bytes) -> PuzzleSet:
        pset = decode_payload(payload)
        if pset.set_id == USER_ID:
            raise IndexError("decoder bug")
        return pset

    monkeypatch.setattr("chess_trainer.storage.library.decode_payload", flaky_decode)
    write(sets_dir / "bad.wpset", wpset(USER_ID))
    write(sets_dir / "good.wpset", wpset(OTHER_ID))
    scan = library.scan()
    assert [e.set_id for e in scan.sets] == [DEFAULT_ID, OTHER_ID]
    (problem,) = scan.problems
    assert problem.kind is ProblemKind.INVALID
    assert "IndexError: decoder bug" in problem.message


def test_oversize_files_are_invalid(
    library: SetLibrary, sets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codec, "MAX_FILE_BYTES", 1000)
    write(sets_dir / "big.wpset", b"\0" * 2000)
    (problem,) = library.scan().problems
    assert problem.kind is ProblemKind.INVALID and "larger than" in problem.message


def test_add_rejects_oversize_files(
    library: SetLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codec, "MAX_FILE_BYTES", 1000)
    source = write(tmp_path / "big.wpset", b"\0" * 2000)
    with pytest.raises(SetFileError, match="larger than"):
        library.add(source)
    assert not (library.sets_dir / "big.wpset").exists()


def test_unlistable_sets_folder_is_not_fatal(
    library: SetLibrary, sets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path) -> None:
        raise PermissionError("denied")

    sets_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "iterdir", refuse)
    scan = library.scan()
    assert [e.set_id for e in scan.sets] == [DEFAULT_ID] and not scan.problems
    assert not scan.listed
    monkeypatch.undo()
    assert library.scan().listed


# --- without a bundled set, with an acceptance check (openings, SPEC §14.2) ----------------


def test_library_without_bundled_set(sets_dir: Path, store: EventStore) -> None:
    def accept(pset: PuzzleSet) -> None:
        if pset.name == "Refused":
            raise SetFileError("refused")

    library = SetLibrary(sets_dir, store, bundled=None, accept=accept)
    assert library.scan().sets == ()
    write(sets_dir / "a.wpset", wpset(USER_ID, "Kept"))
    write(sets_dir / "b.wpset", wpset(OTHER_ID, "Refused"))
    scan = library.scan()
    assert [e.name for e in scan.sets] == ["Kept"]
    assert [(p.path.name, p.kind, p.message) for p in scan.problems] == [
        ("b.wpset", ProblemKind.INVALID, "refused")
    ]
    assert library.scan().problems == scan.problems  # cached, still refused
    with pytest.raises(SetFileError, match="refused"):
        library.add(write(sets_dir.parent / "c.wpset", wpset(uuid.uuid4(), "Refused")))
    with pytest.raises(SetLibraryError):
        library.default_entry()


# --- new sets (§4.2) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "file_name"),
    [
        ("My puzzles", "My puzzles.wpset"),
        ("  padded  ", "padded.wpset"),
        ("", "Default name.wpset"),
        ("   ", "Default name.wpset"),
        ("set.wpset", "set.wpset"),
        ("set.WPSET", "set.wpset"),
        ("set .wpset", "set.wpset"),
        (".wpset", "Default name.wpset"),
        ("..hidden", "hidden.wpset"),
        ("v1.2 puzzles", "v1.2 puzzles.wpset"),
        ("19 Okt. Blitz", "19 Okt. Blitz.wpset"),
        ("Échecs", "Échecs.wpset"),
        ("COM10", "COM10.wpset"),
        ("console", "console.wpset"),
        ("x" * MAX_SET_NAME_LENGTH, "x" * MAX_SET_NAME_LENGTH + ".wpset"),
    ],
)
def test_set_file_name(text: str, file_name: str) -> None:
    assert set_file_name(text, "Default name") == file_name


def test_set_file_name_is_nfc() -> None:
    assert set_file_name("E\u0301checs", "Default") == "\u00c9checs.wpset"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("a<b", SetNameProblem.INVALID_CHARACTER),
        ("a>b", SetNameProblem.INVALID_CHARACTER),
        ("a:b", SetNameProblem.INVALID_CHARACTER),
        ('a"b', SetNameProblem.INVALID_CHARACTER),
        ("a/b", SetNameProblem.INVALID_CHARACTER),
        ("a\\b", SetNameProblem.INVALID_CHARACTER),
        ("a|b", SetNameProblem.INVALID_CHARACTER),
        ("a?b", SetNameProblem.INVALID_CHARACTER),
        ("a*b", SetNameProblem.INVALID_CHARACTER),
        ("a\tb", SetNameProblem.INVALID_CHARACTER),
        ("a\x7fb", SetNameProblem.INVALID_CHARACTER),
        ("CON", SetNameProblem.RESERVED),
        ("nul", SetNameProblem.RESERVED),
        ("Aux.wpset", SetNameProblem.RESERVED),
        ("lpt1.old", SetNameProblem.RESERVED),
        ("com9 ", SetNameProblem.RESERVED),
        ("prn .x", SetNameProblem.RESERVED),
        ("set.", SetNameProblem.TRAILING_DOT),
        ("set. .wpset", SetNameProblem.TRAILING_DOT),
        ("x" * (MAX_SET_NAME_LENGTH + 1), SetNameProblem.TOO_LONG),
    ],
)
def test_set_file_name_refuses(text: str, problem: SetNameProblem) -> None:
    with pytest.raises(SetNameError) as caught:
        set_file_name(text, "Default")
    assert caught.value.problem is problem


def test_set_file_name_checks_the_default_too() -> None:
    with pytest.raises(SetNameError):
        set_file_name("", "CON")
    with pytest.raises(ValueError):
        set_file_name("", " ")


def named_set(set_id: uuid.UUID) -> Callable[[str], PuzzleSet]:
    def build(name: str) -> PuzzleSet:
        return PuzzleSet(set_id, name, ("All",), (Section("All", 0, 2),), (PUZZLE,) * 2)

    return build


def test_create_writes_a_set_named_after_its_file(
    library: SetLibrary, sets_dir: Path, store: EventStore
) -> None:
    entry = library.create("Mine.wpset", named_set(USER_ID))
    assert entry.path == sets_dir / "Mine.wpset"
    assert (entry.name, entry.set_id) == ("Mine", USER_ID)
    assert store.known_set(USER_ID) is not None
    assert library.scan().get(USER_ID) == entry
    assert sorted(p.name for p in sets_dir.iterdir()) == ["Mine.wpset"]  # no temp files


def test_create_numbers_a_taken_name_case_insensitively(
    library: SetLibrary, sets_dir: Path
) -> None:
    write(sets_dir / "MINE.wpset", wpset(OTHER_ID))
    entry = library.create("Mine.wpset", named_set(USER_ID))
    assert entry.path == sets_dir / "Mine (2).wpset"
    assert entry.name == "Mine (2)"
    third = library.create("mine.wpset", named_set(uuid.uuid4()))
    assert (third.path, third.name) == (sets_dir / "mine (3).wpset", "mine (3)")
    assert [e.name for e in library.scan().sets[1:]] == ["Set", "Mine (2)", "mine (3)"]


def test_create_refuses_a_set_already_in_the_library(library: SetLibrary, sets_dir: Path) -> None:
    library.create("Mine.wpset", named_set(USER_ID))
    with pytest.raises(DuplicateSetError):
        library.create("Other.wpset", named_set(USER_ID))
    assert sorted(p.name for p in sets_dir.iterdir()) == ["Mine.wpset"]
