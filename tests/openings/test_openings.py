"""Opening files, loading and side grouping (SPEC §14.1, §14.2, §14.4)."""

import uuid
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.openings import (
    FEN_KEY,
    SIDE_KEY,
    Opening,
    OpeningLibrary,
    by_side,
)
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps
from chess_trainer.storage import EventStore, ProblemKind, SetEntry

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def line(fen: str, setup: str, *solution: str) -> Puzzle:
    return Puzzle(
        chesscore.Board(fen),
        chesscore.Move.from_uci(setup),
        tuple(chesscore.Move.from_uci(uci) for uci in solution),
    )


WHITE_LINES = (
    line(AFTER_E4, "e7e5", "g1f3", "b8c6", "f1b5"),  # Ruy Lopez
    line(AFTER_E4, "c7c5", "g1f3"),  # Open Sicilian
)
BLACK_LINES = (
    line(chesscore.STARTING_FEN, "e2e4", "c7c5"),
    line(chesscore.STARTING_FEN, "d2d4", "g8f6"),
)


def opening_set(
    name: str,
    lines: tuple[Puzzle, ...],
    metadata: dict[str, str],
    set_id: uuid.UUID | None = None,
) -> PuzzleSet:
    return PuzzleSet(
        set_id or uuid.uuid4(),
        name,
        ("Lines",),
        (Section("Lines", 0, len(lines)),),
        lines,
        metadata,
    )


def write(directory: Path, file_name: str, puzzle_set: PuzzleSet) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / file_name
    path.write_bytes(dumps(puzzle_set))
    return path


def opening(name: str, side: str) -> Opening:
    lines = WHITE_LINES if side == "white" else BLACK_LINES
    pset = opening_set(name, lines, {SIDE_KEY: side})
    return Opening.of(SetEntry(pset, bytes(32), Path(f"{name}.wpset")))


# --- loading -------------------------------------------------------------------------------


def test_missing_folder_is_created_and_empty(tmp_path: Path, store: EventStore) -> None:
    folder = tmp_path / "openings"
    scan = OpeningLibrary(folder, store, bundled=None).scan()
    assert folder.is_dir()
    assert scan.openings == () and scan.problems == ()


def test_loads_openings_with_their_metadata(tmp_path: Path, store: EventStore) -> None:
    folder = tmp_path / "openings"
    fen = "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3"
    white = opening_set("Ruy Lopez", WHITE_LINES, {SIDE_KEY: "white", FEN_KEY: fen})
    black = opening_set("Sicilian", BLACK_LINES, {SIDE_KEY: "black"})
    write(folder, "a.wpset", white)
    write(folder, "b.WPSET", black)
    scan = OpeningLibrary(folder, store, bundled=None).scan()
    assert scan.problems == ()
    ruy, sicilian = scan.openings
    assert (ruy.name, ruy.side, ruy.line_count) == ("Ruy Lopez", chesscore.WHITE, 2)
    assert ruy.board.board_fen() == chesscore.Board(fen).board_fen()
    assert sicilian.side == chesscore.BLACK
    # without opening.fen: the first line after its setup move
    assert sicilian.board.board_fen() == BLACK_LINES[0].puzzle_board().board_fen()
    known = store.known_set(sicilian.set_id)  # registered like any set, for its events
    assert known is not None and known.puzzle_count == 2


