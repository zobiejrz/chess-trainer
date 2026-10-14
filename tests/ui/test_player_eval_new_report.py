"""The New report view: the form, the cache panel, the estimate, generating, the gate."""

import json
import sys
import threading
import uuid
from collections.abc import Generator, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import chess
import chess.engine
import pytest
from PySide6.QtCore import QDate
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.i18n import tr
from chess_trainer.player_eval.adapters.base import FetchItem, ProfileStats
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import GameStore, Month, MonthValidators
from chess_trainer.player_eval.http import FetchContext, UserAgentSource
from chess_trainer.player_eval.jobs.report_job import Consent, ConsentRequest, Estimate, ReportJob
from chess_trainer.player_eval.models import (
    Account,
    Game,
    LastGames,
    Opening,
    Outcome,
    Platform,
    ReportCriteria,
    Side,
    Termination,
    TimeClass,
    Window,
    WindowKind,
)
from chess_trainer.player_eval.profiles import ProfileCache
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.player_eval.storage import (
    list_reports,
    load_saved_report,
    settings_with_players,
)
from chess_trainer.settings import AppPaths, DownloadPolicy, SettingsStore
from chess_trainer.ui.player_eval.consent import (
    ConsentAnswer,
    ConsentDialog,
    estimate_text,
    remember_answer,
)
from chess_trainer.ui.player_eval.labels import format_moment
from chess_trainer.ui.player_eval.new_report import CUSTOM, NewReportView
from chess_trainer.ui.player_eval.page import PlayerEvalPage, Section
from chess_trainer.ui.player_eval.players import PlayerRegistry

ME = Account(Platform.LICHESS, "Me", "me")
CC = Account(Platform.CHESS_COM, "Cc", "7")
NOW = datetime(2024, 6, 15, 12, tzinfo=UTC)
NOW_MS = int(NOW.timestamp()) * 1000
HOUR_MS = 3_600_000
MOVES = ("g1f3", "g8f6", "f3g1", "f6g8")
SECRET = "Secret/1.0 (secret@example.invalid)"


def make_game(i: int, end_ms: int) -> Game:
    me, other = Side("Me", 1500 + i, "win"), Side("Rival", 1500, "resign")
    return Game(
        id=f"g{i:04d}",
        platform=Platform.LICHESS,
        white=me if i % 2 == 0 else other,
        black=other if i % 2 == 0 else me,
        outcome=Outcome.WIN if i % 2 == 0 else Outcome.LOSS,
        termination=Termination.RESIGNATION,
        time_class=TimeClass.BLITZ,
        time_control="180+2",
        rated=True,
        end_time=end_ms // 1000 * 1000,
        opening=Opening("Reti Opening", "A04", 1),
        moves=tuple(chess.Move.from_uci(m) for m in MOVES),
        clocks=(18_000, 17_900, 17_800, 17_700),
    )


def hourly(count: int, newest_ms: int, first: int = 0) -> list[Game]:
    return [make_game(first + k, newest_ms - (count - 1 - k) * HOUR_MS) for k in range(count)]


class FakeAdapter:
    def __init__(self, games: list[Game], probe: int) -> None:
        self.platform = Platform.LICHESS
        self.all_games = games
        self.probe = probe
        self.probes = 0
        self.fetches: list[tuple[int, int]] = []
        self.gate: threading.Event | None = None

    def probe_game_count(self, account: Account, ctx: FetchContext) -> int:
        self.probes += 1
        ctx.requests += 1
        return self.probe

    def fetch_games(
        self,
        account: Account,
        since_ms: int,
        until_ms: int,
        ctx: FetchContext,
        *,
        validators: Mapping[Month, MonthValidators] | None = None,
    ) -> Generator[FetchItem]:
        self.fetches.append((since_ms, until_ms))
        ctx.requests += 1
        games = sorted(
            (g for g in self.all_games if since_ms <= g.end_time <= until_ms),
            key=lambda g: g.end_time,
            reverse=True,
        )
        for game in games:
            if self.gate is not None:
                self.gate.wait(5)
            ctx.check_cancel()
            ctx.games += 1
            ctx.report()
            yield game


