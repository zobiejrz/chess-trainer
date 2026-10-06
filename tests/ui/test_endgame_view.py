"""The endgame page: a download prompt until the tablebases are there, then one row of cards per
rating band, after a check of the bundled data and the tables (SPEC §8, §12.10, §12.13)."""

import dataclasses
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import chess
import pytest
from PySide6.QtWidgets import QLabel, QWidget
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.endgames import (
    BANDS,
    Attempt,
    EndgameAggregate,
    EndgameFileError,
    EndgameType,
    Role,
    apply_attempt,
    load_catalog,
)
from chess_puzzle_trainer.i18n import set_language
from chess_puzzle_trainer.pieceset import PieceSetScan
from chess_puzzle_trainer.settings import BoardColours, Settings, SettingsStore
from chess_puzzle_trainer.tablebase import (
    DownloadError,
    NotEnoughSpace,
    Progress,
    TableFile,
)
from chess_puzzle_trainer.tablebase.store import DownloadCancelled
from chess_puzzle_trainer.ui.endgame_view import (
    SHUTDOWN_WAIT_MS,
    EndgameView,
    ScoreRing,
    format_size,
)
from chess_puzzle_trainer.ui.pieces import scan_renderable

CATALOG = load_catalog()
POSITIONS = {(t.entry.representative_fen, t.roles[0]) for t in CATALOG}
"""The thumbnails first shown (two types may share a representative position)."""

FILES = (
    TableFile("KQvK.rtbw", 500_000_000, "a" * 64),
    TableFile("KQvK.rtbz", 450_000_000, "b" * 64),
)


