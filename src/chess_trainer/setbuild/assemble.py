"""Group converted puzzles into tiers and sections. See SPEC.md §10.3."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from chess_trainer.setbuild.source import SourcePuzzle
from chess_trainer.setfile import PuzzleSet, Section


@dataclass(frozen=True, slots=True)
class RatingTier:
    label: str
    below: int | None
    """Exclusive upper rating bound; `None` for the last, unbounded tier."""


def parse_rating_tiers(spec: str) -> list[RatingTier]:
    """Parse ``"Easy:1500,Intermediate:2000,Advanced"`` (bounds exclusive, ascending)."""
    tiers: list[RatingTier] = []
    parts = [part.strip() for part in spec.split(",")]
    for i, part in enumerate(parts):
        label, sep, bound = part.rpartition(":") if ":" in part else (part, "", "")
        label = label.strip()
        if not label:
            raise ValueError(f"empty tier label in {spec!r}")
        last = i == len(parts) - 1
        if last != (not sep):
            raise ValueError(f"every tier but the last needs a ':bound' in {spec!r}")
        below = int(bound) if sep else None
        if below is not None and tiers and tiers[-1].below is not None and below <= tiers[-1].below:
            raise ValueError(f"tier bounds must increase in {spec!r}")
        tiers.append(RatingTier(label, below))
    return tiers


def rating_tier_index(tiers: Sequence[RatingTier], item: SourcePuzzle) -> int:
    rating = item.puzzle.rating
    if rating is None:
        raise ValueError(f"{item.ref}: no rating, cannot assign a rating tier")
    for index, tier in enumerate(tiers):
        if tier.below is None or rating < tier.below:
            return index
    raise AssertionError("last tier is unbounded")


def assemble_set(
    items: Sequence[SourcePuzzle],
    *,
    set_id: uuid.UUID,
    name: str,
    tiers: Sequence[str],
    tier_of: Callable[[SourcePuzzle], int] | None = None,
    section_size: int | None = None,
    metadata: Mapping[str, str] | None = None,
) -> PuzzleSet:
    """Build a set from `items`, keeping input order within each tier.

    Puzzles are stably grouped by `tier_of` (default: all in tier 0) in `tiers` order; empty
    tiers are dropped. Within a tier, sections are chunks of `section_size` labelled
    "<tier> <n>", or else runs of equal `group`, labelled by group when the input has several
    groups and by tier otherwise.
    """
    buckets: list[list[SourcePuzzle]] = [[] for _ in tiers]
    for item in items:
        buckets[tier_of(item) if tier_of else 0].append(item)
    several_groups = len({item.group for item in items}) > 1

    used_tiers: list[str] = []
    sections: list[Section] = []
    ordered: list[SourcePuzzle] = []
    for label, bucket in zip(tiers, buckets, strict=True):
        if not bucket:
            continue
        tier_index = len(used_tiers)
        used_tiers.append(label)
        ordered += bucket
        if section_size:
            for n, start in enumerate(range(0, len(bucket), section_size), start=1):
                count = min(section_size, len(bucket) - start)
                sections.append(Section(f"{label} {n}", tier_index, count))
            continue
        run_start = 0
        for i in range(1, len(bucket) + 1):
            if i == len(bucket) or bucket[i].group != bucket[run_start].group:
                run_label = bucket[run_start].group if several_groups else label
                sections.append(Section(run_label, tier_index, i - run_start))
                run_start = i

    return PuzzleSet(
        set_id=set_id,
        name=name,
        tiers=tuple(used_tiers),
        sections=tuple(sections),
        puzzles=tuple(item.puzzle for item in ordered),
        metadata=dict(metadata or {}),
    )