@pytest.mark.parametrize(
    ("lines", "metadata", "message"),
    [
        (WHITE_LINES, {}, "not an opening"),
        (WHITE_LINES, {SIDE_KEY: "both"}, "not an opening"),
        (WHITE_LINES, {SIDE_KEY: "black"}, "line 1 is not played by black"),
        ((*BLACK_LINES, WHITE_LINES[0]), {SIDE_KEY: "black"}, "line 3"),
        (BLACK_LINES, {SIDE_KEY: "black", FEN_KEY: "not a fen"}, "bad opening.fen"),
    ],
)
def test_a_file_that_is_not_an_opening_is_a_problem(
    tmp_path: Path,
    store: EventStore,
    lines: tuple[Puzzle, ...],
    metadata: dict[str, str],
    message: str,
) -> None:
    folder = tmp_path / "openings"
    write(folder, "bad.wpset", opening_set("Bad", lines, metadata))
    write(folder, "good.wpset", opening_set("Good", BLACK_LINES, {SIDE_KEY: "black"}))
    (folder / "junk.wpset").write_bytes(b"not zstd")
    scan = OpeningLibrary(folder, store, bundled=None).scan()
    assert [o.name for o in scan.openings] == ["Good"]
    problems = {p.path.name: p for p in scan.problems}
    assert set(problems) == {"bad.wpset", "junk.wpset"}
    assert problems["bad.wpset"].kind is ProblemKind.INVALID
    assert message in problems["bad.wpset"].message


def test_id_collisions_follow_the_set_rules(tmp_path: Path, store: EventStore) -> None:
    folder = tmp_path / "openings"
    set_id = uuid.uuid4()
    write(folder, "a.wpset", opening_set("First", BLACK_LINES, {SIDE_KEY: "black"}, set_id))
    write(folder, "b.wpset", opening_set("Second", BLACK_LINES, {SIDE_KEY: "black"}, set_id))
    scan = OpeningLibrary(folder, store, bundled=None).scan()
    assert [o.name for o in scan.openings] == ["First"]
    assert [p.kind for p in scan.problems] == [ProblemKind.DUPLICATE]


# --- grouping ------------------------------------------------------------------------------


def test_a_rebuilt_opening_keeps_its_id_and_progress(tmp_path: Path, store: EventStore) -> None:
    """§3.7, §14.2: a rebuild that renames the opening and appends a line is the same opening."""
    folder = tmp_path / "openings"
    set_id = uuid.uuid4()
    write(
        folder,
        "gp.wpset",
        opening_set("Grand Prix attack", WHITE_LINES[:1], {SIDE_KEY: "white"}, set_id),
    )
    library = OpeningLibrary(folder, store, bundled=None)
    library.scan()
    store.record_cycle_started(set_id, 1, {"kind": "halving"})
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_move(shown.id, 0, "g1f3", True)
    write(
        folder,
        "gp.wpset",
        opening_set("Grand Prix Attack", WHITE_LINES, {SIDE_KEY: "white"}, set_id),
    )
    scan = library.scan()
    assert scan.problems == ()
    [opening] = scan.openings
    assert (opening.set_id, opening.name, opening.line_count) == (set_id, "Grand Prix Attack", 2)
    assert store.record_puzzle_shown(set_id, 1).puzzle_index == 1  # the new line is known
    assert len(store.events(set_id)) == 4

    write(
        folder,
        "gp.wpset",
        opening_set("Grand Prix", WHITE_LINES[::-1], {SIDE_KEY: "white"}, set_id),
    )
    [problem] = library.scan().problems
    assert problem.kind is ProblemKind.CHANGED


def test_by_side_white_first_sorted_alphabetically() -> None:
    openings = [
        opening("sicilian", "black"),
        opening("Ruy Lopez", "white"),
        opening("Caro-Kann", "black"),
        opening("italian", "white"),
        opening("Alekhine", "black"),
    ]
    groups = by_side(openings)
    assert [g.side for g in groups] == [chesscore.WHITE, chesscore.BLACK]
    assert [o.name for o in groups[0].openings] == ["italian", "Ruy Lopez"]
    assert [o.name for o in groups[1].openings] == ["Alekhine", "Caro-Kann", "sicilian"]


def test_by_side_leaves_out_an_empty_side() -> None:
    groups = by_side([opening("Sicilian", "black")])
    assert [g.side for g in groups] == [chesscore.BLACK]
    assert by_side([]) == ()
