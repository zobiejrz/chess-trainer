"""Building one report, from the cache check to the saved file. See SPEC.md §13.11.

A plain, blocking function for a worker thread (Qt-free like the rest of the core): the UI
wraps it in `ui/player_eval/report_job_worker.py`, which turns the callbacks into signals.

1. *Check*: the cache's coverage (§13.5) and, when it has any, the platform's game count
   (one request) for staleness.
2. *Consent* (DESIGN §8), only if games are missing: the `player_eval.download` mode `always`
   allows and `never` denies without asking; `ask` calls `consent` with an estimate (DESIGN
   §4) and blocks until Allow, Deny or Cancel.
3. *Download* the missing games (Allow), recording each complete part in the cache as it
   arrives, within the request budget. A failed download is not fatal: the report is built
   from what is cached, with a `download_incomplete` warning.
4. *Analyse* with the engine (if any), at most `max_engine_games` games: above that a
   deterministic uniform sample seeded by the report id, whose ids the report records.
5. *Build* the basic and engine sections (§13.9, §13.10), *save* the report (§13.2). The
   rating trend also records the player's all-time best rating for the time control, from
   the cached profile (no request; none without one).

Cancellation (the `cancel` event, or Cancel at the consent) is honoured at every phase and
raises `FetchCancelled`; what was already stored in the caches stays valid.
"""

from __future__ import annotations

import logging
import math
import random
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from chess_trainer.clock import Clock, Instant
from chess_trainer.player_eval.adapters.base import MonthFetched, PlatformAdapter
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import Coverage, GameStore, Month
from chess_trainer.player_eval.engine_pass import (
    EngineConfig,
    EngineError,
    EngineFactory,
    EngineProgress,
    analyze_games,
    popen_engine,
)
from chess_trainer.player_eval.http import (
    FetchCancelled,
    FetchContext,
    FetchProgress,
    NetworkError,
)
from chess_trainer.player_eval.models import (
    ExclusionReason,
    Game,
    LastGames,
    Platform,
    ReportCriteria,
    Window,
    day_bounds_ms,
)
from chess_trainer.player_eval.profiles import ProfileCache
from chess_trainer.player_eval.report_schema import (
    ALGORITHM_VERSION,
    SCHEMA_VERSION,
    MetaJson,
    ReportJson,
    SectionJson,
    WarningJson,
    selection_to_json,
)
from chess_trainer.player_eval.stats import (
    build_basic_sections,
    build_engine_sections,
    low_sample_warnings,
)
from chess_trainer.player_eval.stats.stats import opening_family, player_color
from chess_trainer.player_eval.storage import save_report
from chess_trainer.settings import AppPaths, DownloadPolicy

_log = logging.getLogger(__name__)

DEFAULT_MAX_REQUESTS = 60
DEFAULT_MAX_ENGINE_GAMES = 100
UNRATED_MAX_AGE_MS = 3_600_000
"""The platforms' game counts cover rated games only; a cache used for a report that
includes casual games is also stale after this long."""
LICHESS_LATE_END_MS = 6 * 3_600_000
"""A lichess forward fetch also asks again for games that ended this long before `covered_to`:
lichess dates a game by its last move (`lastMoveAt`, §13.8), so a game still running at the
last fetch that then ended without a move (a resignation, a flag, an abandonment) is dated
before it. A real-time game's clock (at most 180 min + 180 s per move) runs out well within
this; refetched games are merged by id, and the request already reaches 2 days further back."""
CHESS_COM_GAMES_PER_MONTH = 30
"""Guess for sizing a chess.com download when the cache cannot tell."""
SECONDS_PER_REQUEST = 1.0
GAMES_PER_SECOND = 20.0
"""lichess's anonymous export speed."""
SECONDS_PER_PLY = 0.05
"""A depth-14 search on one thread, roughly."""
DEFAULT_PLIES_PER_GAME = 80


DownloadMode = DownloadPolicy
"""The `player_eval.download` setting (DESIGN §8)."""


