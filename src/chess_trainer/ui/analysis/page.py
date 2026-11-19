"""The analysis board page. See SPEC.md §15.

The board, the evaluation bar left of it and a panel, laid out like the Evaluation page's
analysis board (§13.12). The page edits one analysis at a time (`analysis.AnalysisTree`): moves
on the board, the move text's menu, the comment box and the NAG buttons edit it; the panel's
buttons and menu open, save, paste and copy it (`analysis.files`); every change is autosaved
a second later. The engine (`analysis.engine`) searches every position of an opened analysis
quickly, then the shown position without limit while the page is shown.

Results from the engine's threads reach the page through `_EngineSignals`, connected to slots
of the page; one for a position or a pass no longer current is dropped.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from pathlib import Path

import chess
import chess.pgn
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QAction,
    QFocusEvent,
    QGuiApplication,
    QHideEvent,
    QKeySequence,
    QResizeEvent,
    QShowEvent,
    QWindow,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer._chess_bridge import (
    board_to_native,
    move_from_native,
    move_to_native,
    moves_to_native,
)
from chess_trainer.analysis import (
    INFO_HEADERS,
    MOVE_NAGS,
    NAG_GLYPHS,
    POSITION_NAGS,
    AnalysisTree,
    AutosaveState,
    LoadedGame,
    NodePath,
    Opened,
    PgnError,
    comment_text,
    existing_file,
    fen_game,
    file_name,
    file_stem,
    header_value,
    line_game,
    list_games,
    load_game,
    looks_like_pgn,
    player,
    read_autosave,
    read_pgn_file,
    save_pgn,
    write_autosave,
)
from chess_trainer.analysis.eco import opening_name
from chess_trainer.analysis.engine import (
    QUICK_DEPTH,
    AnalysisEngineFactory,
    KnownResults,
    LiveSearch,
    QuickPass,
    SearchResult,
    popen_analysis_engine,
    quick_pass_boards,
)
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.player_eval.engine_pass import (
    EngineConfig,
    EngineError,
    EngineFactory,
    engine_config_from_settings,
    popen_engine,
)
from chess_trainer.player_eval.live_eval import EnginePool, terminal_eval
from chess_trainer.player_eval.players import shown_opponent, shown_username
from chess_trainer.player_eval.positions import PositionEval, position_key
from chess_trainer.player_eval.storage import players_from_settings
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.ui.analysis.dialogs import (
    AnalysisDialogs,
    QtAnalysisDialogs,
    Unsaved,
)
from chess_trainer.ui.analysis.engine_box import EngineBox
from chess_trainer.ui.analysis.move_text import MoveText
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.board import ChessBoardWidget
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import NavButton, NavIcon
from chess_trainer.ui.player_eval.eval_widgets import EvalBar
from chess_trainer.ui.player_eval.game_view import BAR_GAP
from chess_trainer.ui.solving_view import GAP, MARGIN, PANEL_WIDTH
from chess_trainer.ui.sound import SoundService, move_sound
from chess_trainer.ui.theme import board_theme

_log = logging.getLogger(__name__)

AUTOSAVE_DELAY_MS = 1000
ENGINE_REFRESH_MS = 100
"""The engine box and the bar are redrawn at most this often."""

_STYLE = """
#panel { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#analysisName { font-size: 15px; font-weight: 600; }
#moveText { background: transparent; }
#nagButton { min-width: 26px; padding: 1px 2px; }
"""

NAG_TIPS = {
    1: tr_key("analysis.nag.good"),
    2: tr_key("analysis.nag.mistake"),
    3: tr_key("analysis.nag.brilliant"),
    4: tr_key("analysis.nag.blunder"),
    5: tr_key("analysis.nag.interesting"),
    6: tr_key("analysis.nag.dubious"),
    10: tr_key("analysis.nag.equal"),
    13: tr_key("analysis.nag.unclear"),
    14: tr_key("analysis.nag.white_slightly"),
    15: tr_key("analysis.nag.black_slightly"),
    16: tr_key("analysis.nag.white_moderately"),
    17: tr_key("analysis.nag.black_moderately"),
    18: tr_key("analysis.nag.white_decisive"),
    19: tr_key("analysis.nag.black_decisive"),
}
OVER_KEYS = {
    "checkmate": tr_key("analysis.engine.checkmate"),
    "stalemate": tr_key("analysis.engine.stalemate"),
    "insufficient": tr_key("analysis.engine.insufficient"),
}


def _over(board: chess.Board) -> str | None:
    """The message key for a finished position; `None` while play goes on."""
    if board.is_checkmate():
        return OVER_KEYS["checkmate"]
    if board.is_stalemate():
        return OVER_KEYS["stalemate"]
    if board.is_insufficient_material():
        return OVER_KEYS["insufficient"]
    return None


class _EngineSignals(QObject):
    """Carries the engine's results from its threads to the page's thread."""

    live = Signal(int, object)
    """A search's token and a `SearchResult`."""
    live_error = Signal(int, object)
    quick = Signal(object, str, object)
    """The `QuickPass`, a position key and its `PositionEval`."""


