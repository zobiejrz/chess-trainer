"""App-level pins: the app's own output around the chess library (native DESIGN §5.4, §5.6),
against `golden/app.json` and the service part of `golden/syzygy.json`.

These call app code and take no implementation fixture: they must pass unchanged through every
migration card. They build no chess objects themselves: boards come from the app (or from the
type of a board the app returns, so the test follows the app from python-chess to the native
core), moves from those boards.
"""

from __future__ import annotations

from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from chess_trainer.analysis import AnalysisTree, files
from chess_trainer.analysis.sources import line_game
from chess_trainer.endgames import pool as endgame_pool
from chess_trainer.setbuild.cli import main as wpset_main
from chess_trainer.setfile import (
    SetFileError,
    compress,
    decode_move,
    decode_payload,
    decode_position,
    encode_move,
    encode_position,
    loads,
)
from chess_trainer.storage import events, library, set_cache
from chess_trainer.tablebase import TablebaseService, Unsupported
from chesscore.golden import REPO, load

APP: Any = load("app.json")
SYZYGY: Any = load("syzygy.json")


def app_board(fen: str) -> Any:
    """A board of the type `setfile` works with (python-chess until card 06b, then native)."""
    board_type = type(decode_position(bytes.fromhex(APP["initial_position"])))
    return board_type(fen)


def tablebase_board(fen: str) -> Any:
    """A board of the type the endgame code hands the tablebase service: python-chess until
    card 07b, then native (native DESIGN §9.3, B2 and B11)."""
    data = (REPO / "tests" / "data" / "endgame_pool" / "small.wpend").read_bytes()
    return type(endgame_pool.loads(data).position(0).board)(fen)


# -- the analysis board's PGN ------------------------------------------------------------------


def apply(tree: AnalysisTree, op: Sequence[Any]) -> None:
    kind, *args = op
    if kind == "play":
        path = tuple(args[0])
        tree.play(path, tree.board(path).parse_uci(args[1]))
    elif kind == "play_line":
        path = tuple(args[0])
        board = tree.board(path)
        moves = []
        for uci in args[1]:
            moves.append(board.parse_uci(uci))
            board.push(moves[-1])
        tree.play_line(path, moves)
    elif kind == "comment":
        tree.set_comment(tuple(args[0]), args[1])
    elif kind == "nag":
        tree.toggle_nag(tuple(args[0]), args[1])
    elif kind == "shapes":
        tree.set_shapes(tuple(args[0]), [(t, h, c) for t, h, c in args[1]])
    elif kind == "headers":
        tree.set_headers(args[0])
    elif kind == "promote":
        tree.promote(tuple(args[0]))
    elif kind == "make_main_line":
        tree.make_main_line(tuple(args[0]))
    elif kind == "delete":
        tree.delete(tuple(args[0]))
    elif kind == "undo":
        tree.undo(())
    elif kind == "redo":
        tree.redo(())
    else:
        raise AssertionError(f"unknown op {kind}")


def copy_line(tree: AnalysisTree, path: tuple[int, ...]) -> str:
    """What "Copy PGN from here" puts on the clipboard (`ui/analysis/page.py` `copy_line`)."""
    end = tree.line_end(path)
    return str(line_game(tree.game.board(), tree.moves(end), tree.game.headers)) + "\n"


@pytest.mark.parametrize("case", APP["analysis"], ids=lambda c: c["name"])
def test_analysis_pgn(case: dict[str, Any]) -> None:
    """`AnalysisTree.pgn()` (Save, autosave, Copy PGN, every undo snapshot) and "Copy PGN from
    here", byte for byte (SPEC §15.1, native DESIGN §5.4 row 11)."""
    if "text" in case:
        loaded = files.load_game(case["text"])
        assert loaded.dropped == case["dropped"]
        tree = AnalysisTree(loaded.game)
    else:
        tree = AnalysisTree()
        for op, step in zip(case["ops"], case["steps"], strict=True):
            apply(tree, op)
            assert tree.pgn() == step
    assert tree.pgn() == case["pgn"]
    for path, text in case["copy_line"]:
        assert copy_line(tree, tuple(path)) == text