class Consent(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    CANCEL = "cancel"


class Phase(StrEnum):
    CHECKING = "checking"
    CONSENT = "consent"
    DOWNLOADING = "downloading"
    ANALYSING = "analysing"
    BUILDING = "building"
    SAVING = "saving"


@dataclass(frozen=True, slots=True)
class Estimate:
    """What a download (and the analysis after it) would cost (DESIGN §4). `None`: unknown."""

    requests: int
    games_to_download: int | None
    games_to_analyse: int
    plies_to_analyse: int
    seconds: float


@dataclass(frozen=True, slots=True)
class ConsentRequest:
    criteria: ReportCriteria
    estimate: Estimate
    cached_games: int
    """Games the report would have without downloading."""
    requested_games: int | None


@dataclass(frozen=True, slots=True)
class JobProgress:
    phase: Phase
    done: int
    total: int | None
    """Downloading: games (`None` when unknown); analysing: plies."""
    requests: int = 0
    """Downloading: requests sent so far."""


PREVIEW_FRESH_MS = 600_000
"""`preview` (no network) assumes a cache updated this recently has no new games."""


@dataclass(frozen=True, slots=True)
class Preview:
    """What a report for the criteria would start from, worked out without the network."""

    coverage: Coverage
    cached_games: int
    """Matching games the cache holds for the criteria."""
    requested_games: int | None
    steps: tuple[FetchStep, ...]
    """The downloads it would probably need (none when downloads are off)."""
    estimate: Estimate
    expected_games: int | None
    """Games the report should end up with; `None` when only the platform can tell."""


@dataclass(frozen=True, slots=True)
class ReportJobResult:
    report_id: uuid.UUID
    report: ReportJson
    consent: Consent | None
    """`None` when nothing had to be downloaded."""
    downloaded: int
    """New games stored by this job."""


@dataclass(frozen=True, slots=True)
class FetchStep:
    """One complete download: every game that ended in `[since_ms, until_ms]`."""

    since_ms: int
    until_ms: int
    backward: bool
    """Extends the coverage back (claimable in parts, newest first)."""
    stop_after: int | None = None
    """`last_games`: stop once this many more matching games were found."""


@dataclass
class ReportJob:
    """Everything one report build needs; call `run()` in a worker thread."""

    criteria: ReportCriteria
    adapter: PlatformAdapter
    games: GameStore
    paths: AppPaths
    clock: Clock
    rollover_hour: int
    analyses: AnalysisStore | None = None
    profiles: ProfileCache | None = None
    """Where the player's all-time best rating is read from; `None`: not recorded."""
    engine: EngineConfig | None = None
    """`None`: no engine sections."""
    engine_factory: EngineFactory = popen_engine
    download_mode: DownloadMode = DownloadMode.ASK
    consent: Callable[[ConsentRequest], Consent] | None = None
    """Asked in `ask` mode; blocks until the user answers."""
    on_phase: Callable[[Phase], None] | None = None
    on_progress: Callable[[JobProgress], None] | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    max_requests: int = DEFAULT_MAX_REQUESTS
    max_engine_games: int = DEFAULT_MAX_ENGINE_GAMES
    new_id: Callable[[], uuid.UUID] = uuid.uuid4
    offline: bool = False
    """Build from the cache alone: no request at all (no probe, no consent, no download),
    e.g. while the User-Agent settings are unusable (§13.7)."""
    _probe_count: int | None = field(default=None, init=False, repr=False)
    _estimate: Estimate | None = field(default=None, init=False, repr=False)

    # --- the run ---------------------------------------------------------------------------

    def run(self) -> ReportJobResult:
        report_id = self.new_id()
        account = self.criteria.player
        warnings: list[WarningJson] = []
        excluded: Counter[ExclusionReason] = Counter()

        self._phase(Phase.CHECKING)
        now = self.clock.now()
        ctx = FetchContext(self.cancel, self._download_progress, self.max_requests)
        coverage = self.games.coverage(account)
        if self.offline:
            probe, steps = None, []
        else:
            probe = self._probe_count = self._probe(ctx)
            steps = self._plan(coverage, probe, now)

        consent: Consent | None = None
        downloaded = 0
        if steps:
            consent = self._ask(steps, coverage, now)
            if consent is Consent.ALLOW:
                self._phase(Phase.DOWNLOADING)
                try:
                    for step in steps:
                        downloaded += self._fetch(step, ctx, excluded)
                    self._stamp_probe(probe)
                except NetworkError as exc:
                    _log.warning("download incomplete (%s); using the cache", exc)
                    warnings.append({"code": "download_incomplete", "section": "games"})
        self._check_cancel()

        selected = self._select(now)
        meta_engine = None
        analyses = {}
        if self.engine is not None and self.analyses is not None and selected:
            sample = self._sample(selected, report_id)
            self._phase(Phase.ANALYSING)
            try:
                run = analyze_games(
                    sample,
                    self.analyses,
                    self.engine,
                    cancel=self.cancel,
                    progress=self._engine_progress,
                    engine_factory=self.engine_factory,
                )
            except EngineError as exc:
                _log.warning("engine analysis failed: %s", exc)
                warnings.append({"code": "engine_unavailable", "section": "engine"})
            else:
                analyses = run.analyses
                sampled = len(sample) < len(selected)
                meta_engine = {
                    "id": run.engine_id,
                    "depth": run.setting.depth,
                    "multipv": run.setting.multipv,
                    "sampled_ids": sorted(g.id for g in sample) if sampled else [],
                }
        self._check_cancel()

        self._phase(Phase.BUILDING)
        sections = build_basic_sections(selected, self.criteria, utc_offset_s=now.utc_offset_s)
        if meta_engine is not None:
            sections |= build_engine_sections(selected, self.criteria, analyses)
        self._add_all_time_best(sections)
        warnings = low_sample_warnings(sections) + warnings
        report = self._report(selected, sections, warnings, meta_engine, excluded, now)
        self._check_cancel()

        self._phase(Phase.SAVING)
        save_report(self.paths, report, report_id)
        return ReportJobResult(report_id, report, consent, downloaded)

    def _add_all_time_best(self, sections: dict[str, SectionJson]) -> None:
        """The platform's best rating for the time control, from the cached profile, into
        `rating_history` (the chart's all-time peak)."""
        history = sections.get("rating_history")
        if self.profiles is None or history is None or history.get("status") != "ok":
            return
        profile = self.profiles.load(self.criteria.player)
        stats = profile.stats.per_class.get(self.criteria.time_class) if profile else None
        if stats is not None and stats.best is not None:
            history["all_time_best"] = stats.best

    # --- phases ----------------------------------------------------------------------------

    def _phase(self, phase: Phase) -> None:
        """Announce a phase; cancellation is checked before and after (the listener may have
        cancelled), so nothing of the phase runs once cancelled."""
        self._check_cancel()
        if self.on_phase is not None:
            self.on_phase(phase)
        self._check_cancel()

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise FetchCancelled

    def _download_progress(self, progress: FetchProgress) -> None:
        if self.on_progress is not None:
            total = self._estimate.games_to_download if self._estimate else None
            if total is not None:  # an estimate: casual or refetched games can exceed it
                total = max(total, progress.games)
            self.on_progress(
                JobProgress(Phase.DOWNLOADING, progress.games, total, progress.requests)
            )

    def _engine_progress(self, progress: EngineProgress) -> None:
        if self.on_progress is not None:
            self.on_progress(
                JobProgress(Phase.ANALYSING, progress.plies_done, progress.plies_total)
            )

    # --- 1. check --------------------------------------------------------------------------

    def _probe(self, ctx: FetchContext) -> int | None:
        """The platform's game count, or `None` if the probe failed."""
        try:
            return self.adapter.probe_game_count(self.criteria.player, ctx)
        except NetworkError as exc:
            _log.warning("could not check for new games (%s); using the cache", exc)
            return None

    def _window_ms(self, now: Instant) -> tuple[int, int] | None:
        selection = self.criteria.selection
        if isinstance(selection, LastGames):
            return None
        first, last = selection.days(now.local_day(self.rollover_hour))
        return day_bounds_ms(first, last, now.utc_offset_s, self.rollover_hour)

    def _plan(
        self, coverage: Coverage, probe: int | None, now: Instant, *, record: bool = True
    ) -> list[FetchStep]:
        """The downloads that would complete the cache for the criteria (forward first).
        With `record`, a fresh cache is extended to now (no download needed)."""
        selection = self.criteria.selection
        window = self._window_ms(now)
        now_ms = now.ts_ms
        if coverage.empty or coverage.covered_from_ms is None or coverage.covered_to_ms is None:
            if window is None:
                assert isinstance(selection, LastGames)
                return [FetchStep(0, now_ms, backward=True, stop_after=selection.n)]
            return [FetchStep(window[0], now_ms, backward=True)]

        steps = []
        age = coverage.age_ms(now_ms) or 0
        # the platforms count rated games only: an unchanged count says no rated game is new
        unchanged = probe is not None and probe == coverage.probe_count
        # ... and casual games are taken as current only for a recent cache (§13.5)
        current = unchanged and age < UNRATED_MAX_AGE_MS
        if current and now_ms > coverage.covered_to_ms and record:
            # nothing new since the last fetch: the coverage reaches to now at no cost (the
            # only cache write before consent; it records a fact, not a download)
            self.games.record_fetch(
                self.criteria.player,
                [],
                from_ms=coverage.covered_to_ms + 1,
                to_ms=now_ms,
                probe_count=probe,
            )
        elif unchanged and self.criteria.rated_only:
            # nothing new for this report, but the coverage (every game) is not extended: casual
            # games since `covered_to` may exist and are fetched by the next forward step
            pass
        elif not current and now_ms > coverage.covered_to_ms:
            since = self._forward_from(coverage.covered_to_ms)
            steps.append(FetchStep(since, now_ms, backward=False))

        if window is None:
            assert isinstance(selection, LastGames)
            missing = selection.n - self.games.count_last(
                self.criteria.player,
                selection.n,
                time_class=self.criteria.time_class,
                rated_only=self.criteria.rated_only,
            )
            if missing > 0 and not coverage.account_start_reached:
                steps.append(
                    FetchStep(0, coverage.covered_from_ms - 1, backward=True, stop_after=missing)
                )
        elif not coverage.reaches_back_to(window[0]) and window[0] < coverage.covered_from_ms:
            steps.append(FetchStep(window[0], coverage.covered_from_ms - 1, backward=True))
        return steps

    def _forward_from(self, covered_to_ms: int) -> int:
        """Where a forward step starts: after the coverage, or for lichess a margin before its
        end (`LICHESS_LATE_END_MS`); the coverage contains the start either way."""
        if self.criteria.player.platform is Platform.LICHESS:
            return max(0, covered_to_ms + 1 - LICHESS_LATE_END_MS)
        return covered_to_ms + 1

    def _cached_last(self, n: int) -> tuple[Game, ...]:
        return self.games.last_games(
            self.criteria.player,
            n,
            time_class=self.criteria.time_class,
            rated_only=self.criteria.rated_only,
        )

    # --- without the network: the page's preview -------------------------------------------

    def preview(self, *, downloads: bool = True) -> Preview:
        """The cache's state for the criteria and the likely cost, with no request: a cache
        updated within `PREVIEW_FRESH_MS` is assumed current. `downloads=False` (offline, or
        the setting `never`) plans no download."""
        now = self.clock.now()
        coverage = self.games.coverage(self.criteria.player)
        steps: list[FetchStep] = []
        if downloads:
            age = coverage.age_ms(now.ts_ms)
            recent = age is not None and age < PREVIEW_FRESH_MS
            self._probe_count = None
            steps = self._plan(
                coverage, coverage.probe_count if recent else None, now, record=False
            )
            if recent:  # a recent cache is current: no forward step
                steps = [s for s in steps if s.backward]
        cached = self._count_selected(now)
        requested = self._requested_games()
        if requested is not None:
            expected: int | None = requested if steps else min(requested, cached)
        else:
            expected = None if steps else cached
        return Preview(
            coverage,
            cached,
            requested,
            tuple(steps),
            self.estimate(steps, coverage, now),
            expected,
        )

    # --- the cache alone: "Update cache" ----------------------------------------------------

    def update_cache(self, ctx: FetchContext | None = None) -> int:
        """Download what the criteria need, without a report (the user asked: no consent).
        Returns the new games stored. Raises `NetworkError`, `UserAgentError` or
        `FetchCancelled`; complete parts stay in the cache."""
        if ctx is None:
            ctx = FetchContext(self.cancel, self._download_progress, self.max_requests)
        else:
            self.cancel = ctx.cancel
        now = self.clock.now()
        coverage = self.games.coverage(self.criteria.player)
        probe = self._probe_count = self._probe(ctx)
        steps = self._plan(coverage, probe, now)
        downloaded = 0
        for step in steps:
            downloaded += self._fetch(step, ctx, Counter())
        self._stamp_probe(probe)
        return downloaded

    # --- 2. consent ------------------------------------------------------------------------

    def _ask(self, steps: Sequence[FetchStep], coverage: Coverage, now: Instant) -> Consent:
        estimate = self.estimate(steps, coverage, now)
        self._estimate = estimate
        if self.download_mode is DownloadMode.ALWAYS:
            return Consent.ALLOW
        if self.download_mode is DownloadMode.NEVER:
            return Consent.DENY
        if self.consent is None:
            raise ValueError("ask mode needs a consent callback")
        self._phase(Phase.CONSENT)
        cached = self._count_selected(now)
        answer = self.consent(
            ConsentRequest(self.criteria, estimate, cached, self._requested_games())
        )
        if answer is Consent.CANCEL:
            self.cancel.set()
        self._check_cancel()
        return answer

    def estimate(self, steps: Sequence[FetchStep], coverage: Coverage, now: Instant) -> Estimate:
        """A rough cost of the download and the analysis (DESIGN §4)."""
        chess_com = self.criteria.player.platform.value == "chess.com"
        requests = 0
        games: int | None = 0
        cached_total = sum(coverage.cached_counts.values())
        months_covered = max(1, _months(coverage.covered_from_ms, coverage.covered_to_ms))
        per_month = cached_total / months_covered if cached_total else CHESS_COM_GAMES_PER_MONTH
        for step in steps:
            if not step.backward:
                new = None
                probe = self._probe_count
                if probe is not None and coverage.probe_count is not None:
                    new = max(0, probe - coverage.probe_count)
                months = _months(step.since_ms, step.until_ms)
            elif step.stop_after is not None:
                new = step.stop_after
                months = max(1, math.ceil(step.stop_after / max(1.0, per_month)))
            else:
                new = None
                months = _months(step.since_ms, step.until_ms)
            requests += 1 + months if chess_com else 1
            games = None if games is None or new is None else games + new
        requests = min(requests, self.max_requests)

        requested = self._requested_games()
        cached = self._count_selected(now)
        if not steps:  # nothing to download: the cache is all there will be
            expected = cached
        else:
            expected = requested if requested is not None else cached + (games or 0)
        to_analyse = 0 if self.engine is None else min(expected, self.max_engine_games)
        plies = to_analyse * DEFAULT_PLIES_PER_GAME
        workers = self.engine.workers if self.engine is not None else 1
        seconds = (
            requests * SECONDS_PER_REQUEST
            + (games or 0) / GAMES_PER_SECOND
            + plies * SECONDS_PER_PLY / workers
        )
        return Estimate(requests, games, to_analyse, plies, seconds)

    # --- 3. download -----------------------------------------------------------------------

    def _fetch(
        self,
        step: FetchStep,
        ctx: FetchContext,
        excluded: Counter[ExclusionReason],
    ) -> int:
        """Run one step; complete parts go to the cache as soon as they are complete."""
        account = self.criteria.player
        validators = self.games.coverage(account).usable_validators()
        top = step.until_ms
        pending: list[Game] = []
        months: dict[Month, MonthFetched] = {}
        found = 0
        stored = 0
        items = self.adapter.fetch_games(
            account, step.since_ms, step.until_ms, ctx, validators=validators
        )
        try:
            for item in items:
                self._check_cancel()
                if isinstance(item, Game):
                    pending.append(item)
                    if self._matches(item):
                        found += 1
                    stop = step.stop_after is not None and found >= step.stop_after
                    if stop and not self._uses_months(item):
                        # a stream (lichess): everything since the oldest game seen is here
                        oldest = min(g.end_time for g in pending)
                        return stored + self._record(pending, oldest, top, None)
                    continue
                if not isinstance(item, MonthFetched):
                    excluded[item.reason] += 1
                    continue
                months[item.month] = item
                if step.backward:
                    boundary = max(step.since_ms, item.month.start_ms)
                    if boundary <= top:
                        stored += self._record(pending, boundary, top, {item.month: item})
                    pending, top = [], boundary - 1
                    if step.stop_after is not None and found >= step.stop_after:
                        return stored
            # exhausted: the whole range is complete
            start_reached = step.backward and step.since_ms == 0
            if step.since_ms <= top:
                stored += self._record(
                    pending, step.since_ms, top, None if step.backward else months, start_reached
                )
            elif start_reached:  # the months reached the range's start exactly
                edge = self.games.coverage(account).covered_from_ms
                if edge is not None:
                    self.games.record_fetch(
                        account, [], from_ms=edge, to_ms=edge, account_start_reached=True
                    )
            return stored
        finally:
            items.close()

    def _record(
        self,
        games: Sequence[Game],
        from_ms: int,
        to_ms: int,
        months: Mapping[Month, MonthFetched] | None,
        start_reached: bool = False,
    ) -> int:
        return self.games.record_fetch(
            self.criteria.player,
            [g for g in games if from_ms <= g.end_time <= to_ms],
            from_ms=from_ms,
            to_ms=to_ms,
            account_start_reached=start_reached,
            month_validators={m: f.validators for m, f in (months or {}).items()},
        )

    def _stamp_probe(self, probe: int | None) -> None:
        """After a complete download the cache is current: remember the platform's count."""
        covered_to = self.games.coverage(self.criteria.player).covered_to_ms
        if probe is not None and covered_to is not None:
            self.games.record_fetch(
                self.criteria.player, [], from_ms=covered_to, to_ms=covered_to, probe_count=probe
            )

    def _uses_months(self, game: Game) -> bool:
        return game.platform.value == "chess.com"

    def _matches(self, game: Game) -> bool:
        return game.time_class is self.criteria.time_class and (
            game.rated or not self.criteria.rated_only
        )

    # --- 4. select and analyse -------------------------------------------------------------

    def _requested_games(self) -> int | None:
        selection = self.criteria.selection
        return selection.n if isinstance(selection, LastGames) else None

    def _count_selected(self, now: Instant) -> int:
        """How many games `_select` would return, without replaying a move
        (`GameStore.count_games`), so the preview stays cheap on the UI thread."""
        criteria = self.criteria
        selection = criteria.selection
        if isinstance(selection, LastGames):
            return self.games.count_last(
                criteria.player,
                selection.n,
                time_class=criteria.time_class,
                rated_only=criteria.rated_only,
            )
        window = self._window_ms(now)
        assert window is not None
        return self.games.count_games(
            criteria.player,
            time_class=criteria.time_class,
            rated_only=criteria.rated_only,
            start_ms=window[0],
            end_ms=window[1],
        )

    def _select(self, now: Instant) -> list[Game]:
        selection = self.criteria.selection
        if isinstance(selection, LastGames):
            return list(self._cached_last(selection.n))
        assert isinstance(selection, Window)
        window = self._window_ms(now)
        assert window is not None
        return list(
            self.games.games(
                self.criteria.player,
                time_class=self.criteria.time_class,
                rated_only=self.criteria.rated_only,
                start_ms=window[0],
                end_ms=window[1],
            )
        )

    def _sample(self, games: Sequence[Game], report_id: uuid.UUID) -> list[Game]:
        """At most `max_engine_games`, a uniform sample seeded by the report id, in order."""
        if len(games) <= self.max_engine_games:
            return list(games)
        chosen = set(random.Random(report_id.int).sample(range(len(games)), self.max_engine_games))
        return [g for i, g in enumerate(games) if i in chosen]

    # --- 5. the report ---------------------------------------------------------------------

    def _report(
        self,
        games: Sequence[Game],
        sections: dict[str, SectionJson],
        warnings: list[WarningJson],
        engine: dict[str, object] | None,
        excluded: Counter[ExclusionReason],
        now: Instant,
    ) -> ReportJson:
        account = self.criteria.player
        coverage = self.games.coverage(account)
        meta: MetaJson = {
            "player": {
                "platform": account.platform.value,
                "id": account.platform_id,
                "name": account.username,
            },
            "time_class": self.criteria.time_class.value,
            "rated_only": self.criteria.rated_only,
            "criteria": selection_to_json(self.criteria.selection),
            "requested_games": self._requested_games(),
            "actual_games": len(games),
            "date_range": (
                {"first_ms": games[0].end_time, "last_ms": games[-1].end_time} if games else None
            ),
            "generated_at_ms": now.ts_ms,
            "utc_offset_s": now.utc_offset_s,
            "engine": engine,  # type: ignore[typeddict-item]
            "cache_age_ms": coverage.age_ms(now.ts_ms),
            "excluded": {reason.value: n for reason, n in sorted(excluded.items())},
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "algorithm_version": ALGORITHM_VERSION,
            "meta": meta,
            "games": [
                {
                    "id": g.id,
                    "end_time": g.end_time,
                    "color": player_color(g, account),
                    "outcome": g.outcome_for(account).value,
                    "opp_rating": g.opponent_of(account).rating,
                    "opening_family": opening_family(g.opening.name) or None,
                }
                for g in games
            ],
            "sections": sections,
            "warnings": warnings,
        }


def _months(from_ms: int | None, to_ms: int | None) -> int:
    """UTC months touched by `[from_ms, to_ms]`."""
    if from_ms is None or to_ms is None or to_ms < from_ms:
        return 0
    first, last = Month.of(max(0, from_ms)), Month.of(max(0, to_ms))
    return (last.year - first.year) * 12 + last.month - first.month + 1
