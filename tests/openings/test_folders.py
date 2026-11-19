"""Opening folders: `openings.json` (folders, pins, migration, icons) and conflicts between
openings (SPEC §14.7)."""

import json
import logging
import time
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.openings import (
    SIDE_KEY,
    FolderError,
    FolderStore,
    NameProblem,
    Opening,
    OpeningFolder,
    OpeningScan,
    Pin,
    conflicts,
    conflicts_with,
    name_problem,
    repertoire,
)
from chess_trainer.openings import folders as folders_module
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.storage import ProblemKind, SetEntry, SetProblem

A, B, C = (uuid.UUID(int=i) for i in (1, 2, 3))
F1, F2, F3 = (uuid.UUID(f"f0000000-0000-4000-8000-00000000000{i}") for i in (1, 2, 3))


def line(moves: str) -> Puzzle:
    """A line from the initial position: White's first move is played before the pre-setup
    position for a White line (§14.1); a Black line starts from the initial position."""
    ucis = [chesscore.Move.from_uci(u) for u in moves.split()]
    board = chesscore.Board()
    if len(ucis) % 2 == 1:  # odd: a White line, whose last move is White's
        board.push(ucis.pop(0))
    return Puzzle(board, ucis[0], tuple(ucis[1:]))


def opening(name: str, side: str, *lines: str, set_id: uuid.UUID | None = None) -> Opening:
    puzzles = tuple(line(m) for m in lines)
    pset = PuzzleSet(
        set_id or uuid.uuid5(uuid.NAMESPACE_URL, name),
        name,
        ("Lines",),
        (Section("Lines", 0, len(puzzles)),),
        puzzles,
        {SIDE_KEY: side},
    )
    return Opening.of(SetEntry(pset, b"", None))


# --- openings.json -----------------------------------------------------------------------------


def folder_ids() -> Iterator[uuid.UUID]:
    """Folder ids in a known order: F1, F2, F3, then more."""
    yield from (F1, F2, F3)
    while True:
        yield uuid.uuid4()


def make_store(directory: Path) -> FolderStore:
    return FolderStore(directory, new_id=folder_ids().__next__)


def read(store: FolderStore) -> object:
    return json.loads(store.path.read_text(encoding="utf-8"))


def write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_missing_file_has_no_folders_and_no_pins(tmp_path: Path) -> None:
    scan = FolderStore(tmp_path).load()
    assert scan.folders == () and scan.pins == () and scan.problem is None
    assert not (tmp_path / "openings.json").exists()


def test_create_saves_and_loads_sorted_by_name(tmp_path: Path) -> None:
    store = make_store(tmp_path / "openings")
    made = store.create("  Main  ", [A, B, A])
    assert made == OpeningFolder(F1, "Main", (A, B))  # trimmed, each opening once
    blitz = store.create("blitz", [C])
    assert store.load().folders == (blitz, made)
    assert store.path == tmp_path / "openings" / "openings.json"
    assert read(store) == {
        "format": 1,
        "pins": [],
        "folders": [
            {"id": str(F2), "name": "blitz", "openings": [str(C)]},
            {"id": str(F1), "name": "Main", "openings": [str(A), str(B)]},
        ],
    }
    assert [p.name for p in store.path.parent.iterdir()] == ["openings.json"]  # no temp file


def test_new_folders_get_random_lower_case_ids(tmp_path: Path) -> None:
    store = FolderStore(tmp_path)
    first, second = store.create("One", [A]), store.create("Two", [A])
    assert first.id != second.id
    data = read(store)
    assert isinstance(data, dict)
    assert [f["id"] for f in data["folders"]] == [str(first.id), str(second.id)]
    assert all(f["id"] == f["id"].lower() for f in data["folders"])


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
    assert name_problem(name, [OpeningFolder(F1, "Main", (A,))]) is problem


def test_create_refuses_a_bad_name_or_no_opening(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    main = store.create("Main", [A])
    with pytest.raises(FolderError, match="taken"):
        store.create("MAIN", [B])
    with pytest.raises(FolderError, match="empty"):
        store.create(" ", [B])
    with pytest.raises(FolderError, match="at least one"):
        store.create("Other", [])
    assert store.load().folders == (main,)


def test_update_keeps_the_id_and_changes_the_name_and_openings(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A])
    blitz = store.create("Blitz", [B])
    assert store.update(F1, " Zeta ", [C, A]) == OpeningFolder(F1, "Zeta", (C, A))
    assert store.load().folders == (blitz, OpeningFolder(F1, "Zeta", (C, A)))
    assert store.update(F1, "ZETA", [A]) == OpeningFolder(F1, "ZETA", (A,))  # its own name


