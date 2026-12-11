"""The puzzle page's "Rated puzzles" section (SPEC §17.6)."""

from pytestqt.qtbot import QtBot

from chess_trainer.endgames import rating as glicko
from chess_trainer.stats import Streak
from chess_trainer.storage import Mode
from chess_trainer.ui.rated_puzzles_section import RatedPuzzlesSection


def section(qtbot: QtBot, rating: glicko.Rating) -> RatedPuzzlesSection:
    widget = RatedPuzzlesSection(lambda: rating)
    qtbot.addWidget(widget)
    return widget


def test_shows_the_rating_and_plays_the_chosen_mode(qtbot: QtBot) -> None:
    widget = section(qtbot, glicko.Rating())
    assert widget.title.text() == "Rated puzzles"
    assert widget.rating_label.text() == "1000?"  # provisional
    assert "Provisional" in widget.rating_label.toolTip()
    assert widget.mode is Mode.NORMAL
    widget.mode_buttons[Mode.HARDER].click()
    with qtbot.waitSignal(widget.play_requested) as requested:
        widget.play_button.click()
    assert requested.args == [Mode.HARDER, None]


def test_practice_follows_the_rating_until_changed(qtbot: QtBot) -> None:
    widget = section(qtbot, glicko.Rating(1512.0, 60.0))
    assert widget.rating_label.text() == "1512"
    assert widget.practice_spin.value() == 1500
    widget.practice_spin.setValue(1800)
    widget.refresh()
    assert widget.practice_spin.value() == 1800
    with qtbot.waitSignal(widget.play_requested) as requested:
        widget.practice_button.click()
    assert requested.args == [Mode.PRACTICE, 1800]


def test_a_failing_rating_source_shows_the_start_rating(qtbot: QtBot) -> None:
    def broken() -> glicko.Rating:
        raise RuntimeError("damaged")

    widget = RatedPuzzlesSection(broken)
    qtbot.addWidget(widget)
    assert widget.rating_label.text() == "1000?"


def test_shows_the_streak_once_there_is_one(qtbot: QtBot) -> None:
    streak = Streak()
    widget = RatedPuzzlesSection(glicko.Rating, streak_source=lambda: streak)
    qtbot.addWidget(widget)
    assert widget.streak_label.isHidden()
    streak = Streak(current=0, best=4, previous_best=4)
    widget.refresh()
    assert not widget.streak_label.isHidden()
    assert widget.streak_label.text() == "Streak 0 · best 4"
    assert widget.streak_label.toolTip() == (
        "Rated puzzles solved in a row; practice does not count"
    )
    streak = Streak(current=6, best=6, previous_best=4)
    widget.refresh()
    assert widget.streak_label.text() == "Streak 6 · new best!"


def test_a_failing_streak_source_shows_no_streak(qtbot: QtBot) -> None:
    def broken() -> Streak:
        raise RuntimeError("damaged")

    widget = RatedPuzzlesSection(glicko.Rating, streak_source=broken)
    qtbot.addWidget(widget)
    assert widget.streak_label.isHidden() and widget.rating_label.text() == "1000?"


def test_without_a_streak_source_no_streak_is_shown(qtbot: QtBot) -> None:
    widget = section(qtbot, glicko.Rating())
    assert widget.streak_label.isHidden()


def test_play_waits_for_the_pool_check(qtbot: QtBot) -> None:
    import threading

    release = threading.Event()
    widget = RatedPuzzlesSection(glicko.Rating, lambda: release.wait(5))
    qtbot.addWidget(widget)
    widget.show()
    assert widget.pool_ready is None
    assert not widget.play_button.isEnabled() and not widget.practice_button.isEnabled()
    assert widget.status_label.text() == "Loading the puzzles…"
    with qtbot.assertNotEmitted(widget.play_requested):
        widget.play()
    release.set()
    qtbot.waitUntil(lambda: widget.pool_ready is True)
    assert widget.play_button.isEnabled() and widget.status_label.isHidden()
    qtbot.waitUntil(lambda: widget._check_thread is None)


def test_a_pool_that_does_not_read_is_shown(qtbot: QtBot) -> None:
    from chess_trainer.rated_puzzles import PoolError

    def broken() -> None:
        raise PoolError("rated_pool.wpset does not read: truncated")

    widget = RatedPuzzlesSection(glicko.Rating, broken)
    qtbot.addWidget(widget)
    widget.show()
    qtbot.waitUntil(lambda: widget.pool_ready is False)
    assert not widget.play_button.isEnabled() and not widget.practice_button.isEnabled()
    assert "unavailable" in widget.status_label.text()
    assert "truncated" in widget.status_label.text() and "reinstall" in widget.status_label.text()
    qtbot.waitUntil(lambda: widget._check_thread is None)
