from datetime import UTC, datetime
from pathlib import Path

from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.player_eval.cache.game_store import GameStore
from chess_puzzle_trainer.player_eval.http import UserAgentError
from chess_puzzle_trainer.player_eval.jobs.report_job import (
    Consent,
    ConsentRequest,
    Phase,
    ReportJob,
    ReportJobResult,
)
from chess_puzzle_trainer.player_eval.models import (
    Account,
    LastGames,
    Platform,
    ReportCriteria,
    TimeClass,
)
from chess_puzzle_trainer.player_eval.report_schema import games_shortfall
from chess_puzzle_trainer.settings import AppPaths
from chess_puzzle_trainer.ui.player_eval.report_job_worker import ReportJobTask

ME = Account(Platform.LICHESS, "Me", "me")


class EmptyPlatform:
    """A platform without games (the job's network side is tested in tests/player_eval)."""

    platform = Platform.LICHESS

    def __init__(self, probe_error: Exception | None = None) -> None:
        self.probe_error = probe_error

    def probe_game_count(self, account: Account, ctx: object) -> int:
        if self.probe_error is not None:
            raise self.probe_error
        return 0

    def fetch_games(self, *args: object, **kwargs: object) -> object:
        yield from ()


def make_job(tmp_path: Path, adapter: object) -> ReportJob:
    paths = AppPaths.under(tmp_path)
    return ReportJob(
        criteria=ReportCriteria(ME, TimeClass.BLITZ, LastGames(10)),
        adapter=adapter,  # type: ignore[arg-type]
        games=GameStore.for_paths(paths),
        paths=paths,
        clock=ManualClock(datetime(2024, 6, 1, tzinfo=UTC)),
        rollover_hour=4,
    )


def run_task(qtbot: QtBot, task: ReportJobTask, signal: str) -> list[object]:
    with (
        qtbot.waitSignal(task.done, timeout=5000),
        qtbot.waitSignal(getattr(task.worker, signal), timeout=5000) as blocker,
    ):
        task.start()
    return list(blocker.args or [])


def test_consent_round_trip(qtbot: QtBot, tmp_path: Path) -> None:
    task = ReportJobTask(make_job(tmp_path, EmptyPlatform()))
    asked: list[ConsentRequest] = []
    phases: list[Phase] = []
    task.worker.phase.connect(phases.append)

    def answer(request: ConsentRequest) -> None:
        asked.append(request)
        task.worker.answer_consent(Consent.ALLOW)

    task.worker.consent_needed.connect(answer)
    [result] = run_task(qtbot, task, "finished")
    assert isinstance(result, ReportJobResult) and result.consent is Consent.ALLOW
    assert len(asked) == 1 and asked[0].requested_games == 10
    assert games_shortfall(result.report["meta"]) == (0, 10)
    assert phases[:3] == [Phase.CHECKING, Phase.CONSENT, Phase.DOWNLOADING]


def test_cancel_while_waiting_for_consent(qtbot: QtBot, tmp_path: Path) -> None:
    task = ReportJobTask(make_job(tmp_path, EmptyPlatform()))
    task.worker.consent_needed.connect(lambda request: task.cancel())
    run_task(qtbot, task, "cancelled")
    assert not task.running


def test_user_agent_error_signal(qtbot: QtBot, tmp_path: Path) -> None:
    error = UserAgentError(tmp_path / "developer_constants.json", "the file does not exist")
    task = ReportJobTask(make_job(tmp_path, EmptyPlatform(probe_error=error)))
    [message] = run_task(qtbot, task, "user_agent_error")
    assert message == str(error)


def test_shutdown(qtbot: QtBot, tmp_path: Path) -> None:
    task = ReportJobTask(make_job(tmp_path, EmptyPlatform()))
    task.worker.consent_needed.connect(lambda request: None)  # never answered
    with qtbot.waitSignal(task.worker.consent_needed, timeout=5000):
        task.start()
    assert task.shutdown()
