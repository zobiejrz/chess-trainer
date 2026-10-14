"""The New report view of the player evaluation page. See SPEC.md §13.13.

The form: one time class, rated games only (default) or all, and the games — the last N
(40, 60, 100 or a custom 10 to 1000) or a period (day, week, month, quarter, year or custom
dates, at most five years). Below it the estimate and **Generate report**. A sample likely
below `LOW_SAMPLE_GAMES` is warned about.

The view also owns the *Downloaded games* card (`cache_card`), which the page shows on the
Summary (§13.12): games cached, the newest game, when it was last updated and how long ago,
**Update cache** (downloads what the form's criteria need, in a worker thread) and **Clear
cache**, with its own message line.

Generating runs a `ReportJob` with progress in two stages — the download (with its details),
then the report (analysis and building) — and Cancel. The download consent popup comes from
the job (DESIGN §8). When the developer constants are unusable (§13.7) nothing can be
downloaded: Update cache is disabled, the constants message shows, and Generate builds from
the cached games alone (offline: no request, no consent popup), if there are any.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt, Signal, Slot
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.engine_pass import engine_config_from_settings
from chess_trainer.player_eval.http import FetchContext, FetchProgress, UserAgentError
from chess_trainer.player_eval.jobs.report_job import (
    DEFAULT_MAX_REQUESTS,
    Consent,
    ConsentRequest,
    JobProgress,
    Phase,
    Preview,
    ReportJob,
    ReportJobResult,
)
from chess_trainer.player_eval.models import (
    MAX_LAST_GAMES,
    MIN_LAST_GAMES,
    Account,
    LastGames,
    Platform,
    ReportCriteria,
    Selection,
    TimeClass,
    Window,
    WindowKind,
)
from chess_trainer.player_eval.players import shown_username
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.player_eval.stats.sections import LOW_SAMPLE_GAMES
from chess_trainer.settings import DownloadPolicy, Settings
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.player_eval.consent import (
    AskConsent,
    estimate_text,
    qt_ask_consent,
    remember_answer,
)
from chess_trainer.ui.player_eval.fetch_worker import FetchTask
from chess_trainer.ui.player_eval.labels import (
    TIME_CLASS_KEYS,
    BlockedPanel,
    error_reason,
    format_age,
    format_moment,
    missing,
)
from chess_trainer.ui.player_eval.report_job_worker import ReportJobTask
from chess_trainer.ui.widgets import Toggle

_log = logging.getLogger(__name__)

Confirm = Callable[[str, str, str], bool]
LAST_GAMES_PRESETS = (40, 60, 100)
CUSTOM = "custom"
WINDOW_KEYS = {
    WindowKind.DAY: tr_key("player_eval.new.window_day"),
    WindowKind.WEEK: tr_key("player_eval.new.window_week"),
    WindowKind.MONTH: tr_key("player_eval.new.window_month"),
    WindowKind.QUARTER: tr_key("player_eval.new.window_quarter"),
    WindowKind.YEAR: tr_key("player_eval.new.window_year"),
    WindowKind.CUSTOM: tr_key("player_eval.new.custom"),
}
DEFAULT_CUSTOM_DAYS = 30


def _qdate(day: date) -> QDate:
    return QDate(day.year, day.month, day.day)


def _pydate(day: QDate) -> date:
    return date(day.year(), day.month(), day.day())


def _segments(
    texts: Texts, choices: list[tuple[object, str]], parent: QWidget
) -> tuple[QButtonGroup, dict[object, QPushButton], QHBoxLayout]:
    group = QButtonGroup(parent)
    group.setExclusive(True)
    buttons: dict[object, QPushButton] = {}
    row = QHBoxLayout()
    row.setSpacing(0)
    for index, (choice, key) in enumerate(choices):
        button = QPushButton()
        if key.startswith("player_eval."):
            texts.bind(button.setText, key)
        else:
            button.setText(key)  # a number
        button.setObjectName("segment")
        button.setCheckable(True)
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if index == 0:
            button.setProperty("position", "first")
        elif index == len(choices) - 1:
            button.setProperty("position", "last")
        group.addButton(button)
        buttons[choice] = button
        row.addWidget(button)
    row.addStretch(1)
    return group, buttons, row


class StageRow(QWidget):
    """One stage of the progress: its name, what it is doing, a bar."""

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._texts = Texts()
        self.name = QLabel()
        self.name.setObjectName("stageName")
        self._texts.bind(self.name.setText, key)
        self.detail = QLabel()
        self.detail.setObjectName("muted")
        self.detail.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setObjectName("stageBar")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.name)
        layout.addWidget(self.detail)
        layout.addWidget(self.bar)
        on_language_changed(self, self._texts.apply)

    def show_state(self, detail: str, done: int | None = None, total: int | None = None) -> None:
        """`total` `None` with `done` `None`: no bar; `total` `None` alone: a busy bar."""
        self.detail.setText(detail)
        self.bar.setVisible(done is not None or total is not None)
        if total is None or total <= 0:
            self.bar.setRange(0, 0 if done is not None else 1)
        else:
            self.bar.setRange(0, total)
            self.bar.setValue(min(done or 0, total))


class NewReportView(QWidget):
    report_created = Signal(object)
    """The new report's `uuid.UUID`."""
    cache_changed = Signal()
    """A cache update, clear or report job ended: the cached games may differ."""

    def __init__(
        self,
        services: PlayerEvalServices,
        *,
        ask_consent: AskConsent | None = None,
        confirm: Confirm | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._ask_consent = ask_consent or qt_ask_consent(self)
        self._confirm = confirm or QtDialogs(self).confirm
        self._account: Account | None = None
        self._user_agent_error: UserAgentError | None = None
        self._preview: Preview | None = None
        self._job_task: ReportJobTask | None = None
        self._cache_task: FetchTask | None = None
        self._analyses: AnalysisStore | None = None
        self._downloaded_any = False
        self._download_denied = False
        self._message: tuple[str, dict[str, object], bool] | None = None
        self._cache_message: tuple[str, dict[str, object], bool] | None = None
        self._texts = Texts()
        self._building = True  # no previews while the controls are set up

        # --- the form ---
        self.time_group, self.time_buttons, time_row = _segments(
            self._texts, [(tc, TIME_CLASS_KEYS[tc]) for tc in TimeClass], self
        )
        self.time_buttons[TimeClass.BLITZ].setChecked(True)
        self.rated_box = Toggle()
        self._texts.bind(self.rated_box.setText, "player_eval.new.rated_only")
        self.rated_box.setChecked(True)

        self.last_radio = QRadioButton()
        self._texts.bind(self.last_radio.setText, "player_eval.new.last_games")
        self.window_radio = QRadioButton()
        self._texts.bind(self.window_radio.setText, "player_eval.new.period")
        self.last_radio.setChecked(True)
        mode_group = QButtonGroup(self)
        mode_group.addButton(self.last_radio)
        mode_group.addButton(self.window_radio)

        self.last_group, self.last_buttons, last_row = _segments(
            self._texts,
            [
                *((n, str(n)) for n in LAST_GAMES_PRESETS),
                (CUSTOM, tr_key("player_eval.new.custom")),
            ],
            self,
        )
        self.last_buttons[LAST_GAMES_PRESETS[0]].setChecked(True)
        self.last_spin = QSpinBox()
        self.last_spin.setRange(MIN_LAST_GAMES, MAX_LAST_GAMES)
        self.last_spin.setValue(50)
        self._texts.bind(self.last_spin.setToolTip, "player_eval.new.last_bounds")
        last_row.insertWidget(last_row.count() - 1, self.last_spin)

        self.window_group, self.window_buttons, window_row = _segments(
            self._texts, list(WINDOW_KEYS.items()), self
        )
        self.window_buttons[WindowKind.MONTH].setChecked(True)
        today = services.clock.now().local_day(services.settings.current.rollover_hour)
        self.start_edit = QDateEdit(_qdate(today - timedelta(days=DEFAULT_CUSTOM_DAYS - 1)))
        self.end_edit = QDateEdit(_qdate(today))
        for edit in (self.start_edit, self.end_edit):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("yyyy-MM-dd")  # unambiguous in every language
            edit.setMaximumDate(_qdate(today))
        self.dates = QWidget()
        dates = QHBoxLayout(self.dates)
        dates.setContentsMargins(0, 0, 0, 0)
        from_label, to_label = QLabel(), QLabel()
        self._texts.bind(from_label.setText, "player_eval.new.from")
        self._texts.bind(to_label.setText, "player_eval.new.to")
        dates.addWidget(from_label)
        dates.addWidget(self.start_edit)
        dates.addWidget(to_label)
        dates.addWidget(self.end_edit)
        dates.addStretch(1)
        self.criteria_error = QLabel()
        self.criteria_error.setObjectName("problems")
        self.criteria_error.setWordWrap(True)

        form = QGridLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        for row, (key, field) in enumerate(
            (
                (tr_key("player_eval.new.time_class"), time_row),
                (tr_key("player_eval.new.games"), None),
            )
        ):
            label = QLabel()
            self._texts.bind(label.setText, key)
            form.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            if field is not None:
                form.addLayout(field, row, 1)
        games = QVBoxLayout()
        games.setSpacing(6)
        games.addWidget(self.rated_box)
        games.addWidget(self.last_radio)
        games.addLayout(last_row)
        games.addWidget(self.window_radio)
        games.addLayout(window_row)
        games.addWidget(self.dates)
        games.addWidget(self.criteria_error)
        form.addLayout(games, 1, 1)
        form.setColumnStretch(1, 1)

        # --- the cache panel ---
        self.cache_card = QFrame()
        self.cache_card.setObjectName("card")
        cache_title = QLabel()
        cache_title.setObjectName("cardTitle")
        self._texts.bind(cache_title.setText, "player_eval.cache.title")
        self.cache_games = QLabel()
        self.cache_newest = QLabel()
        self.cache_updated = QLabel()
        self.update_button = QPushButton()
        self._texts.bind(self.update_button.setText, "player_eval.cache.update")
        self.update_button.setAutoDefault(False)
        self.update_button.clicked.connect(self.update_cache)
        self.clear_button = QPushButton()
        self._texts.bind(self.clear_button.setText, "player_eval.cache.clear")
        self.clear_button.setAutoDefault(False)
        self.clear_button.clicked.connect(self.clear_cache)
        self.cache_cancel_button = QPushButton()
        self._texts.bind(self.cache_cancel_button.setText, "common.cancel")
        self.cache_cancel_button.setAutoDefault(False)
        self.cache_cancel_button.clicked.connect(self.cancel)
        self.cache_progress = QLabel()
        self.cache_progress.setObjectName("muted")
        self.cache_message = QLabel()
        self.cache_message.setWordWrap(True)
        self.blocked = BlockedPanel()
        self.blocked.check_again_requested.connect(self.check_user_agent)
        cache_buttons = QHBoxLayout()
        cache_buttons.addWidget(self.update_button)
        cache_buttons.addWidget(self.cache_cancel_button)
        cache_buttons.addWidget(self.cache_progress, 1)
        cache_buttons.addWidget(self.clear_button)
        card = QVBoxLayout(self.cache_card)
        card.setContentsMargins(16, 12, 16, 12)
        card.setSpacing(4)
        card.addWidget(cache_title)
        card.addWidget(self.cache_games)
        card.addWidget(self.cache_newest)
        card.addWidget(self.cache_updated)
        card.addSpacing(6)
        card.addLayout(cache_buttons)
        card.addWidget(self.cache_message)

        # --- estimate and generate ---
        self.warning = QLabel()
        self.warning.setObjectName("warning")
        self.warning.setWordWrap(True)
        self.estimate_label = QLabel()
        self.estimate_label.setObjectName("muted")
        self.estimate_label.setWordWrap(True)
        self.generate_button = QPushButton()
        self.generate_button.setObjectName("primaryButton")
        self.generate_button.setAutoDefault(False)
        self.generate_button.clicked.connect(self.generate)
        self.message = QLabel()
        self.message.setWordWrap(True)
        generate_row = QHBoxLayout()
        generate_row.addWidget(self.generate_button)
        generate_row.addWidget(self.estimate_label, 1)

        self.form = QWidget()
        form_layout = QVBoxLayout(self.form)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setSpacing(14)
        form_layout.addLayout(form)
        form_layout.addWidget(self.blocked)
        form_layout.addWidget(self.warning)
        form_layout.addLayout(generate_row)
        form_layout.addWidget(self.message)

        # --- progress ---
        self.progress = QFrame()
        self.progress.setObjectName("card")
        progress_title = QLabel()
        progress_title.setObjectName("cardTitle")
        self._texts.bind(progress_title.setText, "player_eval.progress.title")
        self.download_stage = StageRow(tr_key("player_eval.progress.download"))
        self.report_stage = StageRow(tr_key("player_eval.progress.report"))
        self.cancel_button = QPushButton()
        self._texts.bind(self.cancel_button.setText, "common.cancel")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.cancel)
        progress = QVBoxLayout(self.progress)
        progress.setContentsMargins(16, 12, 16, 12)
        progress.setSpacing(12)
        progress.addWidget(progress_title)
        progress.addWidget(self.download_stage)
        progress.addWidget(self.report_stage)
        progress.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignLeft)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.addWidget(self.form)
        layout.addWidget(self.progress)
        layout.addStretch(1)

        for group in (self.time_group, self.last_group, self.window_group, mode_group):
            group.buttonClicked.connect(self._on_form_changed)
        self.rated_box.toggled.connect(self._on_form_changed)
        self.last_spin.valueChanged.connect(self._on_form_changed)
        self.start_edit.dateChanged.connect(self._on_form_changed)
        self.end_edit.dateChanged.connect(self._on_form_changed)
        self._preview_inputs = _preview_inputs(services.settings.current)
        unsubscribe = services.settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())
        self._building = False
        self.progress.setVisible(False)
        self.refresh()
        on_language_changed(self, self.retranslate)

    # --- state -----------------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._job_task is not None or self._cache_task is not None

    @property
    def offline(self) -> bool:
        """No download can work: the developer constants are unusable."""
        return self._user_agent_error is not None

    def set_player(self, account: Account | None) -> None:
        self._account = account
        chess_com = account is not None and account.platform is Platform.CHESS_COM
        classical = self.time_buttons[TimeClass.CLASSICAL]
        classical.setVisible(not chess_com)  # chess.com has no classical games
        if chess_com and classical.isChecked():
            self.time_buttons[TimeClass.RAPID].setChecked(True)
        self._set_message(None)
        self._set_cache_message(None)
        self.check_user_agent()

    def retranslate(self) -> None:
        self._texts.apply()
        self.refresh()

    def check_user_agent(self) -> None:
        """Read the developer constants again (no network) and update the controls."""
        try:
            self._services.check_user_agent()
        except UserAgentError as exc:
            self._user_agent_error = exc
        else:
            self._user_agent_error = None
        self.refresh()

    def selected_time_class(self) -> TimeClass:
        return next(tc for tc in TimeClass if self.time_buttons[tc].isChecked())

    def criteria(self) -> ReportCriteria | None:
        """The criteria the form shows; `None` (with the reason shown) if they are invalid."""
        account = self._account
        if account is None:
            return None
        time_class = self.selected_time_class()
        selection: Selection
        try:
            if self.last_radio.isChecked():
                chosen = next(k for k, b in self.last_buttons.items() if b.isChecked())
                n = chosen if isinstance(chosen, int) else self.last_spin.value()
                selection = LastGames(n)
            else:
                kind = next(k for k, b in self.window_buttons.items() if b.isChecked())
                assert isinstance(kind, WindowKind)
                if kind is WindowKind.CUSTOM:
                    start, end = _pydate(self.start_edit.date()), _pydate(self.end_edit.date())
                    if end < start:
                        raise _Invalid(tr_key("player_eval.new.error_order"))
                    selection = Window(kind, start, end)
                else:
                    selection = Window(kind)
        except _Invalid as exc:
            self.criteria_error.setText(tr(exc.key))
            return None
        except ValueError:
            self.criteria_error.setText(tr("player_eval.new.error_long"))
            return None
        self.criteria_error.setText("")
        return ReportCriteria(account, time_class, selection, self.rated_box.isChecked())

    def _job(self, criteria: ReportCriteria, *, offline: bool = False) -> ReportJob:
        services = self._services
        settings = services.settings.current
        engine = engine_config_from_settings(settings)
        return ReportJob(
            criteria=criteria,
            adapter=services.adapter(criteria.player.platform),
            games=services.games,
            profiles=services.profiles,
            paths=services.paths,
            clock=services.clock,
            rollover_hour=settings.rollover_hour,
            engine=engine if engine.engine_path() is not None else None,
            engine_factory=services.engine_factory,
            download_mode=settings.player_eval_download,
            offline=offline,
            max_requests=DEFAULT_MAX_REQUESTS,
        )

    def refresh(self) -> None:
        """Show the cache, the estimate and the warning for the form's criteria."""
        if self._building:
            return
        custom_last = self.last_buttons[CUSTOM].isChecked()
        self.last_spin.setVisible(custom_last)
        last = self.last_radio.isChecked()
        for button in (*self.last_buttons.values(), self.last_spin):
            button.setEnabled(last)
        for button in self.window_buttons.values():
            button.setEnabled(not last)
        self.dates.setVisible(not last and self.window_buttons[WindowKind.CUSTOM].isChecked())
        self.blocked.set_error(self._user_agent_error)

        criteria = self.criteria()
        account = self._account
        preview = None
        if criteria is not None and not self.busy:
            policy = self._services.settings.current.player_eval_download
            downloads = not self.offline and policy is not DownloadPolicy.NEVER
            preview = self._job(criteria, offline=self.offline).preview(downloads=downloads)
            self._preview = preview
        elif not self.busy:
            self._preview = None
        preview = self._preview
        self._show_cache(account, preview)
        self._show_estimate(criteria, preview)

        can_start = account is not None and not self.busy
        for widget in (
            *self.time_buttons.values(),
            self.rated_box,
            self.last_radio,
            self.window_radio,
        ):
            widget.setEnabled(not self.busy)
        self.update_button.setEnabled(can_start and criteria is not None and not self.offline)
        self.update_button.setVisible(self._cache_task is None)
        self.cache_cancel_button.setVisible(self._cache_task is not None)
        coverage = preview.coverage if preview is not None else None
        has_cache = coverage is not None and (not coverage.empty or bool(coverage.cached_counts))
        self.clear_button.setEnabled(can_start and has_cache)
        offline_possible = preview is not None and preview.cached_games > 0
        self.generate_button.setEnabled(
            can_start and criteria is not None and (not self.offline or offline_possible)
        )
        self.generate_button.setText(
            tr("player_eval.new.generate_offline")
            if self.offline
            else tr("player_eval.new.generate")
        )
        self._show_message()

    def _show_cache(self, account: Account | None, preview: Preview | None) -> None:
        if account is None or preview is None:
            for label in (self.cache_games, self.cache_newest, self.cache_updated):
                label.setText("")
            return
        coverage = preview.coverage
        total = sum(coverage.cached_counts.values())
        time_class = self.selected_time_class()
        self.cache_games.setText(
            tr(
                "player_eval.cache.games",
                count=total,
                matching=coverage.cached_counts.get(time_class, 0),
                time_class=tr(TIME_CLASS_KEYS[time_class]),
            )
        )
        now = self._services.clock.now()
        newest = coverage.high_water_ms
        self.cache_newest.setText(
            tr(
                "player_eval.cache.newest",
                when=missing() if newest is None else format_moment(newest, now.utc_offset_s),
            )
        )
        updated = coverage.covered_to_ms
        if updated is None:
            self.cache_updated.setText(tr("player_eval.cache.never"))
        else:
            self.cache_updated.setText(
                tr(
                    "player_eval.cache.updated",
                    when=format_moment(updated, now.utc_offset_s),
                    age=format_age(max(0, now.ts_ms - updated)),
                )
            )

    def _show_estimate(self, criteria: ReportCriteria | None, preview: Preview | None) -> None:
        if criteria is None or preview is None:
            self.estimate_label.setText("")
            self.warning.setVisible(False)
            return
        if self.offline or not preview.steps:
            self.estimate_label.setText(
                tr("player_eval.estimate.cached_only", count=preview.estimate.games_to_analyse)
                if preview.estimate.games_to_analyse
                else tr("player_eval.estimate.cached_only_no_engine")
            )
        else:
            self.estimate_label.setText(estimate_text(preview.estimate))
        expected = preview.expected_games
        low = expected is not None and expected < LOW_SAMPLE_GAMES
        self.warning.setVisible(low)
        if low:
            self.warning.setText(
                tr("player_eval.new.insufficient", count=expected, minimum=LOW_SAMPLE_GAMES)
            )

    def _set_message(self, key: str | None, *, problem: bool = False, **params: object) -> None:
        self._message = None if key is None else (key, params, problem)
        self._show_message()

    def _set_cache_message(
        self, key: str | None, *, problem: bool = False, **params: object
    ) -> None:
        self._cache_message = None if key is None else (key, params, problem)
        self._show_message()

    def _show_message(self) -> None:
        for label, message in (
            (self.message, self._message),
            (self.cache_message, self._cache_message),
        ):
            label.setVisible(message is not None)
            if message is not None:
                key, params, problem = message
                label.setText(tr(key, **params))
                label.setObjectName("problems" if problem else "muted")
                label.style().unpolish(label)
                label.style().polish(label)

    @Slot()
    def _on_form_changed(self, *_args: object) -> None:
        self.refresh()

    def _on_settings(self, settings: Settings) -> None:
        """Preview again only when a setting it depends on changed (not, say, the volume)."""
        inputs = _preview_inputs(settings)
        if inputs != self._preview_inputs:
            self._preview_inputs = inputs
            self.refresh()

    # --- cache actions ---------------------------------------------------------------------

    def update_cache(self) -> None:
        """Download what the criteria need into the cache (no report, no consent)."""
        criteria = self.criteria()
        if criteria is None or self.busy:
            return
        self.check_user_agent()
        if self.offline:
            return
        job = self._job(criteria)

        def run(ctx: FetchContext) -> object:
            return job.update_cache(ctx)

        task = FetchTask(run, self, max_requests=DEFAULT_MAX_REQUESTS)
        task.worker.progress.connect(self._on_cache_progress)
        task.worker.finished.connect(self._on_cache_updated)
        task.worker.error.connect(self._on_cache_error)
        task.worker.cancelled.connect(self._on_cache_cancelled)
        task.worker.user_agent_error.connect(self._on_cache_user_agent_error)
        task.done.connect(self._on_cache_task_done)
        self._cache_task = task
        self._set_cache_message(None)
        self.cache_progress.setText(tr("player_eval.cache.checking"))
        self.refresh()
        task.start()

    @Slot(object)
    def _on_cache_progress(self, progress: object) -> None:
        if isinstance(progress, FetchProgress):
            self.cache_progress.setText(
                tr(
                    "player_eval.cache.downloading",
                    count=progress.games,
                    requests=progress.requests,
                )
            )

    @Slot(object)
    def _on_cache_updated(self, count: object) -> None:
        self._set_cache_message(tr_key("player_eval.cache.updated_count"), count=count)

    @Slot(object)
    def _on_cache_error(self, error: object) -> None:
        self._set_cache_message(
            tr_key("player_eval.cache.update_failed"), problem=True, reason=error_reason(error)
        )

    @Slot()
    def _on_cache_cancelled(self) -> None:
        self._set_cache_message(tr_key("player_eval.cache.update_cancelled"))

    @Slot()
    def _on_cache_task_done(self) -> None:
        task, self._cache_task = self._cache_task, None
        if task is not None:
            task.deleteLater()
        self.cache_progress.setText("")
        self.refresh()
        self.cache_changed.emit()

    def clear_cache(self) -> None:
        """After a confirmation, delete the player's cached games (reports are kept)."""
        account = self._account
        if account is None or self.busy:
            return
        if self._confirm(
            tr("player_eval.cache.clear_title"),
            tr(
                "player_eval.cache.clear_text",
                name=shown_username(self._services.settings.current, account.username),
            ),
            tr("player_eval.cache.clear"),
        ):
            self._services.games.clear(account)
            self._set_cache_message(tr_key("player_eval.cache.cleared"))
            self.refresh()
            self.cache_changed.emit()

    # --- generating ------------------------------------------------------------------------

    def generate(self) -> None:
        criteria = self.criteria()
        if criteria is None or self.busy:
            return
        self.check_user_agent()
        offline = self.offline
        if offline and (self._preview is None or self._preview.cached_games == 0):
            return
        job = self._job(criteria, offline=offline)
        self._analyses = self._services.open_analyses() if job.engine is not None else None
        job.analyses = self._analyses
        task = ReportJobTask(job, self)
        worker = task.worker
        worker.phase.connect(self._on_phase)
        worker.progress.connect(self._on_progress)
        worker.consent_needed.connect(self._on_consent_needed)
        worker.finished.connect(self._on_finished)
        worker.cancelled.connect(self._on_cancelled)
        worker.error.connect(self._on_error)
        worker.user_agent_error.connect(self._on_user_agent_error)
        task.done.connect(self._on_job_done)
        self._job_task = task
        self._downloaded_any = False
        self._download_denied = False
        self._set_message(None)
        self.download_stage.show_state(
            tr("player_eval.progress.offline") if offline else tr("player_eval.progress.waiting")
        )
        self.report_stage.show_state(tr("player_eval.progress.waiting"))
        self.cancel_button.setEnabled(True)
        self.form.setVisible(False)
        self.progress.setVisible(True)
        self.refresh()
        task.start()

    def cancel(self) -> None:
        """Cancel the running report or cache update."""
        if self._job_task is not None:
            self._job_task.cancel()
            self.cancel_button.setEnabled(False)
        if self._cache_task is not None:
            self._cache_task.cancel()

    @Slot(object)
    def _on_phase(self, phase: object) -> None:
        if phase is Phase.CHECKING:
            key = (
                tr_key("player_eval.progress.offline")
                if self.offline
                else tr_key("player_eval.progress.checking")
            )
            self.download_stage.show_state(tr(key))
        elif phase is Phase.CONSENT:
            self.download_stage.show_state(tr("player_eval.progress.consent"))
        elif phase is Phase.DOWNLOADING:
            self._downloaded_any = True
            self.download_stage.show_state(tr("player_eval.progress.starting"), 0, None)
        else:
            if phase is Phase.ANALYSING or not self._downloaded_any:
                self._finish_download_stage()
            keys = {
                Phase.ANALYSING: tr_key("player_eval.progress.analysing_start"),
                Phase.BUILDING: tr_key("player_eval.progress.building"),
                Phase.SAVING: tr_key("player_eval.progress.saving"),
            }
            assert isinstance(phase, Phase)
            self.report_stage.show_state(tr(keys[phase]), 0, None)

    def _finish_download_stage(self) -> None:
        detail = self.download_stage.detail.text()
        if self.offline:
            self.download_stage.show_state(tr("player_eval.progress.offline"))
        elif self._download_denied:
            self.download_stage.show_state(tr("player_eval.progress.denied"))
        elif not self._downloaded_any:
            self.download_stage.show_state(tr("player_eval.progress.not_needed"))
        else:
            self.download_stage.show_state(tr("player_eval.progress.done", detail=detail))

    @Slot(object)
    def _on_progress(self, progress: object) -> None:
        if not isinstance(progress, JobProgress):
            return
        if progress.phase is Phase.DOWNLOADING:
            key = (
                tr_key("player_eval.progress.downloading_of")
                if progress.total
                else tr_key("player_eval.progress.downloading")
            )
            self.download_stage.show_state(
                tr(key, count=progress.done, total=progress.total or 0, requests=progress.requests),
                progress.done,
                progress.total or None,
            )
        elif progress.phase is Phase.ANALYSING:
            self.report_stage.show_state(
                tr("player_eval.progress.analysing", done=progress.done, total=progress.total or 0),
                progress.done,
                progress.total,
            )

    @Slot(object)
    def _on_consent_needed(self, request: object) -> None:
        task = self._job_task
        if task is None:
            return
        if self.offline or not isinstance(request, ConsentRequest):
            task.worker.answer_consent(Consent.CANCEL)  # never ask when nothing can download
            return
        answer = self._ask_consent(request)
        remember_answer(self._services.settings, answer)
        if answer.consent is Consent.DENY:
            self._download_denied = True
            self.download_stage.show_state(tr("player_eval.progress.denied"))
        task.worker.answer_consent(answer.consent)

    @Slot(object)
    def _on_finished(self, result: object) -> None:
        if isinstance(result, ReportJobResult):
            self._set_message(tr_key("player_eval.new.created"))
            self.report_created.emit(result.report_id)

    @Slot()
    def _on_cancelled(self) -> None:
        self._set_message(tr_key("player_eval.new.cancelled"))

    @Slot(object)
    def _on_error(self, error: object) -> None:
        _log.warning("report not created: %r", error)
        self._set_message(
            tr_key("player_eval.new.failed"), problem=True, reason=error_reason(error)
        )

    @Slot(str)
    def _on_user_agent_error(self, _message: str) -> None:
        self.check_user_agent()
        self._set_message(tr_key("player_eval.new.blocked"), problem=True)

    @Slot(str)
    def _on_cache_user_agent_error(self, _message: str) -> None:
        self.check_user_agent()
        self._set_cache_message(tr_key("player_eval.new.blocked"), problem=True)

    @Slot()
    def _on_job_done(self) -> None:
        task, self._job_task = self._job_task, None
        if task is not None:
            task.deleteLater()
        if self._analyses is not None:
            self._analyses.close()
            self._analyses = None
        self.progress.setVisible(False)
        self.form.setVisible(True)
        self.refresh()
        self.cache_changed.emit()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self.busy:
            self.check_user_agent()

    def shutdown(self) -> None:
        for task in (self._job_task, self._cache_task):
            if task is not None:
                task.shutdown()


def _preview_inputs(settings: Settings) -> tuple[object, ...]:
    """The settings a preview and its estimate depend on (§13.13)."""
    return (
        settings.player_eval_download,
        engine_config_from_settings(settings),
        settings.rollover_hour,
    )


class _Invalid(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