class FakeSource:
    """A stand-in for the store: `behave` plays the download."""

    def __init__(self, directory: Path, behave: Callable[..., None] | None = None) -> None:
        self.directory = directory
        self.files = FILES
        self.total_bytes = sum(f.size for f in FILES)
        self.have: set[str] = set()
        self.behave = behave or self.finish
        self.calls = 0
        self.corrupt: set[str] = set()
        self.checks = 0
        self.check_gate: threading.Event | None = None
        """When set, the hash check waits for it (or for its cancel event)."""
        self.removed: list[str] = []

    def missing_files(self) -> list[TableFile]:
        return [f for f in self.files if f.name not in self.have]

    def is_complete(self) -> bool:
        return not self.missing_files()

    def damaged_files(
        self,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> list[TableFile]:
        self.checks += 1
        assert progress is not None and cancel is not None
        progress(1, 2)
        gate = self.check_gate
        if gate is not None:
            while not gate.wait(0.01):
                if cancel.is_set():
                    raise DownloadCancelled
        return [f for f in self.files if f.name in self.have and f.name in self.corrupt]

    def remove(self, files: Sequence[TableFile]) -> None:
        for f in files:
            self.removed.append(f.name)
            self.have.discard(f.name)
            self.corrupt.discard(f.name)

    def finish(self, progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        for number, f in enumerate(self.missing_files(), 1):
            progress(Progress(f.size // 2, self.total_bytes, f.name, number, 2))
            self.have.add(f.name)

    def download(
        self,
        progress: Callable[[Progress], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.calls += 1
        assert progress is not None
        assert cancel is not None
        self.behave(progress, cancel)


def shown_texts(view: QWidget) -> list[str]:
    return [
        label.text()
        for label in view.findChildren(QLabel)
        if label.isVisibleTo(view) and label.text()
    ]


def complete(source: FakeSource) -> FakeSource:
    source.have = {f.name for f in FILES}
    return source


def make_view(
    qtbot: QtBot,
    source: FakeSource | None,
    *,
    settings: SettingsStore | None = None,
    statistics: Callable[[], list[EndgameAggregate]] = list,
    catalog: Callable[[], Sequence[EndgameType]] = lambda: CATALOG,
    piece_sets: PieceSetScan | None = None,
) -> EndgameView:
    view = EndgameView(
        source,
        settings or SettingsStore(None),
        piece_sets or scan_renderable(None),
        statistics,
        catalog=catalog,
    )
    qtbot.addWidget(view)
    view.resize(1100, 700)
    view.show()
    return view


def ready_view(qtbot: QtBot, tmp_path: Path, **options: object) -> EndgameView:
    """The page with every table in place, after its hash check."""
    view = make_view(qtbot, complete(FakeSource(tmp_path)), **options)  # type: ignore[arg-type]
    qtbot.waitUntil(lambda: view.verified, timeout=3000)
    return view


def aggregate(type_id: str, role: Role, *accuracies: float) -> EndgameAggregate:
    """The aggregate after attempts of these accuracies (10 moves each, no hints)."""
    result = EndgameAggregate(type_id, role)
    for accuracy in accuracies:
        correct = round(accuracy * 10)
        result = apply_attempt(result, Attempt(True, correct, 10, 0, 0, 5_000), 0, 0)
    return result


def test_without_tablebases_the_page_shows_nothing_but_the_prompt(
    qtbot: QtBot, tmp_path: Path
) -> None:
    view = make_view(qtbot, FakeSource(tmp_path / "tablebases"))
    assert view.stack.currentIndex() == EndgameView.PROMPT
    texts = shown_texts(view)
    assert texts[0] == "Endgame training needs the tablebases"
    assert any("one-time download of 950 MB from tablebase.lichess.ovh" in t for t in texts)
    assert any(str(tmp_path / "tablebases") in t for t in texts)  # where they are saved
    assert view.download_button.isVisible()
    assert not view.title_label.isVisible()  # not even the page title
    assert not view.intro_label.isVisible()
    assert not any(card.isVisible() for card in view.cards.values())
    assert not view.partial_label.isVisible()
    assert not view.bar.isVisible()


def test_a_partial_folder_says_so_and_asks_only_for_what_is_missing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    source = FakeSource(tmp_path)
    source.have.add("KQvK.rtbw")
    view = make_view(qtbot, source)
    assert view.stack.currentIndex() == EndgameView.PROMPT
    assert view.partial_label.isVisible()
    assert view.partial_label.text() == "1 of 2 files are already there."
    assert "450 MB" in view.explain_label.text()


def test_with_the_tablebases_in_place_the_page_itself_is_shown(
    qtbot: QtBot, tmp_path: Path
) -> None:
    view = ready_view(qtbot, tmp_path)
    assert view.stack.currentIndex() == EndgameView.READY
    assert view.title_label.isVisible()
    assert not view.download_button.isVisible()


def test_downloading_shows_progress_then_the_page(qtbot: QtBot, tmp_path: Path) -> None:
    release = threading.Event()

    def slow(progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        progress(Progress(237_500_000, 950_000_000, "KQvK.rtbw", 1, 2))
        release.wait(5)
        source.have.update(f.name for f in FILES)

    source = FakeSource(tmp_path, slow)
    view = make_view(qtbot, source)
    view.download_button.click()
    assert view.downloading
    assert view.stack.currentIndex() == EndgameView.PROGRESS
    qtbot.waitUntil(lambda: view.bar.value() > 0, timeout=3000)
    assert view.bar.value() == 250  # a quarter of the way
    assert view.progress_label.text() == "238 MB of 950 MB"
    assert view.file_label.text() == "File 1 of 2: KQvK.rtbw"
    assert view.cancel_button.isVisible()
    assert not view.download_button.isVisible()
    release.set()
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.READY, timeout=3000)
    assert not view.downloading
    assert source.calls == 1
    # no table was hashed in this run before the download: the files already there are now
    qtbot.waitUntil(lambda: view.verified, timeout=3000)
    assert source.checks == 1


def test_cancel_returns_to_the_prompt_and_keeps_what_was_fetched(
    qtbot: QtBot, tmp_path: Path
) -> None:
    started = threading.Event()

    def until_cancelled(progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        source.have.add("KQvK.rtbw")
        progress(Progress(500_000_000, 950_000_000, "KQvK.rtbz", 2, 2))
        started.set()
        cancel.wait(5)
        raise DownloadCancelled

    source = FakeSource(tmp_path, until_cancelled)
    view = make_view(qtbot, source)
    view.download_button.click()
    qtbot.waitUntil(started.is_set, timeout=3000)
    view.cancel_button.click()
    assert not view.cancel_button.isEnabled()
    qtbot.waitUntil(lambda: not view.downloading, timeout=3000)
    assert view.stack.currentIndex() == EndgameView.PROMPT
    assert view.partial_label.isVisible()  # one file is in place


def test_a_failed_download_explains_and_can_be_retried(qtbot: QtBot, tmp_path: Path) -> None:
    attempts: list[int] = []

    def flaky(progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise DownloadError("KQvK.rtbz: connection refused")
        source.have.update(f.name for f in FILES)

    source = FakeSource(tmp_path, flaky)
    view = make_view(qtbot, source)
    view.download_button.click()
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.ERROR, timeout=3000)
    assert view.error_title.text() == "The download stopped"
    assert "KQvK.rtbz: connection refused" in view.error_label.text()
    assert "trying again resumes" in view.error_label.text()
    view.retry_button.click()
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.READY, timeout=3000)
    assert len(attempts) == 2


def test_not_enough_disk_space_is_explained_in_plain_words(qtbot: QtBot, tmp_path: Path) -> None:
    def full(progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        raise NotEnoughSpace(1_013_000_000, 200_000_000)

    view = make_view(qtbot, FakeSource(tmp_path, full))
    view.download_button.click()
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.ERROR, timeout=3000)
    assert view.error_label.text() == (
        "There is not enough free disk space: 1,013 MB are needed and 200 MB are free."
    )


def test_a_bug_in_the_download_ends_it_instead_of_hanging(qtbot: QtBot, tmp_path: Path) -> None:
    def broken(progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        raise RuntimeError("boom")

    view = make_view(qtbot, FakeSource(tmp_path, broken))
    view.download_button.click()
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.ERROR, timeout=3000)
    assert "boom" in view.error_label.text()


def test_the_page_follows_the_disk_when_it_is_shown_again(qtbot: QtBot, tmp_path: Path) -> None:
    source = complete(FakeSource(tmp_path))
    view = make_view(qtbot, source)
    assert view.stack.currentIndex() == EndgameView.READY
    source.have.clear()  # the user deleted the folder
    view.hide()
    view.show()
    assert view.stack.currentIndex() == EndgameView.PROMPT


def test_shutdown_stops_a_running_download(qtbot: QtBot, tmp_path: Path) -> None:
    started = threading.Event()
    stopped = threading.Event()

    def until_cancelled(progress: Callable[[Progress], None], cancel: threading.Event) -> None:
        started.set()
        cancel.wait(5)
        stopped.set()
        raise DownloadCancelled

    view = make_view(qtbot, FakeSource(tmp_path, until_cancelled))
    view.download_button.click()
    qtbot.waitUntil(started.is_set, timeout=3000)
    began = time.monotonic()
    view.shutdown()
    assert stopped.is_set()
    view.shutdown()  # idempotent
    assert time.monotonic() - began < SHUTDOWN_WAIT_MS / 1000 / 2  # did not wait it out


def test_texts_follow_the_language(qtbot: QtBot, tmp_path: Path, german: Path) -> None:
    view = make_view(qtbot, FakeSource(tmp_path))
    assert view.download_button.text() == "Download"
    set_language("de")
    assert view.prompt_title.text() == "Endspieltraining braucht die Tablebases"
    assert view.download_button.text() == "Herunterladen"
    assert "one-time download of 950 MB" in view.explain_label.text()  # not translated: English
    set_language("en")
    assert view.download_button.text() == "Download"


def test_sizes_are_shown_in_megabytes() -> None:
    assert format_size(949_000_000) == "949 MB"
    assert format_size(1_234_000_000) == "1,234 MB"
    assert format_size(0) == "0 MB"


@pytest.mark.parametrize("state", [EndgameView.PROMPT, EndgameView.PROGRESS, EndgameView.ERROR])
def test_every_state_renders(qtbot: QtBot, tmp_path: Path, state: int) -> None:
    view = make_view(qtbot, FakeSource(tmp_path))
    view.stack.setCurrentIndex(state)
    assert not view.grab().isNull()


# --- the page itself (§12.13) -----------------------------------------------------------------


def test_one_row_per_band_in_order_with_every_type_of_the_index(
    qtbot: QtBot, tmp_path: Path
) -> None:
    view = ready_view(qtbot, tmp_path)
    shown = [row.band.band for row in view.band_rows]
    assert shown == [band for band in BANDS if any(t.entry.band == band for t in CATALOG)]
    assert [card.kind.id for row in view.band_rows for card in row.cards] == [t.id for t in CATALOG]
    first = view.band_rows[0]
    assert first.name_label.text() == "Unrated"
    assert first.range_label.text() == "below 1000"
    assert view.band_rows[1].name_label.text() == "Class E"
    assert view.band_rows[1].range_label.text() == "1000\u20131199"
    assert first.average_label.text() == "Not practiced yet"
    card = view.cards["unrated_kqvk"]
    assert card.name_label.text() == "King and queen against king"
    assert card.play_button.isVisible() and card.play_button.isEnabled()
    assert card.ring.value is None and card.ring.text() == "—"


def test_band_cards_wrap_onto_more_lines_instead_of_scrolling_sideways(
    qtbot: QtBot, tmp_path: Path
) -> None:
    view = ready_view(qtbot, tmp_path)
    widest = max(view.band_rows, key=lambda row: len(row.cards))
    tops = sorted({card.geometry().top() for card in widest.cards})
    assert len(tops) > 1  # eleven cards do not fit on one line in 1100 px
    page_width = view.scroll_area.viewport().width()
    assert all(card.geometry().right() < widest.width() <= page_width for card in widest.cards)
    assert view.scroll_area.horizontalScrollBar().maximum() == 0
    view.resize(420, 700)  # narrow: a card per line, still no sideways scrolling
    qtbot.waitUntil(lambda: len({c.geometry().top() for c in widest.cards}) == len(widest.cards))
    assert view.scroll_area.horizontalScrollBar().maximum() == 0


def test_a_card_has_a_role_toggle_only_when_both_roles_are_trainable(
    qtbot: QtBot, tmp_path: Path
) -> None:
    view = ready_view(qtbot, tmp_path)
    both = [t for t in CATALOG if len(t.roles) == 2]
    single = [t for t in CATALOG if len(t.roles) == 1]
    assert both and single
    for kind in both:
        assert set(view.cards[kind.id].role_buttons) == {Role.ATTACK, Role.DEFEND}
    for kind in single:
        card = view.cards[kind.id]
        assert card.role_buttons == {} and card.role_label is not None
        assert card.role is kind.roles[0]


def test_the_ring_shows_the_selected_role_and_the_band_averages_practiced_types(
    qtbot: QtBot, tmp_path: Path
) -> None:
    kind = next(
        t
        for t in CATALOG
        if len(t.roles) == 2 and sum(o.entry.band == t.entry.band for o in CATALOG) > 1
    )
    band = kind.entry.band
    others = [t for t in CATALOG if t.entry.band == band and t.id != kind.id]
    stats = [
        aggregate(kind.id, Role.ATTACK, 1.0),
        aggregate(kind.id, Role.DEFEND, 0.5),
        aggregate(others[0].id, others[0].roles[0], 0.7),
    ]
    view = ready_view(qtbot, tmp_path, statistics=lambda: stats)
    card = view.cards[kind.id]
    assert card.role is Role.ATTACK
    assert card.ring.value == 1.0 and card.ring.text() == "100%"
    card.role_buttons[Role.DEFEND].click()
    assert card.role == Role.DEFEND  # type: ignore[comparison-overlap]  # mypy kept ATTACK
    assert card.ring.value == 0.5 and card.ring.text() == "50%"
    row = next(r for r in view.band_rows if r.band.band == band)
    # the type's score is the mean of its practiced roles (0.75); the band's the mean of
    # its practiced types (0.75 and 0.7), the unpracticed ones left out
    assert row.average_label.text() == "Average learned score: 72%"


def test_scores_are_read_again_when_the_page_is_shown(qtbot: QtBot, tmp_path: Path) -> None:
    stats: list[EndgameAggregate] = []
    view = ready_view(qtbot, tmp_path, statistics=lambda: list(stats))
    stats.append(aggregate("e_kpvk", Role.ATTACK, 0.9))
    view.hide()
    view.show()
    assert view.cards["e_kpvk"].ring.text() == "90%"


def test_play_asks_for_the_type_and_the_selected_role(qtbot: QtBot, tmp_path: Path) -> None:
    view = ready_view(qtbot, tmp_path)
    kind = next(t for t in CATALOG if len(t.roles) == 2)
    card = view.cards[kind.id]
    with qtbot.waitSignal(view.play_requested) as blocker:
        card.play_button.click()
    assert blocker.args == [kind.id, Role.ATTACK]
    card.role_buttons[Role.DEFEND].click()
    with qtbot.waitSignal(view.play_requested) as blocker:
        card.play_button.click()
    assert blocker.args == [kind.id, Role.DEFEND]


def test_thumbnails_are_cached_and_follow_the_role_side(qtbot: QtBot, tmp_path: Path) -> None:
    view = ready_view(qtbot, tmp_path)
    renders = view.mini_boards.renders
    assert renders >= len(POSITIONS)
    kind = next(t for t in CATALOG if len(t.roles) == 2)
    card = view.cards[kind.id]
    white = card.board_label.pixmap().toImage()
    card.role_buttons[Role.DEFEND].click()  # the defender plays Black: Black at the bottom
    black = card.board_label.pixmap().toImage()
    assert black != white
    card.role_buttons[Role.ATTACK].click()
    assert card.board_label.pixmap().toImage() == white
    assert view.mini_boards.renders == renders + 1  # the White view came from the cache
    view.hide()
    view.show()
    assert view.mini_boards.renders == renders + 1


def test_thumbnails_are_painted_again_when_the_board_look_changes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    scan = scan_renderable(None)
    bundled = next(iter(scan.sets.values()))
    other = dataclasses.replace(bundled, id="other", name="Other")
    piece_sets = PieceSetScan({**scan.sets, "other": other}, ())
    settings = SettingsStore(None)
    view = ready_view(qtbot, tmp_path, settings=settings, piece_sets=piece_sets)
    card = view.cards["unrated_kqvk"]
    before = card.board_label.pixmap().toImage()
    renders = view.mini_boards.renders
    settings.update(animation_ms=0)  # not about the board's look: nothing is painted
    assert view.mini_boards.renders == renders
    settings.update(board_theme=BoardColours("#dee3e6", "#8ca2ad"))
    assert view.mini_boards.renders == renders + len(POSITIONS)
    assert card.board_label.pixmap().toImage() != before
    corner = card.board_label.pixmap().toImage().pixelColor(44, 165)  # c1: dark, empty
    assert corner.name() == "#8ca2ad"
    settings.update(piece_set="other")
    assert view.mini_boards.renders == renders + 2 * len(POSITIONS)
    assert view.mini_boards.theme.piece_set.id == "other"


def test_the_representative_position_is_drawn(qtbot: QtBot, tmp_path: Path) -> None:
    view = ready_view(qtbot, tmp_path)
    kind = view.cards["unrated_kqvk"].kind
    assert kind.board.piece_at(chess.C2) == chess.Piece(chess.QUEEN, chess.WHITE)
    image = view.cards["unrated_kqvk"].board_label.pixmap().toImage()
    square = image.width() // 8
    empty = image.pixelColor(square * 3 + 1, square * 6 + 1)  # d2's corner: the square colour
    queen = [image.pixelColor(square * 2 + square // 2, square * 6 + y) for y in range(square)]
    assert any(c != empty and c.name() not in ("#f0d9b5", "#b58863") for c in queen)


def test_score_ring_never_rounds_up_to_a_perfect_score(qtbot: QtBot) -> None:
    ring = ScoreRing()
    qtbot.addWidget(ring)
    ring.set_value(0.996)
    assert ring.text() == "99%"
    assert "99%" in ring.toolTip()
    ring.set_value(None)
    assert ring.text() == "—" and ring.toolTip() == "Not practiced yet in this task"
    assert not ring.grab().isNull()


# --- checking the data on first open (§12.13) ------------------------------------------------


def test_play_waits_for_the_hash_check_of_the_tables(qtbot: QtBot, tmp_path: Path) -> None:
    source = complete(FakeSource(tmp_path))
    source.check_gate = threading.Event()
    view = make_view(qtbot, source)
    assert view.stack.currentIndex() == EndgameView.READY  # sizes are fine: shown at once
    assert view.checking and not view.verified
    qtbot.waitUntil(lambda: view.check_label.text() == "Checking the tablebases… 50%", timeout=3000)
    assert view.check_label.isVisible()
    card = view.cards["unrated_kqvk"]
    assert not card.play_button.isEnabled()
    assert card.play_button.toolTip() == "Available once the tablebases have been checked"
    source.check_gate.set()
    qtbot.waitUntil(lambda: view.verified, timeout=3000)
    assert card.play_button.isEnabled() and not view.check_label.isVisible()


def test_the_hashes_are_checked_once_per_run(qtbot: QtBot, tmp_path: Path) -> None:
    source = complete(FakeSource(tmp_path))
    view = make_view(qtbot, source)
    qtbot.waitUntil(lambda: view.verified, timeout=3000)
    for _ in range(3):
        view.hide()
        view.show()
    assert source.checks == 1


def test_damaged_tables_are_offered_for_download_again(qtbot: QtBot, tmp_path: Path) -> None:
    source = complete(FakeSource(tmp_path))
    source.corrupt = {"KQvK.rtbz"}
    view = make_view(qtbot, source)
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.DAMAGED, timeout=3000)
    assert view.damaged_title.text() == "Some tablebase files are damaged"
    assert view.damaged_label.text().startswith(
        "1 downloaded tablebase file no longer matches its checksum (KQvK.rtbz)"
    )
    assert not view.verified
    view.redownload_button.click()
    assert source.removed == ["KQvK.rtbz"]
    qtbot.waitUntil(lambda: view.stack.currentIndex() == EndgameView.READY, timeout=3000)
    # the other file was hashed in this run, the fetched one on arrival: no second check
    assert view.verified and source.checks == 1
    assert view.cards["unrated_kqvk"].play_button.isEnabled()


def test_a_missing_table_brings_back_the_prompt_without_hashing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    source = FakeSource(tmp_path)
    source.have = {"KQvK.rtbw"}  # the other file is absent or of the wrong size
    view = make_view(qtbot, source)
    assert view.stack.currentIndex() == EndgameView.PROMPT
    assert source.checks == 0


def test_broken_bundled_endgame_files_ask_for_a_reinstall(qtbot: QtBot, tmp_path: Path) -> None:
    def broken() -> Sequence[EndgameType]:
        raise EndgameFileError("a_kqvkr.wpend: checksum mismatch")

    source = complete(FakeSource(tmp_path))
    view = make_view(qtbot, source, catalog=broken)
    assert view.stack.currentIndex() == EndgameView.BROKEN
    assert view.broken_title.text() == "Endgame training is unavailable"
    assert "a_kqvkr.wpend: checksum mismatch" in view.broken_label.text()
    assert "reinstall the app" in view.broken_label.text()
    assert source.checks == 0 and not view.download_button.isVisible()


def test_an_unreadable_manifest_asks_for_a_reinstall(qtbot: QtBot) -> None:
    view = make_view(qtbot, None)
    assert view.stack.currentIndex() == EndgameView.BROKEN
    assert "the list of tablebase files cannot be read" in view.broken_label.text()
    view.start_download()  # nothing to download from
    assert not view.downloading


def test_shutdown_stops_a_running_check(qtbot: QtBot, tmp_path: Path) -> None:
    source = complete(FakeSource(tmp_path))
    source.check_gate = threading.Event()
    view = make_view(qtbot, source)
    assert view.checking
    view.shutdown()
    qtbot.waitUntil(lambda: not view.checking, timeout=3000)
    assert not view.verified


def test_the_page_texts_follow_the_language(qtbot: QtBot, tmp_path: Path, german: Path) -> None:
    view = ready_view(qtbot, tmp_path)
    card = view.cards["unrated_kqvk"]
    set_language("de")  # the partial German catalog falls back to English for these
    assert card.play_button.text() == "Play"
    assert view.band_rows[0].name_label.text() == "Unrated"
    set_language("en")
    assert card.name_label.text() == "King and queen against king"


@pytest.mark.parametrize("state", [EndgameView.DAMAGED, EndgameView.BROKEN, EndgameView.READY])
def test_the_new_states_render(qtbot: QtBot, tmp_path: Path, state: int) -> None:
    view = ready_view(qtbot, tmp_path)
    view.stack.setCurrentIndex(state)
    assert not view.grab().isNull()


def test_the_catalog_defaults_to_attack_on_cards_with_both_roles() -> None:
    assert all(t.roles[0] is Role.ATTACK for t in CATALOG if len(t.roles) == 2)
    assert {Settings().piece_set} <= set(scan_renderable(None).sets)
