"""Opening folders: the folders file and conflicts between openings (SPEC §14.7)."""

import json
import uuid
from collections.abc import Sequence
from pathlib import Path

import chess
import pytest

from chess_trainer.openings import (
    SIDE_KEY,
    FolderError,
    FolderStore,
    NameProblem,
    Opening,
    OpeningFolder,
    conflicts,
    name_problem,
    repertoire,
)
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.storage import SetEntry

A, B, C = (uuid.UUID(int=i) for i in (1, 2, 3))


def line(moves: str) -> Puzzle:
    """A line from the initial position: White's first move is played before the pre-setup
    position for a White line (§14.1); a Black line starts from the initial position."""
    ucis = [chess.Move.from_uci(u) for u in moves.split()]
    board = chess.Board()
    if len(ucis) % 2 == 1:  # odd: a White line, whose last move is White's
        board.push(ucis.pop(0))
    return Puzzle(board, ucis[0], tuple(ucis[1:]))


def opening(name: str, side: str, *lines: str) -> Opening:
    puzzles = tuple(line(m) for m in lines)
    pset = PuzzleSet(
        uuid.uuid5(uuid.NAMESPACE_URL, name),
        name,
        ("Lines",),
        (Section("Lines", 0, len(puzzles)),),
        puzzles,
        {SIDE_KEY: side},
    )
    return Opening.of(SetEntry(pset, b"", None))


# --- the folders file ------------------------------------------------------------------------


def test_a_missing_file_has_no_folders(tmp_path: Path) -> None:
    scan = FolderStore(tmp_path / "folders.json").load()
    assert scan.folders == () and scan.problem is None


def test_create_saves_and_loads_sorted_by_name(tmp_path: Path) -> None:
    store = FolderStore(tmp_path / "openings" / "folders.json")
    made = store.create("  Main  ", [A, B, A])
    assert made == OpeningFolder("Main", (A, B))  # trimmed, each opening once
    store.create("blitz", [C])
    assert store.load().folders == (OpeningFolder("blitz", (C,)), made)
    assert json.loads(store.path.read_text(encoding="utf-8")) == {
        "format": 1,
        "folders": [
            {"name": "blitz", "openings": [str(C)]},
            {"name": "Main", "openings": [str(A), str(B)]},
        ],
    }
    assert [p.name for p in store.path.parent.iterdir()] == ["folders.json"]  # no temp file


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("", NameProblem.EMPTY),
        ("   ", NameProblem.EMPTY),
        ("x" * 101, NameProblem.TOO_LONG),
        ("main", NameProblem.TAKEN),
        (" MAIN ", NameProblem.TAKEN),
        ("Main 2", None),
    ],
)
def test_names_must_be_new(name: str, problem: NameProblem | None) -> None:
    assert name_problem(name, [OpeningFolder("Main", (A,))]) is problem


def test_create_refuses_a_bad_name_or_no_opening(tmp_path: Path) -> None:
    store = FolderStore(tmp_path / "folders.json")
    store.create("Main", [A])
    with pytest.raises(FolderError, match="taken"):
        store.create("MAIN", [B])
    with pytest.raises(FolderError, match="empty"):
        store.create(" ", [B])
    with pytest.raises(FolderError, match="at least one"):
        store.create("Other", [])
    assert store.load().folders == (OpeningFolder("Main", (A,)),)


def test_update_renames_and_changes_the_openings(tmp_path: Path) -> None:
    store = FolderStore(tmp_path / "folders.json")
    store.create("Main", [A])
    store.create("Blitz", [B])
    assert store.update("Main", " Zeta ", [C, A]) == OpeningFolder("Zeta", (C, A))
    assert store.load().folders == (OpeningFolder("Blitz", (B,)), OpeningFolder("Zeta", (C, A)))
    assert store.update("Zeta", "ZETA", [A]) == OpeningFolder("ZETA", (A,))  # its own name


def test_update_refuses_a_taken_name_no_opening_or_a_missing_folder(tmp_path: Path) -> None:
    store = FolderStore(tmp_path / "folders.json")
    store.create("Main", [A])
    store.create("Blitz", [B])
    with pytest.raises(FolderError, match="taken"):
        store.update("Main", "blitz", [A])
    with pytest.raises(FolderError, match="at least one"):
        store.update("Main", "Main", [])
    with pytest.raises(FolderError, match="no folder"):
        store.update("Gone", "Gone", [A])
    assert store.load().folders == (OpeningFolder("Blitz", (B,)), OpeningFolder("Main", (A,)))


