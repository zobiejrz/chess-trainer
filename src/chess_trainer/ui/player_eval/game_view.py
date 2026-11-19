"""The analysis board for one downloaded game. See SPEC.md §13.12.

Laid out like the puzzle-solving view (§8): the board and a panel of the same height, centred
together. The board is oriented so that the player is at the bottom and the opponent at the
top, and takes no moves. The panel shows the back link, the two players (opponent first, as on
the board), the time control and date, the result and how the game ended, the book choice,
then one scrolling area (the evaluation, the review and accuracy tables and the moves as text), and
at the bottom the four move-navigation buttons (§7.2: a single step is animated and plays its
move sound; a jump is instant). Clicking a move in the text shows the position after it; the
current move is highlighted and kept in view.

Evaluation: with `LiveEvaluations`, showing a game starts a background evaluation of all its
positions (`player_eval.live_eval`) at the settings' depth, with the shown position first. An
`EvalBar` left of the board shows the shown position's score as soon as it is known; above
the moves an `EvalProgress` (positions done, time left) stands until every position is
known, then the `EvalGraph`, whose clicks seek; while the quick preview's evals are still being
deepened, a compact `EvalProgress` stays under the graph. Updates come from worker threads through
`_EvalSignals` to a slot of the view; one from an evaluation no longer current is dropped.
Leaving the game, or showing another, cancels the evaluation (what it searched stays cached);
a change of the engine settings starts it again.

Move review: once every position is known, the moves are classified (`move_review`). The
`ReviewTable` under the graph counts each side's classes, the `AccuracyTable` under it gives
each side's accuracy per phase (the report's phases, §13.9) and over the game; the graph
marks both sides' notable moves and the player's misses and best moves with dots; the move
text colours and annotates them; and a shown position after an error carries fixed arrows
(the engine's punishing reply in red, the better move in green; after the player's own miss
only the green one).

Book: the box in place of the opening's name offers that name first (no book: the engine
alone), then the user's openings (`openings`, rescanned for each game) of the player's colour.
Choosing one finds how far the game follows it (`player_eval.book`) and shows the review again
with those moves as book (`apply_book`): the table's *book* row, the accuracies, and the last
book move marked with a book dot on the graph and, in the move text, in the book colour with
a book icon; an error's own mark there wins (its dot on the graph, its colour in the text).
When the player's move left the book, the position after it also shows the book's move(s)
there as brown fixed arrows. The other moves' text and the arrows keep the engine's classes.
Each game starts without a book.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

import chess
from PySide6.QtCore import QObject, QRect, QSize, Qt, Signal, Slot
from PySide6.QtGui import QIcon, QKeySequence, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_from_native, move_from_native, moves_to_native
from chess_trainer.analysis import from_eval_game
from chess_trainer.clock import Clock
from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import Opening
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.player_eval.book import book_graph, book_length, missed_book_moves
from chess_trainer.player_eval.engine_pass import EngineConfig, engine_config_from_settings
from chess_trainer.player_eval.live_eval import (
    EvalUpdate,
    GameEvaluator,
    LiveEvaluations,
    NoEngineError,
)
from chess_trainer.player_eval.models import Account, Game, Side, Termination
from chess_trainer.player_eval.move_review import (
    ERRORS,
    MoveKind,
    MoveReview,
    apply_book,
    count_reviews,
    game_accuracies,
    review_game,
)
from chess_trainer.player_eval.positions import PositionEval
from chess_trainer.player_eval.stats.stats import (
    capitalization_window_end_ply,
    opening_phase_end_ply,
)
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.solving import MoveHistory
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.board import ChessBoardWidget
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import AnalysisButton, NavButton, NavIcon, SidebarIcon, sidebar_icon
from chess_trainer.ui.player_eval.eval_widgets import (
    REVIEW_COLORS,
    REVIEW_SYMBOLS,
    AccuracyTable,
    EvalBar,
    EvalGraph,
    EvalProgress,
    ReviewTable,
)
from chess_trainer.ui.player_eval.games_list import RESULT_KEYS
from chess_trainer.ui.player_eval.labels import TIME_CLASS_KEYS, format_moment
from chess_trainer.ui.solving_view import GAP, MARGIN, PANEL_WIDTH
from chess_trainer.ui.sound import SoundService, move_sound
from chess_trainer.ui.theme import board_theme

_STYLE = """
#panel { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#gameSide { font-size: 15px; font-weight: 600; }
#panelScroll, #panelContent, #moveList { border: none; background: transparent; }
#moveNumber { color: palette(placeholder-text); }
#moveButton { text-align: left; padding: 3px 6px; border: none; border-radius: 4px;
              background: transparent; }
