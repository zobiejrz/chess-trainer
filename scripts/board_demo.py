"""Standalone demo of the chess board widget (SPEC.md §7, §8).

    .venv/bin/python scripts/board_demo.py [--pieces DIR] [--animation-ms MS]

Free play: move either side; play a random move, show (and take back) a wrong move, undo.
Puzzles: solve puzzles from the bundled default set with the SPEC §7 flow: animated setup move,
exact-line checking, wrong moves shown then taken back, animated opponent replies. This is a
throwaway controller for trying the widget, not the app's solving state machine.
"""

from __future__ import annotations

import argparse
import dataclasses
import random
import sys
from collections.abc import Callable
from enum import Enum, auto
from pathlib import Path

import chess
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from chess_trainer._chess_bridge import board_from_native, move_from_native, move_to_native
from chess_trainer.pieceset import PieceSetScan, scan_piece_sets
from chess_trainer.setfile import PuzzleSet, loads
from chess_trainer.storage.library import read_bundled_default
from chess_trainer.ui.board import ChessBoardWidget, SquareMark
from chess_trainer.ui.theme import BoardTheme

BOARD_COLOURS = {
    "Brown": ("#f0d9b5", "#b58863"),
    "Blue": ("#dee3e6", "#8ca2ad"),
    "Green": ("#ffffdd", "#86a666"),
    "Grey": ("#e0e0e0", "#a0a0a0"),
}
SETUP_DELAY_MS = 500
REPLY_DELAY_MS = 300
WRONG_DISPLAY_MS = 600


class Phase(Enum):
    FREE = auto()
    SETUP = auto()
    """The setup move is animating; input is off."""
    USER = auto()
    WAIT = auto()
    """Between the user's correct move and the opponent's reply."""
    REPLY = auto()
    DONE = auto()


