"""The analysis board's game tree: edits, undo, comments, NAGs, shapes (SPEC.md §15.2)."""

import io

import pytest

from chess_trainer import chesscore
from chess_trainer.analysis import AnalysisTree, comment_text, header_value, nag_suffix, player
from chess_trainer.analysis.tree import with_comment_text
from chess_trainer.chesscore import pgn

E4, E5, C5, NF3, NC6, D4 = (
    chesscore.Move.from_uci(u) for u in ("e2e4", "e7e5", "c7c5", "g1f3", "b8c6", "d2d4")
)


def tree_of(text: str) -> AnalysisTree:
    game = pgn.read_game(io.StringIO(text))
    assert game is not None
    return AnalysisTree(game)


def sans(tree: AnalysisTree) -> str:
    return tree.pgn().split("\n\n", 1)[1].strip()


def test_playing_follows_existing_moves_and_adds_new_ones_last() -> None:
    tree = AnalysisTree()
    assert tree.play((), E4) == (0,)
    assert tree.play((0,), E5) == (0, 0)
    assert tree.play((0,), E5) == (0, 0)  # already there: no edit
    assert tree.play((0,), C5) == (0, 1)
    assert sans(tree) == "1. e4 e5 ( 1... c5 ) *"
    with pytest.raises(ValueError):
        tree.play((), E5)


def test_a_line_is_one_undo_step() -> None:
    tree = AnalysisTree()
    tree.play_line((), [E4, E5])
    end = tree.play_line((), [E4, C5, NF3])
    assert end == (0, 1, 0)
    assert tree.undo(end) == ()
    assert sans(tree) == "1. e4 e5 *"
    with pytest.raises(ValueError):
        tree.play_line((), [E4, E4])


def test_promote_and_make_main_line_keep_the_nodes() -> None:
    tree = tree_of("1. e4 e5 (1... c5) (1... d5) 2. Nf3 *")
    node = tree.node((0, 2))
    assert tree.promote((0, 2)) == (0, 1)
    assert tree.node((0, 1)) is node
    assert tree.promote((0, 0, 0)) == (0, 0, 0)  # the main line: nothing above it
    assert tree.make_main_line((0, 1)) == (0, 0)
    assert sans(tree) == "1. e4 d5 ( 1... e5 2. Nf3 ) ( 1... c5 ) *"


def test_make_main_line_promotes_at_every_branch() -> None:
    tree = tree_of("1. e4 (1. d4 d5 (1... Nf6 2. c4)) e5 *")
    assert tree.make_main_line((1, 1, 0)) == (0, 0, 0)
    assert sans(tree) == "1. d4 ( 1. e4 e5 ) 1... Nf6 ( 1... d5 ) 2. c4 *"


def test_delete_removes_the_rest_of_the_line() -> None:
    tree = tree_of("1. e4 e5 (1... c5 2. Nf3) 2. Nf3 *")
    assert tree.delete((0, 1)) == (0,)
    assert sans(tree) == "1. e4 e5 2. Nf3 *"
    assert tree.delete(()) == ()


def test_navigation_helpers() -> None:
    tree = tree_of("1. e4 e5 (1... c5) (1... d5) 2. Nf3 *")
    assert tree.forward(()) == (0,)
    assert tree.forward((0, 2)) == (0, 2)
    assert tree.line_end((0,)) == (0, 0, 0)
    assert tree.sibling((0, 0), 1) == (0, 1)
    assert tree.sibling((0, 0), -1) == (0, 0)
    assert tree.sibling((0, 2), 1) == (0, 2)
    assert tree.moves((0, 0, 0)) == [E4, E5, NF3]
    assert len(tree.board((0, 0, 0)).move_stack) == 3


def test_comments_keep_their_commands() -> None:
    assert comment_text("[%clk 0:03:00] good  idea [%cal Ge2e4]") == "good idea"
    assert with_comment_text("[%clk 0:03:00] old", "new\ntext") == "[%clk 0:03:00] new text"
    tree = tree_of("1. e4 { [%clk 0:03:00] } *")
    tree.set_comment((0,), "Best by test")
    assert tree.node((0,)).comment == "[%clk 0:03:00] Best by test"
    tree.set_comment((), "A game comment")
    assert tree.pgn().split("\n\n", 1)[1].startswith("{ A game comment } 1. e4")


def test_a_closing_brace_never_enters_a_comment() -> None:
    assert with_comment_text("", "hello } world") == "hello world"
    tree = tree_of("1. e4 *")
    tree.set_comment((0,), "a } b")
    written = tree.node((0,)).comment
    assert written == "a b"
    tree.toggle_nag((0,), 1)  # an unrelated edit, then its undo re-reads the PGN
    tree.undo((0,))
    assert tree.node((0,)).comment == written
    assert tree_of(tree.pgn()).node((0,)).comment == written  # as saved


def test_nags_one_per_group() -> None:
    tree = tree_of("1. e4 *")
    tree.toggle_nag((0,), 1)
    tree.toggle_nag((0,), 2)
    tree.toggle_nag((0,), 16)
    assert tree.node((0,)).nags == {2, 16}
    tree.toggle_nag((0,), 16)
    assert tree.node((0,)).nags == {2}
    with pytest.raises(ValueError):
        tree.toggle_nag((), 1)
    assert nag_suffix({5, 16, 146}) == "!? ± $146"


def test_shapes_round_trip_through_the_pgn() -> None:
    tree = tree_of("1. e4 { keep } *")
    shapes = [(chesscore.E2, chesscore.E4, "green"), (chesscore.D4, chesscore.D4, "red")]
    tree.set_shapes((0,), shapes)
    again = tree_of(tree.pgn())
    assert sorted(again.shapes((0,))) == sorted(shapes)
    assert comment_text(again.node((0,)).comment) == "keep"
    before = len(tree.pgn())
    tree.set_shapes((0,), [])
    assert len(tree.pgn()) < before and tree.shapes((0,)) == []


def test_headers_keep_the_seven_tag_roster() -> None:
    tree = tree_of('[White "Kasparov"]\n[WhiteElo "2851"]\n\n1. e4 *')
    tree.set_headers({"White": "", "WhiteElo": "", "Event": "Casual"})
    headers = tree.game.headers
    assert headers["White"] == "?" and "WhiteElo" not in headers and headers["Event"] == "Casual"
    assert header_value(headers, "White") == ""
    assert player(
        tree_of('[Black "Anand"]\n[BlackElo "x"]\n\n*').game.headers, chesscore.BLACK
    ) == (
        "Anand",
        "",
    )


def test_undo_and_redo_restore_the_tree_and_mark_it_changed() -> None:
    tree = AnalysisTree()
    assert not tree.changed and not tree.can_undo
    tree.play((), E4)
    tree.set_comment((0,), "hi")
    assert tree.changed
    assert tree.undo((0,)) == (0,)
    assert comment_text(tree.node((0,)).comment) == ""
    assert tree.undo((0,)) == ()
    assert not tree.has((0,)) and tree.undo(()) is None
    assert tree.redo(()) == (0,)  # where the undo was made
    assert tree.redo((0,)) == (0,)
    assert comment_text(tree.node((0,)).comment) == "hi"
    tree.play((0,), E5)
    assert not tree.can_redo  # a new edit drops what could be redone