#moveButton:hover { background: palette(alternate-base); }
#reviewHeader, #accuracyTitle, #accuracyOverall { font-size: 12px; font-weight: 600; }
#reviewName, #reviewCount { font-size: 12px; }
"""
_REVIEW_STYLE = "".join(
    f'#moveButton[review="{kind}"] {{ color: {REVIEW_COLORS[kind].name()}; font-weight: 600; }}\n'
    for kind in MoveKind
)
_CURRENT_STYLE = """
#moveButton[current="true"] { background: palette(highlight); color: palette(highlighted-text);
                              font-weight: 600; }
"""
"""After the classes' colours: the current move reads as the current one."""

TEXT_KINDS = frozenset(
    {
        MoveKind.BRILLIANT,
        MoveKind.GREAT,
        MoveKind.BEST,
        MoveKind.MISTAKE,
        MoveKind.MISS,
        MoveKind.BLUNDER,
    }
)
"""Moves coloured and annotated in the move text (both sides)."""
GRAPH_KINDS = frozenset({MoveKind.BRILLIANT, MoveKind.GREAT, MoveKind.MISTAKE, MoveKind.BLUNDER})
"""Moves marked on the graph for both sides."""
PLAYER_GRAPH_KINDS = frozenset({MoveKind.BEST, MoveKind.MISS})
"""Moves marked on the graph for the player only."""

BOOK_ICON_SIZE = 14
"""The book icon before the last book move in the move text."""

BAR_GAP = 8
"""Space between the evaluation bar and the board."""

TERMINATION_KEYS = {
    Termination.CHECKMATE: tr_key("player_eval.game.termination.checkmate"),
    Termination.RESIGNATION: tr_key("player_eval.game.termination.resignation"),
    Termination.TIMEOUT: tr_key("player_eval.game.termination.timeout"),
    Termination.TIMEOUT_VS_INSUFFICIENT: tr_key(
        "player_eval.game.termination.timeout_vs_insufficient"
    ),
    Termination.ABANDONED: tr_key("player_eval.game.termination.abandoned"),
    Termination.STALEMATE: tr_key("player_eval.game.termination.stalemate"),
    Termination.INSUFFICIENT_MATERIAL: tr_key("player_eval.game.termination.insufficient_material"),
    Termination.REPETITION: tr_key("player_eval.game.termination.repetition"),
    Termination.FIFTY_MOVES: tr_key("player_eval.game.termination.fifty_moves"),
    Termination.AGREEMENT: tr_key("player_eval.game.termination.agreement"),
    Termination.OTHER: tr_key("player_eval.game.termination.other"),
}


def _label(name: str | None = None) -> QLabel:
    label = QLabel()
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


