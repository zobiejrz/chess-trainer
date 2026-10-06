"""The endgame training page. See SPEC.md §8, §12.10 and §12.13.

Endgame training needs the Syzygy tablebases, which are not bundled. Until they are in the
user's folder the page shows nothing but a prompt to download them once; then the download's
progress, or why it stopped. With the tables in place it shows the page itself: one row of cards
per rating band, each card an endgame type with a thumbnail of its representative position, its
learned score as a ring, an Attack / Defend toggle when both roles are trainable, and "Play";
a "Statistics" button beside the title opens the endgame statistics page.

The first time the page is opened in a run it checks its data: the bundled endgame files and the
tables' manifest at once (a failure asks the user to reinstall), the tables' sizes at once (a
missing file brings back the download prompt), and their SHA-256 in a worker thread, during which
"Play" waits. Damaged tables are offered for download again, so that a session never fails
half-way on a corrupt file.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QObject, QRectF, Qt, QThread, Signal, Slot
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPalette, QPen, QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.endgames import (
    BANDS,
    Band,
    EndgameAggregate,
    EndgameFileError,
    EndgameType,
    Role,
    bands,
    learned_scores,
    load_catalog,
)
from chess_puzzle_trainer.endgames.overview import Scores
from chess_puzzle_trainer.i18n import tr, tr_key
from chess_puzzle_trainer.pieceset import PieceSetScan
from chess_puzzle_trainer.settings import Settings, SettingsStore
from chess_puzzle_trainer.storage import StorageError
from chess_puzzle_trainer.tablebase import DownloadError, NotEnoughSpace, Progress, TableFile
from chess_puzzle_trainer.tablebase.store import HOST, DownloadCancelled
from chess_puzzle_trainer.ui.appearance import ACCENT
from chess_puzzle_trainer.ui.formatting import format_score
from chess_puzzle_trainer.ui.home_view import CONTENT_WIDTH
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.mini_board import MiniBoards
from chess_puzzle_trainer.ui.theme import board_theme
from chess_puzzle_trainer.ui.widgets import FlowLayout

_log = logging.getLogger(__name__)

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#promptTitle { font-size: 18px; font-weight: 600; }
#downloadBar { max-height: 8px; }
#bandName { font-size: 16px; font-weight: 600; }
#endgameCard { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#endgameCard:hover { border-color: palette(dark); }
#cardName { font-weight: 600; }
#statsButton { padding: 8px 12px; }
#roleButton { padding: 3px 8px; font-size: 12px; }
#roleButton:checked { font-weight: 600; }
"""

SHUTDOWN_WAIT_MS = 10_000
"""How long closing the window waits for a cancelled download or check to stop."""
THUMBNAIL = 168
"""Side of a card's board thumbnail, in logical pixels."""
RING = 44
CARD_PADDING = 12
MAX_PAGE_WIDTH = 1240
NO_SCORE = "—"

BAND_NAMES = dict(
    zip(
        BANDS,
        (
            tr_key("endgames.band.unrated"),
            tr_key("endgames.band.E"),
            tr_key("endgames.band.D"),
            tr_key("endgames.band.C"),
            tr_key("endgames.band.B"),
            tr_key("endgames.band.A"),
            tr_key("endgames.band.expert"),
        ),
        strict=True,
    )
)
BAND_RANGES = dict(
    zip(
        BANDS,
        (
            tr_key("endgames.range.unrated"),
            tr_key("endgames.range.E"),
            tr_key("endgames.range.D"),
            tr_key("endgames.range.C"),
            tr_key("endgames.range.B"),
            tr_key("endgames.range.A"),
            tr_key("endgames.range.expert"),
        ),
        strict=True,
    )
)
ROLE_NAMES = {
    Role.ATTACK: tr_key("endgames.page.attack"),
    Role.DEFEND: tr_key("endgames.page.defend"),
}
ROLE_TIPS = {
    Role.ATTACK: tr_key("endgames.page.attack_tip"),
    Role.DEFEND: tr_key("endgames.page.defend_tip"),
}


