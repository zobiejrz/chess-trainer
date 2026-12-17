"""The About dialog of a puzzle set, an opening and a folder (SPEC §8, §14.10)."""

import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.i18n import format_day_month_year_time
from chess_trainer.openings.about import EcoInfo, EcoName, FolderInfo, OpeningInfo
from chess_trainer.storage.set_info import (
    DEFINED_KEYS,
    GeneralInfo,
    MistakesInfo,
    SectionInfo,
    SetInfo,
    TechnicalInfo,
)
from chess_trainer.ui.set_info_dialog import MISSING, SetInfoDialog

SET_ID = uuid.UUID("05e70001-0000-4000-8000-000000000001")
FOLDER_ID = uuid.UUID("f0000000-0000-4000-8000-000000000001")
DIGEST = "0123456789abcdef" * 4
LINES = "fedcba9876543210" * 4
MODIFIED = 1_700_000_000_000
FIRST_SEEN = 1_790_000_000_000


def general(**defined: str) -> GeneralInfo:
    return GeneralInfo(
        "Tactics",
        tuple((key, defined.get(key)) for key in DEFINED_KEYS),
        (SectionInfo("Warm-up", "Easy", 1), SectionInfo("Main", "Hard", 1200)),
        (("event", "Club night"),),
    )


def technical(path: Path | None) -> TechnicalInfo:
    return TechnicalInfo(
        SET_ID,
        "1.1",
        path,
        31_346,
        None if path is None else MODIFIED,
        FIRST_SEEN,
        DIGEST,
        LINES,
    )


def dialog(
    qtbot: QtBot, content: SetInfo | OpeningInfo | FolderInfo, opened: list[Path] | None = None
) -> SetInfoDialog:
    """The dialog; "Show in file manager" appends to `opened`."""
    shown = SetInfoDialog(content, open_folder=(opened if opened is not None else []).append)
    qtbot.addWidget(shown)
    return shown


def moment(ts_ms: int) -> str:
    return format_day_month_year_time(datetime.fromtimestamp(ts_ms / 1000))


