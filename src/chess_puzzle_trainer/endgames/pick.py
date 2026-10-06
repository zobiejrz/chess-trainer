"""Random variety for stored endgame positions. See SPEC.md §12.1 (4) and §12.9."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

import chess

from chess_puzzle_trainer.endgames.codec import EndgameFile, EndgamePosition, Goal, Role


@dataclass(frozen=True, slots=True)
class PickedPosition:
    """A stored position after the random symmetries; the user plays `user_color`.

    The board is shown from the user's side, so `user_color` is also its orientation.
    """

    board: chess.Board
    role: Role
    user_color: chess.Color
    theme: str
    goal: Goal
    optimal_length: int
    budget: int | None
    featured: bool
    hint_key: str | None
    flipped: bool
    swapped: bool


def transform(position: EndgamePosition, *, flip: bool, swap: bool) -> PickedPosition:
    """Mirror the files (`flip`) and/or swap the colours (`swap`) of a stored position.

    Both are exact symmetries without castling rights, so the game-theoretic result for the
    user is unchanged. A swap turns the board over (python-chess `mirror`), so the user,
    White in the stored position of an attack, becomes Black.
    """
    board = position.board.copy(stack=False)
    if flip:
        board = board.transform(chess.flip_horizontal)
    user_color = position.role.user_color
    if swap:
        board = board.mirror()
        user_color = not user_color
    return PickedPosition(
        board=board,
        role=position.role,
        user_color=user_color,
        theme=position.theme,
        goal=position.goal.swapped() if swap else position.goal,
        optimal_length=position.optimal_length,
        budget=position.budget,
        featured=position.featured,
        hint_key=position.hint_key,
        flipped=flip,
        swapped=swap,
    )


def pick(
    source: EndgameFile | Sequence[EndgamePosition],
    rng: random.Random,
    role: Role | None = None,
) -> PickedPosition:
    """A random position (of `role`, if given) with a random flip and/or colour swap."""
    positions = source.positions if isinstance(source, EndgameFile) else source
    candidates = [p for p in positions if role is None or p.role is role]
    if not candidates:
        raise LookupError("no endgame position to pick" if role is None else f"none for {role}")
    chosen = rng.choice(candidates)
    flip = rng.random() < 0.5
    swap = rng.random() < 0.5
    return transform(chosen, flip=flip, swap=swap)
