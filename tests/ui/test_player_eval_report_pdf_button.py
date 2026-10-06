"""The report view's Save as PDF button."""

import json
import uuid
from pathlib import Path

from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.i18n import tr
from chess_puzzle_trainer.ui.player_eval.report_view import ZERO_WIDTH_SPACE, ReportView

FIXTURE = Path(__file__).parents[1] / "player_eval" / "fixtures" / "report_fixture.json"


class Chooser:
    def __init__(self, answer: str | None) -> None:
        self.answer = answer
        self.suggested: list[str] = []

    def __call__(self, suggested: str) -> str | None:
        self.suggested.append(suggested)
        return self.answer


def open_view(qtbot: QtBot, chooser: Chooser) -> ReportView:
    view = ReportView(choose_pdf=chooser)
    qtbot.addWidget(view)
    view.show()
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(uuid.uuid4(), report)
    return view


def test_save_as_pdf(qtbot: QtBot, tmp_path: Path) -> None:
    target = tmp_path / "my report"  # no extension: ".pdf" is added
    chooser = Chooser(str(target))
    view = open_view(qtbot, chooser)
    assert view.save_button.text() == tr("player_eval.pdf.save")
    with qtbot.waitSignal(view.pdf_saved, timeout=30_000) as saved:
        view.save_button.click()
        assert view.saving and not view.save_button.isEnabled()
        assert view.save_status.text() == tr("player_eval.pdf.saving")
    path = tmp_path / "my report.pdf"
    assert saved.args == [path]
    assert Path(chooser.suggested[0]).name == "2024-06-15 Me report.pdf"
    assert path.read_bytes().startswith(b"%PDF")
    qtbot.waitUntil(lambda: not view.saving)
    assert view.save_button.isEnabled()
    shown = view.save_status.text().replace(ZERO_WIDTH_SPACE, "")  # break points in the path
    assert shown == tr("player_eval.pdf.saved", path=str(path))


def test_cancelled_dialog_writes_nothing(qtbot: QtBot, tmp_path: Path) -> None:
    view = open_view(qtbot, Chooser(None))
    view.save_button.click()
    assert not view.saving and view.save_status.text() == ""
    assert list(tmp_path.iterdir()) == []


def test_failure_is_shown(qtbot: QtBot, tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    view = open_view(qtbot, Chooser(str(blocker / "inside.pdf")))  # its folder is a file
    with qtbot.waitSignal(view.pdf_finished, timeout=30_000):
        view.save_button.click()
    assert view.save_status.text().startswith(tr("player_eval.pdf.failed", error="")[:20])
    assert view.save_button.isEnabled()
