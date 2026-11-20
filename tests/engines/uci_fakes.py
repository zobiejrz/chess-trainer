"""Helpers for the UCI client's tests (native DESIGN §13): the fake engines' commands and what
they recorded. Never a real engine."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

ENGINES = Path(__file__).resolve().parent
FAKE = ENGINES / "fake_uci.py"
"""The logging fake engine (Stockfish and Maia-3 dialects)."""
SCRIPTED = ENGINES / "scripted_uci.py"
"""The scripted fake engine (any reply, misbehaviour included)."""


def scripted(tmp: Path, script: dict[str, Any], name: str = "script") -> list[str]:
    """The command running the scripted engine on `script`; it writes its transcript to `tmp`
    and its pid to `tmp/<name>.pid`."""
    path = tmp / f"{name}.json"
    path.write_text(json.dumps(script), encoding="utf-8")
    return [
        sys.executable,
        str(SCRIPTED),
        str(path),
        "--transcript",
        str(tmp),
        "--pidfile",
        str(tmp / f"{name}.pid"),
    ]


def received(tmp: Path, number: int = 1) -> list[str]:
    """The lines engine process `number` received."""
    text = (tmp / f"{number:02d}.txt").read_text(encoding="utf-8")
    return [line[2:] for line in text.splitlines() if line.startswith("> ")]


def pid(tmp: Path, name: str = "script") -> int:
    return int((tmp / f"{name}.pid").read_text(encoding="utf-8"))


def uci_threads() -> list[threading.Thread]:
    """The client's reader threads still alive."""
    return [t for t in threading.enumerate() if t.name in ("uci-stdout", "uci-stderr")]
