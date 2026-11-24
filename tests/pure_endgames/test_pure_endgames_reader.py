"""The Pure Endgames positions reader (SPEC §12.17)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from chess_trainer import chesscore
from chess_trainer.pure_endgames import (
    SCHEMA_VERSION,
    PureEndgamesError,
    Task,
    load_positions,
    loads,
)

KRK_WHITE = "8/8/8/4k3/8/8/8/R3K3 w - - 0 1"
KRK_BLACK_STRONG = "r3k3/8/8/8/4K3/8/8/8 b - - 0 1"
KPK_LONE_KING = "8/8/8/4k3/8/8/4P3/4K3 b - - 0 1"


def _doc() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "source": {"license": "CC0-1.0"},
        "cards": [
            {
                "id": "krk",
                "material": "KRvK",
                "task": "win",
                "positions": [
                    {"fen": KRK_WHITE, "source": "https://lichess.org/training/abcde", "ply": 3},
                    {
                        "fen": KRK_BLACK_STRONG,
                        "source": "https://lichess.org/AbCdEfGh",
                        "ply": 80,
                        "reply": "e5e4",
                    },
                ],
            },
            {
                "id": "kpk_draw",
                "material": "KPvK",
                "task": "draw",
                "positions": [{"fen": KPK_LONE_KING, "source": "x", "ply": 0}],
            },
        ],
    }


def test_a_valid_file_reads_into_frozen_dataclasses() -> None:
    parsed = loads(json.dumps(_doc()))
    krk, kpk = parsed.cards
    assert (krk.id, krk.material, krk.task, krk.trainee_strong) == ("krk", "KRvK", Task.WIN, True)
    first, second = krk.positions
    assert first.trainee == chesscore.WHITE and first.reply is None and first.ply == 3
    assert second.trainee == chesscore.BLACK and second.reply == "e5e4"
    assert kpk.task is Task.DRAW and not kpk.trainee_strong
    assert kpk.positions[0].trainee == chesscore.BLACK
    assert parsed.card("kpk_draw") is kpk and parsed.source == {"license": "CC0-1.0"}
    with pytest.raises(KeyError):
        parsed.card("nope")
    with pytest.raises(AttributeError):
        krk.id = "other"  # type: ignore[misc]


def _broken(path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    doc = copy.deepcopy(_doc())
    target: Any = doc
    for key in path[:-1]:
        target = target[key]
    if value is KeyError:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return doc


POS = ("cards", 0, "positions", 0)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("schema_version",), 2, "schema_version"),
        (("schema_version",), KeyError, "schema_version"),
        (("source",), [], "source"),
        (("cards",), [], "cards"),
        (("cards",), {}, "cards"),
        (("cards", 0, "task"), "lose", "unknown task"),
        (("cards", 0, "material"), "KRvX", "bad material"),
        (("cards", 0, "id"), "", "bad card id"),
        (("cards", 0, "extra"), 1, "exactly the keys"),
        (("cards", 0, "positions"), [], "non-empty"),
        (("cards", 1, "id"), "krk", "same id"),
        ((*POS, "fen"), KeyError, "needs"),
        ((*POS, "colour"), "w", "unknown position keys"),
        ((*POS, "fen"), 7, "strings"),
        ((*POS, "source"), "", "strings"),
        ((*POS, "ply"), -1, "bad ply"),
        ((*POS, "ply"), True, "bad ply"),
        ((*POS, "reply"), 3, "bad reply"),
        ((*POS, "fen"), "not a fen", "bad FEN"),
        ((*POS, "fen"), "8/8/8/4k3/8/8/8/R3KK2 w - - 0 1", "not a legal position"),
        ((*POS, "fen"), "k7/1R6/2K5/8/8/8/8/8 b - - 0 1", "not a legal position"),  # stalemate
        ((*POS, "fen"), "8/8/8/4k3/8/8/8/3QK3 w - - 0 1", "is KQvK, not KRvK"),
        ((*POS, "fen"), "8/8/8/4k3/8/8/8/R3K3 b - - 0 1", "trainee is not to move"),
        (("cards", 0, "positions", 1, "fen"), KRK_WHITE, "appears twice"),
    ],
)
def test_malformed_files_are_rejected(path: tuple[Any, ...], value: Any, message: str) -> None:
    with pytest.raises(PureEndgamesError, match=message):
        loads(json.dumps(_broken(path, value)))


@pytest.mark.parametrize("data", [b"{", b"\xff", b"[]", b"null"])
def test_garbage_is_a_reported_problem(data: bytes) -> None:
    with pytest.raises(PureEndgamesError):
        loads(data)


def test_the_bundled_positions_read() -> None:
    parsed = load_positions()
    assert [card.id for card in parsed.cards] == [
        "kqk",
        "krk",
        "kpk_win",
        "kpk_draw",
        "kqkp",
        "krkp",
        "kbbk",
        "kbnk",
        "krrk",
        "kqrk",
        "kqkr",
        "lucena",
        "philidor",
        "vancura",
    ]
    assert all(card.positions for card in parsed.cards)
    assert parsed.source["license"] == "CC0-1.0"
