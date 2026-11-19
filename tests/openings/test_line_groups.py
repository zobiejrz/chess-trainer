"""The line selector's groups (SPEC §14.5)."""

from chess_trainer import chesscore
from chess_trainer.openings import line_groups
from chess_trainer.openings.line_groups import MAX_GROUPS, SPLIT_ABOVE
from chess_trainer.setfile import Puzzle

MIDDLEGAME = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


def line(sans: str, fen: str = chesscore.STARTING_FEN) -> Puzzle:
    """A line for the side not to move in `fen`: its first move is the setup move."""
    board = chesscore.Board(fen)
    moves = []
    for san in sans.split():
        moves.append(board.push_san(san))
    return Puzzle(chesscore.Board(fen), moves[0], tuple(moves[1:]))


def rows(puzzles: list[Puzzle]) -> list[tuple[str, str, list[str]]]:
    return [
        (group.moves, group.branch, [f"{label.index}: {label.moves}" for label in group.lines])
        for group in line_groups(puzzles)
    ]


def test_a_few_lines_are_one_group_without_their_shared_start() -> None:
    lines = [line("e4 c5 Nf3 d6"), line("e4 c5 Nf3 Nc6"), line("e4 c5 c3")]
    assert rows(lines) == [("1. e4 c5", "1. e4 c5", ["0: 2. Nf3 d6", "1: 2. Nf3 Nc6", "2: 2. c3"])]


def test_a_shared_start_ending_with_white_continues_with_black() -> None:
    lines = [line("e4 c5 Nf3"), line("e4 e5 Nf3")]
    assert rows(lines) == [("1. e4", "1. e4", ["0: 1...c5 2. Nf3", "1: 1...e5 2. Nf3"])]


def test_lines_sharing_no_move_show_every_move() -> None:
    assert rows([line("e4 e5"), line("d4 d5")]) == [("", "", ["0: 1. e4 e5", "1: 1. d4 d5"])]


def test_no_lines_no_groups() -> None:
    assert line_groups([]) == ()


def test_many_lines_split_where_they_branch() -> None:
    sicilian = [line(f"e4 c5 Nf3 {reply}") for reply in ("d6", "Nc6", "e6", "g6", "a6")]
    open_game = [line(f"e4 e5 Nf3 Nc6 {move}") for move in ("Bb5", "Bc4", "d4", "Nc3", "c3")]
    lines = sicilian + open_game
    assert len(lines) > SPLIT_ABOVE
    assert rows(lines) == [
        (
            "1. e4 c5 2. Nf3",
            "1. e4 c5 2. Nf3",
            [f"{i}: 2...{m}" for i, m in enumerate(("d6", "Nc6", "e6", "g6", "a6"))],
        ),
        (
            "1. e4 e5 2. Nf3 Nc6",
            "1...e5 2. Nf3 Nc6",
            [f"{i + 5}: 3. {m}" for i, m in enumerate(("Bb5", "Bc4", "d4", "Nc3", "c3"))],
        ),
    ]


def test_the_largest_group_splits_first_and_a_branch_reads_from_the_previous_group() -> None:
    # 1.e4 e5: twelve lines in two branches of six; 1.e4 c5: four lines (too few to split)
    lines = [line(f"e4 e5 Nf3 Nc6 Bb5 {reply}") for reply in ("a6", "Nf6", "d6", "f5", "g6", "Bc5")]
    lines += [
        line(f"e4 e5 Nf3 Nc6 Bc4 {reply}") for reply in ("Bc5", "Nf6", "Be7", "d6", "h6", "g6")
    ]
    lines += [line(f"e4 c5 Nf3 {reply}") for reply in ("d6", "Nc6", "e6", "g6")]
    groups = line_groups(lines)
    assert [(g.moves, g.branch, len(g.lines)) for g in groups] == [
        ("1. e4 e5 2. Nf3 Nc6 3. Bb5", "1. e4 e5 2. Nf3 Nc6 3. Bb5", 6),
        ("1. e4 e5 2. Nf3 Nc6 3. Bc4", "3. Bc4", 6),
        ("1. e4 c5 2. Nf3", "1...c5 2. Nf3", 4),
    ]


def test_a_split_never_makes_more_than_the_maximum_of_groups() -> None:
    replies = ["a6", "a5", "b6", "b5", "c6", "c5", "d6", "d5", "e6", "e5", "f6", "f5", "g6", "g5"]
    assert len(replies) > MAX_GROUPS
    lines = [line(f"e4 {reply} Nf3") for reply in replies]
    [group] = line_groups(lines)
    assert group.moves == "1. e4"
    assert [label.moves for label in group.lines] == [f"1...{r} 2. Nf3" for r in replies]


def test_every_line_keeps_a_move_of_its_own() -> None:
    lines = [line("e4 e5")] + [line(f"e4 e5 Nf3 {reply}") for reply in ("Nc6", "d6", "Nf6")]
    assert rows(lines) == [
        (
            "1. e4",
            "1. e4",
            ["0: 1...e5", "1: 1...e5 2. Nf3 Nc6", "2: 1...e5 2. Nf3 d6", "3: 1...e5 2. Nf3 Nf6"],
        ),
    ]
    duplicates = [line("e4 e5 Nf3")] * (SPLIT_ABOVE + 1)
    [group] = line_groups(duplicates)
    assert group.moves == "1. e4 e5" and {label.moves for label in group.lines} == {"2. Nf3"}


def test_lines_from_other_positions_are_grouped_apart() -> None:
    lines = [line(f"e4 {reply} Nf3 Nc6") for reply in ("e5", "c5", "e6", "d6", "d5")]
    lines += [
        line(moves, MIDDLEGAME)
        for moves in ("Bc4 Bc5 d3", "Bc4 Nf6 d3", "Bc4 Be7 d3", "Bb5 a6 Ba4", "Bb5 Nf6 O-O")
    ]
    groups = line_groups(lines)
    assert [(g.moves, g.branch, len(g.lines)) for g in groups] == [
        ("1. e4", "1. e4", 5),
        ("", "", 5),  # shares no move: the selector shows a rule
    ]
    assert groups[1].lines[0].moves == "3. Bc4 Bc5 4. d3"


def test_every_line_once_in_set_order_within_its_group() -> None:
    lines = [line(f"e4 e5 Nf3 Nc6 {move} a6") for move in ("Bb5", "Bc4", "d4")] * 3
    lines += [line(f"d4 d5 c4 {reply}") for reply in ("e6", "c6", "dxc4", "Nf6", "e5", "Bf5")]
    indexes = [[label.index for label in group.lines] for group in line_groups(lines)]
    assert sorted(i for group in indexes for i in group) == list(range(len(lines)))
    assert all(group == sorted(group) for group in indexes)
    assert [group[0] for group in indexes] == sorted(group[0] for group in indexes)