def test_a_user_puzzle_set(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "sets" / "tactics.wpset"
    opened: list[Path] = []
    shown = dialog(qtbot, SetInfo(general(source="chessreps.com"), technical(path)), opened)
    assert shown.windowTitle() == "About Tactics"
    assert [label.text() for label in shown.section_titles] == ["General", "Technical"]
    assert shown.value("name") == "Tactics"
    assert shown.value("source") == "chessreps.com"
    for missing in ("description", "author", "license", "created"):
        assert shown.value(missing) == MISSING  # a defined field the file lacks
    assert shown.value("sections") == "Warm-up · Easy · 1 puzzle\nMain · Hard · 1,200 puzzles"
    assert shown.value("custom:event") == "Club night"
    assert "side" not in shown.values and "trunk" not in shown.values  # openings only

    assert shown.value("set_id") == str(SET_ID)
    assert shown.value("version") == "1.1"
    assert shown.value("kind") == "File"
    assert shown.value("file_name") == "tactics.wpset"
    assert shown.value("path") == str(path)
    assert shown.value("size") == "31 KB"
    assert shown.value("modified") == moment(MODIFIED)
    assert shown.value("first_seen") == moment(FIRST_SEEN)
    assert shown.value("content_digest") == "0123456789ab…"
    assert shown.values["content_digest"].toolTip() == DIGEST
    assert shown.value("lines_digest") == "fedcba987654…"

    clipboard = QGuiApplication.clipboard()
    shown.copy_buttons["content_digest"].click()
    assert clipboard.text() == DIGEST
    shown.copy_buttons["set_id"].click()
    assert clipboard.text() == str(SET_ID)
    shown.copy_buttons["path"].click()
    assert clipboard.text() == str(path)
    assert shown.show_button is not None
    shown.show_button.click()
    assert opened == [path.parent]


def test_a_built_in_set_has_no_file(qtbot: QtBot) -> None:
    shown = dialog(qtbot, SetInfo(general(license="CC0-1.0"), technical(None)))
    assert shown.value("license") == "CC0-1.0"
    assert shown.value("kind") == "Built into the app"
    assert shown.value("path") == "Built in" and shown.value("file_name") == MISSING
    assert shown.value("modified") == MISSING and shown.value("size") == "31 KB"
    assert shown.show_button is None and "path" not in shown.copy_buttons


def test_an_opening(qtbot: QtBot, tmp_path: Path) -> None:
    long = "A repertoire for club players. " * 20
    info = OpeningInfo(
        SetInfo(general(description=long), technical(tmp_path / "ruy.wpset")),
        chesscore.WHITE,
        chesscore.STARTING_FEN,
        EcoInfo(
            "C60 Ruy Lopez",
            (EcoName("C65 Ruy Lopez: Berlin Defense", 12), EcoName("C70 Morphy Defense", 1)),
        ),
    )
    shown = dialog(qtbot, info)
    assert [label.text() for label in shown.section_titles] == ["General", "ECO", "Technical"]
    assert shown.value("side") == "White"
    assert shown.value("description") == long and shown.values["description"].wordWrap()
    assert shown.value("fen") == chesscore.STARTING_FEN
    shown.copy_buttons["fen"].click()
    assert QGuiApplication.clipboard().text() == chesscore.STARTING_FEN
    assert shown.value("sections") == "Warm-up · Easy · 1 line\nMain · Hard · 1,200 lines"
    assert shown.value("trunk") == "C60 Ruy Lopez"
    assert shown.value("reached") == (
        "C65 Ruy Lopez: Berlin Defense — 12 lines\nC70 Morphy Defense — 1 line"
    )

    plain = OpeningInfo(info.set, chesscore.BLACK, chesscore.STARTING_FEN, EcoInfo(None, ()))
    shown = dialog(qtbot, plain)
    assert shown.value("side") == "Black"
    assert shown.value("trunk") == MISSING and shown.value("reached") == MISSING


def test_a_folder(qtbot: QtBot, tmp_path: Path) -> None:
    info = FolderInfo(FOLDER_ID, "Main", 3, 1, 40, 25, None, tmp_path / "openings.json", tmp_path)
    opened: list[Path] = []
    shown = dialog(qtbot, info, opened)
    assert shown.windowTitle() == "About Main"
    assert [label.text() for label in shown.section_titles] == ["Totals", "Technical"]
    assert shown.value("openings") == "3 loaded · 1 not loaded"
    assert (shown.value("white_lines"), shown.value("black_lines")) == ("40", "25")
    assert shown.value("lines") == "65"
    assert shown.value("folder_id") == str(FOLDER_ID)
    assert shown.value("icon") == MISSING
    assert shown.value("openings_file") == str(tmp_path / "openings.json")
    shown.copy_buttons["openings_file"].click()
    assert QGuiApplication.clipboard().text() == str(tmp_path / "openings.json")
    assert shown.show_button is not None
    shown.show_button.click()
    assert opened == [tmp_path]

    icon = tmp_path / "icons" / f"{FOLDER_ID}.png"
    with_icon = FolderInfo(FOLDER_ID, "Main", 1, 0, 1, 0, icon, info.file, tmp_path)
    assert dialog(qtbot, with_icon).value("icon") == str(icon)


class Clearing:
    """The confirmation (answering `answer`) and the clear (answering `cleared`)."""

    def __init__(self, *, answer: bool = True, cleared: bool = True) -> None:
        self.answer, self.cleared = answer, cleared
        self.questions: list[tuple[str, str, str]] = []
        self.clears = 0

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.questions.append((title, text, action))
        return self.answer

    def clear(self) -> bool:
        self.clears += 1
        return self.cleared


def test_a_puzzle_set_shows_its_mistakes_and_a_danger_zone(qtbot: QtBot) -> None:
    """§8: "To correct: n puzzles", and at the bottom "Clear mistakes…" after a confirmation."""
    clearing = Clearing()
    content = SetInfo(general(), technical(None), MistakesInfo(7, clearing.clear))
    shown = SetInfoDialog(content, confirm=clearing.confirm)
    qtbot.addWidget(shown)
    titles = [title.text() for title in shown.section_titles]
    assert titles == ["General", "Mistakes", "Technical"]
    assert shown.value("to_correct") == "7 puzzles"
    button = shown.clear_button
    assert button is not None and button.isEnabled() and button.text() == "Clear mistakes…"
    assert button.objectName() == "dangerButton"
    button.click()
    [(title, text, action)] = clearing.questions
    assert (title, action) == ("Clear mistakes", "Clear mistakes")
    assert text.startswith("Clear the mistakes of “Tactics”?")
    assert "training history is kept" in text and "cannot be undone" in text
    assert "other computers" in text
    assert clearing.clears == 1
    assert shown.value("to_correct") == "0 puzzles" and not button.isEnabled()


def test_a_declined_or_failed_clear_changes_nothing(qtbot: QtBot) -> None:
    for clearing in (Clearing(answer=False), Clearing(cleared=False)):
        content = SetInfo(general(), technical(None), MistakesInfo(1, clearing.clear))
        shown = SetInfoDialog(content, confirm=clearing.confirm)
        qtbot.addWidget(shown)
        shown.clear_mistakes()
        assert clearing.clears == (0 if not clearing.answer else 1)
        assert shown.value("to_correct") == "1 puzzle"


def test_without_a_clear_there_is_no_danger_zone(qtbot: QtBot) -> None:
    """From the solving page's "i": the count, but no Clear button."""
    shown = dialog(qtbot, SetInfo(general(), technical(None), MistakesInfo(3)))
    assert shown.value("to_correct") == "3 puzzles" and shown.clear_button is None
    plain = dialog(qtbot, SetInfo(general(), technical(None)))  # an opening's set: no section
    assert "to_correct" not in plain.values and plain.clear_button is None


def test_close_closes(qtbot: QtBot) -> None:
    shown = dialog(qtbot, SetInfo(general(), technical(None)))
    shown.show()
    shown.close_button.click()
    assert not shown.isVisible() and shown.result() == SetInfoDialog.DialogCode.Rejected


def test_a_narrow_dialog_elides_values_and_keeps_its_buttons(qtbot: QtBot, tmp_path: Path) -> None:
    """Values are elided to the width they have (a path in the middle, so its file name stays),
    the whole value in the tooltip; the buttons stay inside the dialog, which never scrolls
    sideways. The description wraps instead."""
    path = tmp_path / ("a-very-long-folder-name-" * 6) / "tactics.wpset"
    long = "A repertoire for club players who like sharp positions. " * 6
    content = SetInfo(
        general(description=long, source="https://example.org/" + "x" * 200), technical(path)
    )
    shown = dialog(qtbot, content)
    shown.show()
    qtbot.waitExposed(shown)
    narrowest = shown.minimumSizeHint().width()
    assert narrowest < 500  # the long values ask for no width
    for width in (narrowest, 200, 700):
        shown.resize(width, 600)
        qtbot.wait(10)
        assert shown.width() == max(width, narrowest)
        viewport, content_widget = shown.scroll_area.viewport(), shown.scroll_area.widget()
        assert content_widget is not None
        assert content_widget.width() <= viewport.width()  # no sideways scrolling
        for button in [*shown.copy_buttons.values(), shown.show_button]:
            assert button is not None and button.isVisible()
            left = button.mapTo(viewport, button.rect().topLeft()).x()
            right = button.mapTo(viewport, button.rect().topRight()).x()
            assert left >= 0 and right < viewport.width()

    shown.resize(narrowest, 600)
    qtbot.wait(10)
    label = shown.values["path"]
    assert label.text() != str(path) and "…" in label.text()  # a part shows even here
    assert str(path).endswith(label.text().split("…")[-1])  # elided in the middle
    assert label.toolTip() == str(path) and shown.value("path") == str(path)
    source = shown.values["source"]
    assert source.text().endswith("…")  # elided on the right
    assert shown.value("source").startswith(source.text()[:-1])
    assert source.toolTip() == shown.value("source")
    description = shown.values["description"]
    assert description.wordWrap() and description.text() == long  # wrapped, never elided

    shown.resize(560, 600)
    qtbot.wait(10)
    assert label.text().endswith("/tactics.wpset") and "…" in label.text()  # name in view
    assert shown.values["name"].text() == "Tactics"  # room enough: shown whole