class TablebaseSource(Protocol):
    """What the page needs of the tablebases (`TablebaseStore` implements it)."""

    @property
    def directory(self) -> Path: ...

    @property
    def total_bytes(self) -> int: ...

    @property
    def files(self) -> Sequence[TableFile]: ...

    def missing_files(self) -> list[TableFile]: ...

    def is_complete(self) -> bool: ...

    def damaged_files(
        self,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> list[TableFile]: ...

    def remove(self, files: Sequence[TableFile]) -> None: ...

    def download(
        self,
        progress: Callable[[Progress], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> None: ...


Statistics = Callable[[], Iterable[EndgameAggregate]]
Catalog = Callable[[], Sequence[EndgameType]]


class _Worker(QObject):
    """Runs the download off the UI thread."""

    progress = Signal(object)
    succeeded = Signal()
    cancelled = Signal()
    failed = Signal(object)

    def __init__(self, source: TablebaseSource, cancel: threading.Event) -> None:
        super().__init__()
        self._source = source
        self._cancel = cancel

    @Slot()
    def run(self) -> None:
        try:
            self._source.download(self.progress.emit, self._cancel)
        except DownloadCancelled:
            self.cancelled.emit()
        except DownloadError as exc:
            self.failed.emit(exc)
        except Exception as exc:  # a bug must end the download, not leave the page waiting
            _log.exception("tablebase download failed")
            self.failed.emit(DownloadError(str(exc)))
        else:
            self.succeeded.emit()


class _Checker(QObject):
    """Hashes the tables off the UI thread."""

    progress = Signal(int, int)
    checked = Signal(object)
    """The damaged files (a list), or `None` when the check was cancelled."""

    def __init__(self, source: TablebaseSource, cancel: threading.Event) -> None:
        super().__init__()
        self._source = source
        self._cancel = cancel

    @Slot()
    def run(self) -> None:
        damaged: list[TableFile] | None
        try:
            damaged = self._source.damaged_files(self.progress.emit, self._cancel)
        except DownloadCancelled:
            damaged = None
        except Exception:  # a bug in the check must not lock the page
            _log.exception("checking the tablebases failed; playing with them anyway")
            damaged = []
        self.checked.emit(damaged)


def format_size(size: int) -> str:
    return tr("endgames.download.size", value=f"{size / 1e6:,.0f}")


class ScoreRing(QWidget):
    """A learned score as a ring that fills clockwise, the percentage inside; empty and a dash
    while the role has not been practiced."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value: float | None = None
        self.setFixedSize(RING, RING)
        self._update_texts()

    @property
    def value(self) -> float | None:
        return self._value

    def set_value(self, value: float | None) -> None:
        self._value = value
        self._update_texts()
        self.update()

    def text(self) -> str:
        return NO_SCORE if self._value is None else format_score(self._value)

    def _update_texts(self) -> None:
        tip = (
            tr("endgames.page.score_tip", score=self.text())
            if self._value is not None
            else tr("endgames.page.no_score_tip")
        )
        self.setToolTip(tip)
        self.setAccessibleName(tip)

    def paintEvent(self, event: QPaintEvent) -> None:
        width = 4.0
        rect = QRectF(self.rect()).adjusted(width / 2, width / 2, -width / 2, -width / 2)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        track = QPen(palette.color(QPalette.ColorRole.Mid), width)
        painter.setPen(track)
        painter.drawEllipse(rect)
        if self._value is not None and self._value > 0:
            arc = QPen(QColor(ACCENT), width)
            arc.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(arc)
            painter.drawArc(rect, 90 * 16, -round(360 * 16 * min(1.0, self._value)))
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class EndgameCard(QFrame):
    """One endgame type: thumbnail, name, learned score, role toggle and "Play"."""

    play_requested = Signal(str, object)
    """(type id, `Role`)."""
    role_changed = Signal(object)

    def __init__(self, kind: EndgameType, role: Role, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self._role = role if role in kind.roles else kind.roles[0]
        self._scores: Scores = {}
        self._texts = Texts()
        self.setObjectName("endgameCard")
        self.setFixedWidth(THUMBNAIL + 2 * CARD_PADDING)

        self.board_label = QLabel()
        self.board_label.setFixedSize(THUMBNAIL, THUMBNAIL)
        self.name_label = QLabel()
        self.name_label.setObjectName("cardName")
        self.name_label.setWordWrap(True)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.name_label.setFixedHeight(2 * self.name_label.fontMetrics().lineSpacing() + 2)
        self._texts.bind(self.name_label.setText, kind.entry.name_key)
        self._texts.bind(self.setToolTip, kind.entry.description_key)
        self.ring = ScoreRing()

        self.role_buttons: dict[Role, QPushButton] = {}
        self._group = QButtonGroup(self)
        roles = QHBoxLayout()
        roles.setSpacing(0)
        if len(kind.roles) > 1:
            for r in kind.roles:
                button = QPushButton()
                button.setObjectName("roleButton")
                button.setCheckable(True)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                self._texts.bind(button.setText, ROLE_NAMES[r])
                self._texts.bind(button.setToolTip, ROLE_TIPS[r])
                button.clicked.connect(lambda _checked=False, r=r: self.set_role(r))
                self._group.addButton(button)
                self.role_buttons[r] = button
                roles.addWidget(button)
            self.role_label = None
        else:
            self.role_label = QLabel()
            self.role_label.setObjectName("muted")
            self._texts.bind(self.role_label.setText, ROLE_NAMES[self._role])
            self._texts.bind(self.role_label.setToolTip, ROLE_TIPS[self._role])
            roles.addWidget(self.role_label)
        self.play_button = QPushButton()
        self.play_button.setObjectName("primaryButton")
        self.play_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.play_button.setText, "endgames.page.play")
        self.play_button.clicked.connect(self._play)

        score_row = QHBoxLayout()
        score_row.setSpacing(8)
        score_row.addWidget(self.ring)
        score_row.addStretch(1)
        score_row.addLayout(roles)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(CARD_PADDING, CARD_PADDING, CARD_PADDING, CARD_PADDING)
        layout.setSpacing(8)
        layout.addWidget(self.board_label)
        layout.addWidget(self.name_label)
        layout.addLayout(score_row)
        layout.addWidget(self.play_button)
        self._show_role()

    @property
    def role(self) -> Role:
        return self._role

    def set_role(self, role: Role) -> None:
        if role not in self.kind.roles:
            return
        changed = role is not self._role
        self._role = role
        self._show_role()
        if changed:
            self.role_changed.emit(role)

    def _show_role(self) -> None:
        button = self.role_buttons.get(self._role)
        if button is not None:
            button.setChecked(True)
        self.ring.set_value(self._scores.get((self.kind.id, self._role)))

    def set_scores(self, scores: Scores) -> None:
        self._scores = scores
        self._show_role()

    def set_playable(self, playable: bool) -> None:
        self.play_button.setEnabled(playable)
        self.play_button.setToolTip("" if playable else tr("endgames.page.checking_tip"))

    def retranslate(self) -> None:
        self._texts.apply()
        self.ring.set_value(self.ring.value)
        if not self.play_button.isEnabled():
            self.set_playable(False)

    def _play(self) -> None:
        self.play_requested.emit(self.kind.id, self._role)


class BandRow(QWidget):
    """A band's header (name, rating range, average learned score) over its cards, which wrap
    onto further lines when the page is too narrow for them."""

    def __init__(self, band: Band, cards: Sequence[EndgameCard]) -> None:
        super().__init__()
        self.band = band
        self.cards = list(cards)
        self._average: float | None = None
        self.name_label = QLabel(tr(BAND_NAMES[band.band]))
        self.name_label.setObjectName("bandName")
        self.range_label = QLabel(tr(BAND_RANGES[band.band]))
        self.range_label.setObjectName("muted")
        self.average_label = QLabel()
        self.average_label.setObjectName("muted")
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(self.name_label)
        header.addWidget(self.range_label)
        header.addStretch(1)
        header.addWidget(self.average_label)

        self.cards_layout = FlowLayout(spacing=12)
        for card in self.cards:
            self.cards_layout.addWidget(card)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(header)
        layout.addLayout(self.cards_layout)
        self.set_average(None)

    def set_average(self, average: float | None) -> None:
        self._average = average
        self.average_label.setText(
            tr("endgames.page.not_practiced")
            if average is None
            else tr("endgames.page.average", score=format_score(average))
        )

    def retranslate(self) -> None:
        self.name_label.setText(tr(BAND_NAMES[self.band.band]))
        self.range_label.setText(tr(BAND_RANGES[self.band.band]))
        self.set_average(self._average)
        for card in self.cards:
            card.retranslate()


class EndgameView(QWidget):
    PROMPT, PROGRESS, ERROR, READY, DAMAGED, BROKEN = range(6)

    play_requested = Signal(str, object)
    """(type id, `Role`): play that endgame type (§12.11)."""
    stats_requested = Signal()
    """The user asked for the endgame statistics (§12.12)."""

    def __init__(
        self,
        tablebases: TablebaseSource | None,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        statistics: Statistics,
        parent: QWidget | None = None,
        *,
        catalog: Catalog = load_catalog,
    ) -> None:
        """`tablebases` is `None` when the bundled manifest cannot be read (the page then asks
        for a reinstall); `statistics` reads the endgame aggregates (§12.12)."""
        super().__init__(parent)
        self._source = tablebases
        self._settings = settings
        self._piece_sets = piece_sets
        self._statistics = statistics
        self._catalog = catalog
        self._texts = Texts()
        self._thread: QThread | None = None
        self._worker: _Worker | None = None
        self._cancel: threading.Event | None = None
        self._progress: Progress | None = None
        self._failure: DownloadError | None = None
        self._checked = False
        """The page has been opened in this run (its data was checked)."""
        self._broken: str | None = None
        """Why the bundled data cannot be used; the page then asks for a reinstall."""
        self._types: tuple[EndgameType, ...] = ()
        self._check_thread: QThread | None = None
        self._checker: _Checker | None = None
        self._check_cancel: threading.Event | None = None
        self._check_progress = 0.0
        self._hashes_checked = False
        """A hash check completed in this run."""
        self._verified = False
        """Every table has been hashed (or freshly downloaded) in this run."""
        self._damaged: list[TableFile] = []
        self._roles: dict[str, Role] = {}
        """The role chosen on each card, kept for the run."""
        self.cards: dict[str, EndgameCard] = {}
        self.band_rows: list[BandRow] = []
        self.mini_boards = MiniBoards(board_theme(settings.current, piece_sets))

        # the prompt
        self.prompt_title = self._label("promptTitle", tr_key("endgames.download.title"))
        self.explain_label = QLabel()
        self.explain_label.setWordWrap(True)
        self.partial_label = QLabel()
        self.partial_label.setObjectName("muted")
        self.partial_label.setWordWrap(True)
        self.download_button = self._button(tr_key("endgames.download.start"), primary=True)
        self.download_button.clicked.connect(self.start_download)
        prompt = self._page(
            self.prompt_title, self.explain_label, self.partial_label, self.download_button
        )

        # the progress
        self.progress_title = self._label("promptTitle", tr_key("endgames.download.running"))
        self.bar = QProgressBar()
        self.bar.setObjectName("downloadBar")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.progress_label = QLabel()
        self.file_label = QLabel()
        self.file_label.setObjectName("muted")
        self.cancel_button = self._button(tr_key("endgames.download.cancel"))
        self.cancel_button.clicked.connect(self.cancel_download)
        progress = self._page(
            self.progress_title, self.bar, self.progress_label, self.file_label, self.cancel_button
        )

        # the error
        self.error_title = self._label("promptTitle", tr_key("endgames.download.stopped"))
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.retry_button = self._button(tr_key("endgames.download.retry"), primary=True)
        self.retry_button.clicked.connect(self.start_download)
        error = self._page(self.error_title, self.error_label, self.retry_button)

        # damaged tables
        self.damaged_title = self._label("promptTitle", tr_key("endgames.damaged.title"))
        self.damaged_label = QLabel()
        self.damaged_label.setWordWrap(True)
        self.damaged_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.redownload_button = self._button(tr_key("endgames.damaged.redownload"), primary=True)
        self.redownload_button.clicked.connect(self.download_damaged)
        damaged = self._page(self.damaged_title, self.damaged_label, self.redownload_button)

        # broken bundled data
        self.broken_title = self._label("promptTitle", tr_key("endgames.broken.title"))
        self.broken_label = QLabel()
        self.broken_label.setWordWrap(True)
        self.broken_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        broken = self._page(self.broken_title, self.broken_label)

        # the page itself, once the tables are there
        self.title_label = self._label("title", tr_key("endgames.title"))
        self.stats_button = self._button(tr_key("endgames.page.statistics"))
        self.stats_button.setObjectName("statsButton")
        self._texts.bind(self.stats_button.setToolTip, "endgames.page.statistics_tip")
        self.stats_button.clicked.connect(lambda: self.stats_requested.emit())
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.stats_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.intro_label = self._label("muted", tr_key("endgames.page.intro"))
        self.intro_label.setWordWrap(True)
        self.check_label = QLabel()
        self.check_label.setObjectName("muted")
        self.check_label.hide()
        self._bands_layout = QVBoxLayout()
        self._bands_layout.setSpacing(24)
        ready_column = QWidget()
        ready_column.setMaximumWidth(MAX_PAGE_WIDTH)
        ready_column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        ready_layout = QVBoxLayout(ready_column)
        ready_layout.setContentsMargins(24, 24, 24, 24)
        ready_layout.setSpacing(8)
        ready_layout.addLayout(title_row)
        ready_layout.addWidget(self.intro_label)
        ready_layout.addWidget(self.check_label)
        ready_layout.addSpacing(12)
        ready_layout.addLayout(self._bands_layout)
        ready_layout.addStretch(1)
        ready_content = QWidget()
        centre = QHBoxLayout(ready_content)
        centre.setContentsMargins(0, 0, 0, 0)
        centre.addStretch(1)
        centre.addWidget(ready_column, 100)
        centre.addStretch(1)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setWidget(ready_content)

        self.stack = QStackedWidget()
        for page in (prompt, progress, error):
            self.stack.addWidget(self._narrow(page))
        self.stack.addWidget(self.scroll_area)
        for page in (damaged, broken):
            self.stack.addWidget(self._narrow(page))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)
        self.setStyleSheet(_STYLE)
        unsubscribe = settings.subscribe(self.apply_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    # --- construction helpers ---------------------------------------------------------------

    def _label(self, name: str, key: str) -> QLabel:
        label = QLabel()
        label.setObjectName(name)
        self._texts.bind(label.setText, key)
        return label

    def _button(self, key: str, *, primary: bool = False) -> QPushButton:
        button = QPushButton()
        if primary:
            button.setObjectName("primaryButton")
            button.setAutoDefault(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(button.setText, key)
        return button

    @staticmethod
    def _page(*widgets: QWidget) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        for widget in widgets:  # text and bar span the page; buttons keep their size
            if isinstance(widget, QPushButton):
                layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignLeft)
            else:
                layout.addWidget(widget)
        layout.addStretch(1)
        return page

    @staticmethod
    def _narrow(page: QWidget) -> QWidget:
        """`page` in a centred column as wide as the home screen's."""
        column = QWidget()
        column.setMaximumWidth(CONTENT_WIDTH)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(24, 24, 24, 24)
        column_layout.addWidget(page)
        outer = QWidget()
        layout = QHBoxLayout(outer)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        layout.addWidget(column, 100)
        layout.addStretch(1)
        return outer

    # --- state -----------------------------------------------------------------------------

    @property
    def downloading(self) -> bool:
        return self._thread is not None

    @property
    def checking(self) -> bool:
        """The tables' hashes are being checked."""
        return self._check_thread is not None

    @property
    def verified(self) -> bool:
        return self._verified

    @property
    def types(self) -> tuple[EndgameType, ...]:
        return self._types

    def _check_bundled(self) -> None:
        """Once per run: read the endgame files (their checksums) and build the cards."""
        if self._checked:
            return
        self._checked = True
        if self._source is None:
            self._broken = tr("endgames.broken.manifest")
            return
        try:
            self._types = tuple(self._catalog())
            groups = bands(self._types)
        except EndgameFileError as exc:
            _log.error("the bundled endgame files are unusable: %s", exc)
            self._broken = str(exc)
            return
        self._build_cards(groups)

    def refresh(self) -> None:
        """Show the page that fits the data (not while a download runs)."""
        if self.downloading:
            return
        self._check_bundled()
        source = self._source
        if self._broken is not None or source is None:
            self.stack.setCurrentIndex(self.BROKEN)
        elif not source.is_complete():
            self.stack.setCurrentIndex(self.PROMPT)
        elif self._damaged:
            self.stack.setCurrentIndex(self.DAMAGED)
        else:
            self.stack.setCurrentIndex(self.READY)
            if not self._verified:
                self.start_check()
            self.update_scores()
        self.retranslate()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()
        focus = {
            self.PROMPT: self.download_button,
            self.DAMAGED: self.redownload_button,
        }.get(self.stack.currentIndex())
        if focus is not None:
            focus.setFocus()

    def retranslate(self) -> None:
        self._texts.apply()
        for row in self.band_rows:
            row.retranslate()
        self._show_check()
        self.broken_label.setText(tr("endgames.broken.explain", detail=self._broken or ""))
        self.damaged_label.setText(
            tr(
                "endgames.damaged.explain",
                count=len(self._damaged),
                names=", ".join(f.name for f in self._damaged),
            )
        )
        source = self._source
        if source is None:
            return
        missing = source.missing_files()
        need = sum(f.size for f in missing)
        self.explain_label.setText(
            tr(
                "endgames.download.explain",
                size=format_size(need or source.total_bytes),
                host=HOST,
                folder=str(source.directory),
            )
        )
        present = len(source.files) - len(missing)
        self.partial_label.setText(
            tr("endgames.download.partial", present=present, total=len(source.files))
            if 0 < present < len(source.files)
            else ""
        )
        self.partial_label.setVisible(bool(self.partial_label.text()))
        progress = self._progress
        if progress is not None:
            self.progress_label.setText(
                tr(
                    "endgames.download.progress",
                    done=format_size(progress.done),
                    total=format_size(progress.total),
                )
            )
            self.file_label.setText(
                tr(
                    "endgames.download.file",
                    number=progress.number,
                    count=progress.count,
                    name=progress.name,
                )
            )
        failure = self._failure
        if failure is not None:
            self.error_label.setText(self._failure_text(failure))

    @staticmethod
    def _failure_text(failure: DownloadError) -> str:
        if isinstance(failure, NotEnoughSpace):
            return tr(
                "endgames.download.no_space",
                needed=format_size(failure.needed),
                free=format_size(failure.free),
            )
        return tr("endgames.download.failed", error=str(failure))

    # --- the cards -------------------------------------------------------------------------

    def _build_cards(self, groups: Sequence[Band]) -> None:
        for group in groups:
            cards = []
            for kind in group.types:
                card = EndgameCard(kind, self._roles.get(kind.id, kind.roles[0]))
                card.play_requested.connect(self.play_requested)
                card.role_changed.connect(lambda role, card=card: self._on_role_changed(card))
                self.cards[kind.id] = card
                cards.append(card)
            row = BandRow(group, cards)
            self.band_rows.append(row)
            self._bands_layout.addWidget(row)
        self._render_thumbnails()
        self._update_playable()

    def _on_role_changed(self, card: EndgameCard) -> None:
        self._roles[card.kind.id] = card.role
        self._render_thumbnail(card)

    def _render_thumbnail(self, card: EndgameCard) -> None:
        """The representative position from the side the user plays in the chosen role."""
        ratio = card.devicePixelRatioF() or 1.0
        pixmap = self.mini_boards.pixmap(card.kind.board, THUMBNAIL, ratio, card.role.user_color)
        card.board_label.setPixmap(pixmap)

    def _render_thumbnails(self) -> None:
        for card in self.cards.values():
            self._render_thumbnail(card)

    def update_scores(self) -> None:
        """Re-read the learned scores into the rings and band averages."""
        try:
            scores = learned_scores(self._statistics())
        except (sqlite3.Error, StorageError):
            _log.exception("reading the endgame statistics failed")
            scores = {}
        for card in self.cards.values():
            card.set_scores(scores)
        for row in self.band_rows:
            row.set_average(row.band.average(scores))

    def _update_playable(self) -> None:
        for card in self.cards.values():
            card.set_playable(self._verified)

    def apply_settings(self, settings: Settings) -> None:
        if self.mini_boards.set_theme(board_theme(settings, self._piece_sets)):
            self._render_thumbnails()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.apply_settings(self._settings.current)

    # --- the hash check --------------------------------------------------------------------

    def start_check(self) -> None:
        """Hash every table in a worker thread; "Play" waits for it."""
        source = self._source
        if self.checking or source is None:
            return
        self._check_progress = 0.0
        self._check_cancel = threading.Event()
        thread = QThread(self)
        checker = _Checker(source, self._check_cancel)
        checker.moveToThread(thread)
        thread.started.connect(checker.run)
        checker.progress.connect(self._on_check_progress)
        checker.checked.connect(self._on_checked)
        # direct: quit() is thread-safe, and a queued call would wait for the UI thread, which
        # shutdown() blocks
        checker.checked.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._on_check_thread_finished)
        self._check_thread, self._checker = thread, checker
        self._show_check()
        thread.start()

    @Slot(int, int)
    def _on_check_progress(self, done: int, total: int) -> None:
        self._check_progress = done / max(1, total)
        self._show_check()

    @Slot(object)
    def _on_checked(self, damaged: list[TableFile] | None) -> None:
        if damaged is None:
            return  # cancelled: checked again when the page shows next
        self._hashes_checked = True
        self._damaged = damaged
        self._verified = not damaged
        self._update_playable()
        if damaged:
            _log.warning("damaged tablebase files: %s", ", ".join(f.name for f in damaged))

    @Slot()
    def _on_check_thread_finished(self) -> None:
        thread, checker = self._check_thread, self._checker
        self._check_thread = self._checker = self._check_cancel = None
        if checker is not None:
            checker.deleteLater()
        if thread is not None:
            thread.deleteLater()
        self._update_playable()
        self._show_check()
        if self._damaged:
            self.refresh()

    def _show_check(self) -> None:
        self.check_label.setVisible(self.checking)
        if self.checking:
            self.check_label.setText(
                tr("endgames.page.checking", percent=round(100 * self._check_progress))
            )

    def download_damaged(self) -> None:
        """Delete the damaged tables and fetch them again."""
        source = self._source
        if source is None or self.downloading:
            return
        try:
            source.remove(self._damaged)
        except OSError as exc:
            _log.exception("removing damaged tablebase files failed")
            self._failure = DownloadError(str(exc))
            self.stack.setCurrentIndex(self.ERROR)
            self.retranslate()
            return
        self._damaged = []
        self.start_download()

    # --- the download ------------------------------------------------------------------------

    def start_download(self) -> None:
        source = self._source
        if self.downloading or source is None:
            return
        self._progress = None
        self._failure = None
        self._cancel = threading.Event()
        self.bar.setValue(0)
        self.cancel_button.setEnabled(True)
        self.progress_label.setText("")
        self.file_label.setText("")
        self.stack.setCurrentIndex(self.PROGRESS)
        thread = QThread(self)
        worker = _Worker(source, self._cancel)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_succeeded)
        worker.cancelled.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        for signal in (worker.succeeded, worker.cancelled, worker.failed):
            signal.connect(thread.quit, Qt.ConnectionType.DirectConnection)  # see start_check
        thread.finished.connect(self._on_thread_finished)
        self._thread, self._worker = thread, worker
        thread.start()

    def cancel_download(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.cancel_button.setEnabled(False)

    @Slot(object)
    def _on_progress(self, progress: Progress) -> None:
        self._progress = progress
        self.bar.setValue(round(1000 * progress.done / max(1, progress.total)))
        self.retranslate()

    @Slot()
    def _on_succeeded(self) -> None:
        # Downloaded files are verified as they arrive; the others are known good only if a
        # hash check completed in this run.
        self._verified = self._hashes_checked
        self._on_finished()

    @Slot()
    def _on_finished(self) -> None:
        self._failure = None  # shown once the thread has ended

    @Slot(object)
    def _on_failed(self, failure: DownloadError) -> None:
        self._failure = failure

    @Slot()
    def _on_thread_finished(self) -> None:
        thread, worker = self._thread, self._worker
        self._thread = self._worker = self._cancel = None
        if worker is not None:
            worker.deleteLater()
        if thread is not None:
            thread.deleteLater()
        self._update_playable()
        if self._failure is not None:
            self.stack.setCurrentIndex(self.ERROR)
            self.retranslate()
            self.retry_button.setFocus()
        else:
            self._progress = None
            self.refresh()

    def shutdown(self) -> None:
        """Stop a running download (partial files are kept for the next run) or check."""
        for thread, stop in (
            (self._thread, self.cancel_download),
            (self._check_thread, self._cancel_check),
        ):
            if thread is not None:
                stop()
                thread.wait(SHUTDOWN_WAIT_MS)

    def _cancel_check(self) -> None:
        if self._check_cancel is not None:
            self._check_cancel.set()
