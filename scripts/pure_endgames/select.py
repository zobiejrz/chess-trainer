"""Deterministic, varied selection of each card's positions (SPEC §12.17).

Candidates are ranked by a seeded SHA-256 of the card and EPD, never by input order, and taken
round-robin over the card's buckets (DTZ bands, pawn ranks), one position per source (puzzle or
game) while that is possible. Mate-in-1 positions come last, only when the others run out.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable, Mapping

from pure_endgames.cards import Candidate

SEED = "pure-endgames-1"
QUOTA = 12
TOPUP_FACTOR = 3
"""The game scan for a short card stops once it has this many times the missing positions,
each from another game, to choose from."""


def rank_key(candidate: Candidate) -> bytes:
    return hashlib.sha256(f"{SEED}\0{candidate.card}\0{candidate.epd}".encode()).digest()


def _round_robin(
    candidates: list[Candidate], quota: int, picks: list[Candidate], unique_sources: bool
) -> None:
    buckets: dict[int, list[Candidate]] = {}
    for candidate in sorted(candidates, key=rank_key):
        buckets.setdefault(candidate.bucket, []).append(candidate)
    order = sorted(buckets)
    taken = {c.epd for c in picks}
    sources = {c.source for c in picks}
    progress = True
    while progress and len(picks) < quota:
        progress = False
        for b in order:
            if len(picks) == quota:
                break
            for candidate in buckets[b]:
                if candidate.epd in taken or (unique_sources and candidate.source in sources):
                    continue
                picks.append(candidate)
                taken.add(candidate.epd)
                sources.add(candidate.source)
                progress = True
                break


def select(
    candidates: Iterable[Candidate], quota: int = QUOTA, exclude: Collection[str] = ()
) -> list[Candidate]:
    """Up to `quota` of one card's candidates, none with an EPD in `exclude`."""
    pool = [c for c in candidates if c.epd not in exclude]
    picks: list[Candidate] = []
    for mates in (False, True):
        group = [c for c in pool if c.mate_in_one == mates]
        _round_robin(group, quota, picks, unique_sources=True)
        _round_robin(group, quota, picks, unique_sources=False)
    return picks


def shortfall(found: Mapping[str, Mapping[str, Candidate]], cards: Iterable[str]) -> dict[str, int]:
    """Per card, how many positions a selection from `found` would miss (0: none)."""
    return {card: max(0, QUOTA - len(select(found.get(card, {}).values()))) for card in cards}


def enough_for_topup(
    game_found: Mapping[str, Mapping[str, Candidate]], need: Mapping[str, int]
) -> bool:
    """Whether the game scan has enough choice for every short card (`need`: missing counts)."""
    for card, missing in need.items():
        sources = {c.source for c in game_found.get(card, {}).values() if not c.mate_in_one}
        if len(sources) < TOPUP_FACTOR * missing:
            return False
    return True


def ordered(picks: Iterable[Candidate]) -> list[Candidate]:
    """A card's positions in file order: by bucket, then DTZ, then rank (easier ones first)."""
    return sorted(picks, key=lambda c: (c.bucket, c.dtz, rank_key(c)))