@pytest.mark.parametrize("case", APP["load"]["load_game"], ids=lambda c: repr(c["text"])[:50])
def test_loading_games(case: dict[str, Any]) -> None:
    """The analysis board's refusals (`PgnError` texts, incl. the impossible-FEN refusal of
    5c36d4b and python-chess's FEN messages inside them) and what loads."""
    if "error" in case:
        with pytest.raises(files.PgnError) as caught:
            files.load_game(case["text"], case["offset"])
        assert str(caught.value) == case["error"]
        return
    loaded = files.load_game(case["text"], case["offset"])
    assert loaded.dropped == case["dropped"]
    if "pgn_error" in case:  # accepted, then refused when the board is built (native DESIGN §5.6)
        with pytest.raises(ValueError) as refused:
            AnalysisTree(loaded.game).pgn()
        assert [type(refused.value).__name__, str(refused.value)] == case["pgn_error"]
    else:
        assert AnalysisTree(loaded.game).pgn() == case["pgn"]


@pytest.mark.parametrize("case", APP["load"]["fen_game"], ids=lambda c: repr(c["text"])[:50])
def test_pasted_fen(case: dict[str, Any]) -> None:
    game = files.fen_game(case["text"])
    assert (None if game is None else AnalysisTree(game).pgn()) == case["pgn"]


def test_looks_like_pgn() -> None:
    assert [[t, files.looks_like_pgn(t)] for t, _ in APP["load"]["looks_like_pgn"]] == APP["load"][
        "looks_like_pgn"
    ]


@pytest.mark.parametrize("case", APP["load"]["decode"], ids=lambda c: c["hex"][:16])
def test_decoded_files(case: dict[str, Any]) -> None:
    """UTF-8 (BOM dropped) or Latin-1 text, listed and loaded as the analysis board does."""
    text = files.decode(bytes.fromhex(case["hex"]))
    assert text == case["text"]
    listed = [
        [g.offset, g.white, g.black, g.event, g.date, g.result] for g in files.list_games(text)
    ]
    assert listed == case["games"]
    assert AnalysisTree(files.load_game(text).game).pgn() == case["pgn"]


# -- set files ---------------------------------------------------------------------------------


def outcome(call: Any) -> dict[str, Any]:
    try:
        result = call()
    except SetFileError as exc:
        return {"error": str(exc)}
    return {"ok": result.hex() if isinstance(result, bytes) else result}


def without_input(case: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in case.items() if k not in keys}


@pytest.mark.parametrize("case", APP["setfile"]["decode_position"], ids=lambda c: c["hex"])
def test_decoding_positions(case: dict[str, Any]) -> None:
    """`SetFileError` texts with `board.fen()` and `repr(board.status())` in them (the set
    manager lists them, native DESIGN §5.4 row 13), or the position, encoded again."""
    data = bytes.fromhex(case["hex"])
    assert outcome(lambda: encode_position(decode_position(data))) == without_input(case, "hex")


@pytest.mark.parametrize("case", APP["setfile"]["encode_position"], ids=lambda c: c["fen"])
def test_encoding_positions(case: dict[str, Any]) -> None:
    board = app_board(case["fen"])
    assert outcome(lambda: encode_position(board)) == without_input(case, "fen")


@pytest.mark.parametrize(
    "case", APP["setfile"]["moves"], ids=lambda c: f"{c.get('uci', c.get('index'))} {c['fen']}"
)
def test_move_indices_and_their_errors(case: dict[str, Any]) -> None:
    board = app_board(case["fen"])
    if "uci" in case:
        move = type(decode_move(board, 0)).from_uci(case["uci"])
        assert outcome(lambda: encode_move(board, move)) == without_input(case, "fen", "uci")
    else:
        assert outcome(lambda: decode_move(board, case["index"]).uci()) == without_input(
            case, "fen", "index"
        )


@pytest.mark.parametrize("case", APP["setfile"]["decode_payload"], ids=lambda c: c["hex"][-24:])
def test_decoding_payloads(case: dict[str, Any]) -> None:
    payload = bytes.fromhex(case["hex"])
    assert outcome(lambda: decode_payload(payload).name) == without_input(case, "hex")


def test_an_unexpected_decoder_error_is_a_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    """`storage.library`'s text for an exception the decoder did not expect (SPEC §4.2)."""

    def broken(payload: bytes) -> object:
        raise IndexError("list index out of range")

    monkeypatch.setattr(library, "decode_payload", broken)
    with pytest.raises(SetFileError) as caught:
        library._parse(compress(b"payload"))
    assert str(caught.value) == "cannot be decoded (IndexError: list index out of range)"


