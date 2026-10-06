import threading
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.player_eval.adapters.base import AccountError, AccountProblem
from chess_puzzle_trainer.player_eval.http import (
    ErrorKind,
    FetchContext,
    FetchProgress,
    NetworkError,
    UserAgentError,
)
from chess_puzzle_trainer.ui.player_eval.fetch_worker import FetchTask


def run(qtbot: QtBot, task: FetchTask, signal_name: str) -> list[object]:
    """Start `task`, wait for `signal_name` and for the thread to end; the signal's args."""
    received: list[object] = []
    others = {"finished", "cancelled", "error", "user_agent_error"} - {signal_name}
    for name in others:
        getattr(task.worker, name).connect(lambda *a, n=name: received.append(("WRONG", n)))
    with (
        qtbot.waitSignal(task.done, timeout=5000),
        qtbot.waitSignal(getattr(task.worker, signal_name), timeout=5000) as blocker,
    ):
        task.start()
    assert not any(isinstance(r, tuple) and r[0] == "WRONG" for r in received)
    assert not task.running
    return list(blocker.args or [])


def test_finished_with_progress(qtbot: QtBot) -> None:
    progress: list[FetchProgress] = []

    def job(ctx: FetchContext) -> int:
        ctx.requests = 2
        ctx.report()
        return 42

    task = FetchTask(job, max_requests=5)
    task.worker.progress.connect(progress.append)
    assert run(qtbot, task, "finished") == [42]
    qtbot.waitUntil(lambda: progress == [FetchProgress(2, 0, 0)])


def test_user_agent_error_has_its_own_signal(qtbot: QtBot) -> None:
    def job(ctx: FetchContext) -> None:
        raise UserAgentError(Path("/x/developer_constants.json"), "the file does not exist")

    [message] = run(qtbot, FetchTask(job), "user_agent_error")
    assert message == "/x/developer_constants.json: the file does not exist"


@pytest.mark.parametrize(
    "failure",
    [
        NetworkError(ErrorKind.RATE_LIMITED, "https://x.test/", 429),
        AccountError(AccountProblem.NOT_FOUND, "ghost"),
        RuntimeError("bug"),
    ],
)
def test_errors(qtbot: QtBot, failure: Exception) -> None:
    def job(ctx: FetchContext) -> None:
        raise failure

    assert run(qtbot, FetchTask(job), "error") == [failure]


def test_cancel(qtbot: QtBot) -> None:
    started = threading.Event()

    def job(ctx: FetchContext) -> None:
        started.set()
        ctx.cancel.wait(5)
        ctx.check_cancel()

    task = FetchTask(job)
    with qtbot.waitSignal(task.worker.cancelled, timeout=5000):
        task.start()
        assert started.wait(5)
        task.cancel()
    qtbot.waitUntil(lambda: not task.running)


def test_shutdown_stops_a_running_job(qtbot: QtBot) -> None:
    def job(ctx: FetchContext) -> None:
        ctx.cancel.wait(5)
        ctx.check_cancel()

    task = FetchTask(job)
    task.start()
    assert task.shutdown()
    assert not task.running
