"""The report job end to end, with a fake platform adapter and a stub engine (no network)."""

import dataclasses
import sys
import threading
import uuid
from collections.abc import Generator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from chess_trainer import chesscore
from chess_trainer.chesscore import engine as uci_engine
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.player_eval.adapters.base import (
    FetchItem,
    MonthFetched,
    ProfileStats,
    TimeClassStats,
)
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import (
    COVERAGE_FILE,
    GameStore,
    Month,
    MonthValidators,
)
from chess_trainer.player_eval.engine_pass import EngineConfig
from chess_trainer.player_eval.http import (
    ErrorKind,
    FetchCancelled,
    FetchContext,
    NetworkError,
)
from chess_trainer.player_eval.jobs.report_job import (
    LICHESS_LATE_END_MS,
    Consent,
    ConsentRequest,
    DownloadMode,
    JobProgress,
    Phase,
    ReportJob,
)
from chess_trainer.player_eval.models import (
    Account,
    Excluded,
    ExclusionReason,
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
from chess_trainer.player_eval.profiles import CachedProfile, ProfileCache
from chess_trainer.player_eval.report_schema import games_shortfall, validate_report
from chess_trainer.player_eval.storage import list_reports, load_saved_report
from chess_trainer.settings import AppPaths

NOW = datetime(2024, 6, 15, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp()) * 1000
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
LICHESS_ME = Account(Platform.LICHESS, "Me", "me")
CHESSCOM_ME = Account(Platform.CHESS_COM, "Me", "1")
MOVES = ("g1f3", "g8f6", "f3g1", "f6g8", "e2e4", "e7e5", "d2d4", "e5d4")
REPORT_ID = uuid.UUID("12345678-1234-5678-1234-567812345678")


def make_game(
    i: int,
    end_ms: int,
    *,
    account: Account = LICHESS_ME,
    clocks: bool = True,
    opp_rating: int | None = 1500,
) -> Game:
    me, other = Side("Me", 1500 + i, "win"), Side("Rival", opp_rating, "resigned")
    white = i % 2 == 0
    moves = tuple(chesscore.Move.from_uci(m) for m in MOVES)
    return Game(
        id=f"g{i:04d}",
        platform=account.platform,
        white=me if white else other,
        black=other if white else me,
        outcome=(Outcome.WIN, Outcome.DRAW, Outcome.LOSS)[i % 3] if white else Outcome.WIN,
        termination=Termination.RESIGNATION,
        time_class=TimeClass.BLITZ,
        time_control="180+2",
        rated=True,
        end_time=end_ms // 1000 * 1000,
        opening=Opening("Italian Game: Giuoco Piano", "C50", 2),
        moves=moves,
        clocks=tuple(18_000 - 150 * k for k in range(len(moves))) if clocks else (),
    )


def hourly(count: int, newest_ms: int, first: int = 0, **kwargs: Any) -> list[Game]:
    """`count` games one hour apart, the newest ending at `newest_ms`."""
    return [
        make_game(first + k, newest_ms - (count - 1 - k) * HOUR_MS, **kwargs) for k in range(count)
    ]


class FakeAdapter:
    """The platform: every game of the account, newest first, one request per call. With
    `months`, a chess.com-style "month fetched" item follows each month's games."""

    def __init__(
        self,
        games: list[Game],
        probe: int | None,
        *,
        months: bool = False,
        cancel_after: int | None = None,
        fail_after: int | None = None,
        excluded: int = 0,
    ) -> None:
        self.platform = games[0].platform if games else Platform.LICHESS
        self.all_games = games
        self.probe = probe
        self.months = months
        self.cancel_after = cancel_after
        self.fail_after = fail_after
        self.excluded = excluded
        self.probes = 0
        self.fetches: list[tuple[int, int]] = []
        self.yielded = 0

    def validate_account(self, username: str, ctx: FetchContext) -> Account:
        raise NotImplementedError

    def get_profile_stats(self, account: Account, ctx: FetchContext) -> Any:
        raise NotImplementedError

    def probe_game_count(self, account: Account, ctx: FetchContext) -> int | None:
        self.probes += 1
        ctx.requests += 1
        if self.probe is None:
            raise NetworkError(ErrorKind.CONNECTION, "https://x.test/probe")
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
        for _ in range(self.excluded):
            yield Excluded(ExclusionReason.VARIANT, "x")
        month = None
        for game in games:
            if self.months and month is not None and Month.of(game.end_time) != month:
                yield MonthFetched(month, MonthValidators(f'"{month}"'), False)
            month = Month.of(game.end_time)
            ctx.check_cancel()
            if self.fail_after is not None and self.yielded >= self.fail_after:
                raise NetworkError(ErrorKind.CONNECTION, "https://x.test/games")
            self.yielded += 1
            ctx.games += 1
            ctx.report()
            yield game
            if self.cancel_after is not None and self.yielded >= self.cancel_after:
                ctx.cancel.set()
        if self.months and month is not None:
            yield MonthFetched(month, MonthValidators(f'"{month}"'), False)


class ArchiveAdapter(FakeAdapter):
    """chess.com's monthly archives: every month overlapping the range, newest first, filtered
    to the range; a month whose archive is unchanged since the validators sent answers "not
    modified" (its games are not sent again)."""

    def __init__(self, games: list[Game], probe: int | None) -> None:
        super().__init__(games, probe)
        self.sent: list[dict[Month, MonthValidators]] = []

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
        self.sent.append(dict(validators or {}))
        first, last = Month.of(since_ms), Month.of(until_ms)
        months = {Month.of(g.end_time) for g in self.all_games}
        for month in sorted((m for m in months if first <= m <= last), reverse=True):
            ctx.requests += 1
            current = MonthValidators(f'"{month}"')
            if (validators or {}).get(month) == current:
                yield MonthFetched(month, current, not_modified=True)
                continue
            in_month = (
                g
                for g in self.all_games
                if Month.of(g.end_time) == month and since_ms <= g.end_time <= until_ms
            )
            yield from sorted(in_month, key=lambda g: g.end_time, reverse=True)
            yield MonthFetched(month, current, False)


class StubEngine:
    def __init__(self) -> None:
        self.id = {"name": "Stub 1"}

    def configure(self, options: Mapping[str, Any]) -> None:
        pass

    def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
        score = uci_engine.PovScore(uci_engine.Cp(len(board.move_stack) * 10), board.turn)
        legal = sorted(board.legal_moves, key=lambda m: m.uci())
        return [{"score": score, "pv": [m]} for m in legal[:multipv]] or [{"score": score}]

    def quit(self) -> None:
        pass


class Recorder:
    def __init__(self, answer: Consent | None = None) -> None:
        self.answer = answer
        self.requests: list[ConsentRequest] = []
        self.phases: list[Phase] = []
        self.progress: list[JobProgress] = []

    def consent(self, request: ConsentRequest) -> Consent:
        if self.answer is None:
            raise AssertionError("consent was asked")
        self.requests.append(request)
        return self.answer


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths.under(tmp_path)


def make_job(
    paths: AppPaths,
    adapter: FakeAdapter,
    criteria: ReportCriteria,
    recorder: Recorder,
    *,
    mode: DownloadMode = DownloadMode.ASK,
    engine: bool = True,
    **kwargs: Any,
) -> ReportJob:
    return ReportJob(
        criteria=criteria,
        adapter=adapter,
        games=GameStore.for_paths(paths),
        paths=paths,
        clock=ManualClock(NOW),
        rollover_hour=4,
        analyses=AnalysisStore(None) if engine else None,
        engine=EngineConfig(path=sys.executable, engines=1, depth=6, multipv=2) if engine else None,
        engine_factory=lambda path: StubEngine(),
        download_mode=mode,
        consent=recorder.consent,
        on_phase=recorder.phases.append,
        on_progress=recorder.progress.append,
        new_id=lambda: REPORT_ID,
        **kwargs,
    )


def seed(
    paths: AppPaths, games: list[Game], *, until_ms: int, probe: int, account: Account = LICHESS_ME
) -> None:
    """The cache after an earlier complete fetch, back to the account's start."""
    GameStore.for_paths(paths).record_fetch(
        account, games, from_ms=0, to_ms=until_ms, account_start_reached=True, probe_count=probe
    )


LAST_40 = ReportCriteria(LICHESS_ME, TimeClass.BLITZ, LastGames(40))


def test_cached_only(paths: AppPaths) -> None:
    games = hourly(40, NOW_MS - DAY_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS, probe=40)
    adapter = FakeAdapter(games, probe=40)
    recorder = Recorder(answer=None)  # asking would fail the test
    result = make_job(paths, adapter, LAST_40, recorder).run()

    assert adapter.probes == 1 and adapter.fetches == []
    assert result.consent is None and result.downloaded == 0
    assert recorder.phases == [Phase.CHECKING, Phase.ANALYSING, Phase.BUILDING, Phase.SAVING]
    meta = result.report["meta"]
    assert (meta["actual_games"], meta["requested_games"]) == (40, 40)
    assert games_shortfall(meta) is None
    assert meta["engine"] is not None and meta["engine"]["sampled_ids"] == []
    assert result.report["sections"]["forks"]["n"] == 40
    assert [e.report_id for e in list_reports(paths).reports] == [REPORT_ID]
    assert load_saved_report(paths, REPORT_ID) == result.report
    # no rated game is new, but casual ones may be (the cache is an hour old): the coverage
    # of every game is not extended
    assert GameStore.for_paths(paths).coverage(LICHESS_ME).covered_to_ms == NOW_MS - HOUR_MS
    analysing = [p for p in recorder.progress if p.phase is Phase.ANALYSING]
    assert analysing[-1].done == analysing[-1].total == 40 * len(MOVES)


def stale_setup(paths: AppPaths) -> tuple[list[Game], FakeAdapter]:
    """30 games cached up to two days ago; 10 newer ones on the platform (probe 30 → 40)."""
    old = hourly(30, NOW_MS - 3 * DAY_MS)
    new = hourly(10, NOW_MS - HOUR_MS, first=30)
    seed(paths, old, until_ms=NOW_MS - 2 * DAY_MS, probe=30)
    return old + new, FakeAdapter(old + new, probe=40)


def test_stale_and_allowed(paths: AppPaths) -> None:
    _games, adapter = stale_setup(paths)
    recorder = Recorder(Consent.ALLOW)
    result = make_job(paths, adapter, LAST_40, recorder).run()

    [request] = recorder.requests
    assert request.estimate.requests == 1 and request.estimate.games_to_download == 10
    assert request.cached_games == 30 and request.requested_games == 40
    assert request.estimate.games_to_analyse == 40 and request.estimate.seconds > 0
    # forward only, for lichess from a margin before the coverage's end (late-ending games)
    assert adapter.fetches == [(NOW_MS - 2 * DAY_MS + 1 - LICHESS_LATE_END_MS, NOW_MS)]
    assert result.consent is Consent.ALLOW and result.downloaded == 10
    assert Phase.CONSENT in recorder.phases and Phase.DOWNLOADING in recorder.phases
    downloading = [p for p in recorder.progress if p.phase is Phase.DOWNLOADING]
    assert downloading[-1] == JobProgress(Phase.DOWNLOADING, 10, 10, requests=2)  # probe + 1
    assert result.report["meta"]["actual_games"] == 40
    coverage = GameStore.for_paths(paths).coverage(LICHESS_ME)
    assert coverage.probe_count == 40 and coverage.covered_to_ms == NOW_MS


@pytest.mark.parametrize("mode", [DownloadMode.ASK, DownloadMode.NEVER])
def test_stale_and_denied(paths: AppPaths, mode: DownloadMode) -> None:
    _games, adapter = stale_setup(paths)
    recorder = Recorder(Consent.DENY if mode is DownloadMode.ASK else None)
    result = make_job(paths, adapter, LAST_40, recorder, mode=mode).run()

    assert adapter.fetches == []
    assert result.consent is Consent.DENY and Phase.DOWNLOADING not in recorder.phases
    meta = result.report["meta"]
    assert games_shortfall(meta) == (30, 40)  # "30 of 40 requested games"
    assert GameStore.for_paths(paths).coverage(LICHESS_ME).probe_count == 30  # still stale


def test_always_mode_downloads_without_asking(paths: AppPaths) -> None:
    _games, adapter = stale_setup(paths)
    result = make_job(paths, adapter, LAST_40, Recorder(None), mode=DownloadMode.ALWAYS).run()
    assert result.consent is Consent.ALLOW and result.downloaded == 10


def test_cancel_at_consent(paths: AppPaths) -> None:
    _games, adapter = stale_setup(paths)
    with pytest.raises(FetchCancelled):
        make_job(paths, adapter, LAST_40, Recorder(Consent.CANCEL)).run()
    assert adapter.fetches == [] and list_reports(paths).reports == ()


def test_cancel_mid_download_keeps_complete_months(paths: AppPaths) -> None:
    # chess.com: three months of games, cancelled in the middle month
    games = (
        hourly(5, int(datetime(2024, 4, 20, tzinfo=UTC).timestamp()) * 1000, account=CHESSCOM_ME)
        + hourly(
            5, int(datetime(2024, 5, 20, tzinfo=UTC).timestamp()) * 1000, 5, account=CHESSCOM_ME
        )
        + hourly(
            5, int(datetime(2024, 6, 10, tzinfo=UTC).timestamp()) * 1000, 10, account=CHESSCOM_ME
        )
    )
    adapter = FakeAdapter(games, probe=15, months=True, cancel_after=7)
    recorder = Recorder(Consent.ALLOW)
    criteria = ReportCriteria(CHESSCOM_ME, TimeClass.BLITZ, LastGames(40))
    with pytest.raises(FetchCancelled):
        make_job(paths, adapter, criteria, recorder).run()

    assert recorder.phases[-1] is Phase.DOWNLOADING
    assert list_reports(paths).reports == ()
    store = GameStore.for_paths(paths)
    coverage = store.coverage(CHESSCOM_ME)
    # June was complete when the cancel came: it is cached and covered; May is not
    assert coverage.covered_from_ms == Month(2024, 6).start_ms
    assert coverage.covered_to_ms == NOW_MS
    assert {g.id for g in store.games(CHESSCOM_ME)} == {g.id for g in games[10:]}
    assert coverage.month_validators == {"2024-06": MonthValidators('"2024-06"')}
    assert coverage.probe_count is None  # the download did not finish


def test_months_backward_to_the_account_start(paths: AppPaths) -> None:
    games = hourly(
        3, int(datetime(2024, 4, 20, tzinfo=UTC).timestamp()) * 1000, account=CHESSCOM_ME
    )
    games += hourly(
        4, int(datetime(2024, 6, 10, tzinfo=UTC).timestamp()) * 1000, 3, account=CHESSCOM_ME
    )
    adapter = FakeAdapter(games, probe=7, months=True)
    criteria = ReportCriteria(CHESSCOM_ME, TimeClass.BLITZ, LastGames(40))
    result = make_job(paths, adapter, criteria, Recorder(Consent.ALLOW), engine=False).run()
    coverage = GameStore.for_paths(paths).coverage(CHESSCOM_ME)
    assert coverage.account_start_reached and coverage.covered_from_ms == 0
    assert coverage.probe_count == 7
    assert games_shortfall(result.report["meta"]) == (7, 40)  # all there is


def test_stream_stops_once_enough_games(paths: AppPaths) -> None:
    games = hourly(60, NOW_MS - HOUR_MS)
    adapter = FakeAdapter(games, probe=60, excluded=2)
    result = make_job(paths, adapter, LAST_40, Recorder(Consent.ALLOW), engine=False).run()
    assert adapter.yielded == 40  # the stream was closed after the 40th game
    coverage = GameStore.for_paths(paths).coverage(LICHESS_ME)
    assert coverage.covered_from_ms == games[20].end_time and not coverage.account_start_reached
    meta = result.report["meta"]
    assert meta["actual_games"] == 40 and meta["excluded"] == {"variant": 2}


def test_window_on_an_empty_cache(paths: AppPaths) -> None:
    games = hourly(50, NOW_MS - HOUR_MS, account=CHESSCOM_ME)  # the last ~2 days
    older = hourly(5, NOW_MS - 60 * DAY_MS, 100, account=CHESSCOM_ME)
    adapter = FakeAdapter(older + games, probe=55, months=True)
    criteria = ReportCriteria(CHESSCOM_ME, TimeClass.BLITZ, Window(WindowKind.WEEK))
    result = make_job(paths, adapter, criteria, Recorder(Consent.ALLOW), engine=False).run()
    week_start = adapter.fetches[0][0]
    assert adapter.fetches == [(week_start, NOW_MS)] and week_start > NOW_MS - 8 * DAY_MS
    assert result.report["meta"]["actual_games"] == 50
    assert result.report["meta"]["requested_games"] is None
    assert GameStore.for_paths(paths).coverage(CHESSCOM_ME).reaches_back_to(week_start)


def test_failed_download_builds_from_the_cache(paths: AppPaths) -> None:
    _games, adapter = stale_setup(paths)
    adapter.fail_after = 3
    result = make_job(paths, adapter, LAST_40, Recorder(Consent.ALLOW), engine=False).run()
    assert {"code": "download_incomplete", "section": "games"} in result.report["warnings"]
    assert games_shortfall(result.report["meta"]) == (30, 40)


def test_offline_probe_with_a_satisfied_cache_asks_then_falls_back(paths: AppPaths) -> None:
    games = hourly(40, NOW_MS - DAY_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS, probe=40)
    adapter = FakeAdapter(games, probe=None, fail_after=0)
    result = make_job(paths, adapter, LAST_40, Recorder(Consent.DENY), engine=False).run()
    assert result.report["meta"]["actual_games"] == 40  # the cache had them all


def test_a_month_fetched_in_part_is_fetched_whole_later(paths: AppPaths) -> None:
    def at(month: int, day: int) -> int:
        return int(datetime(2024, month, day, 12, tzinfo=UTC).timestamp()) * 1000

    days = [(5, 28), (6, 2), (6, 5), (6, 8), (6, 12), (6, 13), (6, 14)]
    games = [make_game(i, at(m, d), account=CHESSCOM_ME) for i, (m, d) in enumerate(days)]
    adapter = ArchiveAdapter(games, probe=7)

    def report(kind: WindowKind) -> Any:
        criteria = ReportCriteria(CHESSCOM_ME, TimeClass.BLITZ, Window(kind))
        return make_job(paths, adapter, criteria, Recorder(Consent.ALLOW), engine=False).run()

    assert report(WindowKind.WEEK).report["meta"]["actual_games"] == 3  # June 8 .. 15: part
    # the month's games before the week were never downloaded: June is not answered "not
    # modified" (it would vouch for them), it is fetched again in full
    assert report(WindowKind.MONTH).report["meta"]["actual_games"] == 7
    assert Month(2024, 6) not in adapter.sent[-1]
    assert {g.id for g in GameStore.for_paths(paths).games(CHESSCOM_ME)} == {g.id for g in games}


def test_a_month_held_whole_is_not_downloaded_again(paths: AppPaths) -> None:
    june = Month(2024, 6)
    games = hourly(5, NOW_MS - 2 * DAY_MS, account=CHESSCOM_ME)
    store = GameStore.for_paths(paths)
    store.record_fetch(
        CHESSCOM_ME,
        games,
        from_ms=june.start_ms,
        to_ms=NOW_MS - DAY_MS,
        month_validators={june: MonthValidators(f'"{june}"')},
        probe_count=5,
    )
    adapter = ArchiveAdapter(games, probe=6)  # a new game: a forward step
    criteria = ReportCriteria(CHESSCOM_ME, TimeClass.BLITZ, Window(WindowKind.WEEK))
    make_job(paths, adapter, criteria, Recorder(Consent.ALLOW), engine=False).run()
    assert adapter.sent == [{june: MonthValidators(f'"{june}"')}]  # answered "not modified"


def test_a_rated_only_report_does_not_vouch_for_casual_games(paths: AppPaths) -> None:
    rated = hourly(40, NOW_MS - 2 * DAY_MS)
    seed(paths, rated, until_ms=NOW_MS - 2 * DAY_MS, probe=40)
    casual = [
        dataclasses.replace(g, id=f"c{i}", rated=False)
        for i, g in enumerate(hourly(5, NOW_MS - HOUR_MS))
    ]
    adapter = FakeAdapter(rated + casual, probe=40)  # the count leaves casual games out

    make_job(paths, adapter, LAST_40, Recorder(None), engine=False).run()
    assert adapter.fetches == []  # no rated game is new: nothing to download
    coverage = GameStore.for_paths(paths).coverage(LICHESS_ME)
    assert coverage.covered_to_ms == NOW_MS - 2 * DAY_MS  # nor is the coverage extended

    everything = ReportCriteria(LICHESS_ME, TimeClass.BLITZ, LastGames(45), rated_only=False)
    result = make_job(paths, adapter, everything, Recorder(Consent.ALLOW), engine=False).run()
    assert result.report["meta"]["actual_games"] == 45
    assert sum(g["id"].startswith("c") for g in result.report["games"]) == 5


def test_a_recent_cache_with_an_unchanged_count_is_current(paths: AppPaths) -> None:
    games = hourly(40, NOW_MS - DAY_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS // 2, probe=40)
    adapter = FakeAdapter(games, probe=40)
    everything = ReportCriteria(LICHESS_ME, TimeClass.BLITZ, LastGames(40), rated_only=False)
    make_job(paths, adapter, everything, Recorder(None), engine=False).run()
    assert adapter.fetches == []
    assert GameStore.for_paths(paths).coverage(LICHESS_ME).covered_to_ms == NOW_MS


def test_a_lichess_game_that_ended_without_a_move_is_found(paths: AppPaths) -> None:
    covered_to = NOW_MS - 2 * DAY_MS
    old = hourly(30, NOW_MS - 3 * DAY_MS)
    seed(paths, old, until_ms=covered_to, probe=30)
    # running at the last fetch, then resigned: lichess dates it by its last move
    late = make_game(99, covered_to - HOUR_MS)
    adapter = FakeAdapter([*old, late], probe=31)
    result = make_job(paths, adapter, LAST_40, Recorder(Consent.ALLOW), engine=False).run()
    assert result.downloaded == 1  # games fetched again are not new
    assert late.id in {g.id for g in GameStore.for_paths(paths).games(LICHESS_ME)}


def test_games_left_outside_the_coverage_do_not_stop_a_backward_step(paths: AppPaths) -> None:
    older = hourly(30, NOW_MS - 30 * DAY_MS)
    gap = hourly(10, NOW_MS - 15 * DAY_MS, first=30)
    newer = hourly(10, NOW_MS - HOUR_MS, first=40)
    store = GameStore.for_paths(paths)
    store.record_fetch(LICHESS_ME, older, from_ms=0, to_ms=NOW_MS - 20 * DAY_MS)
    (store.player_dir(LICHESS_ME) / COVERAGE_FILE).unlink()  # a reset; the files stay
    newer_from = NOW_MS - 5 * DAY_MS
    store.record_fetch(LICHESS_ME, newer, from_ms=newer_from, to_ms=NOW_MS, probe_count=50)

    adapter = FakeAdapter(older + gap + newer, probe=50)
    result = make_job(paths, adapter, LAST_40, Recorder(Consent.ALLOW), engine=False).run()
    assert adapter.fetches == [(0, newer_from - 1)]  # 30 games missing, not 0
    assert {g.id for g in gap} <= {g["id"] for g in result.report["games"]}


def test_insufficient_sample_sections(paths: AppPaths) -> None:
    game = make_game(0, NOW_MS - DAY_MS, clocks=False, opp_rating=None)
    seed(paths, [game], until_ms=NOW_MS - HOUR_MS, probe=1)
    adapter = FakeAdapter([game], probe=1)
    result = make_job(paths, adapter, LAST_40, Recorder(None), engine=False).run()
    sections = result.report["sections"]
    for name in ("rating_history", "time_by_phase", "time_advantage", "opponent_rating"):
        assert sections[name]["status"] == "insufficient", name
    assert sections["rating_history"] == {"status": "insufficient", "n": 1, "min": 2}
    assert "forks" not in sections and result.report["meta"]["engine"] is None
    low = {w["section"] for w in result.report["warnings"] if w["code"] == "low_sample"}
    assert low == {name for name, s in sections.items() if s["status"] == "ok"}
    assert games_shortfall(result.report["meta"]) == (1, 40)
    validate_report(load_saved_report(paths, REPORT_ID))


def test_engine_sample_is_capped_and_deterministic(paths: AppPaths) -> None:
    games = hourly(12, NOW_MS - DAY_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS, probe=12)
    criteria = ReportCriteria(LICHESS_ME, TimeClass.BLITZ, LastGames(12))
    runs = [
        make_job(
            paths, FakeAdapter(games, probe=12), criteria, Recorder(None), max_engine_games=5
        ).run()
        for _ in range(2)
    ]
    sampled = [r.report["meta"]["engine"]["sampled_ids"] for r in runs]  # type: ignore[index]
    assert len(sampled[0]) == 5 and sampled[0] == sampled[1]
    assert runs[0].report["sections"]["forks"]["n"] == 5
    assert runs[0].report["sections"]["results_by_color"]["n"] == 12


@pytest.mark.parametrize("phase", [Phase.CHECKING, Phase.ANALYSING, Phase.BUILDING, Phase.SAVING])
def test_cancel_at_every_phase(paths: AppPaths, phase: Phase) -> None:
    games = hourly(20, NOW_MS - DAY_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS, probe=20)
    recorder = Recorder(None)
    cancel = threading.Event()

    def on_phase(p: Phase) -> None:
        recorder.phases.append(p)
        if p is phase:
            cancel.set()

    job = make_job(paths, FakeAdapter(games, probe=20), LAST_40, recorder, cancel=cancel)
    job.on_phase = on_phase
    with pytest.raises(FetchCancelled):
        job.run()
    assert recorder.phases[-1] is phase
    assert list_reports(paths).reports == ()


def test_all_time_best_comes_from_the_cached_profile(paths: AppPaths) -> None:
    games = hourly(40, NOW_MS - DAY_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS, probe=40)
    profiles = ProfileCache.for_paths(paths)

    def history() -> dict[str, Any]:
        recorder = Recorder(answer=None)
        adapter = FakeAdapter(games, probe=40)
        job = make_job(paths, adapter, LAST_40, recorder, engine=False, profiles=profiles)
        section = job.run().report["sections"]["rating_history"]
        assert section["status"] == "ok"
        return section

    assert "all_time_best" not in history()  # no cached profile
    stats = ProfileStats(LICHESS_ME, per_class={TimeClass.BLITZ: TimeClassStats(best=2100)})
    profiles.save(CachedProfile(stats, Instant(NOW_MS, 0)))
    assert history()["all_time_best"] == 2100
    stats = ProfileStats(LICHESS_ME, per_class={TimeClass.RAPID: TimeClassStats(best=2100)})
    profiles.save(CachedProfile(stats, Instant(NOW_MS, 0)))
    assert "all_time_best" not in history()  # nothing for blitz


@pytest.mark.parametrize(
    "criteria",
    [LAST_40, ReportCriteria(LICHESS_ME, TimeClass.BLITZ, Window(WindowKind.WEEK))],
)
def test_preview_counts_without_replaying_moves(
    paths: AppPaths, criteria: ReportCriteria, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page asks for a preview on the UI thread: it counts from the records' heads."""
    games = hourly(300, NOW_MS - HOUR_MS)
    seed(paths, games, until_ms=NOW_MS - HOUR_MS // 2, probe=300)
    adapter = FakeAdapter(games, probe=300)
    expected = len(make_job(paths, adapter, criteria, Recorder())._select(Instant(NOW_MS, 0)))

    def replay(*args: object) -> None:
        raise AssertionError("a move was replayed")

    monkeypatch.setattr("chess_trainer.player_eval.cache.game_store._read_game", replay)
    preview = make_job(paths, adapter, criteria, Recorder()).preview()
    assert preview.cached_games == expected > 0
