"""The About of an opening and of a folder: ECO trunk and names reached, folder totals
(SPEC §14.10)."""

import uuid
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.openings import SIDE_KEY, FolderStore, Opening
from chess_trainer.openings.about import EcoInfo, EcoName, eco_info, folder_info, opening_info
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.storage import SetEntry

F1 = uuid.UUID("f0000000-0000-4000-8000-000000000001")


def line(sans: str, fen: str = chesscore.STARTING_FEN, *, white: bool = False) -> Puzzle:
    """A line from `fen` in SAN. For a White line (`white`) the first move is played before the
    pre-setup position, as an opening file stores it (§14.1)."""
    board = chesscore.Board(fen)
    moves = []
    for san in sans.split():
        moves.append(board.push_san(san))
    start = chesscore.Board(fen)
    if white:
        start.push(moves.pop(0))
    return Puzzle(start, moves[0], tuple(moves[1:]))


def opening(name: str, side: str, *lines: Puzzle) -> Opening:
    pset = PuzzleSet(
        uuid.uuid5(uuid.NAMESPACE_URL, name),
        name,
        ("Lines",),
        (Section("Lines", 0, len(lines)),),
        lines,
        {SIDE_KEY: side},
    )
    return Opening.of(SetEntry(pset, bytes(32), None, 100))


def test_a_white_opening_trunk_and_names_reached() -> None:
    """A White line's first move is inferred; the trunk is the deepest name of the shared moves;
    the names reached are counted per line, in the order of the first line."""
    ruy = opening(
        "Ruy",
        "white",
        line("e4 e5 Nf3 Nc6 Bb5 Nf6 O-O", white=True),
        line("e4 e5 Nf3 Nc6 Bb5 a6 Ba4", white=True),
        line("e4 e5 Nf3 Nc6 Bb5 Nf6 Qe2", white=True),  # leaves theory: keeps the Berlin
        line("e4 e5 Nf3 Nc6 Bb5 a6 Ba4", white=True),
    )
    assert eco_info(ruy.puzzle_set) == EcoInfo(
        "C60 Ruy Lopez",
        (
            EcoName("C65 Ruy Lopez: Berlin Defense", 2),
            EcoName("C70 Ruy Lopez: Morphy Defense", 2),
        ),
    )


def test_a_black_opening_from_the_initial_position() -> None:
    sicilian = opening(
        "Sicilian", "black", line("e4 c5 Nf3 d6"), line("e4 c5 Nc3 Nc6"), line("e4 c5 Nf3 d6 a3 h6")
    )
    assert eco_info(sicilian.puzzle_set) == EcoInfo(
        "B20 Sicilian Defense",
        (
            EcoName("B50 Sicilian Defense: Modern Variations", 2),
            EcoName("B23 Sicilian Defense: Closed, Traditional", 1),
        ),
    )


def test_a_line_whose_start_is_not_one_move_from_the_initial_position() -> None:
    """It is left out of the trunk (which would otherwise have no shared move), but its own
    positions still name it."""
    after_c4 = "rnbqkbnr/ppp1pppp/8/3p4/2PP4/8/PP2PPPP/RNBQKBNR b KQkq - 0 2"
    mixed = opening(
        "Mixed",
        "white",
        line("e4 e5 Nf3 Nc6 Bb5 a6 Ba4", white=True),
        line("e6 Nc3", after_c4),
        line("e4 e5 Nf3 Nc6 Bc4 Bc5 c3", white=True),
    )
    info = eco_info(mixed.puzzle_set)
    assert info.trunk == "C44 King's Knight Opening: Normal Variation"
    qgd = "D31 Queen's Gambit Declined: Queen's Knight Variation"
    assert [n.name for n in info.reached][1] == qgd

    alone = opening("Alone", "white", line("e6 Nc3", after_c4))
    assert eco_info(alone.puzzle_set).trunk is None


def test_an_opening_with_no_eco_name() -> None:
    endgame = "8/8/4k3/8/3PK3/8/8/8 b - - 0 1"
    pawns = opening("Pawns", "white", line("Kd6 Kf5 Kd5 Kf6", endgame))
    assert eco_info(pawns.puzzle_set) == EcoInfo(None, ())


def test_opening_info_has_the_side_fen_and_set_info() -> None:
    sicilian = opening("Sicilian", "black", line("e4 c5 Nf3 d6"))
    info = opening_info(sicilian, lambda set_id: 1234)
    assert info.name == "Sicilian" and info.side == chesscore.BLACK and info.fen == sicilian.fen
    assert info.set.technical.first_seen_ms == 1234 and info.set.technical.size == 100
    assert info.eco.trunk == "B50 Sicilian Defense: Modern Variations"


def test_folder_totals_count_loaded_and_missing_openings(tmp_path: Path) -> None:
    ruy = opening(
        "Ruy", "white", line("e4 e5 Nf3", white=True), line("e4 e5 Nf3 Nc6 Bb5", white=True)
    )
    sicilian = opening("Sicilian", "black", line("e4 c5 Nf3 d6"))
    gone = uuid.uuid4()
    store = FolderStore(tmp_path / "openings", new_id=lambda: F1)
    folder = store.create("Main", (ruy.set_id, gone, sicilian.set_id))

    info = folder_info(folder, (ruy, sicilian, opening("Other", "black", line("d4 d5"))), store)
    assert (info.folder_id, info.name) == (F1, "Main")
    assert (info.loaded, info.missing) == (2, 1)
    assert (info.white_lines, info.black_lines, info.lines) == (2, 1, 3)
    assert info.icon is None
    assert info.file == tmp_path / "openings" / "openings.json"
    assert info.directory == tmp_path / "openings"

    store.save_icon(F1, b"png")
    assert folder_info(folder, (), store).icon == store.icon_path(F1)
    assert (folder_info(folder, (), store).loaded, folder_info(folder, (), store).missing) == (0, 3)