def test_update_refuses_a_taken_name_no_opening_or_a_missing_folder(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    main = store.create("Main", [A])
    blitz = store.create("Blitz", [B])
    with pytest.raises(FolderError, match="taken"):
        store.update(F1, "blitz", [A])
    with pytest.raises(FolderError, match="at least one"):
        store.update(F1, "Main", [])
    with pytest.raises(FolderError, match="no folder"):
        store.update(F3, "Gone", [A])
    assert store.load().folders == (blitz, main)


def test_rename_keeps_the_id_openings_pin_and_icon(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A, B])
    blitz = store.create("Blitz", [C])
    store.pin(Pin.folder(F1))
    store.save_icon(F1, b"png")
    renamed = store.rename(F1, "  Weekend ")
    assert renamed == OpeningFolder(F1, "Weekend", (A, B))
    scan = store.load()
    assert scan.folders == (blitz, renamed) and scan.pins == (Pin.folder(F1),)
    assert store.icon_path(F1).read_bytes() == b"png"
    assert store.rename(F1, "WEEKEND").name == "WEEKEND"  # its own name in another case


def test_rename_refuses_a_bad_name_or_a_missing_folder(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    main = store.create("Main", [A])
    blitz = store.create("Blitz", [B])
    content = store.path.read_text(encoding="utf-8")
    with pytest.raises(FolderError, match="taken"):
        store.rename(F1, "BLITZ")
    with pytest.raises(FolderError, match="empty"):
        store.rename(F1, "  ")
    with pytest.raises(FolderError, match="too_long"):
        store.rename(F1, "x" * 101)
    with pytest.raises(FolderError, match="no folder"):
        store.rename(F3, "Other")
    assert store.load().folders == (blitz, main)
    assert store.path.read_text(encoding="utf-8") == content


def test_delete_removes_the_folder_its_pin_and_its_icon(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A])
    blitz = store.create("Blitz", [A, B])
    store.pin(Pin.opening(A))
    store.pin(Pin.folder(F1))
    store.pin(Pin.folder(F2))
    store.save_icon(F1, b"main")
    store.save_icon(F2, b"blitz")
    store.delete(F1)
    scan = store.load()
    assert scan.folders == (blitz,) and scan.pins == (Pin.opening(A), Pin.folder(F2))
    assert not store.icon_path(F1).exists() and store.icon_path(F2).exists()
    with pytest.raises(FolderError, match="no folder"):
        store.delete(F1)
    store.delete(F2)
    assert read(store) == {"format": 1, "pins": [{"opening": str(A)}], "folders": []}


def test_two_thousand_folders_load_quickly(tmp_path: Path) -> None:
    """Duplicate names are found with a set, not by comparing every pair."""
    folders = [
        {"id": str(uuid.UUID(int=i + 1)), "name": f"Folder {i}", "openings": [str(A)]}
        for i in range(2000)
    ]
    write(tmp_path / "openings.json", {"format": 1, "pins": [], "folders": folders})
    started = time.perf_counter()
    scan = FolderStore(tmp_path).load()
    assert time.perf_counter() - started < 1.0
    assert scan.problem is None and len(scan.folders) == 2000
    folders.append({"id": str(uuid.uuid4()), "name": "FOLDER 1999", "openings": [str(A)]})
    write(tmp_path / "openings.json", {"format": 1, "pins": [], "folders": folders})
    assert "two folders are named" in str(FolderStore(tmp_path).load().problem)