def test_delete_removes_only_that_folder(tmp_path: Path) -> None:
    store = FolderStore(tmp_path / "folders.json")
    store.create("Main", [A])
    store.create("Blitz", [A, B])
    store.delete("Main")
    assert store.load().folders == (OpeningFolder("Blitz", (A, B)),)
    with pytest.raises(FolderError, match="no folder"):
        store.delete("Main")
    store.delete("Blitz")
    assert json.loads(store.path.read_text(encoding="utf-8")) == {"format": 1, "folders": []}


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"format": 2, "folders": []}',
        '{"format": 1}',
        '{"format": 1, "folders": [{"name": "A", "openings": ["nope"]}]}',
        '{"format": 1, "folders": [{"name": " A", "openings": []}]}',
        '{"format": 1, "folders": [{"name": "A", "openings": "x"}]}',
        '{"format": 1, "folders": [{"name": "A", "openings": []}, {"name": "a", "openings": []}]}',
        f'{{"format": 1, "folders": [{{"name": "A", "openings": ["{A}", "{A}"]}}]}}',
    ],
)
def test_a_damaged_file_is_a_problem_and_is_never_overwritten(tmp_path: Path, content: str) -> None:
    path = tmp_path / "folders.json"
    path.write_text(content, encoding="utf-8")
    store = FolderStore(path)
    scan = store.load()
    assert scan.folders == () and scan.problem
    with pytest.raises(FolderError):
        store.create("New", [A])
    with pytest.raises(FolderError):
        store.update("A", "B", [A])
    with pytest.raises(FolderError):
        store.delete("A")
    assert path.read_text(encoding="utf-8") == content


def test_an_unwritable_folder_is_a_folder_error(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("", encoding="utf-8")
    with pytest.raises(FolderError):
        FolderStore(tmp_path / "file" / "folders.json").create("Main", [A])


# --- conflicts -------------------------------------------------------------------------------


def test_repertoire_has_the_users_moves_including_whites_first() -> None:
    italian = opening("Italian", "white", "e2e4 e7e5 g1f3 b8c6 f1c4")
    moves = repertoire(italian.puzzle_set, chess.WHITE)
    start = chess.Board()
    assert moves[start.epd()] == {chess.Move.from_uci("e2e4")}
    assert len(moves) == 3


def ids(found: dict[uuid.UUID, frozenset[uuid.UUID]], openings: Sequence[Opening]) -> list[str]:
    names = {o.set_id: o.name for o in openings}
    return sorted(f"{names[a]}-{names[b]}" for a, others in found.items() for b in others)


def test_conflicts_are_different_moves_in_a_shared_position() -> None:
    openings = [
        opening("Italian", "white", "e2e4 e7e5 g1f3 b8c6 f1c4"),
        opening("Spanish", "white", "e2e4 e7e5 g1f3 b8c6 f1b5"),  # differs at move 3
        opening("Open Sicilian", "white", "e2e4 c7c5 g1f3"),  # agrees on 1.e4, other position
        opening("London", "white", "d2d4 d7d5 c1f4"),  # 1.d4 against 1.e4
        opening("Sicilian", "black", "e2e4 c7c5"),
        opening("French", "black", "e2e4 e7e6"),  # another answer to 1.e4
        opening("KID", "black", "d2d4 g8f6"),  # answers another move
    ]
    assert ids(conflicts(openings), openings) == [
        "French-Sicilian",
        "Italian-London",
        "Italian-Spanish",
        "London-Italian",
        "London-Open Sicilian",
        "London-Spanish",
        "Open Sicilian-London",
        "Sicilian-French",
        "Spanish-Italian",
        "Spanish-London",
    ]


def test_transpositions_count_as_the_same_position() -> None:
    openings = [
        opening("A", "white", "g1f3 d7d5 d2d4 g8f6 c2c4"),
        opening("B", "white", "d2d4 d7d5 g1f3 g8f6 c1f4"),  # same position after move 2
    ]
    found = conflicts(openings)
    assert found[openings[0].set_id] == {openings[1].set_id}