class StubEngine:
    def __init__(self) -> None:
        self.id = {"name": "Stub 1"}

    def configure(self, options: Mapping[str, Any]) -> None:
        pass

    def analyse(self, board: chess.Board, limit: chess.engine.Limit, *, multipv: int) -> Any:
        score = chess.engine.PovScore(chess.engine.Cp(0), board.turn)
        legal = sorted(board.legal_moves, key=lambda m: m.uci())
        return [{"score": score, "pv": [m]} for m in legal[:multipv]] or [{"score": score}]

    def quit(self) -> None:
        pass


class Consents:
    def __init__(self, answer: ConsentAnswer | None) -> None:
        self.answer = answer
        self.asked: list[ConsentRequest] = []

    def __call__(self, request: ConsentRequest) -> ConsentAnswer:
        if self.answer is None:
            raise AssertionError("the consent popup was shown")
        self.asked.append(request)
        return self.answer


class Env:
    def __init__(self, tmp_path: Path, adapter: FakeAdapter, ua: Path | None = None) -> None:
        self.paths = AppPaths.under(tmp_path)
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.ua_path = ua or self.paths.data_dir / "developer_constants.json"
        if ua is None:
            self.ua_path.write_text(json.dumps({"useragent": "Tests/1.0"}), encoding="utf-8")
        self.settings = SettingsStore(None)
        self.settings.update(
            extra=settings_with_players(self.settings.current, [ME]).extra,
            engine_path=sys.executable,
            engine_count=1,
            engine_depth=4,
            engine_multipv=2,
        )
        self.adapter = adapter
        self.games = GameStore.for_paths(self.paths)
        self.services = PlayerEvalServices(
            paths=self.paths,
            settings=self.settings,
            clock=ManualClock(NOW),
            validate=lambda platform, username, ctx: ME,
            profiles=ProfileCache(tmp_path / "profiles"),
            fetch_profile=lambda account, ctx: ProfileStats(account),
            adapter=lambda platform: adapter,  # type: ignore[arg-type,return-value]
            games=self.games,
            open_analyses=lambda: AnalysisStore(None),
            check_user_agent=UserAgentSource(self.ua_path).get,
            engine_factory=lambda path: StubEngine(),
        )

    def seed(self, games: list[Game], *, until_ms: int, probe: int) -> None:
        self.games.record_fetch(
            ME, games, from_ms=0, to_ms=until_ms, account_start_reached=True, probe_count=probe
        )


def make_view(
    qtbot: QtBot,
    env: Env,
    consents: Consents | None = None,
    confirm: bool = True,
    account: Account = ME,
) -> NewReportView:
    view = NewReportView(
        env.services,
        ask_consent=consents or Consents(None),
        confirm=lambda title, text, action: confirm,
    )
    qtbot.addWidget(view)
    view.set_player(account)
    view.show()
    return view


def wait_idle(qtbot: QtBot, view: NewReportView) -> None:
    qtbot.waitUntil(lambda: not view.busy, timeout=10_000)


# --- the form ------------------------------------------------------------------------------


def test_form_defaults_and_criteria(qtbot: QtBot, tmp_path: Path) -> None:
    view = make_view(qtbot, Env(tmp_path, FakeAdapter([], 0)))
    assert view.criteria() == ReportCriteria(ME, TimeClass.BLITZ, LastGames(40), True)
    view.last_buttons[100].click()
    view.time_buttons[TimeClass.RAPID].click()
    view.rated_box.setChecked(False)
    assert view.criteria() == ReportCriteria(ME, TimeClass.RAPID, LastGames(100), False)
    view.last_buttons[CUSTOM].click()
    assert view.last_spin.isVisible()
    view.last_spin.setValue(5)  # bounded
    assert view.criteria() == ReportCriteria(ME, TimeClass.RAPID, LastGames(10), False)
    view.last_spin.setValue(5000)
    assert view.criteria().selection == LastGames(1000)  # type: ignore[union-attr]
    view.window_radio.click()
    assert view.criteria().selection == Window(WindowKind.MONTH)  # type: ignore[union-attr]
    view.window_buttons[WindowKind.QUARTER].click()
    assert view.criteria().selection == Window(WindowKind.QUARTER)  # type: ignore[union-attr]


