"""Which endgame position comes next. See SPEC.md §12.11.

Featured positions the user has not completed come first, in file order (each once per run of
the app, so a position that is failed does not come back at once). After them the positions
come from a shuffle bag per (type, role), in memory: every position once, in random order,
then a reshuffle. A featured position that is still pending is kept out of the bag; once it is
completed it is an ordinary position. Which featured positions are completed is asked of
`is_done` (the endgame statistics remember them, §12.12); recording a completion is not the
selector's business. Each position is shown with a random horizontal flip and
colour swap (SPEC §12.1).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

from chess_puzzle_trainer.endgames.codec import EndgameFile, EndgamePosition, Role
from chess_puzzle_trainer.endgames.pick import PickedPosition, transform


@dataclass(frozen=True, slots=True)
class Choice:
    """The next position: the transformed one to play, and where it came from."""

    type_id: str
    index: int
    """Index in the endgame file."""
    stored: EndgamePosition
    picked: PickedPosition
    fingerprint: str
    """FEN of the stored board: how the statistics remember a featured position."""

    @property
    def featured(self) -> bool:
        return self.stored.featured

    @property
    def role(self) -> Role:
        return self.stored.role


class PositionSelector:
    def __init__(
        self, is_done: Callable[[str, Role, str], bool], rng: random.Random | None = None
    ) -> None:
        """`is_done(type_id, role, fingerprint)`: has the user completed that featured position?"""
        self._is_done = is_done
        self._rng = rng or random.Random()
        self._offered: dict[tuple[str, Role], set[int]] = {}
        self._bags: dict[tuple[str, Role], list[int]] = {}
        self._last: dict[tuple[str, Role], int] = {}

    def next(self, endgame: EndgameFile, role: Role) -> Choice:
        """The next position of `endgame` for the user's `role`; no difficulty choice exists."""
        key = (endgame.template_id, role)
        indexes = [i for i, p in enumerate(endgame.positions) if p.role is role]
        if not indexes:
            raise LookupError(f"{endgame.template_id} has no position for {role.name.lower()}")
        offered = self._offered.setdefault(key, set())
        for i in indexes:
            stored = endgame.positions[i]
            if stored.featured and i not in offered and not self._done(key, stored):
                offered.add(i)
                return self._choice(endgame, i)
        bag = self._bags.setdefault(key, [])
        if not bag:
            bag.extend(self._fresh_bag(endgame, key, indexes))
        index = bag.pop()
        self._last[key] = index
        return self._choice(endgame, index)

    def _done(self, key: tuple[str, Role], stored: EndgamePosition) -> bool:
        return self._is_done(key[0], key[1], stored.board.fen())

    def _fresh_bag(
        self, endgame: EndgameFile, key: tuple[str, Role], indexes: list[int]
    ) -> list[int]:
        """The bag, as a stack (popped from the end): pending featured positions stay out; the
        position shown last is not the first of a new bag."""
        pool = [
            i
            for i in indexes
            if not (endgame.positions[i].featured and not self._done(key, endgame.positions[i]))
        ] or indexes
        self._rng.shuffle(pool)
        last = self._last.get(key)
        if len(pool) > 1 and pool[-1] == last:
            pool[0], pool[-1] = pool[-1], pool[0]
        return pool

    def _choice(self, endgame: EndgameFile, index: int) -> Choice:
        stored = endgame.positions[index]
        flip, swap = self._rng.random() < 0.5, self._rng.random() < 0.5
        return Choice(
            endgame.template_id,
            index,
            stored,
            transform(stored, flip=flip, swap=swap),
            stored.board.fen(),
        )