class _CommentEdit(QPlainTextEdit):
    focus_lost = Signal()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.focus_lost.emit()


class AnalysisPage(QWidget):
    """The Analysis page (§15.3)."""

    def __init__(
        self,
        folder: Path,
        settings: SettingsStore,
        sounds: SoundService,
        piece_sets: PieceSetScan,
        *,
        dialogs: AnalysisDialogs | None = None,
        live_engine: AnalysisEngineFactory = popen_analysis_engine,
        pass_engine: EngineFactory = popen_engine,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.folder = folder
        self._settings = settings
        self._sounds = sounds
        self._piece_sets = piece_sets
        self._dialogs: AnalysisDialogs = dialogs or QtAnalysisDialogs(self)
        self._texts = Texts()
        self.tree = AnalysisTree()
        self.path: NodePath = ()
        self.file: str | None = None
        """The bound file's name in `folder`; `None`: unbound."""
        self.suggested_name = ""
        """The name offered on an unbound analysis's first save."""
        self._orientation = chess.WHITE
        self._restored = False
        self.known = KnownResults()
        self._live_engine = live_engine
        self._live: LiveSearch | None = None
        self._token = 0
        self._search_key: str | None = None
        self._pool = EnginePool(pass_engine)
        self._pass: QuickPass | None = None
        self._pass_due = False
        self._engine_config: tuple[EngineConfig, bool, int] | None = None
        self._engine_problem: str | None = None
        """The message key of the last engine failure, until the engine is turned on again."""
        self._shut_down = False
        """`shutdown` ran: no engine starts again (the window still hides afterwards)."""
        self._window: QWindow | None = None
        self._signals = _EngineSignals(self)
        self._signals.live.connect(self._on_live_result)
        self._signals.live_error.connect(self._on_live_error)
        self._signals.quick.connect(self._on_quick_result)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(AUTOSAVE_DELAY_MS)
        self._autosave_timer.timeout.connect(self.autosave)
        self._engine_timer = QTimer(self)
        self._engine_timer.setSingleShot(True)
        self._engine_timer.setInterval(ENGINE_REFRESH_MS)
        self._engine_timer.timeout.connect(self._show_engine)

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets))
        self.board.move_made.connect(self._on_board_move)
        self.board.annotations_changed.connect(self._on_annotations_changed)
        self.eval_bar = EvalBar()
        self._build_panel()
        self._build_actions()
        self.board.setParent(self)
        self.eval_bar.setParent(self)
        self.panel.setParent(self)
        self.setStyleSheet(_STYLE)

        self.apply_settings(settings.current)
        unsubscribe = settings.subscribe(self.apply_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)
        self._show(())

    # -- building ---------------------------------------------------------------------------

    def _button(self, key: str, slot: object) -> QPushButton:
        button = QPushButton()
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAutoDefault(False)
        self._texts.bind(button.setText, key)
        button.clicked.connect(slot)
        return button

    def _build_panel(self) -> None:
        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.name_label = QLabel()
        self.name_label.setObjectName("analysisName")
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.new_button = self._button(tr_key("analysis.new"), self.new_analysis)
        self.open_button = self._button(tr_key("analysis.open"), self.open_file)
        self.save_button = self._button(tr_key("analysis.save"), self.save)
        self.menu_button = QToolButton()
        self.menu_button.setText("⋯")
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._texts.bind(self.menu_button.setToolTip, "analysis.menu_tip")
        self.menu = QMenu(self)
        self.menu_button.setMenu(self.menu)
        self.players_label = QLabel()
        self.players_label.setWordWrap(True)
        self.opening_label = QLabel()
        self.opening_label.setObjectName("muted")
        self.opening_label.setWordWrap(True)
        self.status_label = QLabel()
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        self.engine_box = EngineBox()
        self.engine_box.toggled.connect(self._on_engine_toggled)
        self.engine_box.lines_changed.connect(
            lambda lines: self._settings.update(analysis_lines=lines)
        )
        self.engine_box.move_chosen.connect(self.play_engine_line)
        self.move_text = MoveText()
        self.move_text.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.move_text.node_chosen.connect(self.go_to)
        self.move_text.menu_requested.connect(self._show_move_menu)
        self.comment_edit = _CommentEdit()
        self.comment_edit.setFixedHeight(self.fontMetrics().lineSpacing() * 3 + 12)
        self._texts.bind(self.comment_edit.setPlaceholderText, "analysis.comment_placeholder")
        self.comment_edit.focus_lost.connect(self._commit_comment)
        self.nag_buttons: dict[int, QToolButton] = {}
        nag_rows = []
        for group in (MOVE_NAGS, POSITION_NAGS):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            for nag in group:
                button = QToolButton()
                button.setObjectName("nagButton")
                button.setText(NAG_GLYPHS[nag])
                button.setCheckable(True)
                button.setAutoRaise(True)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                self._texts.bind(button.setToolTip, NAG_TIPS[nag])
                button.clicked.connect(lambda _checked=False, n=nag: self.toggle_nag(n))
                row.addWidget(button)
                self.nag_buttons[nag] = button
            row.addStretch(1)
            nag_rows.append(row)

        self.first_button = NavButton(NavIcon.FIRST)
        self.first_button.clicked.connect(lambda: self.go_to(()))
        self.previous_button = NavButton(NavIcon.PREVIOUS)
        self.previous_button.setAutoRepeat(True)
        self.previous_button.clicked.connect(lambda: self.go_to(self.path[:-1]))
        self.forward_button = NavButton(NavIcon.NEXT)
        self.forward_button.setAutoRepeat(True)
        self.forward_button.clicked.connect(lambda: self.go_to(self.tree.forward(self.path)))
        self.last_button = NavButton(NavIcon.LAST)
        self.last_button.clicked.connect(lambda: self.go_to(self.tree.line_end(self.path)))
        navigation = QHBoxLayout()
        navigation.setContentsMargins(0, 4, 0, 0)
        navigation.setSpacing(4)
        navigation.addStretch(1)
        for button in self._nav_buttons():
            navigation.addWidget(button)
        navigation.addStretch(1)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(4)
        for widget in (self.new_button, self.open_button, self.save_button):
            toolbar.addWidget(widget)
        toolbar.addStretch(1)
        toolbar.addWidget(self.menu_button)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 14, 20)
        layout.setSpacing(6)
        layout.addWidget(self.name_label)
        layout.addLayout(toolbar)
        layout.addWidget(self.players_label)
        layout.addWidget(self.opening_label)
        layout.addWidget(self.status_label)
        layout.addSpacing(4)
        layout.addWidget(self.engine_box)
        layout.addSpacing(4)
        layout.addWidget(self.move_text, 1)
        layout.addWidget(self.comment_edit)
        for row in nag_rows:
            layout.addLayout(row)
        layout.addLayout(navigation)

    def _action(
        self, key: str, slot: object, shortcut: QKeySequence | None = None, *, menu: bool = True
    ) -> QAction:
        action = QAction(self)
        self._texts.bind(action.setText, key)
        if shortcut is not None:
            action.setShortcut(shortcut)
        action.triggered.connect(slot)
        self.addAction(action)
        if menu:
            self.menu.addAction(action)
        return action

    def _build_actions(self) -> None:
        keys = QKeySequence.StandardKey
        self.save_as_action = self._action(
            tr_key("analysis.save_as"), self.save_as, QKeySequence(keys.SaveAs)
        )
        self.copy_pgn_action = self._action(tr_key("analysis.copy_pgn"), self.copy_pgn)
        self.copy_fen_action = self._action(tr_key("analysis.copy_fen"), self.copy_fen)
        self.paste_action = self._action(
            tr_key("analysis.paste"), self.paste, QKeySequence(keys.Paste)
        )
        self.info_action = self._action(tr_key("analysis.game_info"), self.edit_info)
        self.menu.addSeparator()
        self.flip_action = self._action(tr_key("analysis.flip"), self.flip, QKeySequence("F"))
        self.arrow_action = self._action(tr_key("analysis.best_arrow"), self._on_arrow_toggled)
        self.arrow_action.setCheckable(True)
        self.menu.addSeparator()
        self.undo_action = self._action(tr_key("analysis.undo"), self.undo, QKeySequence(keys.Undo))
        self.redo_action = self._action(tr_key("analysis.redo"), self.redo, QKeySequence(keys.Redo))
        hidden = (
            (self.new_analysis, QKeySequence(keys.New)),
            (self.open_file, QKeySequence(keys.Open)),
            (self.save, QKeySequence(keys.Save)),
            (self.toggle_engine, QKeySequence("E")),
            (lambda: self.go_to(self.path[:-1]), QKeySequence(Qt.Key.Key_Left)),
            (lambda: self.go_to(self.tree.forward(self.path)), QKeySequence(Qt.Key.Key_Right)),
            (lambda: self.go_to(()), QKeySequence(Qt.Key.Key_Home)),
            (lambda: self.go_to(self.tree.line_end(self.path)), QKeySequence(Qt.Key.Key_End)),
            (lambda: self.go_to(self.tree.sibling(self.path, -1)), QKeySequence(Qt.Key.Key_Up)),
            (lambda: self.go_to(self.tree.sibling(self.path, 1)), QKeySequence(Qt.Key.Key_Down)),
            (lambda: self.delete_from(self.path), QKeySequence(Qt.Key.Key_Delete)),
        )
        for slot, shortcut in hidden:
            action = QAction(self)
            action.setShortcut(shortcut)
            action.triggered.connect(slot)
            self.addAction(action)

    def _nav_buttons(self) -> tuple[NavButton, NavButton, NavButton, NavButton]:
        return (self.first_button, self.previous_button, self.forward_button, self.last_button)

    # -- geometry (as the Evaluation page's analysis board) ---------------------------------

    def group_rects(self) -> tuple[QRect, QRect, QRect]:
        bar = self.eval_bar.width() + BAR_GAP
        width = self.width() - 2 * MARGIN - bar - GAP - PANEL_WIDTH
        height = self.height() - 2 * MARGIN
        side = max(self.board.minimumWidth(), min(width, height))
        left = max(MARGIN, (self.width() - bar - side - GAP - PANEL_WIDTH) // 2) + bar
        top = max(MARGIN, (self.height() - side) // 2)
        panel_height = max(side, min(self.panel.minimumSizeHint().height(), height))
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
        side = self.board.minimumWidth()
        width = 2 * MARGIN + self.eval_bar.width() + BAR_GAP + side + GAP + PANEL_WIDTH
        return QSize(width, 2 * MARGIN + max(side, self.panel.minimumSizeHint().height()))

    # -- showing a node ---------------------------------------------------------------------

    def go_to(self, path: NodePath) -> None:
        """Show the node at `path`; a single step is animated and plays its move's sound."""
        if path == self.path or not self.tree.has(path):
            return
        self._commit_comment()
        old, tree = self.path, self.tree
        self.board.finish_animations()
        if path[:-1] == old:
            move = move_to_native(tree.moves(path)[-1])  # bridge: removed by card 09
            self._sounds.play(move_sound(self._native_board(old), move))
            self.path = path
            self.board.play_move(move, animate=True)
        elif old[:-1] == path:
            move = move_to_native(tree.moves(old)[-1])  # bridge: removed by card 09
            self._sounds.play(move_sound(self._native_board(path), move))
            self.path = path
            self.board.undo_move(animate=True)
        else:
            self.path = path
            self.board.set_board(self._native_board(path), orientation=self._orientation)
        self._refresh_node()

    def _show(self, path: NodePath) -> None:
        """Show `path` at once (after an edit, an undo or opening an analysis)."""
        self.path = path if self.tree.has(path) else ()
        self.board.set_board(self._native_board(self.path), orientation=self._orientation)
        self._refresh_node()

    def _native_board(self, path: NodePath) -> chesscore.Board:
        """The position at `path` for the board, `move_sound`, `position_key` and
        `terminal_eval`: the tree's starting board, its clocks reset (none of them reads them,
        and the core refuses clocks above 2^64 - 1), then the moves from the root, so the last
        move and repetitions are as in `tree.board`."""
        start = self.tree.game.board()  # bridge: removed by card 09
        start.halfmove_clock, start.fullmove_number = 0, 1
        board = board_to_native(start)  # bridge: removed by card 09
        for move in moves_to_native(self.tree.moves(path)):  # bridge: removed by card 09
            board.push(move)
        return board

    def _refresh_node(self) -> None:
        """Everything that follows the shown node."""
        tree, path = self.tree, self.path
        self.move_text.show_tree(tree, path)
        self.comment_edit.blockSignals(True)
        self.comment_edit.setPlainText(comment_text(tree.node(path).comment))
        self.comment_edit.blockSignals(False)
        nags = tree.node(path).nags
        for nag, button in self.nag_buttons.items():
            button.setEnabled(bool(path))
            button.setChecked(nag in nags)
        annotations = self.board.annotations()
        annotations.clear()
        for tail, head, color in tree.shapes(path):
            if tail == head:
                annotations.toggle_highlight(tail, AnnotationColor(color))
            else:
                annotations.toggle_arrow(tail, head, AnnotationColor(color))
        self.board.update()
        back, forward = bool(path), bool(tree.node(path).variations)
        self.first_button.setEnabled(back)
        self.previous_button.setEnabled(back)
        self.forward_button.setEnabled(forward)
        self.last_button.setEnabled(forward)
        self._show_texts()
        self._restart_search()
        self._schedule_autosave()

    def _show_texts(self) -> None:
        tree = self.tree
        name = file_stem(self.file) if self.file else tr("analysis.untitled")
        self.name_label.setText(("● " if tree.changed else "") + name)
        self.name_label.setToolTip(name)
        headers = tree.game.headers
        (white, white_elo), (black, black_elo) = (player(headers, c) for c in chess.COLORS)
        white_name, black_name = self._shown_names(white, black)
        self.players_label.setText(
            tr(
                "analysis.players",
                white=self._side(white_name or "?", white_elo),
                black=self._side(black_name or "?", black_elo),
            )
        )
        self.players_label.setVisible(bool(white or black))
        start = tree.game.board()  # bridge: removed by card 09
        start.halfmove_clock, start.fullmove_number = 0, 1  # in the core's range; EPD has none
        line = moves_to_native(tree.moves(self.path))  # bridge: removed by card 09
        name_of_opening = opening_name(board_to_native(start), line)  # bridge: removed by card 09
        self.opening_label.setText(name_of_opening or "")
        self.opening_label.setVisible(name_of_opening is not None)
        self.undo_action.setEnabled(tree.can_undo)
        self.redo_action.setEnabled(tree.can_redo)
        self.arrow_action.setChecked(self._settings.current.analysis_best_arrow)

    def _shown_names(self, white: str, black: str) -> tuple[str, str]:
        """The two names as the screen shows them: in streamer mode a configured player's is
        masked and, in a game of theirs, the opponent's hidden (§13.3)."""
        settings = self._settings.current
        names = {p.username.casefold() for p in players_from_settings(settings)}
        mine = (white.casefold() in names, black.casefold() in names)
        if not any(mine):
            return white, black

        def shown(name: str, is_player: bool) -> str:
            if not name:
                return name
            if is_player:
                return shown_username(settings, name)
            return shown_opponent(settings, name)

        return shown(white, mine[0]), shown(black, mine[1])

    def _side(self, name: str, elo: str) -> str:
        return tr("analysis.side", name=name, elo=elo) if elo else name

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    # -- edits ------------------------------------------------------------------------------

    def _edited(self, path: NodePath) -> None:
        self._set_status("")
        self._show(path)

    @Slot(object)
    def _on_board_move(self, move: object) -> None:
        if not isinstance(move, chesscore.Move):
            return
        self._commit_comment()
        self._sounds.play(move_sound(self._native_board(self.path), move))
        self.path = self.tree.play(self.path, move_from_native(move))  # bridge: removed by card 09
        self._set_status("")
        self._refresh_node()  # the board shows the move already

    def _on_annotations_changed(self) -> None:
        annotations = self.board.annotations()
        shapes = [(f, t, c.value) for (f, t), c in annotations.arrows.items()]
        shapes += [(s, s, c.value) for s, c in annotations.highlights.items()]
        self.tree.set_shapes(self.path, shapes)
        self._show_texts()
        self._schedule_autosave()

    def _commit_comment(self) -> None:
        text = self.comment_edit.toPlainText()
        if text != comment_text(self.tree.node(self.path).comment):
            self.tree.set_comment(self.path, text)
            self._show_texts()
            self.move_text.show_tree(self.tree, self.path)
            self._schedule_autosave()

    def toggle_nag(self, nag: int) -> None:
        if self.path:
            self._commit_comment()
            self.tree.toggle_nag(self.path, nag)
            self._edited(self.path)

    def promote(self, path: NodePath) -> None:
        self._restructure(lambda: self.tree.promote(path))

    def make_main_line(self, path: NodePath) -> None:
        self._restructure(lambda: self.tree.make_main_line(path))

    def delete_from(self, path: NodePath) -> None:
        if path:
            self._restructure(lambda: self.tree.delete(path))

    def _restructure(self, edit: Callable[[], NodePath]) -> None:
        """Run `edit` and keep showing the same node, or the path `edit` returns if that node
        is gone (edits change the tree in place, so its nodes stay the same objects)."""
        self._commit_comment()
        shown = self.tree.node(self.path)
        fallback = edit()
        try:
            path = self.tree.path_of(shown)
        except ValueError:  # deleted
            path = fallback
        self._edited(path)

    def play_engine_line(self, line: int, count: int) -> None:
        """Play the shown position's engine line `line` up to its `count`th move."""
        native = self._native_board(self.path)  # bridge: removed by card 09
        result = self.known.get(position_key(native))
        if result is None or line >= len(result.lines):
            return
        self._commit_comment()
        try:
            path = self.tree.play_line(self.path, result.lines[line].moves[:count])
        except ValueError:
            return
        self._edited(path)

    def undo(self) -> None:
        self._commit_comment()
        path = self.tree.undo(self.path)
        if path is not None:
            self._edited(path)

    def redo(self) -> None:
        self._commit_comment()
        path = self.tree.redo(self.path)
        if path is not None:
            self._edited(path)

    def edit_info(self) -> None:
        self._commit_comment()
        headers = self.tree.game.headers
        current = {key: header_value(headers, key) for key in INFO_HEADERS}
        edited = self._dialogs.edit_info(current)
        if edited is not None:
            self.tree.set_headers(edited)
            self._edited(self.path)

    def _show_move_menu(self, path: NodePath, where: QPoint) -> None:
        menu = QMenu(self)
        entries = (
            (tr("analysis.promote"), lambda: self.promote(path), any(path)),
            (tr("analysis.make_main_line"), lambda: self.make_main_line(path), any(path)),
            (tr("analysis.delete_from_here"), lambda: self.delete_from(path), True),
            (tr("analysis.copy_line"), lambda: self.copy_line(path), True),
        )
        for text, slot, enabled in entries:
            action = menu.addAction(text)
            action.setEnabled(enabled)
            action.triggered.connect(slot)
        menu.popup(where)

    # -- files ------------------------------------------------------------------------------

    def ensure_restored(self) -> None:
        """Read the autosave back the first time it is needed in a run (§15.1)."""
        if self._restored:
            return
        self._restored = True
        found = read_autosave(self.folder)
        if found is None:
            return
        game, state = found
        file = state.file if state.file and (self.folder / state.file).is_file() else None
        self._load(game, state.node, state.orientation, file, changed=state.changed)

    def _load(
        self,
        game: chess.pgn.Game,
        node: NodePath,
        orientation: chess.Color,
        file: str | None,
        *,
        changed: bool = False,
        name: str = "",
    ) -> None:
        self.tree = AnalysisTree(game)
        self.tree.changed = changed
        self.file = file
        self.suggested_name = name or (file_stem(file) if file else "")
        self._orientation = orientation
        self.eval_bar.set_orientation(orientation)
        self.eval_bar.reset()
        self.comment_edit.blockSignals(True)
        self.comment_edit.clear()  # the old node's comment is not committed to the new tree
        self.comment_edit.blockSignals(False)
        self._set_status("")
        self._show(node)
        self._start_pass()

    def _confirm_replace(self) -> bool:
        """Before the analysis is replaced: ask about unsaved changes; whether to go on."""
        self.ensure_restored()
        self._commit_comment()
        if not self.tree.changed:
            return True
        answer = self._dialogs.ask_unsaved(self.name_label.toolTip())
        if answer is Unsaved.SAVE:
            return self.save()
        return answer is Unsaved.DISCARD

    def new_analysis(self) -> None:
        if self._confirm_replace():
            self._load(chess.pgn.Game(), (), chess.WHITE, None)

    def open_opened(self, opened: Opened) -> bool:
        """Show `opened` as a new, unbound analysis (§15.6); `False` if the user kept the
        current one."""
        if not self._confirm_replace():
            return False
        self._load(opened.game, opened.node, opened.orientation, None, name=opened.name)
        return True

    def open_file(self) -> None:
        path = self._dialogs.choose_pgn(self.folder)
        if path is None:
            return
        try:
            text = read_pgn_file(path)
            picked = self._pick_game(text)
        except PgnError as exc:
            self._dialogs.error(
                tr("analysis.open_failed_title"), tr("analysis.open_failed", error=exc)
            )
            return
        if picked is None or not self._confirm_replace():
            return
        loaded, count = picked
        file = path.name if count <= 1 and _same_folder(path.parent, self.folder) else None
        self._load(loaded.game, (), chess.WHITE, file, changed=loaded.dropped, name=path.stem)
        if loaded.dropped:
            self._set_status(tr("analysis.dropped"))

    def _pick_game(self, text: str) -> tuple[LoadedGame, int] | None:
        """The game of `text` (the user picks one of several) and the number of games;
        `None` if the user cancelled."""
        games = list_games(text)
        index = 0
        if len(games) > 1:
            labels = [
                tr(
                    "analysis.pick_item",
                    number=number,
                    white=game.white,
                    black=game.black,
                    event=game.event,
                    date=game.date,
                    result=game.result,
                )
                for number, game in enumerate(games, start=1)
            ]
            chosen = self._dialogs.pick_game(labels)
            if chosen is None:
                return None
            index = chosen
        return load_game(text, games[index].offset if games else 0), len(games)

    def save(self) -> bool:
        """Save to the bound file, else as a new one; whether it was saved."""
        self._commit_comment()
        if self.file is None:
            return self.save_as()
        return self._write(self.file)

    def save_as(self) -> bool:
        self._commit_comment()
        name = self._dialogs.ask_name(self.suggested_name or tr("analysis.untitled"))
        if name is None:
            return False
        try:
            target = file_name(name)
        except ValueError:
            self._dialogs.error(tr("analysis.save_failed_title"), tr("analysis.bad_name"))
            return False
        found = existing_file(self.folder, target)
        if found is not None:
            if found.name != self.file and not self._dialogs.confirm_replace(found.name):
                return False
            target = found.name
        return self._write(target)

    def _write(self, name: str) -> bool:
        try:
            save_pgn(self.folder / name, self.tree.pgn())
        except OSError as exc:
            self._dialogs.error(
                tr("analysis.save_failed_title"), tr("analysis.save_failed", error=exc)
            )
            return False
        self.file = name
        self.suggested_name = file_stem(name)
        self.tree.changed = False
        self._show_texts()
        self.autosave()
        return True

    def paste(self) -> None:
        """A FEN or a PGN from the clipboard as a new, unbound analysis (§15.1)."""
        text = QGuiApplication.clipboard().text()
        game = fen_game(text)
        dropped = False
        if game is None:
            if not looks_like_pgn(text):
                self._set_status(tr("analysis.paste_nothing"))
                return
            try:
                picked = self._pick_game(text)
            except PgnError as exc:
                self._set_status(tr("analysis.paste_failed", error=exc))
                return
            if picked is None:
                return
            game, dropped = picked[0].game, picked[0].dropped
        if not self._confirm_replace():
            return
        orientation = game.board().turn  # a pasted position from its mover's side
        self._load(game, (), orientation, None, changed=True)
        if dropped:
            self._set_status(tr("analysis.dropped"))

    def copy_pgn(self) -> None:
        self._commit_comment()
        QGuiApplication.clipboard().setText(self.tree.pgn())

    def copy_fen(self) -> None:
        QGuiApplication.clipboard().setText(self.tree.board(self.path).fen())

    def copy_line(self, path: NodePath) -> None:
        """The moves from the root to the end of `path`'s line, as PGN."""
        self._commit_comment()
        end = self.tree.line_end(path)
        game = line_game(self.tree.game.board(), self.tree.moves(end), self.tree.game.headers)
        QGuiApplication.clipboard().setText(str(game) + "\n")

    def flip(self) -> None:
        self._orientation = not self._orientation
        self.board.set_orientation(self._orientation)
        self.eval_bar.set_orientation(self._orientation)
        self._schedule_autosave()

    def _schedule_autosave(self) -> None:
        if self._restored:
            self._autosave_timer.start()

    def autosave(self) -> None:
        """Write the autosave now (§15.1)."""
        self._autosave_timer.stop()
        if not self._restored:
            return
        state = AutosaveState(self.file, self.tree.changed, self.path, self._orientation)
        try:
            write_autosave(self.folder, self.tree.pgn(), state)
        except OSError:
            _log.warning("could not write the analysis autosave", exc_info=True)

    # -- engine -----------------------------------------------------------------------------

    def _active(self) -> bool:
        """Shown, its window not minimised, and not shut down."""
        if self._shut_down:
            return False
        window = self._window
        minimised = window is not None and window.visibility() == QWindow.Visibility.Minimized
        return self.isVisible() and not minimised

    def toggle_engine(self) -> None:
        self._on_engine_toggled(not self._settings.current.analysis_engine)

    def _on_engine_toggled(self, on: bool) -> None:
        if on == self._settings.current.analysis_engine:
            return
        if on:
            self._engine_problem = None
        self._settings.update(analysis_engine=on)
        if on:
            self._start_pass()

    def _on_arrow_toggled(self) -> None:
        self._settings.update(analysis_best_arrow=not self._settings.current.analysis_best_arrow)

    def _restart_search(self) -> None:
        settings = self._settings.current
        board = self.tree.board(self.path)
        native = self._native_board(self.path)  # bridge: removed by card 09
        config = engine_config_from_settings(settings)
        engine = config.engine_path()
        wanted = (
            self._active()
            and settings.analysis_engine
            and engine is not None
            and terminal_eval(native) is None
        )
        if not wanted:
            self._search_key = None
            if self._live is not None:
                self._live.stop()
        else:
            assert engine is not None
            self._token += 1
            self._search_key = position_key(native)
            self._live_search().search(
                self._token, board, settings.analysis_lines, engine, config.thread_budget
            )
        self._show_engine()

    def _live_search(self) -> LiveSearch:
        if self._live is None:
            signals = self._signals

            def on_result(token: int, result: SearchResult) -> None:  # in the search's thread
                with contextlib.suppress(RuntimeError):  # the page is gone
                    signals.live.emit(token, result)

            def on_error(token: int, error: EngineError) -> None:
                with contextlib.suppress(RuntimeError):
                    signals.live_error.emit(token, error)

            self._live = LiveSearch(on_result, on_error, self._live_engine)
        return self._live

    @Slot(int, object)
    def _on_live_result(self, token: int, result: object) -> None:
        key = self._search_key
        if token != self._token or key is None or not isinstance(result, SearchResult):
            return
        if self.known.offer(key, result) and not self._engine_timer.isActive():
            self._engine_timer.start()

    @Slot(int, object)
    def _on_live_error(self, token: int, error: object) -> None:
        if token != self._token:
            return
        self._engine_problem = tr_key("analysis.engine.stopped")
        self._settings.update(analysis_engine=False)

    def _start_pass(self) -> None:
        self._stop_pass()
        settings = self._settings.current
        config = engine_config_from_settings(settings)
        engine = config.engine_path()
        if engine is None or not settings.analysis_engine:
            return
        if not self._active():
            self._pass_due = True
            return
        boards = quick_pass_boards(self.tree, self.known)
        signals = self._signals
        holder: list[QuickPass] = []

        def on_eval(key: str, value: PositionEval) -> None:  # in the pass's threads
            if holder:
                try:
                    signals.quick.emit(holder[0], key, value)
                except RuntimeError:
                    holder[0].cancel()

        threads = max(1, config.thread_budget // 2)
        quick = QuickPass(boards, engine, threads, config.workers, self._pool, on_eval, _ignore)
        holder.append(quick)
        self._pass = quick
        quick.start()

    def _stop_pass(self) -> None:
        self._pass_due = False
        quick, self._pass = self._pass, None
        if quick is not None:
            quick.cancel()

    def _pause_pass(self) -> None:
        """The page is hidden or minimised: a pass under way stops after its current searches
        and starts again when the page is active, with what is still unknown (§15.4)."""
        quick = self._pass
        if quick is not None and not quick.done:
            self._stop_pass()
            self._pass_due = True

    @Slot(object, str, object)
    def _on_quick_result(self, _quick: object, key: str, value: object) -> None:
        """Kept from any pass, also one paused or replaced meanwhile: a result belongs to its
        position, not to the pass (a resumed pass then skips it)."""
        if not isinstance(value, PositionEval):
            return
        native = self._native_board(self.path)  # bridge: removed by card 09
        shown = key == position_key(native)
        kept = self.known.offer(key, SearchResult.of(value, QUICK_DEPTH))
        if kept and shown and not self._engine_timer.isActive():
            self._engine_timer.start()

    def _show_engine(self) -> None:
        """The engine box, the bar and the best-move arrow for the shown position."""
        settings = self._settings.current
        board = self.tree.board(self.path)
        native = self._native_board(self.path)  # bridge: removed by card 09
        result = self.known.get(position_key(native))
        terminal = terminal_eval(native)
        value = terminal or (PositionEval(result.best.white_cp) if result is not None else None)
        if value is not None and value != self.eval_bar.value:
            self.eval_bar.set_value(value)
        box = self.engine_box
        box.set_engine_on(settings.analysis_engine)
        box.set_lines(settings.analysis_lines)
        over = _over(board)
        no_engine = engine_config_from_settings(settings).engine_path() is None
        if over is not None:
            box.show_message(tr(over))
        elif self._engine_problem is not None:
            box.show_message(tr(self._engine_problem))
        elif no_engine:
            box.show_message(tr("analysis.engine.no_engine"))
        elif not settings.analysis_engine:
            box.show_message("")
        else:
            box.show_result(board, result, self._live.engine_name if self._live else "")
        arrows = []
        if (
            settings.analysis_engine
            and settings.analysis_best_arrow
            and result is not None
            and result.best.moves
            and over is None
        ):
            move = result.best.moves[0]
            arrows.append((move.from_square, move.to_square, AnnotationColor.BLUE))
        self.board.set_fixed_arrows(arrows)

    # -- settings, language, life -----------------------------------------------------------

    def apply_settings(self, settings: Settings) -> None:
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_show_legal_moves(settings.show_legal_moves)
        self.board.set_highlight_last_move(settings.highlight_last_move)
        config = (
            engine_config_from_settings(settings),
            settings.analysis_engine,
            settings.analysis_lines,
        )
        if config != self._engine_config:
            self._engine_config = config
            self._restart_search()
        else:
            self._show_engine()
        self._show_texts()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.board.set_theme(board_theme(self._settings.current, piece_sets))

    def retranslate(self) -> None:
        self._texts.apply()
        self.engine_box.retranslate()
        self._show_texts()
        self._show_engine()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.ensure_restored()
        window = self.window().windowHandle()
        if window is not None and window is not self._window:
            self._window = window
            window.visibilityChanged.connect(self._on_visibility)
        if self._pass_due:
            self._start_pass()
        self._restart_search()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._commit_comment()
        self._pause_pass()
        self._restart_search()  # stops it
        self.autosave()

    @Slot(object)
    def _on_visibility(self, _visibility: object) -> None:
        if not self._active():
            self._pause_pass()
        elif self._pass_due:
            self._start_pass()
        self._restart_search()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "move_text"):
            self.move_text.show_tree(self.tree, self.path)

    def shutdown(self, timeout_s: float = 5.0) -> None:
        """Save the autosave, stop the searches and the engines (closing the window)."""
        self._shut_down = True
        if self._restored:
            self._commit_comment()
            self.autosave()
        quick = self._pass
        self._stop_pass()
        if quick is not None:
            quick.wait(timeout_s)
        if self._live is not None:
            self._live.close(timeout_s)
            self._live = None
        self._pool.close()


def _ignore(_error: EngineError) -> None:
    """The quick pass's failures: the live search reports the engine's problems."""


def _same_folder(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False