def test_classical_is_hidden_for_chess_com(qtbot: QtBot, tmp_path: Path) -> None:
    view = make_view(qtbot, Env(tmp_path, FakeAdapter([], 0)))
    view.time_buttons[TimeClass.CLASSICAL].click()
    view.set_player(CC)
    assert not view.time_buttons[TimeClass.CLASSICAL].isVisible()
    assert view.selected_time_class() is TimeClass.RAPID
    view.set_player(ME)
    assert view.time_buttons[TimeClass.CLASSICAL].isVisible()


def test_custom_period_bounds(qtbot: QtBot, tmp_path: Path) -> None:
    view = make_view(qtbot, Env(tmp_path, FakeAdapter([], 0)))
    view.window_radio.click()
    view.window_buttons[WindowKind.CUSTOM].click()
    assert view.dates.isVisible()
    view.start_edit.setDate(QDate(2024, 6, 10))
    view.end_edit.setDate(QDate(2024, 6, 1))
    assert view.criteria() is None and not view.generate_button.isEnabled()
    assert view.criteria_error.text() == tr("player_eval.new.error_order")
    view.start_edit.setDate(QDate(2019, 1, 1))
    view.end_edit.setDate(QDate(2024, 6, 1))
    assert view.criteria() is None
    assert view.criteria_error.text() == tr("player_eval.new.error_long")
    view.start_edit.setDate(QDate(2024, 6, 1))
    view.end_edit.setDate(QDate(2024, 6, 1))  # one day
    selection = view.criteria().selection  # type: ignore[union-attr]
    assert selection == Window(WindowKind.CUSTOM, date(2024, 6, 1), date(2024, 6, 1))
    assert view.generate_button.isEnabled() and view.criteria_error.text() == ""
    assert view.end_edit.maximumDate() == QDate(2024, 6, 15)  # nothing after today


# --- the cache panel and the estimate ------------------------------------------------------


def test_cache_panel(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter([], 0))
    view = make_view(qtbot, env)
    assert view.cache_updated.text() == tr("player_eval.cache.never")
    assert not view.clear_button.isEnabled()
    env.seed(hourly(30, NOW_MS - 3 * HOUR_MS), until_ms=NOW_MS - 2 * HOUR_MS, probe=30)
    view.refresh()
    assert view.cache_games.text() == tr(
        "player_eval.cache.games", count=30, matching=30, time_class="Blitz"
    )
    newest = format_moment(NOW_MS - 3 * HOUR_MS, 0)
    assert view.cache_newest.text() == tr("player_eval.cache.newest", when=newest)
    assert tr("player_eval.age.hours", count=2) in view.cache_updated.text()
    assert view.clear_button.isEnabled()


def test_estimate_and_insufficient_warning(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter([], 0))
    view = make_view(qtbot, env)
    # empty cache: one download step for the last 40 games
    expected = estimate_text(Estimate(1, 40, 40, 40 * 80, 0))
    requests = tr("player_eval.estimate.requests", count=1)
    assert view.estimate_label.text().startswith(requests)
    assert tr("player_eval.estimate.analyse", count=40) in view.estimate_label.text()
    assert expected.split(", ")[:3] == view.estimate_label.text().split(", ")[:3]
    assert not view.warning.isVisible()
    view.last_buttons[CUSTOM].click()
    view.last_spin.setValue(12)  # too few requested
    assert view.warning.isVisible()
    assert view.warning.text() == tr("player_eval.new.insufficient", count=12, minimum=20)
    # downloads off: the cache decides
    env.seed(hourly(5, NOW_MS - 3 * HOUR_MS), until_ms=NOW_MS - 2 * HOUR_MS, probe=5)
    env.settings.update(player_eval_download=DownloadPolicy.NEVER)
    view.last_buttons[40].click()
    assert view.warning.text() == tr("player_eval.new.insufficient", count=5, minimum=20)
    assert view.estimate_label.text() == tr("player_eval.estimate.cached_only", count=5)


