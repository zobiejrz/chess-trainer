"""Analysis files: reading untrusted PGN, names, the autosave (SPEC.md §15.1)."""

import json
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.analysis import (
    AnalysisTree,
    AutosaveState,
    PgnError,
    existing_file,
    fen_game,
    file_name,
    file_stem,
    files,
    line_game,
    list_games,
    load_game,
    looks_like_pgn,
    read_autosave,
    read_pgn_file,
    save_pgn,
    write_autosave,
)

TWO_GAMES = (
    '[Event "One"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n\n'
    '[Event "Two"]\n[White "C"]\n[Black "D"]\n\n1. d4 d5 2. c4 *\n'
)


def test_text_is_utf8_else_latin1() -> None:
    assert files.decode('﻿[White "Réti"]'.encode()) == '[White "Réti"]'
    assert files.decode('[White "Réti"]'.encode("latin-1")) == '[White "Réti"]'


def test_games_are_listed_and_loaded_by_offset() -> None:
    games = list_games(TWO_GAMES)
    assert [(g.event, g.white, g.black, g.result) for g in games] == [
        ("One", "A", "B", "1-0"),
        ("Two", "C", "D", "*"),
    ]
    second = load_game(TWO_GAMES, games[1].offset).game
    assert [m.uci() for m in second.mainline_moves()] == ["d2d4", "d7d5", "c2c4"]
    assert list_games("") == []


def test_unusable_games_are_refused() -> None:
    with pytest.raises(PgnError, match="no game"):
        load_game("")
    with pytest.raises(PgnError, match="not standard chess"):
        load_game('[Variant "Atomic"]\n\n1. e4 *')
    with pytest.raises(PgnError, match="invalid FEN"):
        load_game('[FEN "nonsense"]\n[SetUp "1"]\n\n*')
    assert not load_game('[Variant "From Position"]\n\n1. e4 *').dropped


ROSTER = (
    '[Event "?"]\n[Site "?"]\n[Date "????.??.??"]\n[Round "?"]\n'
    '[White "?"]\n[Black "?"]\n[Result "*"]\n'
)
ENDGAME = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"


@pytest.mark.parametrize(
    ("variant", "fen"),
    [
        (" Standard ", None),
        ("Standard\t", None),
        ("\u00a0chess", None),  # a no-break space
        ("", None),
        ("   ", None),
        ("STANDARD", None),
        (" From Position ", None),
        (" from position ", ENDGAME),
        ("\u017ftandard", None),  # a long s, which casefolds to s
    ],
)
def test_every_standard_spelling_opens_as_standard_chess(
    tmp_path: Path, variant: str, fen: str | None
) -> None:
    """A `Variant` the check accepts is standard chess wherever a board is built (the tree,
    undo and redo, the autosave, a copied line), and is written back as read."""
    headers = f'[Variant "{variant}"]\n' + (f'[FEN "{fen}"]\n[SetUp "1"]\n' if fen else "")
    loaded = load_game(f"{headers}\n1. e4 *\n")
    assert not loaded.dropped
    tree = AnalysisTree(loaded.game)
    start = chesscore.Board(fen) if fen else chesscore.Board()
    assert tree.board(()) == start
    assert tree.pgn() == f"{ROSTER}{headers}\n1. e4 *\n"
    reply = next(iter(tree.board((0,)).legal_moves))
    assert tree.play((0,), reply) == (0, 0)
    assert tree.undo((0, 0)) == (0,) and tree.board((0,)).fullmove_number == 1
    assert tree.redo((0,)) == (0, 0) and tree.board((0, 0)).fullmove_number == 2
    write_autosave(tmp_path, tree.pgn(), AutosaveState(None, True, (0, 0), chesscore.WHITE))
    found = read_autosave(tmp_path)
    assert found is not None and found[0].board() == start
    line = str(line_game(tree.board(()), tree.moves((0, 0)), tree.game.headers))
    assert f'[Variant "{variant}"]\n' in line and "\n\n1. e4 " in line


def test_broken_variations_open_up_to_the_damage(tmp_path: Path) -> None:
    """The broken-PGN exception (native DESIGN §2, §12.4 classes 1 and 2): after an illegal move
    in a variation, a `)` too many ends the game, and moves of the parent line read in the
    variation's position stay as the core writes them; writing and reading back never raises
    and settles after one round."""
    unbalanced = load_game("1. e4 (1. d4 Qxd2) e5 ) Nc6 *")
    assert unbalanced.dropped
    assert AnalysisTree(unbalanced.game).pgn().endswith("\n\n1. e4 ( 1. d4 ) 1... e5 *\n")
    misplaced = load_game("1. e4 (1. Nf3 Qxd2) Nc6 2. Ne5 Nf6 *")
    assert misplaced.dropped
    tree = AnalysisTree(misplaced.game)
    assert [m.uci() for m in tree.moves((0, 0, 0, 0))] == ["e2e4", "b8c6", "f3e5", "g8f6"]
    saved = tree.pgn()
    assert saved.endswith("\n\n1. e4 ( 1. Nf3 ) 1... Nc6 2. f3e5 Nf6 *\n")
    tree.toggle_nag((0,), 1)
    assert tree.undo((0,)) == (0,)  # the snapshot reads back without the misplaced moves
    assert tree.pgn().endswith("\n\n1. e4 ( 1. Nf3 ) 1... Nc6 *\n")
    write_autosave(tmp_path, saved, AutosaveState(None, True, (), chesscore.WHITE))
    found = read_autosave(tmp_path)
    assert found is not None
    again = AnalysisTree(found[0]).pgn()
    assert again == tree.pgn() and AnalysisTree(load_game(again).game).pgn() == again