def _file(pins: str = "[]", folders: str | None = None) -> str:
    folders = folders if folders is not None else f'[{{"id": "{F1}", "name": "A", "openings": []}}]'
    return f'{{"format": 1, "pins": {pins}, "folders": {folders}}}'


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"format": 2, "pins": [], "folders": []}',
        '{"format": 1, "pins": []}',
        '{"format": 1, "folders": []}',  # no pins
        _file(pins="{}"),
        _file(folders=f'[{{"id": "{F1}", "name": "A", "openings": ["nope"]}}]'),
        _file(folders=f'[{{"id": "{F1}", "name": " A", "openings": []}}]'),
        _file(folders=f'[{{"id": "{F1}", "name": "A", "openings": "x"}}]'),
        _file(folders=f'[{{"id": "{F1}", "name": "A", "openings": ["{A}", "{A}"]}}]'),
        _file(folders='[{"name": "A", "openings": []}]'),  # no id
        _file(folders='[{"id": "nope", "name": "A", "openings": []}]'),
        _file(folders='[{"id": 7, "name": "A", "openings": []}]'),
        _file(
            folders=f'[{{"id": "{F1}", "name": "A", "openings": []}}, '
            f'{{"id": "{F2}", "name": "a", "openings": []}}]'
        ),
        _file(
            folders=f'[{{"id": "{F1}", "name": "A", "openings": []}}, '
            f'{{"id": "{F1}", "name": "B", "openings": []}}]'
        ),
        _file(pins='["x"]'),
        _file(pins="[{}]"),
        _file(pins=f'[{{"folder": "{F1}", "opening": "{A}"}}]'),  # both
        _file(pins=f'[{{"set": "{A}"}}]'),
        _file(pins='[{"opening": "nope"}]'),
        _file(pins='[{"folder": 3}]'),
        _file(pins=f'[{{"opening": "{A}"}}, {{"opening": "{A}"}}]'),  # pinned twice
        _file(pins=f'[{{"folder": "{F1}"}}, {{"folder": "{F1}"}}]'),
    ],
)
def test_a_damaged_file_is_a_problem_and_is_never_overwritten(tmp_path: Path, content: str) -> None:
    path = tmp_path / "openings.json"
    path.write_text(content, encoding="utf-8")
    store = FolderStore(tmp_path)
    scan = store.load()
    assert scan.folders == () and scan.pins == () and scan.problem
    for change in (
        lambda: store.create("New", [A]),
        lambda: store.update(F1, "B", [A]),
        lambda: store.rename(F1, "B"),
        lambda: store.delete(F1),
        lambda: store.pin(Pin.opening(A)),
        lambda: store.unpin(Pin.opening(A)),
        lambda: store.move_pin(Pin.opening(A), 0),
        lambda: store.save_icon(F1, b"png"),
    ):
        with pytest.raises(FolderError):
            change()
    assert store.prune(OpeningScan((), ())).problem
    assert path.read_text(encoding="utf-8") == content
    assert not store.icons_dir.exists()


def test_ids_may_be_written_in_upper_case(tmp_path: Path) -> None:
    write(
        tmp_path / "openings.json",
        {
            "format": 1,
            "pins": [{"opening": str(A).upper()}],
            "folders": [{"id": str(F1).upper(), "name": "A", "openings": [str(B).upper()]}],
        },
    )
    scan = FolderStore(tmp_path).load()
    assert scan.folders == (OpeningFolder(F1, "A", (B,)),) and scan.pins == (Pin.opening(A),)


def test_an_unwritable_folder_is_a_folder_error(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("", encoding="utf-8")
    with pytest.raises(FolderError):
        FolderStore(tmp_path / "file").create("Main", [A])


# --- pins ------------------------------------------------------------------------------------


def test_pins_keep_the_order_they_are_given(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A])
    store.create("Blitz", [B])
    assert store.pin(Pin.opening(A)) == (Pin.opening(A),)
    assert store.pin(Pin.folder(F2)) == (Pin.opening(A), Pin.folder(F2))
    assert store.pin(Pin.folder(F1), 0) == (Pin.folder(F1), Pin.opening(A), Pin.folder(F2))
    assert store.pin(Pin.opening(B), 99)[-1] == Pin.opening(B)  # clamped
    assert store.pin(Pin.opening(A), 3)[1] == Pin.opening(A)  # pinned already: stays
    assert store.load().pins == (Pin.folder(F1), Pin.opening(A), Pin.folder(F2), Pin.opening(B))
    data = read(store)
    assert isinstance(data, dict)
    assert data["pins"] == [
        {"folder": str(F1)},
        {"opening": str(A)},
        {"folder": str(F2)},
        {"opening": str(B)},
    ]


def test_a_missing_folder_cannot_be_pinned(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A])
    with pytest.raises(FolderError, match="no folder"):
        store.pin(Pin.folder(F3))
    assert store.load().pins == ()