# --- generating ----------------------------------------------------------------------------


def report_ids(env: Env) -> list[uuid.UUID]:
    return [e.report_id for e in list_reports(env.paths).reports]


def test_generate_with_consent_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    games = hourly(45, NOW_MS - HOUR_MS)
    env = Env(tmp_path, FakeAdapter(games, 45))
    env.seed(games[:30], until_ms=games[29].end_time, probe=30)
    consents = Consents(ConsentAnswer(Consent.ALLOW, remember=True))
    view = make_view(qtbot, env, consents)
    created: list[object] = []
    view.report_created.connect(created.append)
    view.generate_button.click()
    assert view.progress.isVisible() and not view.form.isVisible()
    wait_idle(qtbot, view)
    assert len(consents.asked) == 1 and consents.asked[0].cached_games == 30
    assert env.settings.current.player_eval_download is DownloadPolicy.ALWAYS
    assert created == report_ids(env)
    report = load_saved_report(env.paths, created[0])  # type: ignore[arg-type]
    assert report["meta"]["actual_games"] == 40
    assert view.form.isVisible() and not view.progress.isVisible()
    assert view.message.text() == tr("player_eval.new.created")
    assert view.download_stage.detail.text().startswith(tr("player_eval.progress.done", detail=""))


def test_deny_remembered_builds_from_the_cache(qtbot: QtBot, tmp_path: Path) -> None:
    games = hourly(45, NOW_MS - HOUR_MS)
    env = Env(tmp_path, FakeAdapter(games, 45))
    env.seed(games[:30], until_ms=games[29].end_time, probe=30)
    view = make_view(qtbot, env, Consents(ConsentAnswer(Consent.DENY, remember=True)))
    view.generate_button.click()
    wait_idle(qtbot, view)
    assert env.settings.current.player_eval_download is DownloadPolicy.NEVER
    assert env.adapter.fetches == []
    report = load_saved_report(env.paths, report_ids(env)[0])
    assert report["meta"]["actual_games"] == 30
    assert view.download_stage.detail.text() == tr("player_eval.progress.denied")


def test_cancel_at_the_consent_ignores_dont_ask_again(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter(hourly(45, NOW_MS - HOUR_MS), 45))
    view = make_view(qtbot, env, Consents(ConsentAnswer(Consent.CANCEL, remember=True)))
    view.generate_button.click()
    wait_idle(qtbot, view)
    assert env.settings.current.player_eval_download is DownloadPolicy.ASK
    assert report_ids(env) == [] and view.message.text() == tr("player_eval.new.cancelled")


def test_cancel_during_the_download(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter(hourly(45, NOW_MS - HOUR_MS), 45))
    env.adapter.gate = threading.Event()
    env.settings.update(player_eval_download=DownloadPolicy.ALWAYS)
    view = make_view(qtbot, env)
    view.generate_button.click()
    qtbot.waitUntil(lambda: bool(env.adapter.fetches), timeout=5000)
    view.cancel_button.click()
    assert not view.cancel_button.isEnabled()
    env.adapter.gate.set()
    wait_idle(qtbot, view)
    assert report_ids(env) == [] and view.message.text() == tr("player_eval.new.cancelled")
    assert view.form.isVisible()


def test_progress_has_two_stages(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter(hourly(45, NOW_MS - HOUR_MS), 45))
    env.settings.update(player_eval_download=DownloadPolicy.ALWAYS)
    view = make_view(qtbot, env)
    download_values: list[int] = []
    analysis: list[tuple[int, int]] = []
    # both bars change on the UI thread, so plain lambdas are fine here
    view.download_stage.bar.valueChanged.connect(download_values.append)
    view.report_stage.bar.valueChanged.connect(
        lambda value: analysis.append((value, view.report_stage.bar.maximum()))
    )
    view.generate_button.click()
    wait_idle(qtbot, view)
    assert max(download_values) == 40  # games downloaded, against the estimate of 40
    assert (40 * len(MOVES), 40 * len(MOVES)) in analysis  # every ply analysed
    download = view.download_stage.detail.text()
    assert download.startswith(tr("player_eval.progress.done", detail=""))
    assert "40 of ~40 games downloaded" in download
    assert view.report_stage.detail.text() == tr("player_eval.progress.saving")