class MoveList(QWidget):
    """The moves as text, one numbered row per move pair; each move is a button."""

    ply_chosen = Signal(int)
    """The ply after the clicked move (1 for White's first move)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("moveList")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._content: QWidget | None = None
        self.buttons: list[QPushButton] = []
        """`buttons[i]` is the move of ply `i + 1`."""
        self._sans: list[str] = []
        self._current = 0
        self.set_moves([])

    def set_moves(self, sans: list[str]) -> None:
        if self._content is not None:
            self._content.hide()
            self._content.deleteLater()
        content = QWidget()
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        self.buttons = []
        for index, san in enumerate(sans):
            row, column = divmod(index, 2)
            if column == 0:
                number = QLabel(tr("player_eval.game.move_number", number=row + 1))
                number.setObjectName("moveNumber")
                grid.addWidget(number, row, 0)
            button = QPushButton(san)
            button.setObjectName("moveButton")
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, ply=index + 1: self.ply_chosen.emit(ply))
            grid.addWidget(button, row, column + 1)
            self.buttons.append(button)
        self._layout.addWidget(content)
        self._content = content
        self._sans = list(sans)
        self._current = 0

    def set_reviews(self, kinds: Mapping[int, MoveKind]) -> None:
        """Colour the moves of `kinds` (ply → class) and add their symbols (a *book* move: the
        book icon before it); the others plain."""
        book_icon: QIcon | None = None
        for index, button in enumerate(self.buttons):
            kind = kinds.get(index + 1)
            symbol = REVIEW_SYMBOLS.get(kind, "") if kind is not None else ""
            button.setText(self._sans[index] + symbol)
            if kind is MoveKind.BOOK:
                if book_icon is None:
                    book_icon = sidebar_icon(
                        SidebarIcon.OPENINGS, REVIEW_COLORS[MoveKind.BOOK], BOOK_ICON_SIZE
                    )
                button.setIcon(book_icon)
                button.setIconSize(QSize(BOOK_ICON_SIZE, BOOK_ICON_SIZE))
            elif not button.icon().isNull():
                button.setIcon(QIcon())
            value = "" if kind is None else str(kind)
            if (button.property("review") or "") != value:
                button.setProperty("review", value)
                button.style().unpolish(button)
                button.style().polish(button)

    @property
    def current(self) -> int:
        return self._current

    def set_current(self, ply: int) -> None:
        """Highlight the move that led to `ply` (none at 0)."""
        for index, button in enumerate(self.buttons):
            current = index + 1 == ply
            if button.property("current") != current:
                button.setProperty("current", current)
                button.style().unpolish(button)
                button.style().polish(button)
        self._current = ply


class _EvalSignals(QObject):
    """Carries an evaluator's updates from its threads to the view's thread."""

    updated = Signal(object, object)
    """The `GameEvaluator` and its `EvalUpdate`."""


class GameView(QWidget):
    """One game on a board that only replays it."""

    back_requested = Signal()
    analysis_requested = Signal(object)
    """The game at the shown position, to open on the analysis board (an `Opened`)."""

    def __init__(
        self,
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        clock: Clock,
        shown: Callable[[str], str] = str,
        shown_opponent: Callable[[str], str] = str,
        evaluations: LiveEvaluations | None = None,
        openings: Callable[[], Sequence[Opening]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`shown` and `shown_opponent` turn the player's and the opponent's usernames into the
        text shown (streamer mode, §13.3).
        Without `evaluations` nothing is evaluated (no bar, no graph). `openings` scans the
        user's openings, offered as the book (none without it)."""
        super().__init__(parent)
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._clock = clock
        self._shown = shown
        self._shown_opponent = shown_opponent
        self._texts = Texts()
        self._game: Game | None = None
        self._player: Account | None = None
        self._history: MoveHistory | None = None
        self._sans: list[str] = []
        self._evaluations = evaluations
        self._evaluator: GameEvaluator | None = None
        self._engine_config: EngineConfig | None = None
        self._evals: tuple[PositionEval | None, ...] = ()
        self._reviews: tuple[MoveReview, ...] = ()
        self._reviewed: tuple[PositionEval | None, ...] = ()
        self._eval_note = False
        """The progress stays under the graph (deepening the preview, or a problem)."""
        """The evals `_reviews` were made from."""
        self._openings = openings
        self._book_choices: tuple[Opening, ...] = ()
        """The openings in the book box, after its first item (no book)."""
        self._book: Opening | None = None
        self._book_plies = 0
        """How many plies of the game follow `_book`."""
        self._book_missed: tuple[chess.Move, ...] = ()
        """The book's moves where the player's move left it (shown after that move)."""
        self._eval_signals = _EvalSignals(self)
        self._eval_signals.updated.connect(self._on_eval_update)

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets))
        self.board.set_interactive(False)
        self.eval_bar = EvalBar()
        if evaluations is None:
            self.eval_bar.hide()
        self._build_panel()
        self.board.setParent(self)
        self.eval_bar.setParent(self)
        self.panel.setParent(self)
        self.setStyleSheet(_STYLE + _REVIEW_STYLE + _CURRENT_STYLE)

        self.apply_settings(settings.current)
        unsubscribe = settings.subscribe(self.apply_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    def _build_panel(self) -> None:
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.back_button = BackButton(
            BackLabel(tr_key("player_eval.game.back"), tr_key("player_eval.game.back_tip"))
        )
        self.back_button.clicked.connect(self.back_requested)
        self.top_label = _label("gameSide")
        self.bottom_label = _label("gameSide")
        self.details_label = _label("muted")
        self.result_label = _label()
        self.book_box = QComboBox()
        self.book_box.setObjectName("bookBox")
        self.book_box.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.book_box.setMinimumContentsLength(8)
        self.book_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.book_box.currentIndexChanged.connect(self._on_book_chosen)
        moves_caption = _label("caption")
        self._texts.bind(moves_caption.setText, "player_eval.game.moves")
        self.no_moves_label = _label("muted")
        self._texts.bind(self.no_moves_label.setText, "player_eval.game.no_moves")
        self.move_list = MoveList()
        self.move_list.ply_chosen.connect(self.go_to)
        self.eval_graph = EvalGraph()
        self.eval_graph.ply_chosen.connect(self.go_to)
        self.eval_progress = EvalProgress()
        self.review_table = ReviewTable()
        self.review_table.setVisible(False)
        self.accuracy_table = AccuracyTable()
        self.accuracy_table.setVisible(False)
        self.eval_box = QWidget()
        eval_layout = QVBoxLayout(self.eval_box)
        eval_layout.setContentsMargins(0, 0, 0, 0)
        eval_layout.addWidget(self.eval_graph)
        eval_layout.addWidget(self.eval_progress)
        eval_layout.addSpacing(4)
        eval_layout.addWidget(self.review_table)
        eval_layout.addSpacing(8)
        eval_layout.addWidget(self.accuracy_table)
        if self._evaluations is None:
            self.eval_box.hide()

        content = QWidget()
        content.setObjectName("panelContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 6, 0)  # clear of the scroll bar
        content_layout.setSpacing(6)
        content_layout.addWidget(self.eval_box)
        content_layout.addSpacing(6)
        content_layout.addWidget(moves_caption)
        content_layout.addWidget(self.no_moves_label)
        content_layout.addWidget(self.move_list)
        content_layout.addStretch(1)
        self.panel_scroll = QScrollArea()
        self.panel_scroll.setObjectName("panelScroll")
        self.panel_scroll.setWidgetResizable(True)
        self.panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.panel_scroll.setWidget(content)

        self.first_button = NavButton(NavIcon.FIRST)
        self.first_button.setShortcut(QKeySequence(Qt.Key.Key_Home))
        self.first_button.clicked.connect(self.go_to_first)
        self.previous_button = NavButton(NavIcon.PREVIOUS)
        self.previous_button.setShortcut(QKeySequence(Qt.Key.Key_Left))
        self.previous_button.setAutoRepeat(True)
        self.previous_button.clicked.connect(self.go_back)
        self.forward_button = NavButton(NavIcon.NEXT)
        self.forward_button.setShortcut(QKeySequence(Qt.Key.Key_Right))
        self.forward_button.setAutoRepeat(True)
        self.forward_button.clicked.connect(self.go_forward)
        self.last_button = NavButton(NavIcon.LAST)
        self.last_button.setShortcut(QKeySequence(Qt.Key.Key_End))
        self.last_button.clicked.connect(self.go_to_last)
        navigation = QHBoxLayout()
        navigation.setContentsMargins(0, 4, 0, 0)
        navigation.setSpacing(4)
        navigation.addStretch(1)
        for button in self._nav_buttons():
            navigation.addWidget(button)
        navigation.addStretch(1)

        self.analysis_button = AnalysisButton()
        self.analysis_button.clicked.connect(self._request_analysis)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        header.addStretch(1)
        header.addWidget(self.analysis_button)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addSpacing(4)
        layout.addWidget(self.top_label)
        layout.addWidget(self.bottom_label)
        layout.addSpacing(6)
        layout.addWidget(self.details_label)
        layout.addWidget(self.result_label)
        layout.addWidget(self.book_box)
        layout.addSpacing(10)
        layout.addWidget(self.panel_scroll, 1)
        layout.addLayout(navigation)
        self._update_nav()

    def _nav_buttons(self) -> tuple[NavButton, NavButton, NavButton, NavButton]:
        return (self.first_button, self.previous_button, self.forward_button, self.last_button)

    # -- geometry (as the solving view) -----------------------------------------------------

    def _bar_space(self) -> int:
        return self.eval_bar.width() + BAR_GAP if self._evaluations is not None else 0

    def group_rects(self) -> tuple[QRect, QRect, QRect]:
        """Where the evaluation bar, the board and the panel go: centred together, the bar
        and the panel as tall as the board."""
        bar = self._bar_space()
        panel_min = self.panel.minimumSizeHint().height()
        width = self.width() - 2 * MARGIN - bar - GAP - PANEL_WIDTH
        height = self.height() - 2 * MARGIN
        side = max(self.board.minimumWidth(), min(width, height))
        left = max(MARGIN, (self.width() - bar - side - GAP - PANEL_WIDTH) // 2) + bar
        top = max(MARGIN, (self.height() - side) // 2)
        panel_height = max(side, min(panel_min, height))
        panel_top = max(MARGIN, top - (panel_height - side) // 2)
        return (
            QRect(left - bar, top, self.eval_bar.width(), side),
            QRect(left, top, side, side),
            QRect(left + side + GAP, panel_top, PANEL_WIDTH, panel_height),
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        bar, board, panel = self.group_rects()
        self.eval_bar.setGeometry(bar)
        self.board.setGeometry(board)
        self.panel.setGeometry(panel)
        super().resizeEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(1100, 700)

    def minimumSizeHint(self) -> QSize:
        panel = self.panel.minimumSizeHint().height()
        side = self.board.minimumWidth()
        width = 2 * MARGIN + self._bar_space() + side + GAP + PANEL_WIDTH
        return QSize(width, 2 * MARGIN + max(side, panel))

    # -- public -----------------------------------------------------------------------------

    @property
    def game(self) -> Game | None:
        return self._game

    @property
    def shown_ply(self) -> int:
        return 0 if self._history is None else self._history.shown_ply

    def show_game(self, game: Game, player: Account) -> None:
        """Show `game` from its first position, `player`'s side at the bottom."""
        self._game, self._player = game, player
        history = MoveHistory(chesscore.Board())
        sans = []
        board = chesscore.Board()
        for move in moves_to_native(game.moves):  # bridge: removed by card 07b
            sans.append(board.san(move))
            board.push(move)
            history.push(move)
        history.go(0)
        self._history = history
        self._sans = sans
        self.board.set_board(chess.Board(), orientation=self._orientation())
        self.eval_bar.set_orientation(self._orientation())
        self.move_list.set_moves(sans)
        self.move_list.setVisible(bool(sans))
        self.no_moves_label.setVisible(not sans)
        self._fill_book_box()
        self._show_texts()
        self._start_evaluation()
        self._update_nav()

    @property
    def evals(self) -> tuple[PositionEval | None, ...]:
        """What is known of each position's score (`None`: not yet)."""
        return self._evals

    @property
    def evaluator(self) -> GameEvaluator | None:
        return self._evaluator

    @property
    def reviews(self) -> tuple[MoveReview, ...]:
        """Every move's class once every position is known (else empty), the book applied."""
        return self._booked(self._reviews)

    @property
    def book(self) -> Opening | None:
        return self._book

    @property
    def book_plies(self) -> int:
        """How many plies of the game follow the book (0 without one)."""
        return self._book_plies

    def choose_book(self, opening: Opening | None) -> None:
        """Count the moves of `opening` (one of the box's) as book; `None`: no book."""
        index = 0 if opening is None else 1 + self._book_choices.index(opening)
        self.book_box.setCurrentIndex(index)

    def _request_analysis(self) -> None:
        game = self._game
        if game is not None:
            offset = self._clock.now().utc_offset_s
            self.analysis_requested.emit(
                from_eval_game(game, self.shown_ply, self._orientation(), offset)
            )

    def stop_evaluation(self) -> None:
        """Cancel the running evaluation (leaving the game); what it searched stays cached."""
        evaluator, self._evaluator = self._evaluator, None
        if evaluator is not None:
            evaluator.cancel()

    def shutdown(self, timeout_s: float = 5.0) -> None:
        """Cancel the evaluation and wait for its searches (closing the window)."""
        evaluator = self._evaluator
        self.stop_evaluation()
        if evaluator is not None:
            evaluator.wait(timeout_s)

    def go_to(self, ply: int) -> None:
        """Show the position after `ply` moves, with the sound of the move stepped over."""
        history = self._history
        if history is None:
            return
        self.board.finish_animations()
        ply = max(0, min(ply, history.live_ply))
        shown = history.shown_ply
        if ply == shown:
            return
        if self._evaluator is not None:
            self._evaluator.focus(ply)
        before = ply if ply < shown else ply - 1  # the ply before the move stepped over
        moved = move_from_native(history.moves[before])  # bridge: removed by card 07b
        played_on = board_from_native(history.board(before))  # bridge: removed by card 07b
        self._sounds.play(move_sound(played_on, moved))
        history.go(ply)
        if abs(ply - shown) == 1:
            if ply < shown:
                self.board.undo_move(animate=True)
            else:
                self.board.play_move(moved, animate=True)
        else:
            shown_board = board_from_native(history.board(ply))  # bridge: removed by card 07b
            self.board.set_board(shown_board, orientation=self._orientation())
        self._update_nav()

    def go_to_first(self) -> None:
        self.go_to(0)

    def go_back(self) -> None:
        self.go_to(self.shown_ply - 1)

    def go_forward(self) -> None:
        self.go_to(self.shown_ply + 1)

    def go_to_last(self) -> None:
        if self._history is not None:
            self.go_to(self._history.live_ply)

    def apply_settings(self, settings: Settings) -> None:
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_highlight_last_move(settings.highlight_last_move)
        self._show_texts()  # streamer mode
        config = engine_config_from_settings(settings)
        if self._evaluator is not None and config != self._engine_config:
            self._start_evaluation()  # another engine, depth, number of engines or threads

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.board.set_theme(board_theme(self._settings.current, piece_sets))

    def retranslate(self) -> None:
        self._texts.apply()
        self.review_table.retranslate()
        self.accuracy_table.retranslate()
        self._show_texts()
        self._show_evals()
        self._show_review()

    # -- evaluation -------------------------------------------------------------------------

    def _start_evaluation(self) -> None:
        self.stop_evaluation()
        self._evals = ()
        self._eval_note = False
        self.eval_bar.reset()
        self.eval_graph.set_evals(())
        self._update_review()
        game, evaluations = self._game, self._evaluations
        if game is None or evaluations is None:
            return
        self._evals = (None,) * (len(game.moves) + 1)
        config = engine_config_from_settings(self._settings.current)
        self._engine_config = config
        signals = self._eval_signals
        holder: list[GameEvaluator] = []

        def on_update(update: EvalUpdate) -> None:  # in the evaluator's threads
            if not holder:
                return
            try:
                signals.updated.emit(holder[0], update)
            except RuntimeError:  # the view is gone (the window closed): stop searching
                holder[0].cancel()

        evaluator = evaluations.evaluate(game, config, on_update, focus=self.shown_ply, start=False)
        holder.append(evaluator)
        self._evaluator = evaluator
        self.eval_progress.show_progress(0, 0, None)
        self._show_evals()
        evaluator.start()

    @Slot(object, object)
    def _on_eval_update(self, evaluator: object, update: object) -> None:
        if evaluator is not self._evaluator or not isinstance(update, EvalUpdate):
            return  # from an evaluation no longer shown
        self._evals = update.evals
        self._eval_note = update.error is not None or (
            update.provisional > 0 and not update.finished
        )
        if update.error is not None:
            missing = isinstance(update.error, NoEngineError)
            key = (
                tr_key("player_eval.eval.no_engine")
                if missing
                else tr_key("player_eval.eval.failed")
            )
            self.eval_progress.show_problem(tr(key))
        elif not update.complete or update.provisional:
            self.eval_progress.show_progress(
                update.searched, update.to_search, update.seconds_left, deepening=update.complete
            )
        self._show_evals()
        self._update_review()

    def _show_evals(self) -> None:
        evals = self._evals
        complete = bool(evals) and all(e is not None for e in evals)
        self.eval_graph.setVisible(complete)
        self.eval_progress.setVisible(not complete or self._eval_note)
        self.eval_progress.set_compact(complete)
        if complete:
            self.eval_graph.set_evals(evals, self._position_label)
            self.eval_graph.set_current(self.shown_ply)
        ply = self.shown_ply
        value = evals[ply] if 0 <= ply < len(evals) else None
        if value is not None and self.eval_bar.value != value:
            self.eval_bar.set_value(value)

    def _update_review(self) -> None:
        """Classify the moves once every position is known (again only for new evals)."""
        evals, game = self._evals, self._game
        known = [e for e in evals if e is not None]
        if game is None or not evals or len(known) != len(evals):
            self._reviews, self._reviewed = (), ()
        elif evals != self._reviewed:
            self._reviews, self._reviewed = review_game(game.moves, known), evals
        else:
            return
        self._show_review()

    def _booked(self, reviews: tuple[MoveReview, ...]) -> tuple[MoveReview, ...]:
        mine = self._player_color()
        if self._book is None or mine is None:
            return reviews
        return apply_book(reviews, self._book_plies, mine)

    def _show_review(self) -> None:
        """The table and accuracies count the book; the move text and the graph's dots keep
        the engine's classes, but for the last book move unless an error's mark is there."""
        reviews, game = self.reviews, self._game
        self.review_table.setVisible(bool(reviews))
        self.review_table.set_book_shown(self._book is not None)
        self.accuracy_table.setVisible(bool(reviews))
        if reviews and game is not None:
            self.review_table.set_counts(count_reviews(reviews))
            self.accuracy_table.set_accuracies(
                game_accuracies(
                    reviews, opening_phase_end_ply(game), capitalization_window_end_ply(game)
                )
            )
        text = {r.ply: r.kind for r in reviews if r.kind in TEXT_KINDS}
        mine = self._player_color()
        marked = {
            r.ply: r.kind
            for r in reviews
            if r.kind in GRAPH_KINDS or (r.color == mine and r.kind in PLAYER_GRAPH_KINDS)
        }
        last = self._book_plies
        if reviews and self._book is not None and 0 < last <= len(reviews):
            if text.get(last) not in ERRORS:
                text[last] = MoveKind.BOOK
            if marked.get(last) not in ERRORS:
                marked[last] = MoveKind.BOOK
        self.move_list.set_reviews(text)
        self.eval_graph.set_markers({ply: REVIEW_COLORS[kind] for ply, kind in marked.items()})
        self._show_arrows()

    # -- book -------------------------------------------------------------------------------

    def _fill_book_box(self) -> None:
        """The game's opening (no book), then the user's openings of the player's colour by
        name; nothing chosen."""
        mine = self._player_color()
        found = () if self._openings is None or mine is None else self._openings()
        self._book_choices = tuple(
            sorted(
                (o for o in found if o.side == mine),
                key=lambda o: (o.name.casefold(), str(o.set_id)),
            )
        )
        self._book, self._book_plies, self._book_missed = None, 0, ()
        box = self.book_box
        box.blockSignals(True)
        try:
            box.clear()
            box.addItem("")
            for opening in self._book_choices:
                box.addItem(opening.name)
                box.setItemData(box.count() - 1, opening.name, Qt.ItemDataRole.ToolTipRole)
            box.setCurrentIndex(0)
        finally:
            box.blockSignals(False)
        box.setEnabled(bool(self._book_choices))

    def _on_book_chosen(self, index: int) -> None:
        game = self._game
        choices = self._book_choices
        book = choices[index - 1] if game is not None and 0 < index <= len(choices) else None
        self._book = book
        self._book_plies, self._book_missed = 0, ()
        mine = self._player_color()
        if book is not None and game is not None and mine is not None:
            graph = book_graph(book.puzzle_set)
            self._book_plies = book_length(game.moves, graph)
            missed = missed_book_moves(game.moves, graph, mine)
            self._book_missed = tuple(sorted(missed, key=lambda move: move.uci()))
        self._show_book_tip()
        self._show_review()

    def _show_book_tip(self) -> None:
        if self._book_choices:
            self.book_box.setToolTip(tr("player_eval.game.book_tip"))
        elif self._player_color() == chess.BLACK:
            self.book_box.setToolTip(tr("player_eval.game.no_book_black"))
        else:
            self.book_box.setToolTip(tr("player_eval.game.no_book_white"))

    def _show_arrows(self) -> None:
        """After an error: the punishing reply in red and the better move in green (after the
        player's own miss, the green one only). After the player's move that left the book:
        the book's move(s) there in brown (in place of the same green one). The user cannot
        remove them."""
        ply, reviews = self.shown_ply, self._reviews
        review = reviews[ply - 1] if 0 < ply <= len(reviews) else None
        book = (
            [_arrow(m.uci(), AnnotationColor.BROWN) for m in self._book_missed]
            if self._book is not None and ply == self._book_plies + 1
            else []
        )
        arrows: list[tuple[chess.Square, chess.Square, AnnotationColor]] = []
        if review is not None and review.kind in ERRORS:
            own_miss = review.kind is MoveKind.MISS and review.color == self._player_color()
            if review.reply_uci is not None and not own_miss:
                arrows.append(_arrow(review.reply_uci, AnnotationColor.RED))
            if review.best_uci is not None:
                green = _arrow(review.best_uci, AnnotationColor.GREEN)
                if all(arrow[:2] != green[:2] for arrow in book):
                    arrows.append(green)
        self.board.set_fixed_arrows(arrows + book)

    def _position_label(self, ply: int) -> str:
        """ "Start", "12. Nf3", "12… Nc6"."""
        if ply <= 0 or ply > len(self._sans):
            return tr("player_eval.eval.start")
        number = (ply + 1) // 2
        key = (
            tr_key("player_eval.eval.white_move")
            if ply % 2
            else tr_key("player_eval.eval.black_move")
        )
        return tr(key, number=number, san=self._sans[ply - 1])

    # -- display ----------------------------------------------------------------------------

    def _orientation(self) -> chess.Color:
        color = self._player_color()
        return chess.WHITE if color is None else color

    def _player_color(self) -> chess.Color | None:
        """The player's colour in the game; `None` if they did not play it."""
        game, player = self._game, self._player
        if game is None or player is None:
            return None
        try:
            return game.color_of(player)
        except ValueError:
            return None

    def _show_texts(self) -> None:
        game, player = self._game, self._player
        if game is None or player is None:
            for label in (
                self.top_label,
                self.bottom_label,
                self.details_label,
                self.result_label,
            ):
                label.setText("")
            return
        mine = self._orientation()
        own, other = (game.white, game.black) if mine == chess.WHITE else (game.black, game.white)
        self.top_label.setText(self._side(other, player))
        self.bottom_label.setText(self._side(own, player))
        white, black = self._name(game.white, player), self._name(game.black, player)
        self.review_table.set_players(white, black)
        self.accuracy_table.set_players(white, black)
        offset = self._clock.now().utc_offset_s
        self.details_label.setText(
            tr(
                "player_eval.game.details",
                time_class=tr(TIME_CLASS_KEYS[game.time_class]),
                date=format_moment(game.end_time, offset),
            )
        )
        outcome = game.outcome if mine == chess.WHITE else game.outcome.flipped()
        self.result_label.setText(
            tr(
                "player_eval.game.result",
                result=tr(RESULT_KEYS[outcome]),
                termination=tr(TERMINATION_KEYS[game.termination]),
            )
        )
        opening = game.opening
        name = " ".join(part for part in (opening.eco, opening.name) if part)
        if self.book_box.count():
            self.book_box.setItemText(0, name or tr("player_eval.game.unknown_opening"))
        self._show_book_tip()

    def _name(self, side: Side, player: Account) -> str:
        name = side.name
        if name.casefold() == player.username.casefold():
            return self._shown(name)
        return self._shown_opponent(name)

    def _side(self, side: Side, player: Account) -> str:
        name = self._name(side, player)
        if side.rating is None:
            return tr("player_eval.game.side_unrated", name=name)
        return tr("player_eval.game.side", name=name, rating=side.rating)

    def _update_nav(self) -> None:
        history = self._history
        back = history is not None and history.can_go_back
        forward = history is not None and history.can_go_forward
        self.first_button.setEnabled(back)
        self.previous_button.setEnabled(back)
        self.forward_button.setEnabled(forward)
        self.last_button.setEnabled(forward)
        self.move_list.set_current(self.shown_ply)
        self._scroll_to_current()
        self.eval_graph.set_current(self.shown_ply)
        self._show_evals()
        self._show_arrows()

    def _scroll_to_current(self) -> None:
        """Keep the current move in view; the start of the game shows the area's top."""
        ply, buttons = self.shown_ply, self.move_list.buttons
        if 0 < ply <= len(buttons):
            self.panel_scroll.ensureWidgetVisible(buttons[ply - 1], 0, 24)
        elif ply == 0:
            self.panel_scroll.verticalScrollBar().setValue(0)


def _arrow(uci: str, color: AnnotationColor) -> tuple[chess.Square, chess.Square, AnnotationColor]:
    move = chess.Move.from_uci(uci)
    return move.from_square, move.to_square, color
