"""The Reports list (DESIGN §14) and opening a report."""

import copy
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chess
import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.i18n import tr
from chess_puzzle_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_puzzle_trainer.player_eval.cache.game_store import GameStore
from chess_puzzle_trainer.player_eval.models import (
    Account,
    Game,
    Opening,
    Outcome,
    Platform,
    Side,
    Termination,
    TimeClass,
)
from chess_puzzle_trainer.player_eval.services import PlayerEvalServices
from chess_puzzle_trainer.player_eval.storage import list_reports, save_report
from chess_puzzle_trainer.settings import AppPaths, SettingsStore
from chess_puzzle_trainer.ui.player_eval.labels import format_instant_day
from chess_puzzle_trainer.ui.player_eval.reports import COLUMNS, MADE_COLUMN, ReportsView

FIXTURE = Path(__file__).parents[1] / "player_eval" / "fixtures" / "report_fixture.json"
ME = Account(Platform.LICHESS, "Me", "me")
OTHER = Account(Platform.CHESS_COM, "Other", "9")
NOW = datetime(2024, 6, 15, 12, tzinfo=UTC)


def fixture_report(**meta: Any) -> dict[str, Any]:
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report["meta"].update(meta)
    return report  # type: ignore[no-any-return]


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.paths = AppPaths.under(tmp_path)
        self.games = GameStore.for_paths(self.paths)
        self.opened_folders: list[Path] = []
        self.confirm_answer = True
        self.confirmed: list[str] = []
        self.services = PlayerEvalServices(
            paths=self.paths,
            settings=SettingsStore(None),
            clock=ManualClock(NOW),
            validate=lambda platform, username, ctx: ME,
            profiles=None,  # type: ignore[arg-type]
            fetch_profile=None,  # type: ignore[arg-type]
            adapter=lambda platform: None,  # type: ignore[arg-type,return-value]
            games=self.games,
            open_analyses=lambda: AnalysisStore(None),
            check_user_agent=lambda: None,
        )

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.confirmed.append(text)
        return self.confirm_answer


def make_view(qtbot: QtBot, env: Env, account: Account = ME) -> ReportsView:
    view = ReportsView(env.services, confirm=env.confirm, open_folder=env.opened_folders.append)
    qtbot.addWidget(view)
    view.set_player(account)
    view.show()
    return view


def row_texts(view: ReportsView) -> list[list[str]]:
    rows = []
    for index in range(view.tree.topLevelItemCount()):
        item = view.tree.topLevelItem(index)
        assert item is not None
        rows.append([item.text(c) for c in range(len(COLUMNS))])
    return rows


def newer_game(end_ms: int, i: int, time_class: TimeClass = TimeClass.BLITZ) -> Game:
    me, other = Side("Me", 1500, ""), Side("Rival", 1500, "")
    return Game(
        f"new{i}",
        Platform.LICHESS,
        me,
        other,
        Outcome.WIN,
        Termination.RESIGNATION,
        time_class,
        "180+2",
        True,
        end_ms,
        Opening("", "", 0),
        (chess.Move.from_uci("e2e4"),),
        (),
    )


def test_rows_columns_and_sorting(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path)
    older = fixture_report()
    older["meta"]["generated_at_ms"] -= 86_400_000
    first = save_report(env.paths, older)  # type: ignore[arg-type]
    second = save_report(env.paths, fixture_report())  # type: ignore[arg-type]
    theirs = fixture_report(player={"platform": "chess.com", "id": "9", "name": "Other"})
    save_report(env.paths, theirs)  # type: ignore[arg-type]
    view = make_view(qtbot, env)
    assert [view.tree.headerItem().text(c) for c in range(len(COLUMNS))] == [tr(k) for k in COLUMNS]
    assert view.report_ids == [second, first]  # newest first by default
    assert view.tree.sortColumn() == MADE_COLUMN
    assert view.tree.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    row = row_texts(view)[0]
    assert row[0] == "Blitz" and row[1] == "last 40 games"
    assert row[2] == "30 of 40 requested games"
    meta = older["meta"]
    period = tr(
        "player_eval.reports.period_range",
        first=format_instant_day(meta["date_range"]["first_ms"], meta["utc_offset_s"]),
        last=format_instant_day(meta["date_range"]["last_ms"], meta["utc_offset_s"]),
    )
    assert row[3] == period and row[5] == tr("player_eval.summary.missing")
    view.tree.sortItems(MADE_COLUMN, Qt.SortOrder.AscendingOrder)
    assert view.report_ids == [first, second]
    view.tree.sortItems(2, Qt.SortOrder.AscendingOrder)  # games: equal, both listed
    assert set(view.report_ids) == {first, second}
    view.set_player(OTHER)
    assert len(view.report_ids) == 1  # per selected player