def test_unpin_and_move_pin(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A])
    for pin in (Pin.opening(A), Pin.opening(B), Pin.folder(F1), Pin.opening(C)):
        store.pin(pin)
    assert store.move_pin(Pin.opening(C), 0) == (
        Pin.opening(C),
        Pin.opening(A),
        Pin.opening(B),
        Pin.folder(F1),
    )
    assert store.move_pin(Pin.opening(C), 2)[2] == Pin.opening(C)
    assert store.move_pin(Pin.opening(A), -5)[0] == Pin.opening(A)  # clamped
    assert store.move_pin(Pin.opening(A), 50)[-1] == Pin.opening(A)
    assert store.unpin(Pin.opening(B)) == (Pin.opening(C), Pin.folder(F1), Pin.opening(A))
    assert store.unpin(Pin.opening(B)) == (Pin.opening(C), Pin.folder(F1), Pin.opening(A))
    with pytest.raises(FolderError, match="not pinned"):
        store.move_pin(Pin.opening(B), 0)
    assert store.load().pins == (Pin.opening(C), Pin.folder(F1), Pin.opening(A))


# --- pruning ---------------------------------------------------------------------------------


def openings_scan(
    *set_ids: uuid.UUID, problems: tuple[SetProblem, ...] = (), listed: bool = True
) -> OpeningScan:
    return OpeningScan(
        tuple(opening(f"Opening {i}", "white", "e2e4 e7e5 g1f3", set_id=i) for i in set_ids),
        problems,
        listed,
    )


def pinned_file(tmp_path: Path) -> FolderStore:
    """Folder F1 and pins to F1, a missing folder F3, and openings A, B and C."""
    write(
        tmp_path / "openings.json",
        {
            "format": 1,
            "pins": [
                {"opening": str(A)},
                {"folder": str(F3)},
                {"folder": str(F1)},
                {"opening": str(B)},
                {"opening": str(C)},
            ],
            "folders": [{"id": str(F1), "name": "Main", "openings": [str(A)]}],
        },
    )
    return FolderStore(tmp_path)


def test_load_leaves_out_pins_to_missing_folders(tmp_path: Path) -> None:
    store = pinned_file(tmp_path)
    content = store.path.read_text(encoding="utf-8")
    assert store.load().pins == (Pin.opening(A), Pin.folder(F1), Pin.opening(B), Pin.opening(C))
    assert store.path.read_text(encoding="utf-8") == content  # only `prune` writes


def test_prune_removes_pins_to_missing_folders_and_openings(tmp_path: Path) -> None:
    store = pinned_file(tmp_path)
    scan = store.prune(openings_scan(A, C))
    assert scan.pins == (Pin.opening(A), Pin.folder(F1), Pin.opening(C))
    assert store.load().pins == scan.pins
    mtime = store.path.stat().st_mtime_ns
    assert store.prune(openings_scan(A, C)) == scan
    assert store.path.stat().st_mtime_ns == mtime  # nothing to remove: not written


def test_prune_keeps_opening_pins_when_the_folder_cannot_be_listed(tmp_path: Path) -> None:
    store = pinned_file(tmp_path)
    scan = store.prune(openings_scan(listed=False))
    assert scan.pins == (Pin.opening(A), Pin.folder(F1), Pin.opening(B), Pin.opening(C))
    assert store.load().pins == scan.pins  # the missing folder's pin went


def test_prune_keeps_opening_pins_while_a_file_fails_to_load(tmp_path: Path) -> None:
    """An unreadable file's set id is unknown: it may be a pinned opening."""
    store = pinned_file(tmp_path)
    broken = SetProblem(tmp_path / "broken.wpset", ProblemKind.INVALID, "bad")
    scan = store.prune(openings_scan(A, problems=(broken,)))
    assert scan.pins == (Pin.opening(A), Pin.folder(F1), Pin.opening(B), Pin.opening(C))


def test_prune_keeps_a_pin_whose_file_failed_with_a_known_set_id(tmp_path: Path) -> None:
    store = pinned_file(tmp_path)
    changed = SetProblem(tmp_path / "b.wpset", ProblemKind.CHANGED, "changed", B)
    scan = store.prune(openings_scan(A, problems=(changed,)))
    assert scan.pins == (Pin.opening(A), Pin.folder(F1), Pin.opening(B))


# --- converting folders.json -----------------------------------------------------------------


LEGACY = {
    "format": 1,
    "folders": [
        {"name": "blitz", "openings": [str(C)]},
        {"name": "Main", "openings": [str(A), str(B)]},
    ],
}


