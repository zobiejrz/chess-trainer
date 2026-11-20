"""The chess implementations the golden tests run against (native DESIGN §5.6).

Library-level tests reach the chess library only through the fixtures here, parametrized over
`IMPLEMENTATIONS`: `chess` (the core module: boards, moves, constants), `chess_pgn`,
`chess_syzygy` and `chess_svg` (the module with `Arrow`, the type of `[%cal]`/`[%csl]`:
python-chess's `svg`, the facade's `pgn`). A test that needs a submodule an implementation does
not have yet is skipped with the card that adds it.

Adding an implementation is one line in `IMPLEMENTATIONS`. Until card 11 the tests also ran
against python-chess, which wrote the fixtures; card 11 removed it, so only the native core is
left, and the fixtures are frozen (DESIGN §5.6).
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import ModuleType

import pytest


@dataclass(frozen=True, slots=True)
class Implementation:
    name: str
    """The test id."""
    module: str
    """The core module; its submodules `pgn`, `syzygy` and `svg` mirror python-chess's."""
    arrows: str = "svg"
    """The submodule with `Arrow`."""


IMPLEMENTATIONS = (Implementation("chesscore", "chess_trainer.chesscore", arrows="pgn"),)

ADDED_BY = {"pgn": "card 09a", "svg": "card 09a", "syzygy": "card 08"}
"""The card that gives the native core each submodule (native DESIGN §4.1)."""


@pytest.fixture(params=IMPLEMENTATIONS, ids=[i.name for i in IMPLEMENTATIONS])
def implementation(request: pytest.FixtureRequest) -> Implementation:
    implementation: Implementation = request.param
    return implementation


def _submodule(implementation: Implementation, name: str) -> ModuleType:
    full = f"{implementation.module}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name != full:
            raise
        pytest.skip(f"{implementation.name} has no {name} module yet ({ADDED_BY[name]})")


@pytest.fixture
def chess(implementation: Implementation) -> ModuleType:
    return importlib.import_module(implementation.module)


@pytest.fixture
def chess_pgn(implementation: Implementation) -> ModuleType:
    return _submodule(implementation, "pgn")


@pytest.fixture
def chess_svg(implementation: Implementation) -> ModuleType:
    return _submodule(implementation, implementation.arrows)


@pytest.fixture
def chess_syzygy(implementation: Implementation) -> ModuleType:
    return _submodule(implementation, "syzygy")