def test_new_games_since_the_report(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path)
    report = fixture_report()
    last = report["meta"]["date_range"]["last_ms"]
    save_report(env.paths, report)  # type: ignore[arg-type]
    env.games.record_fetch(
        ME,
        [
            newer_game(last + 60_000, 1),
            newer_game(last + 120_000, 2),
            newer_game(last + 180_000, 3, TimeClass.RAPID),  # another kind: not counted
        ],
        from_ms=last + 1,
        to_ms=last + 3_600_000,
    )
    view = make_view(qtbot, env)
    assert row_texts(view)[0][5] == tr("player_eval.reports.new_games", count=2)


def test_problem_files_are_listed_for_deletion_only(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path)
    good = save_report(env.paths, fixture_report())  # type: ignore[arg-type]
    folder = env.paths.player_eval_reports_dir
    newer, damaged = uuid.uuid4(), uuid.uuid4()
    (folder / f"{newer}.json").write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
    (folder / f"{damaged}.json").write_text("{not json", encoding="utf-8")
    view = make_view(qtbot, env)
    texts = {row[0] for row in row_texts(view)}
    assert tr("player_eval.reports.unsupported") in texts
    assert tr("player_eval.reports.damaged") in texts
    assert view.report_ids == [good]  # problems are not reports
    view.select(newer)
    assert not view.open_button.isEnabled() and view.delete_button.isEnabled()
    view.open_selected()
    assert not view.showing_report  # opens nothing
    view.delete_button.click()
    assert f"{newer}.json" in env.confirmed[0]
    assert {p.report_id for p in list_reports(env.paths).problems} == {damaged}


@pytest.mark.parametrize("confirmed", [True, False])
def test_delete_asks(qtbot: QtBot, tmp_path: Path, confirmed: bool) -> None:
    env = Env(tmp_path)
    env.confirm_answer = confirmed
    report_id = save_report(env.paths, fixture_report())  # type: ignore[arg-type]
    view = make_view(qtbot, env)
    view.select(report_id)
    view.delete_button.click()
    assert (view.report_ids == []) is confirmed
    assert view.empty.isVisible() is confirmed


def test_open_folder_and_open_report(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path)
    report_id = save_report(env.paths, fixture_report())  # type: ignore[arg-type]
    view = make_view(qtbot, env)
    view.folder_button.click()
    assert env.opened_folders == [env.paths.player_eval_reports_dir]
    opened: list[object] = []
    view.report_opened.connect(opened.append)
    view.select(report_id)
    view.open_button.click()
    assert view.showing_report and opened == [report_id]
    assert view.report_view.report_id == report_id
    qtbot.waitUntil(lambda: not view.report_view.charts_pending, timeout=20_000)
    view.report_view.back_button.click()
    assert not view.showing_report
    # deleting the open report goes back to the list
    view.open_report(report_id)
    view.delete_selected()
    assert not view.showing_report and view.report_ids == []


def test_show_report_lists_and_opens_a_new_one(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path)
    view = make_view(qtbot, env)
    report_id = save_report(env.paths, copy.deepcopy(fixture_report()))  # type: ignore[arg-type]
    assert view.show_report(report_id) and view.showing_report
    assert not view.show_report(uuid.uuid4())
    qtbot.waitUntil(lambda: not view.report_view.charts_pending, timeout=20_000)


def test_streamer_mode_masks_the_open_report(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path)
    report_id = save_report(env.paths, fixture_report())  # type: ignore[arg-type]
    view = make_view(qtbot, env)
    assert view.open_report(report_id)
    name = view.report_view.report["meta"]["player"]["name"]  # type: ignore[index]
    assert view.report_view.meta.text().startswith(f"{name} ")
    qtbot.waitUntil(lambda: not view.report_view.charts_pending, timeout=20_000)
    env.services.settings.update(streamer_mode=True)
    view.show_names_again()
    assert view.report_view.meta.text().startswith(f"{name[:2]}{'*' * 8} ")
    qtbot.waitUntil(lambda: not view.report_view.charts_pending, timeout=20_000)
    assert view.report_view.report["meta"]["player"]["name"] == name  # type: ignore[index]