class Demo(QMainWindow):
    def __init__(self, piece_sets: PieceSetScan, puzzles: PuzzleSet, animation_ms: int) -> None:
        super().__init__()
        self.setWindowTitle("Board widget demo")
        self._piece_sets = piece_sets
        self._puzzles = puzzles
        self._phase = Phase.FREE
        self._ply = 0
        self._generation = 0  # invalidates delayed callbacks when the position is replaced

        self.board = ChessBoardWidget(BoardTheme(piece_sets.resolve(None)))
        self.board.set_animation_ms(animation_ms)
        self.board.move_made.connect(self._on_move)
        self.board.animation_finished.connect(self._on_animation_finished)

        self.status = QLabel("Free play")
        font = self.status.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self.status.setFont(font)
        self.info = QLabel()
        self.info.setWordWrap(True)

        panel = QVBoxLayout()
        panel.addWidget(self.status)
        panel.addWidget(self.info)
        panel.addWidget(self._puzzle_box())
        panel.addWidget(self._free_play_box())
        panel.addWidget(self._board_box(animation_ms))
        panel.addStretch()

        root = QHBoxLayout()
        root.addWidget(self.board, 1)
        side = QWidget()
        side.setLayout(panel)
        side.setFixedWidth(300)
        root.addWidget(side)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)
        self.resize(1000, 700)

    # -- Panel -----------------------------------------------------------------------------

    def _button(self, text: str, slot: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(slot)
        return button

    def _puzzle_box(self) -> QGroupBox:
        self.puzzle_number = QSpinBox()
        self.puzzle_number.setRange(1, len(self._puzzles.puzzles))
        row = QHBoxLayout()
        row.addWidget(self._button("◀", lambda: self._step_puzzle(-1)))
        row.addWidget(self.puzzle_number, 1)
        row.addWidget(self._button("▶", lambda: self._step_puzzle(1)))
        row.addWidget(self._button("Load", self._load_puzzle))
        box = QGroupBox(f"Puzzles — {self._puzzles.name}")
        box.setLayout(row)
        return box

    def _free_play_box(self) -> QGroupBox:
        layout = QVBoxLayout()
        layout.addWidget(self._button("New game", self._new_game))
        layout.addWidget(self._button("Play a random move", self._random_move))
        layout.addWidget(self._button("Show a wrong move", self._wrong_move))
        layout.addWidget(self._button("Undo", self._undo))
        box = QGroupBox("Free play")
        box.setLayout(layout)
        return box

    def _board_box(self, animation_ms: int) -> QGroupBox:
        form = QFormLayout()
        form.addRow(self._button("Flip board", self.board.flip))

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 1000)
        slider.setValue(animation_ms)
        label = QLabel(f"{animation_ms} ms")

        def set_duration(value: int) -> None:
            self.board.set_animation_ms(value)
            label.setText(f"{value} ms")

        slider.valueChanged.connect(set_duration)
        duration = QHBoxLayout()
        duration.addWidget(slider, 1)
        duration.addWidget(label)
        form.addRow("Animation", duration)

        colours = QComboBox()
        colours.addItems(list(BOARD_COLOURS))
        colours.currentTextChanged.connect(self._set_colours)
        form.addRow("Colours", colours)

        pieces = QComboBox()
        for piece_set in self._piece_sets.sets.values():
            pieces.addItem(piece_set.name, piece_set.id)
        pieces.currentIndexChanged.connect(
            lambda index: self._set_pieces(str(pieces.itemData(index)))
        )
        form.addRow("Pieces", pieces)

        for text, setter in (
            ("Coordinates", self.board.set_show_coordinates),
            ("Legal-move dots", self.board.set_show_legal_moves),
            ("Last-move highlight", self.board.set_highlight_last_move),
        ):
            check = QCheckBox(text)
            check.setChecked(True)
            check.toggled.connect(setter)
            form.addRow(check)

        box = QGroupBox("Board")
        box.setLayout(form)
        return box

    def _set_colours(self, name: str) -> None:
        light, dark = BOARD_COLOURS[name]
        self.board.set_theme(dataclasses.replace(self.board.theme(), light=light, dark=dark))

    def _set_pieces(self, piece_set_id: str) -> None:
        piece_set = self._piece_sets.resolve(piece_set_id)
        self.board.set_theme(dataclasses.replace(self.board.theme(), piece_set=piece_set))
        self.info.setText(
            f"Pieces: {piece_set.name} by {piece_set.author or 'unknown'} ({piece_set.license})"
        )

    # -- Free play -------------------------------------------------------------------------

    def _reset(self, phase: Phase, status: str) -> None:
        self._generation += 1
        self._phase = phase
        self.status.setText(status)

    def _later(self, milliseconds: int, action: Callable[[], None]) -> None:
        generation = self._generation

        def fire() -> None:
            if generation == self._generation:
                action()

        QTimer.singleShot(milliseconds, fire)

    def _new_game(self) -> None:
        self._reset(Phase.FREE, "Free play")
        self.info.clear()
        self.board.set_board(chess.Board())
        self.board.set_interactive(True)

    def _random_move(self) -> None:
        if self._phase is not Phase.FREE:
            self._new_game()
        moves = list(self.board.board().legal_moves)
        if moves:
            self.board.play_move(random.choice(moves))

    def _wrong_move(self) -> None:
        if self._phase is not Phase.FREE:
            self._new_game()
        moves = list(self.board.board().legal_moves)
        if moves:
            self.board.play_move(random.choice(moves))
            self.board.reject_move(WRONG_DISPLAY_MS)

    def _undo(self) -> None:
        if self._phase is Phase.FREE and self.board.board().move_stack:
            self.board.undo_move()

    # -- Puzzles ---------------------------------------------------------------------------

    def _step_puzzle(self, delta: int) -> None:
        self.puzzle_number.setValue(self.puzzle_number.value() + delta)
        self._load_puzzle()

    def _load_puzzle(self) -> None:
        index = self.puzzle_number.value() - 1
        puzzle = self._puzzles.puzzles[index]
        section, number = self._puzzles.section_of(index)
        self._reset(Phase.SETUP, "Watch the setup move…")
        side = "White" if puzzle.user_side == chess.WHITE else "Black"
        self.info.setText(f"Puzzle {index + 1} · {section.label} #{number + 1} · {side} to play")
        self._ply = 0
        self.board.set_interactive(False)
        position = board_from_native(puzzle.position)  # bridge: removed by card 07a
        setup = move_from_native(puzzle.setup_move)  # bridge: removed by card 07a
        self.board.set_board(position, orientation=puzzle.user_side)
        self._later(SETUP_DELAY_MS, lambda: self.board.play_move(setup))

    def _on_animation_finished(self) -> None:
        if self._phase in (Phase.SETUP, Phase.REPLY):
            self._phase = Phase.USER
            self.status.setText("Your move")
            self.board.set_interactive(True)

    def _on_move(self, move: chess.Move) -> None:
        if self._phase is not Phase.USER:
            return
        solution = self._puzzles.puzzles[self.puzzle_number.value() - 1].solution
        if move_to_native(move) != solution[self._ply]:  # bridge: removed by card 07a
            self.status.setText("Wrong — try again")
            self.board.reject_move(WRONG_DISPLAY_MS)
            return
        self._ply += 1
        self.board.clear_marks()
        self.board.set_mark(move.to_square, SquareMark.CORRECT)
        self.board.set_interactive(False)
        if self._ply == len(solution):
            self._phase = Phase.DONE
            self.status.setText("Solved ✓")
            return
        self._phase = Phase.WAIT
        self.status.setText("Correct")
        reply = move_from_native(solution[self._ply])  # bridge: removed by card 07a

        def play_reply() -> None:
            self._phase = Phase.REPLY
            self._ply += 1
            self.board.clear_marks()
            self.board.play_move(reply)

        self._later(REPLY_DELAY_MS, play_reply)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--pieces", type=Path, help="folder of user piece sets (SPEC §9.2)")
    parser.add_argument("--animation-ms", type=int, default=200, metavar="MS")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    piece_sets = scan_piece_sets(args.pieces)
    for problem in piece_sets.problems:
        print(f"skipped piece set {problem.name}: {problem.message}", file=sys.stderr)
    demo = Demo(piece_sets, loads(read_bundled_default()), args.animation_ms)
    demo.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
