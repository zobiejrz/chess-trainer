"""File helpers shared by the core packages (CLAUDE.md, cross-platform rules)."""

from __future__ import annotations

from pathlib import Path

_TEMP_NAME_BYTES = 200
"""The most bytes of the target's name kept in a temporary file's name: with the dot, the
eight random characters of `tempfile.mkstemp` and `.tmp`, it stays within the 255 bytes file
systems allow for a name, even when the target's own name uses all of them."""


def temp_prefix(path: Path) -> str:
    """The `tempfile.mkstemp` prefix of a hidden temporary file that becomes `path`:
    `.{name}.`, the name cut to fit (a long target name must not make the write fail)."""
    name = path.name
    while len(name.encode("utf-8", "surrogateescape")) > _TEMP_NAME_BYTES:
        name = name[:-1]
    return f".{name}."
