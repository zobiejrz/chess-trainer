"""The analysis board page (SPEC.md §15): editing, files, autosave, the engine."""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMenu
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.analysis import AnalysisTree, NodePath, comment_text, from_line, line_game
from chess_trainer.chesscore import engine as uci_engine
from chess_trainer.chesscore import pgn
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.player_eval.positions import position_key
from chess_trainer.settings import SettingsStore
from chess_trainer.ui.analysis.dialogs import Unsaved
from chess_trainer.ui.analysis.move_text import move_text_html
from chess_trainer.ui.analysis.page import AnalysisPage
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.sound import SoundService

TWO_GAMES = '[White "A"]\n\n1. e4 e5 *\n\n[White "C"]\n\n1. d4 d5 2. c4 *\n'


class FakeDialogs:
    def __init__(self) -> None:
        self.unsaved = Unsaved.DISCARD
        self.asked_unsaved: list[str] = []
        self.files: list[Path | None] = []
        self.picks: list[int | None] = []
        self.names: list[str | None] = []
        self.replace = True
        self.info: dict[str, str] | None = None
        self.errors: list[str] = []

    def ask_unsaved(self, name: str) -> Unsaved:
        self.asked_unsaved.append(name)
        return self.unsaved

    def choose_pgn(self, folder: Path) -> Path | None:
        return self.files.pop(0)

    def pick_game(self, games: Sequence[str]) -> int | None:
        return self.picks.pop(0)

    def ask_name(self, suggested: str) -> str | None:
        return self.names.pop(0)

    def confirm_replace(self, name: str) -> bool:
        return self.replace

    def edit_info(self, headers: Mapping[str, str]) -> dict[str, str] | None:
        return self.info

    def error(self, title: str, text: str) -> None:
        self.errors.append(text)


class FakeAnalysis:
    def __init__(self, board: chesscore.Board, multipv: int) -> None:
        self.board, self.multipv = board, multipv
        self.stopped = threading.Event()

    def __enter__(self) -> FakeAnalysis:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def stop(self) -> None:
        self.stopped.set()

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        moves = sorted(self.board.legal_moves, key=lambda m: m.uci())
        for index in range(1, self.multipv + 1):
            first = moves[index - 1]
            after = self.board.copy()
            after.push(first)
            reply = min(after.legal_moves, key=lambda m: m.uci())
            score = uci_engine.PovScore(uci_engine.Cp(30 - index), self.board.turn)
            yield {"depth": 20, "multipv": index, "score": score, "pv": [first, reply]}
        self.stopped.wait(5)


class FakeEngine:
    def __init__(self) -> None:
        self.id = {"name": "Fake 1"}
        self.searches: list[FakeAnalysis] = []

    def configure(self, options: Mapping[str, Any]) -> None:
        pass

    def analysis(self, board: chesscore.Board, *, multipv: int) -> FakeAnalysis:
        self.searches.append(FakeAnalysis(board, multipv))
        return self.searches[-1]

    def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
        score = uci_engine.PovScore(uci_engine.Cp(5), board.turn)
        return [{"score": score, "pv": [min(board.legal_moves, key=lambda m: m.uci())]}]

    def quit(self) -> None:
        pass


@pytest.fixture
def engine_file(tmp_path: Path) -> Path:
    path = tmp_path / "engine"
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def pieces() -> PieceSetScan:
    return scan_renderable(None)


def make_page(
    qtbot: QtBot,
    folder: Path,
    pieces: PieceSetScan,
    *,
    engine: Path | None = None,
    dialogs: FakeDialogs | None = None,
    fake: FakeEngine | None = None,
    shown: bool = True,
) -> tuple[AnalysisPage, FakeDialogs, SettingsStore]:
    settings = SettingsStore(None)
    settings.update(
        animation_ms=0,
        stockfish_path=str(engine) if engine else str(folder / "no-engine"),
        engine_threads=2,
    )
    dialogs = dialogs or FakeDialogs()
    fake = fake or FakeEngine()
    page = AnalysisPage(
        folder,
        settings,
        SoundService(lambda: settings.current),
        pieces,
        dialogs=dialogs,
        live_engine=lambda _path: fake,
        pass_engine=lambda _path: fake,
    )
    qtbot.addWidget(page)
    if shown:
        page.show()
        qtbot.waitExposed(page)
    return page, dialogs, settings