def test_a_valid_folders_json_is_converted_then_deleted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(tmp_path / "folders.json", LEGACY)
    store = make_store(tmp_path)
    with caplog.at_level(logging.INFO):
        scan = store.load()
    assert scan.folders == (OpeningFolder(F1, "blitz", (C,)), OpeningFolder(F2, "Main", (A, B)))
    assert scan.pins == () and scan.problem is None
    assert not (tmp_path / "folders.json").exists()
    assert read(store) == {
        "format": 1,
        "pins": [],
        "folders": [
            {"id": str(F1), "name": "blitz", "openings": [str(C)]},
            {"id": str(F2), "name": "Main", "openings": [str(A), str(B)]},
        ],
    }
    assert "converted" in caplog.text and "deleted" in caplog.text
    assert store.load() == scan  # read from openings.json from now on


@pytest.mark.parametrize(
    "content", ["{oops", '{"format": 1, "folders": [{"name": " x", "openings": []}]}']
)
def test_an_invalid_folders_json_is_deleted_and_there_are_no_folders(
    tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    legacy = tmp_path / "folders.json"
    legacy.write_text(content, encoding="utf-8")
    store = FolderStore(tmp_path)
    with caplog.at_level(logging.INFO):
        scan = store.load()
    assert scan == folders_module.FolderScan(())
    assert not legacy.exists()
    assert "not valid" in caplog.text
    store.create("New", [A])  # a fresh file
    assert [f.name for f in store.load().folders] == ["New"]


def test_openings_json_wins_over_a_folders_json_left_behind(tmp_path: Path) -> None:
    """A crash between writing `openings.json` and deleting `folders.json`."""
    store = make_store(tmp_path)
    kept = store.create("Kept", [A])
    write(tmp_path / "folders.json", LEGACY)
    assert store.load().folders == (kept,)
    assert not (tmp_path / "folders.json").exists()  # the conversion is finished


def test_a_failed_conversion_keeps_folders_json_and_is_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "folders.json", LEGACY)

    def fail(path: Path, data: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(folders_module, "_write_atomically", fail)
    store = FolderStore(tmp_path)
    scan = store.load()
    assert scan.folders == () and "disk full" in str(scan.problem)
    assert (tmp_path / "folders.json").exists() and not store.path.exists()
    with pytest.raises(FolderError):
        store.create("New", [A])
    monkeypatch.undo()
    assert [f.name for f in store.load().folders] == ["blitz", "Main"]  # tried again
    assert not (tmp_path / "folders.json").exists()


# --- icons -----------------------------------------------------------------------------------


def test_icons_live_in_the_icons_folder_by_id(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("Main", [A])
    assert store.icon_path(F1) == tmp_path / "icons" / f"{F1}.png"
    assert store.save_icon(F1, b"first") == store.icon_path(F1)
    store.save_icon(F1, b"second")
    assert store.icon_path(F1).read_bytes() == b"second"
    assert [p.name for p in store.icons_dir.iterdir()] == [f"{F1}.png"]  # no temp file
    store.remove_icon(F1)
    assert not store.icon_path(F1).exists()
    store.remove_icon(F1)  # nothing to remove
    with pytest.raises(FolderError, match="no folder"):
        store.save_icon(F3, b"png")
    assert not store.icon_path(F3).exists()


# --- conflicts -------------------------------------------------------------------------------


def test_repertoire_has_the_users_moves_including_whites_first() -> None:
    italian = opening("Italian", "white", "e2e4 e7e5 g1f3 b8c6 f1c4")
    moves = repertoire(italian.puzzle_set, chesscore.WHITE)
    start = chesscore.Board()
    assert moves[start.epd()] == {chesscore.Move.from_uci("e2e4")}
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


def test_conflicts_with_one_opening_agrees_with_conflicts() -> None:
    openings = [
        opening("Italian", "white", "e2e4 e7e5 g1f3 b8c6 f1c4"),
        opening("Spanish", "white", "e2e4 e7e5 g1f3 b8c6 f1b5"),
        opening("London", "white", "d2d4 d7d5 c1f4"),
        opening("Sicilian", "black", "e2e4 c7c5"),
    ]
    found = conflicts(openings)
    for one in openings:
        assert conflicts_with(one, openings) == found[one.set_id]  # never itself


def test_transpositions_count_as_the_same_position() -> None:
    openings = [
        opening("A", "white", "g1f3 d7d5 d2d4 g8f6 c2c4"),
        opening("B", "white", "d2d4 d7d5 g1f3 g8f6 c1f4"),  # same position after move 2
    ]
    found = conflicts(openings)
    assert found[openings[0].set_id] == {openings[1].set_id}
