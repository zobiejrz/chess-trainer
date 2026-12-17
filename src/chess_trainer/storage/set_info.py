"""What a set's About dialog shows: its metadata and its technical details, and for a puzzle set
its mistakes. See SPEC.md §8 and §14.10.

Shared by puzzle sets and openings (an opening is a set, §14.1). Everything is read from the
loaded `SetEntry`, the file on disk and `known_sets`; a user file is untrusted, so a failure to
stat it is a missing value (`None`), never an exception. A puzzle set's mistakes (how many
puzzles are to correct, §5.4 *Mistakes*, and what clears them) are the caller's.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from chess_trainer.setfile import lines_digest
from chess_trainer.setfile.codec import VERSION_MAJOR
from chess_trainer.storage.library import SetEntry

_log = logging.getLogger(__name__)

DEFINED_KEYS = ("description", "source", "author", "license", "created")
"""The defined metadata keys (§3.3) the General section shows, in its order ("—" if missing)."""
HIDDEN_KEYS = frozenset({"opening.side", "opening.fen", "themes"})
"""Metadata keys shown elsewhere or derived, so not repeated as custom keys."""


@dataclass(frozen=True, slots=True)
class SectionInfo:
    label: str
    tier: str
    """The section's tier label."""
    count: int
    """Its puzzles (an opening's lines)."""


@dataclass(frozen=True, slots=True)
class GeneralInfo:
    """The set's name, its defined metadata, its sections and any other metadata."""

    name: str
    defined: tuple[tuple[str, str | None], ...]
    """Each of `DEFINED_KEYS` with its value; `None` if the file lacks it."""
    sections: tuple[SectionInfo, ...]
    custom: tuple[tuple[str, str], ...]
    """The other metadata keys (not defined, not hidden) with their values, sorted by key."""

    def value(self, key: str) -> str | None:
        """A defined key's value; `None` if missing."""
        return dict(self.defined).get(key)


@dataclass(frozen=True, slots=True)
class TechnicalInfo:
    set_id: uuid.UUID
    version: str
    """The format version as read, e.g. "1.1"."""
    path: Path | None
    """The user file; `None` for a built-in set."""
    size: int | None
    """The file's bytes (a built-in set's bundled file); `None` if it cannot be read."""
    modified_ms: int | None
    """The file's modification time (epoch ms); `None` for a built-in set or if unknown."""
    first_seen_ms: int | None
    """When the app first loaded the set (`known_sets.first_seen_ms`); `None` if unknown."""
    content_digest: str
    """The SHA-256 of the payload (§3.1), lower-case hex."""
    lines_digest: str
    """The SHA-256 of the records (§3.7), lower-case hex."""

    @property
    def bundled(self) -> bool:
        return self.path is None


@dataclass(frozen=True, slots=True)
class MistakesInfo:
    """A puzzle set's Mistakes section and its danger zone (§8)."""

    to_correct: int
    """The set's puzzles to correct (§5.5)."""
    clear: Callable[[], bool] | None = None
    """Clears the set's mistakes once the user has confirmed; whether it did. `None`: no Clear
    button (the About shown from the solving page)."""


@dataclass(frozen=True, slots=True)
class SetInfo:
    """A puzzle set's (or an opening's) General and Technical sections, and a puzzle set's
    mistakes (`None` for an opening)."""

    general: GeneralInfo
    technical: TechnicalInfo
    mistakes: MistakesInfo | None = None

    @property
    def name(self) -> str:
        return self.general.name


def general_info(entry: SetEntry) -> GeneralInfo:
    pset = entry.puzzle_set
    metadata = pset.metadata
    sections = tuple(SectionInfo(s.label, pset.tiers[s.tier_index], s.count) for s in pset.sections)
    custom = tuple(
        (key, metadata[key])
        for key in sorted(metadata)
        if key not in DEFINED_KEYS and key not in HIDDEN_KEYS
    )
    return GeneralInfo(
        pset.name, tuple((key, metadata.get(key)) for key in DEFINED_KEYS), sections, custom
    )


def _stat(path: Path) -> tuple[int | None, int | None]:
    """The file's size and modification time (ms); `None`s if it cannot be read."""
    try:
        stat = path.stat()
    except OSError as exc:
        _log.warning("cannot read the details of %s: %s", path, exc)
        return None, None
    return stat.st_size, stat.st_mtime_ns // 1_000_000


def technical_info(entry: SetEntry, first_seen_ms: int | None) -> TechnicalInfo:
    pset = entry.puzzle_set
    if entry.path is None:
        size, modified = entry.size, None
    else:
        size, modified = _stat(entry.path)
    return TechnicalInfo(
        pset.set_id,
        f"{VERSION_MAJOR}.{pset.version_minor}",
        entry.path,
        size,
        modified,
        first_seen_ms,
        entry.digest.hex(),
        lines_digest(pset.puzzles).hex(),
    )


def set_info(
    entry: SetEntry,
    first_seen: Callable[[uuid.UUID], int | None],
    mistakes: MistakesInfo | None = None,
) -> SetInfo:
    """The About of a loaded set; `first_seen` reads `known_sets` (`EventStore.first_seen_ms`).
    `mistakes` are a puzzle set's (none for an opening)."""
    general, technical = general_info(entry), technical_info(entry, first_seen(entry.set_id))
    return SetInfo(general, technical, mistakes)