KINGLESS = '[FEN "4k3/8/8/8/8/8/8/R7 w - - 0 1"]\n[SetUp "1"]\n\n1. Ra8+ *\n'


def test_a_game_from_an_impossible_position_is_refused() -> None:
    with pytest.raises(PgnError, match=r"invalid FEN \(not a legal position: no white king\)"):
        load_game(KINGLESS)  # parses, and python-chess finds legal moves in it
    assert looks_like_pgn(KINGLESS)  # a paste: its header makes it PGN, refused when opened
    fen = "4k3/8/8/8/8/8/8/R3K3 w Q - 0 1"
    loaded = load_game(f'[FEN "{fen}"]\n[SetUp "1"]\n\n1. Ra8+ *')
    assert loaded.game.board().fen() == fen and not loaded.dropped
    assert [m.uci() for m in loaded.game.mainline_moves()] == ["a1a8"]


def test_illegal_moves_are_left_out() -> None:
    loaded = load_game("1. e4 e5 2. Qxe7 Nc6 *")
    assert loaded.dropped
    assert len(list(loaded.game.mainline_moves())) == 2


def test_a_fen_is_one_valid_position() -> None:
    fen = "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1"
    game = fen_game(f"  {fen}\n")
    assert game is not None and game.headers["FEN"] == fen and game.headers["SetUp"] == "1"
    assert fen_game(f"{fen}\n{fen}") is None
    assert fen_game("not a fen") is None
    assert fen_game("8/8/8/8/8/8/8/8 w - - 0 1") is None  # no kings
    assert fen_game("4k3/8/8/8/8/8/8/R7 w - - 0 1") is None  # no white king


def test_pgn_is_recognised_by_headers_or_moves() -> None:
    assert looks_like_pgn('[Event "x"]')
    assert looks_like_pgn("1. e4 e5")
    assert not looks_like_pgn("hello world")


def test_file_names_are_made_safe() -> None:
    assert file_name("  My: game? ") == "My_ game_.pgn"
    assert file_name("game.PGN") == "game.pgn"
    assert file_name("x" * 150) == "x" * 100 + ".pgn"
    # Windows device names are not files, with any extension (§15.1)
    assert file_name("con") == "con_.pgn"
    assert file_name("Aux.pgn") == "Aux_.pgn"
    assert file_name("com1.game") == "com1_.game.pgn"
    assert file_name("nul .x") == "nul_.x.pgn"
    assert file_name("lpt9 ") == "lpt9_.pgn"
    assert file_name("console") == "console.pgn"
    assert file_name("com10") == "com10.pgn"
    with pytest.raises(ValueError):
        file_name(" ... ")
    assert file_stem("Ruy.pgn") == "Ruy"


def test_existing_files_are_found_ignoring_case(tmp_path: Path) -> None:
    save_pgn(tmp_path / "Ruy.pgn", "*\n")
    found = existing_file(tmp_path, "ruy.PGN")
    assert found is not None and found.name == "Ruy.pgn"
    assert existing_file(tmp_path, "other.pgn") is None
    assert existing_file(tmp_path / "missing", "x.pgn") is None


def test_large_or_missing_files_are_problems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(PgnError):
        read_pgn_file(tmp_path / "missing.pgn")
    path = tmp_path / "big.pgn"
    path.write_bytes(b"1. e4 *")
    monkeypatch.setattr(files, "MAX_FILE_BYTES", 3)
    with pytest.raises(PgnError, match="larger"):
        read_pgn_file(path)


def test_autosave_round_trip(tmp_path: Path) -> None:
    assert read_autosave(tmp_path) is None
    tree = AnalysisTree()
    tree.play_line((), [chesscore.Move.from_uci("e2e4"), chesscore.Move.from_uci("e7e5")])
    state = AutosaveState("Ruy.pgn", True, (0, 0), chesscore.BLACK)
    write_autosave(tmp_path, tree.pgn(), state)
    found = read_autosave(tmp_path)
    assert found is not None
    game, read = found
    assert read == state
    assert len(list(game.mainline_moves())) == 2
    assert (tmp_path / ".autosave.pgn").read_text(encoding="utf-8").endswith("*\n")


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"file": "../escape.pgn"},
        {"changed": "yes"},
        {"node": [0, -1]},
        {"node": [True]},
        {"orientation": "red"},
    ],
)
def test_a_damaged_autosave_is_ignored(tmp_path: Path, change: dict[str, object]) -> None:
    write_autosave(tmp_path, "*\n", AutosaveState(None, False, (), chesscore.WHITE))
    path = tmp_path / ".autosave.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, **change}), encoding="utf-8")
    assert read_autosave(tmp_path) is None


def test_an_autosave_without_its_pgn_is_ignored(tmp_path: Path) -> None:
    write_autosave(tmp_path, "*\n", AutosaveState(None, False, (), chesscore.WHITE))
    (tmp_path / ".autosave.pgn").unlink()
    assert read_autosave(tmp_path) is None


def test_an_autosave_from_an_impossible_position_is_ignored(tmp_path: Path) -> None:
    write_autosave(tmp_path, KINGLESS, AutosaveState(None, False, (), chesscore.WHITE))
    assert read_autosave(tmp_path) is None