# --- the cache actions ---------------------------------------------------------------------


def test_update_cache(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter(hourly(45, NOW_MS - HOUR_MS), 45))
    view = make_view(qtbot, env)  # no consent popup: the user asked
    view.cache_card.show()  # the page shows it on the summary
    view.update_button.click()
    assert view.cache_cancel_button.isVisible() and not view.update_button.isVisible()
    wait_idle(qtbot, view)
    assert view.cache_message.text() == tr("player_eval.cache.updated_count", count=40)
    assert not view.message.isVisible()
    assert env.games.coverage(ME).probe_count == 45
    assert view.cache_games.text() == tr(
        "player_eval.cache.games", count=40, matching=40, time_class="Blitz"
    )
    assert report_ids(env) == []


@pytest.mark.parametrize("confirmed", [True, False])
def test_clear_cache(qtbot: QtBot, tmp_path: Path, confirmed: bool) -> None:
    env = Env(tmp_path, FakeAdapter([], 0))
    env.seed(hourly(5, NOW_MS - 3 * HOUR_MS), until_ms=NOW_MS - 2 * HOUR_MS, probe=5)
    view = make_view(qtbot, env, confirm=confirmed)
    view.clear_button.click()
    assert env.games.coverage(ME).empty is confirmed
    assert view.clear_button.isEnabled() is not confirmed


# --- the developer-constants gate ----------------------------------------------------------


def broken_env(tmp_path: Path, adapter: FakeAdapter) -> Env:
    path = tmp_path / "data" / "developer_constants.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"useragent": SECRET + "\n\u0001"}), encoding="utf-8")
    return Env(tmp_path, adapter, ua=path)


def test_gate_disables_downloads_and_shows_the_message(qtbot: QtBot, tmp_path: Path) -> None:
    env = broken_env(tmp_path, FakeAdapter(hourly(45, NOW_MS - HOUR_MS), 45))
    view = make_view(qtbot, env, Consents(None))
    assert view.offline and view.blocked.isVisible()
    assert view.blocked.title.text() == "Developer constants missing or invalid"
    assert str(env.ua_path) in view.blocked.text.text() and "Secret" not in view.blocked.text.text()
    assert not view.update_button.isEnabled()
    assert not view.generate_button.isEnabled()  # nothing cached: nothing to build from
    assert view.estimate_label.text() == tr("player_eval.estimate.cached_only_no_engine")
    view.update_cache()  # even when called directly
    assert env.adapter.probes == 0 and env.adapter.fetches == []


def test_gate_still_allows_a_cached_only_report(qtbot: QtBot, tmp_path: Path) -> None:
    env = broken_env(tmp_path, FakeAdapter(hourly(45, NOW_MS - HOUR_MS), 45))
    env.seed(hourly(25, NOW_MS - 3 * HOUR_MS), until_ms=NOW_MS - 2 * HOUR_MS, probe=20)
    view = make_view(qtbot, env, Consents(None))  # the popup would fail the test
    assert view.generate_button.isEnabled()
    assert view.generate_button.text() == tr("player_eval.new.generate_offline")
    created: list[object] = []
    view.report_created.connect(created.append)
    view.generate_button.click()
    wait_idle(qtbot, view)
    assert env.adapter.probes == 0 and env.adapter.fetches == []  # no request at all
    report = load_saved_report(env.paths, created[0])  # type: ignore[arg-type]
    assert report["meta"]["actual_games"] == 25
    assert view.download_stage.detail.text() == tr("player_eval.progress.offline")


def test_gate_lifts_when_fixed(qtbot: QtBot, tmp_path: Path) -> None:
    env = broken_env(tmp_path, FakeAdapter([], 0))
    view = make_view(qtbot, env)
    env.ua_path.write_text(json.dumps({"useragent": "Fixed/1.0"}), encoding="utf-8")
    view.blocked.check_again_button.click()
    assert not view.offline and not view.blocked.isVisible()
    assert view.update_button.isEnabled() and view.generate_button.isEnabled()
    assert view.generate_button.text() == tr("player_eval.new.generate")


