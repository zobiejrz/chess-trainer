"""The bundled endgame index and position files. See SPEC.md §12.9.

`resources/endgames/index.json` lists the endgame types in display order (rating band, then
catalog order); each names its position file next to it. A malformed bundled file is a
packaging bug, reported as an `EndgameFileError`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable

from chess_trainer.endgames.codec import EndgameFile, EndgameFileError, Role, loads, roles_of

BANDS = ("unrated", "E", "D", "C", "B", "A", "expert")
"""The rating bands, easiest first: the order the index lists the endgame types in."""
INDEX_NAME = "index.json"
INDEX_VERSION = 1


@dataclass(frozen=True, slots=True)
class EndgameEntry:
    """One endgame type; `name_key` and `description_key` are `tr()` message keys."""

    id: str
    band: str
    name_key: str
    description_key: str
    representative_fen: str
    file: str


def _root() -> Traversable:
    return resources.files("chess_trainer").joinpath("resources", "endgames")


def parse_index(text: str) -> tuple[EndgameEntry, ...]:
    try:
        data = json.loads(text)
        if data["schema_version"] != INDEX_VERSION:
            raise EndgameFileError(f"unsupported endgame index version {data['schema_version']}")
        entries = tuple(EndgameEntry(**item) for item in data["endgames"])
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, EndgameFileError):
            raise
        raise EndgameFileError(f"malformed endgame index: {exc}") from None
    ids = [entry.id for entry in entries]
    if len(set(ids)) != len(ids):
        raise EndgameFileError("duplicate id in the endgame index")
    return entries


def load_index() -> tuple[EndgameEntry, ...]:
    return parse_index(_root().joinpath(INDEX_NAME).read_text(encoding="utf-8"))


def load_endgame(entry: EndgameEntry) -> EndgameFile:
    """The positions of `entry`; the file must belong to it."""
    loaded = loads(_root().joinpath(entry.file).read_bytes())
    if loaded.template_id != entry.id:
        raise EndgameFileError(f"{entry.file} holds {loaded.template_id!r}, not {entry.id!r}")
    return loaded


def load_endgame_roles(entry: EndgameEntry) -> frozenset[Role]:
    """The roles `entry`'s file holds positions for, without decoding them (`roles_of`); the
    file must belong to it."""
    template_id, roles = roles_of(_root().joinpath(entry.file).read_bytes())
    if template_id != entry.id:
        raise EndgameFileError(f"{entry.file} holds {template_id!r}, not {entry.id!r}")
    return roles
