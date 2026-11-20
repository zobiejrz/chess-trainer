"""The analysis board's engine box. See SPEC.md §15.4.

A toggle, the engine's name and depth, the number of lines, then one row per line: its score
(White-relative, as the evaluation bar) and the line in SAN, cut to one row (whole in its
tooltip). Clicking a move of a line asks to play the line up to it.
"""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QSpinBox, QVBoxLayout, QWidget

from chess_trainer import chesscore
from chess_trainer.analysis.engine import MAX_LINES, SearchResult
from chess_trainer.i18n import tr
from chess_trainer.ui.i18n import Texts
from chess_trainer.ui.player_eval.eval_widgets import format_eval
from chess_trainer.ui.widgets import Toggle

LINE_FORMAT = "<b>{score}</b>&nbsp;&nbsp;{moves}"
SHOWN_MOVES = 16
"""Moves of a line put in its row (the row is cut at the panel's edge anyway)."""


def san_line(board: chesscore.Board, moves: tuple[chesscore.Move, ...]) -> list[str]:
    """`moves` from `board` as numbered SAN (`12. Nf3`, `12… Nc6` first, then `Nc6`); stops at
    a move that is not legal."""
    work = board.copy()
    texts: list[str] = []
    for move in moves:
        if not work.is_legal(move):
            break
        san = work.san(move)
        if work.turn == chesscore.WHITE:
            texts.append(f"{work.fullmove_number}. {san}")
        else:
            texts.append(f"{work.fullmove_number}… {san}" if not texts else san)
        work.push(move)
    return texts


class EngineBox(QWidget):
    toggled = Signal(bool)
    lines_changed = Signal(int)
    move_chosen = Signal(int, int)
    """A line's index and how many of its moves to play."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._texts = Texts()
        self.toggle = Toggle()
        self._texts.bind(self.toggle.setText, "analysis.engine.toggle")
        self._texts.bind(self.toggle.setToolTip, "analysis.engine.toggle_tip")
        self.toggle.toggled.connect(self.toggled)
        self.info_label = QLabel()
        self.info_label.setObjectName("muted")
        self.info_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lines_box = QSpinBox()
        self.lines_box.setRange(1, MAX_LINES)
        self._texts.bind(self.lines_box.setToolTip, "analysis.engine.lines_tip")
        self.lines_box.valueChanged.connect(self.lines_changed)
        self.message_label = QLabel()
        self.message_label.setObjectName("muted")
        self.message_label.setWordWrap(True)
        self.line_labels: list[QLabel] = []
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.toggle)
        header.addWidget(self.info_label, 1)
        header.addWidget(self.lines_box)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(header)
        layout.addWidget(self.message_label)
        for index in range(MAX_LINES):
            label = QLabel()
            label.setObjectName("engineLine")
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.linkActivated.connect(
                lambda href, line=index: self.move_chosen.emit(line, int(href[2:]))
            )
            label.hide()
            layout.addWidget(label)
            self.line_labels.append(label)
        self.message_label.hide()

    def set_engine_on(self, on: bool) -> None:
        """Show the toggle `on` (its `toggled` repeats it; the page ignores a no-change)."""
        self.toggle.setChecked(on)

    def set_lines(self, lines: int) -> None:
        self.lines_box.blockSignals(True)
        self.lines_box.setValue(lines)
        self.lines_box.blockSignals(False)

    def show_message(self, text: str) -> None:
        """`text` in place of the lines (empty: nothing)."""
        self.message_label.setText(text)
        self.message_label.setVisible(bool(text))
        for label in self.line_labels:
            label.hide()

    def show_result(self, board: chesscore.Board, result: SearchResult | None, engine: str) -> None:
        """The lines of `result` for `board` (`None`: none yet); `engine` names the engine."""
        self.message_label.hide()
        lines = result.lines if result is not None else ()
        depth = tr("analysis.engine.depth", depth=result.depth) if result is not None else ""
        self.info_label.setText(" · ".join(part for part in (engine, depth) if part))
        for index, label in enumerate(self.line_labels):
            if index >= len(lines):
                label.hide()
                continue
            line = lines[index]
            sans = san_line(board, line.moves)
            score = html.escape(format_eval(line.white_cp))
            links = " ".join(
                f'<a href="m:{count}" style="text-decoration:none">{html.escape(san)}</a>'
                for count, san in enumerate(sans[:SHOWN_MOVES], start=1)
            )
            label.setText(LINE_FORMAT.format(score=score, moves=links))
            label.setToolTip(" ".join(sans))
            label.show()

    def retranslate(self) -> None:
        self._texts.apply()