# --- the consent dialog --------------------------------------------------------------------


def request(cached: int = 30) -> ConsentRequest:
    return ConsentRequest(
        ReportCriteria(ME, TimeClass.BLITZ, LastGames(40)),
        Estimate(2, 10, 40, 3200, 90),
        cached,
        40,
    )


@pytest.mark.parametrize(
    ("button", "remember", "answer"),
    [
        ("allow_button", True, ConsentAnswer(Consent.ALLOW, True)),
        ("deny_button", True, ConsentAnswer(Consent.DENY, True)),
        ("deny_button", False, ConsentAnswer(Consent.DENY, False)),
        ("cancel_button", True, ConsentAnswer(Consent.CANCEL, False)),
    ],
)
def test_consent_dialog(qtbot: QtBot, button: str, remember: bool, answer: ConsentAnswer) -> None:
    dialog = ConsentDialog(request())
    qtbot.addWidget(dialog)
    dialog.remember_box.setChecked(remember)
    getattr(dialog, button).click()
    assert dialog.answer == answer


def test_remember_answer() -> None:
    settings = SettingsStore(None)

    def policy() -> DownloadPolicy:
        return settings.current.player_eval_download

    remember_answer(settings, ConsentAnswer(Consent.ALLOW, False))
    assert policy() is DownloadPolicy.ASK
    remember_answer(settings, ConsentAnswer(Consent.DENY, True))
    assert policy() is DownloadPolicy.NEVER
    remember_answer(settings, ConsentAnswer(Consent.CANCEL, True))
    assert policy() is DownloadPolicy.NEVER
    remember_answer(settings, ConsentAnswer(Consent.ALLOW, True))
    assert policy() is DownloadPolicy.ALWAYS


def test_estimate_text() -> None:
    assert estimate_text(Estimate(2, 10, 40, 90, 120)) == (
        "~2 requests, ~10 games to download, ~40 games to analyze, about 2 minutes"
    )
    assert estimate_text(Estimate(1, None, 1, 80, 10)) == (
        "~1 request, ~1 game to analyze, about 1 minute"
    )


# --- the page: a new report is shown in Reports --------------------------------------------


def test_page_shows_the_new_report(qtbot: QtBot, tmp_path: Path) -> None:
    env = Env(tmp_path, FakeAdapter([], 0))
    env.seed(hourly(25, NOW_MS - 3 * HOUR_MS), until_ms=NOW_MS - 2 * HOUR_MS, probe=25)
    env.settings.update(player_eval_download=DownloadPolicy.NEVER)
    page = PlayerEvalPage(PlayerRegistry(env.settings), env.services, ask_consent=Consents(None))
    qtbot.addWidget(page)
    page.show()
    page.section_buttons[Section.NEW_REPORT].click()
    page.new_report.generate_button.click()
    qtbot.waitUntil(lambda: page.sections.currentIndex() == Section.REPORTS, timeout=10_000)
    [report_id] = report_ids(env)
    assert page.reports.selected() == report_id and page.reports.showing_report
    assert page.reports.report_view.report_id == report_id
    assert page.reports.report_view.title.text() == (
        "Blitz · last 40 games · 25 of 40 requested games"
    )
    qtbot.waitUntil(lambda: not page.reports.report_view.charts_pending, timeout=20_000)


def test_only_the_settings_it_depends_on_preview_again(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path, FakeAdapter([], 0))
    view = make_view(qtbot, env)
    previews: list[object] = []
    real_preview = ReportJob.preview

    def preview(job: ReportJob, **kwargs: Any) -> Any:
        previews.append(job)
        return real_preview(job, **kwargs)

    monkeypatch.setattr(ReportJob, "preview", preview)
    env.settings.update(sound_volume=10, animation_ms=0, streamer_mode=True)
    assert previews == []
    env.settings.update(player_eval_download=DownloadPolicy.NEVER)
    env.settings.update(engine_depth=10)
    env.settings.update(rollover_hour=2)
    assert len(previews) == 3
    assert view.criteria() is not None