def play(page: AnalysisPage, *uci: str) -> None:
    """Moves made on the board by the user."""
    for text in uci:
        move = chesscore.Move.from_uci(text)
        page.board.play_move(move, animate=False)
        page.board.move_made.emit(move)


def shown(page: AnalysisPage) -> NodePath:
    return page.path


def san(page: AnalysisPage, path: NodePath) -> str:
    board = page.tree.board(path[:-1])
    return board.san(page.tree.moves(path)[-1])


def plain(html: str) -> str:
    from PySide6.QtGui import QTextDocument

    document = QTextDocument()
    document.setHtml(html)
    return document.toPlainText()


def test_moves_on_the_board_build_the_tree(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    page.go_to((0,))
    play(page, "c7c5")
    assert shown(page) == (0, 1)
    assert page.tree.changed and page.name_label.text().startswith("●")
    page.go_to((0,))
    play(page, "e7e5")  # an existing move is followed, not added again
    assert shown(page) == (0, 0)
    assert page.tree.pgn().endswith("1. e4 e5 ( 1... c5 ) *\n")
    assert "1. e4 e5 (1… c5)" in page.move_text.toPlainText()
    assert page.opening_label.text().startswith("B20 Sicilian") is False  # e5 is shown
    page.go_to((0, 1))
    assert page.opening_label.text().startswith("B20 Sicilian Defense")


def test_navigation_follows_the_lines(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5", "g1f3")
    page.go_to(())
    assert not page.previous_button.isEnabled() and page.forward_button.isEnabled()
    page.forward_button.click()
    assert shown(page) == (0,) and page.board.board().move_stack == [
        chesscore.Move.from_uci("e2e4")
    ]
    page.last_button.click()
    assert shown(page) == (0, 0, 0) and not page.forward_button.isEnabled()
    page.previous_button.click()
    assert shown(page) == (0, 0)
    page.first_button.click()
    assert shown(page) == () and page.board.board() == chesscore.Board()


def test_the_move_text_puts_two_alternatives_on_rows() -> None:
    game = pgn.read_game(
        __import__("io").StringIO("1. e4 e5 (1... c5 2. Nf3) 2. Nf3 (2. Nc3) (2. f4 exf4) Nc6 *")
    )
    assert game is not None
    text = plain(move_text_html(AnalysisTree(game), (0, 0), ("#ffff00", "#000000"), "#888888"))
    assert text.splitlines() == [
        "1. e4 e5 (1… c5 2. Nf3) 2. Nf3",
        "2. Nc3",
        "2. f4 exf4",
        "2… Nc6",
    ]


def test_comments_and_nags_are_edits(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    assert all(button.isEnabled() for button in page.nag_buttons.values())
    page.comment_edit.setPlainText("A classic")
    page.go_to((0,))  # leaving the move commits its comment
    assert comment_text(page.tree.node((0, 0)).comment) == "A classic"
    page.nag_buttons[1].click()
    page.nag_buttons[16].click()
    assert page.tree.node((0,)).nags == {1, 16} and page.nag_buttons[1].isChecked()
    assert "e4! ±" in page.move_text.toPlainText()
    page.undo_action.trigger()
    assert page.tree.node((0,)).nags == {1}
    page.redo_action.trigger()
    assert page.tree.node((0,)).nags == {1, 16}
    page.go_to(())
    assert not any(button.isEnabled() for button in page.nag_buttons.values())


def test_shapes_belong_to_their_move(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    page.board.annotations().toggle_arrow(chesscore.G1, chesscore.F3, AnnotationColor.GREEN)
    page.board.annotations_changed.emit()
    assert page.tree.shapes((0, 0)) == [(chesscore.G1, chesscore.F3, "green")]
    page.go_to((0,))
    assert not page.board.annotations()
    page.go_to((0, 0))
    assert page.board.annotations().arrows == {(chesscore.G1, chesscore.F3): AnnotationColor.GREEN}


def test_restructuring_keeps_the_shown_move(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    page.go_to((0,))
    play(page, "c7c5", "g1f3")
    assert shown(page) == (0, 1, 0)
    page.make_main_line((0, 1))
    assert shown(page) == (0, 0, 0) and san(page, (0, 0)) == "c5"
    page.delete_from((0, 0))
    assert shown(page) == (0,) and len(page.tree.node((0,)).variations) == 1
    page.undo()
    assert san(page, (0, 0)) == "c5"


def test_a_move_menu_frees_itself_once_closed(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    """Each right-click on a move builds a menu; once it closes it is freed, so menus do not
    pile up on the page, and the chosen action still runs."""
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    page.go_to((0,))
    play(page, "c7c5")
    page.move_text.menu_requested.emit((0, 1), QPoint(0, 0))
    [menu] = page.findChildren(QMenu, options=Qt.FindChildOption.FindDirectChildrenOnly)[-1:]
    promote = next(a for a in menu.actions() if a.text() == "Promote variation")
    menu.hide()
    promote.trigger()
    assert san(page, (0, 0)) == "c5"
    qtbot.waitUntil(lambda: not shiboken6.isValid(menu))


def test_save_binds_the_analysis_to_a_file(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, dialogs, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4")
    dialogs.names = ["My: game"]
    assert page.save()
    path = tmp_path / "My_ game.pgn"
    assert path.read_text(encoding="utf-8").endswith("1. e4 *\n")
    assert page.file == "My_ game.pgn" and not page.tree.changed
    assert page.name_label.text() == "My_ game"
    play(page, "e7e5")
    assert page.save()  # bound: no name asked
    assert path.read_text(encoding="utf-8").endswith("1. e4 e5 *\n")
    dialogs.names = ["my_ GAME"]
    dialogs.replace = False
    page.file = None
    assert not page.save_as()  # another analysis's file is only replaced when confirmed
    dialogs.names = [" .. "]
    assert not page.save_as() and dialogs.errors


def test_the_autosave_brings_the_analysis_back(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, dialogs, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    dialogs.names = ["Open game"]
    page.save()
    play(page, "g1f3")
    page.go_to((0, 0))
    page.flip()
    page.autosave()
    again, _, _ = make_page(qtbot, tmp_path, pieces)
    assert again.file == "Open game.pgn" and again.tree.changed
    assert again.path == (0, 0) and again.board.orientation() == chesscore.BLACK
    assert len(list(again.tree.game.mainline_moves())) == 3


def test_a_page_never_shown_writes_no_autosave(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces, shown=False)
    page.shutdown()
    assert not (tmp_path / ".autosave.pgn").exists()


def test_opening_a_file_picks_one_of_its_games(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    folder = tmp_path / "analysis"
    folder.mkdir()
    page, dialogs, _ = make_page(qtbot, folder, pieces)
    elsewhere = tmp_path / "games.pgn"
    elsewhere.write_text(TWO_GAMES, encoding="utf-8")
    dialogs.files, dialogs.picks = [elsewhere], [1]
    page.open_file()
    assert [m.uci() for m in page.tree.game.mainline_moves()] == ["d2d4", "d7d5", "c2c4"]
    assert page.file is None and page.suggested_name == "games"  # an import: unbound
    inside = folder / "one.pgn"
    inside.write_text("1. f4 *\n", encoding="utf-8")
    dialogs.files = [inside]
    page.open_file()
    assert page.file == "one.pgn"
    broken = folder / "bad.pgn"
    broken.write_text('[Variant "Atomic"]\n\n1. e4 *', encoding="utf-8")
    dialogs.files = [broken]
    page.open_file()
    assert page.file == "one.pgn" and "not standard chess" in dialogs.errors[-1]


def test_a_padded_standard_variant_opens_from_a_file_and_a_paste(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    """`[Variant " Standard "]` is standard chess (§15.1): it opens, and is saved as read."""
    text = '[Event "?"]\n[Site "?"]\n[Date "????.??.??"]\n[Round "?"]\n[White "?"]\n'
    text += '[Black "?"]\n[Result "*"]\n[Variant " Standard "]\n\n1. e4 e5 *\n'
    page, dialogs, _ = make_page(qtbot, tmp_path, pieces)
    path = tmp_path / "padded.pgn"
    path.write_text(text, encoding="utf-8")
    dialogs.files = [path]
    page.open_file()
    assert dialogs.errors == [] and page.file == "padded.pgn" and not page.tree.changed
    assert [m.uci() for m in page.tree.game.mainline_moves()] == ["e2e4", "e7e5"]
    assert not page.status_label.isVisible()
    assert page.save()
    assert path.read_text(encoding="utf-8") == text
    QGuiApplication.clipboard().setText(text)
    page.paste()
    assert page.file is None and page.tree.changed and not page.status_label.isVisible()
    assert page.path == () and page.tree.board(()) == chesscore.Board()
    page.copy_line((0, 0))
    assert QGuiApplication.clipboard().text() == text


def test_unsaved_changes_are_asked_about(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, dialogs, _ = make_page(qtbot, tmp_path, pieces)
    page.new_analysis()
    assert dialogs.asked_unsaved == []  # nothing to lose
    play(page, "e2e4")
    dialogs.unsaved = Unsaved.CANCEL
    page.new_analysis()
    assert page.tree.has((0,))
    dialogs.unsaved = Unsaved.SAVE
    dialogs.names = [None]  # the save is cancelled: so is the new analysis
    page.new_analysis()
    assert page.tree.has((0,))
    dialogs.unsaved = Unsaved.DISCARD
    page.new_analysis()
    assert not page.tree.has((0,)) and not page.tree.changed


def test_paste_a_fen_or_a_pgn(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("hello")
    page.paste()
    assert page.status_label.text() == "The clipboard holds no FEN or PGN."
    fen = "8/8/8/4k3/8/8/4P3/4K3 b - - 0 1"
    clipboard.setText(fen)
    page.paste()
    assert page.tree.game.headers["FEN"] == fen and page.board.orientation() == chesscore.BLACK
    assert page.tree.changed and not page.status_label.isVisible()
    clipboard.setText("1. e4 e5 2. Qxe7 *")
    page.paste()
    assert len(list(page.tree.game.mainline_moves())) == 2
    assert page.status_label.text() == "Some moves were not legal and were left out."
    page.copy_fen()
    assert clipboard.text() == chesscore.STARTING_FEN
    page.copy_pgn()
    assert clipboard.text().endswith("1. e4 e5 *\n")


def test_game_info_edits_the_headers(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, dialogs, settings = make_page(qtbot, tmp_path, pieces)
    assert not page.players_label.isVisible()
    dialogs.info = {"White": "Carlsen", "WhiteElo": "2830", "Black": "", "Event": "Blitz"}
    page.edit_info()
    assert page.players_label.text() == "Carlsen (2830) \u2013 ?"
    assert page.tree.game.headers["Black"] == "?"
    settings.update(
        streamer_mode=True,
        extra={
            "player_eval": {
                "players": [{"platform": "lichess", "username": "carlsen", "platform_id": "c"}]
            }
        },
    )
    assert page.players_label.text() == "Ca******** (2830) \u2013 ?"
    dialogs.info = {"White": "Carlsen", "WhiteElo": "2830", "Black": "Nakamura"}
    page.edit_info()
    assert page.players_label.text() == "Ca******** (2830) \u2013 **********"
    dialogs.info = {"White": "Firouzja", "Black": "Nakamura"}
    page.edit_info()
    assert page.players_label.text() == "Firouzja (2830) \u2013 Nakamura"  # not a player's game


def test_open_in_analysis_board(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    moves = [chesscore.Move.from_uci(u) for u in ("e2e4", "e7e5", "g1f3")]
    opened = from_line(chesscore.Board(), moves, 2, chesscore.BLACK, "Puzzle 4")
    assert page.open_opened(opened)
    assert shown(page) == (0, 0) and page.file is None and not page.tree.changed
    assert page.board.orientation() == chesscore.BLACK and page.suggested_name == "Puzzle 4"


def test_the_engine_shows_lines_the_bar_and_the_best_move(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan, engine_file: Path
) -> None:
    fake = FakeEngine()
    page, _, settings = make_page(qtbot, tmp_path, pieces, engine=engine_file, fake=fake)
    qtbot.waitUntil(lambda: page.engine_box.line_labels[2].isVisible())
    assert page.engine_box.info_label.text() == "Fake 1 · Depth 20"
    assert page.engine_box.line_labels[0].toolTip() == "1. a3 a5"
    assert page.eval_bar.value is not None and page.eval_bar.value.white_cp == 29
    assert page.board.fixed_arrows() == [(chesscore.A2, chesscore.A3, AnnotationColor.BLUE)]
    page.engine_box.move_chosen.emit(1, 2)  # play the second line's two moves
    assert [m.uci() for m in page.tree.moves(page.path)] == ["a2a4", "a7a5"]
    qtbot.waitUntil(lambda: len(fake.searches) >= 2)
    assert fake.searches[0].stopped.is_set()
    page.toggle_engine()
    assert not settings.current.analysis_engine
    assert page.board.fixed_arrows() == [] and not page.engine_box.line_labels[0].isVisible()
    qtbot.waitUntil(lambda: fake.searches[-1].stopped.is_set())
    page.shutdown()


def test_shutting_down_stops_a_search_still_starting(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan, engine_file: Path
) -> None:
    """The window closes while the engine starts its search: the search still stops, instead of
    searching until the app exits."""
    entered, gate = threading.Event(), threading.Event()

    class Endless(FakeAnalysis):
        def __iter__(self) -> Iterator[Mapping[str, Any]]:
            self.stopped.wait(60)  # like a real engine's search without limit
            yield from ()

    class Starting(FakeEngine):
        def analysis(self, board: chesscore.Board, *, multipv: int) -> FakeAnalysis:
            entered.set()
            gate.wait(5)
            self.searches.append(Endless(board, multipv))
            return self.searches[-1]

    fake = Starting()
    page, _, _ = make_page(qtbot, tmp_path, pieces, engine=engine_file, fake=fake)
    assert entered.wait(5)
    page.shutdown(timeout_s=0)
    gate.set()
    qtbot.waitUntil(lambda: bool(fake.searches))
    assert fake.searches[0].stopped.wait(5)


def test_no_engine_starts_after_shutting_down(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan, engine_file: Path
) -> None:
    """The window hides after its pages shut down, telling the page its window changed: no
    search starts then, since nothing would ever end its engine."""
    page, _, _ = make_page(qtbot, tmp_path, pieces, engine=engine_file)
    assert page._live is not None
    page.shutdown()
    page.close()
    assert page._live is None and page._pass is None


def test_without_an_engine_the_box_says_so(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan
) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    assert page.engine_box.message_label.text().startswith("No engine to analyse with.")
    page.open_opened(
        from_line(chesscore.Board("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1"), [], 0, chesscore.WHITE, "mate")
    )
    assert page.engine_box.message_label.text() == "Checkmate"


def test_copying_a_line(qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan) -> None:
    page, _, _ = make_page(qtbot, tmp_path, pieces)
    play(page, "e2e4", "e7e5")
    page.go_to((0,))
    play(page, "c7c5", "g1f3")
    page.copy_line((0, 1))
    text = QApplication.clipboard().text()
    assert text.endswith("1. e4 c5 2. Nf3 *\n")
    assert str(line_game(chesscore.Board(), [])).endswith("*")


def test_the_quick_pass_pauses_while_the_page_is_hidden(
    qtbot: QtBot, tmp_path: Path, pieces: PieceSetScan, engine_file: Path
) -> None:
    gate = threading.Event()
    searched: list[str] = []

    class Gated(FakeEngine):
        def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
            searched.append(board.epd())
            if len(board.move_stack) > 1:
                gate.wait(5)  # the pass is under way when the page is left
            return super().analyse(board, limit, multipv=multipv)

    page, _, _ = make_page(qtbot, tmp_path, pieces, engine=engine_file, fake=Gated())
    line = [chesscore.Move.from_uci(m) for m in ("e2e4", "e7e5", "g1f3", "b8c6", "f1b5")]
    page.open_opened(from_line(chesscore.Board(), line, 0, chesscore.WHITE, "line"))
    qtbot.waitUntil(lambda: len(searched) >= 3)
    first = page._pass
    page.hide()
    assert first is not None and page._pass is None and page._pass_due  # cancelled, kept due
    gate.set()
    assert first.wait(5)
    qtbot.wait(50)  # its last results arrive while the page is hidden
    known = len(searched)
    page.show()
    boards = _line_boards(line)
    qtbot.waitUntil(lambda: all(page.known.get(position_key(b)) is not None for b in boards))
    assert page._pass is not None
    assert len(searched) - known < len(boards)  # what was searched before is not again
    page.shutdown()


def _line_boards(line: list[chesscore.Move]) -> list[chesscore.Board]:
    board = chesscore.Board()
    boards = [board.copy()]
    for move in line:
        board.push(move)
        boards.append(board.copy())
    return boards