@pytest.mark.parametrize("case", APP["indices"], ids=lambda c: c["fen"])
def test_move_indices_and_the_set_cache_form(case: dict[str, Any]) -> None:
    """`.wpset` move indices (SPEC §3.6) and the decoded-set cache's 14 ints and move ints
    (SPEC §4.2, native DESIGN §5.4 rows 1-2) of decoded positions."""
    data = bytes.fromhex(case["position"])
    board = decode_position(data)
    assert board.fen() == case["fen"]
    moves = [decode_move(board, i) for i in range(len(case["moves"]))]
    assert [m.uci() for m in moves] == case["moves"]
    assert [encode_move(board, m) for m in moves] == list(range(len(moves)))
    with pytest.raises(SetFileError):
        decode_move(board, len(moves))
    assert set_cache.board_to_json(board) == case["fields"]
    assert encode_position(set_cache.board_from_json(case["fields"])) == data
    assert [set_cache.move_to_json(m) for m in moves] == case["move_ints"]
    assert [set_cache.move_from_json(v).uci() for v in case["move_ints"]] == case["moves"]


def test_bundled_sets_decode_to_the_same_cache_form() -> None:
    """Every bundled set's and opening's start positions, as the decoded-set cache stores them,
    match the positions' own §3.5 bytes (a cheap end-to-end check of rows 1-2)."""
    folders = [resources.files("chess_trainer.resources").joinpath(f) for f in ("sets", "openings")]
    for folder in folders:
        for item in sorted(folder.iterdir(), key=lambda i: i.name):
            if not item.name.endswith(".wpset"):
                continue
            for puzzle in loads(item.read_bytes()).puzzles[:50]:
                fields = set_cache.board_to_json(puzzle.position)
                again = set_cache.board_from_json(fields)
                assert encode_position(again) == encode_position(puzzle.position)
                assert set_cache.board_to_json(again) == fields


# -- the wpset CLI and the event log -----------------------------------------------------------


@pytest.mark.parametrize("case", APP["wpset"], ids=lambda c: c["command"])
def test_wpset_messages(
    case: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """wpset's stderr, with python-chess's FEN and move messages inside (SPEC §10)."""
    source = tmp_path / case["file"]
    source.write_text(case["text"], encoding="utf-8")
    status = wpset_main(
        [case["command"], str(source), "-o", str(tmp_path / "out.wpset"), "--new-id"]
    )
    assert status == case["status"]
    assert capsys.readouterr().err == case["stderr"]


@pytest.mark.parametrize("case", APP["uci"], ids=lambda c: repr(c["in"]))
def test_event_log_uci(case: dict[str, Any]) -> None:
    """`move_uci` as the event log normalises it (SPEC §5.4)."""
    if "error" in case:
        with pytest.raises(events.EventRejectedError) as caught:
            events._uci(case["in"])
        assert str(caught.value) == case["error"]
    else:
        assert events._uci(case["in"]) == case["out"]


# -- the tablebase service ---------------------------------------------------------------------


def judged(found: object) -> Any:
    if isinstance(found, Unsupported):
        return {"unsupported": [found.reason.value, found.detail]}
    name = getattr(found, "name", None)
    return found if name is None else name


@pytest.mark.parametrize("case", SYZYGY["service"], ids=lambda c: c["fen"])
def test_tablebase_service(tb: TablebaseService, case: dict[str, Any]) -> None:
    """`TablebaseService` results, and `classify_moves` in `legal_moves` order (SPEC §12.3)."""
    board = tablebase_board(case["fen"])
    assert tb.supports(board) == case["supports"]
    assert judged(tb.probe_wdl(board)) == case["probe_wdl"]
    assert judged(tb.probe_dtz(board)) == case["probe_dtz"]
    assert judged(tb.result(board)) == case["result"]
    classified = tb.classify_moves(board)
    if isinstance(classified, Unsupported):
        assert judged(classified) == case["classify"]
    else:
        assert [[e.move.uci(), e.result.name, e.dtz] for e in classified] == case["classify"]
    preserving = tb.result_preserving_moves(board)
    if isinstance(preserving, Unsupported):
        assert judged(preserving) == case["preserving"]
    else:
        assert [m.uci() for m in preserving] == case["preserving"]
    assert board.fen() == case["fen"]
