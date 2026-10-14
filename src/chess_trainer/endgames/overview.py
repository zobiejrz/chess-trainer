"""What the endgame page shows: the types by band, their roles and scores. See SPEC.md §12.13.

Qt-free. `load_catalog` reads the bundled index and every position file once, which also checks
that the bundled content is intact (each file is checksummed and its structure checked, §12.9;
the positions themselves are decoded only when they are played); the page asks the user to
reinstall when it is not. Scores come from the statistics (§12.12): a type's score is the mean of
the learned scores of its practiced roles, a band's average the mean over its practiced types.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import fmean

import chess

from chess_trainer.endgames.codec import EndgameFileError, Role
from chess_trainer.endgames.library import BANDS, EndgameEntry, load_endgame_roles, load_index
from chess_trainer.endgames.scoring import EndgameAggregate

type Scores = Mapping[tuple[str, Role], float]
"""Learned score per (type id, role) that has been practiced."""


@dataclass(frozen=True, slots=True)
class EndgameType:
    """One card of the page: an index entry and the roles its file holds positions for."""

    entry: EndgameEntry
    roles: tuple[Role, ...]
    """In `Role` order; never empty."""

    @property
    def id(self) -> str:
        return self.entry.id

    @property
    def board(self) -> chess.Board:
        """The representative position (a fresh board)."""
        return chess.Board(self.entry.representative_fen)

    def score(self, scores: Scores) -> float | None:
        """Mean learned score of the practiced roles; `None` if none is practiced."""
        found = [scores[self.id, role] for role in self.roles if (self.id, role) in scores]
        return fmean(found) if found else None


@dataclass(frozen=True, slots=True)
class Band:
    band: str
    """One of `BANDS`."""
    types: tuple[EndgameType, ...]

    def average(self, scores: Scores) -> float | None:
        """Mean score over the practiced types; `None` if none is practiced."""
        found = [s for t in self.types if (s := t.score(scores)) is not None]
        return fmean(found) if found else None


def endgame_type(entry: EndgameEntry, held: Collection[Role]) -> EndgameType:
    """The card of `entry`, whose file holds positions for the roles `held`."""
    roles = tuple(role for role in Role if role in held)
    if not roles:
        raise EndgameFileError(f"{entry.file} holds no position")
    try:
        chess.Board(entry.representative_fen)
    except ValueError as exc:
        raise EndgameFileError(f"bad representative position of {entry.id}: {exc}") from None
    return EndgameType(entry, roles)


def load_catalog(
    index: Callable[[], Sequence[EndgameEntry]] = load_index,
    roles: Callable[[EndgameEntry], Collection[Role]] = load_endgame_roles,
) -> tuple[EndgameType, ...]:
    """Every endgame type of the index, in its order; `roles` reads the roles a file holds.
    Any unreadable or inconsistent file raises `EndgameFileError` (a missing one too)."""
    try:
        return tuple(endgame_type(entry, roles(entry)) for entry in index())
    except OSError as exc:
        raise EndgameFileError(f"cannot read the endgame files: {exc}") from None


def bands(types: Iterable[EndgameType]) -> tuple[Band, ...]:
    """The types grouped by band, easiest band first; empty bands are left out. Within a band
    the index order is kept."""
    types = tuple(types)
    unknown = {t.entry.band for t in types} - set(BANDS)
    if unknown:
        raise EndgameFileError(f"unknown rating band {sorted(unknown)[0]!r}")
    grouped = (Band(b, tuple(t for t in types if t.entry.band == b)) for b in BANDS)
    return tuple(band for band in grouped if band.types)


def learned_scores(aggregates: Iterable[EndgameAggregate]) -> dict[tuple[str, Role], float]:
    """The learned score of every (type, role) with at least one attempt."""
    return {(a.type_id, a.role): a.learned for a in aggregates if a.attempts > 0}
