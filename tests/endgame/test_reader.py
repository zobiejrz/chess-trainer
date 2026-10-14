"""The `.wpend` format and the app-side reader (src/chess_trainer/endgames)."""

import random
from typing import Any

import chess
import pytest
from test_templates import BASE, THEME

from chess_trainer.endgames import (
    EndgameFileError,
    EndgamePosition,
    Goal,
    GoalKind,
    Role,
    decode_payload,
    load_endgame,
    load_index,
    loads,
    parse_index,
    pick,
    transform,
)
from chess_trainer.endgames.codec import MAGIC, payload_roles, roles_of
from chess_trainer.setfile import SetFileError, compress, encode_position
from chess_trainer.setfile.binary import write_str, write_varint
from chess_trainer.tablebase import Result, TablebaseService
from endgames import posfile
from endgames.generator import Candidate, canonical
from endgames.template import parse_template

LUCENA = "1K1k4/1P6/8/8/8/8/r7/2R5 w - - 0 1"  # White wins
DRAW = "8/2K5/8/Pk6/8/8/8/8 b - - 0 1"  # Black holds

SPEC: dict[str, Any] = {
    **BASE,
    "id": "sample",
    "material": "KRPvKR",
    "representative_fen": LUCENA,
    "themes": [
        {
            **THEME,
            "id": "lucena",
            "constraints": [],
            "roles": [
                THEME["roles"][0],
                {
                    "role": "defend",
                    "task_side": "black",
                    "target_result": "draw",
                    "goal": {"kind": "hold", "moves": 20},
                },
            ],
        },
        {
            **THEME,
            "id": "grab",
            "constraints": [],
            "roles": [
                {
                    "role": "attack",
                    "task_side": "white",
                    "target_result": "win",
                    "goal": {"kind": "convert", "material": "KRPvK"},
                }
            ],
        },
    ],
}


def candidate(fen: str, theme: str, role: str, length: int, budget: int, **kw: Any) -> Candidate:
    board, key = canonical(chess.Board(fen))
    return Candidate(board, theme, role, length, budget, key, **kw)


def sample_file() -> bytes:
    positions = [
        candidate(LUCENA, "lucena", "attack", 9, 12, featured=True, hint_key="endgames.x.hint"),
        candidate(DRAW, "lucena", "defend", 20, 0),
        candidate(LUCENA, "grab", "attack", 4, 6),
    ]
    return posfile.dumps(parse_template(SPEC), 3, positions)


def test_round_trip_keeps_everything() -> None:
    loaded = loads(sample_file())
    assert (loaded.template_id, loaded.generator_version) == ("sample", 3)
    assert loaded.themes == ("lucena", "grab")
    attack, defend, grab = loaded.positions
    assert (attack.theme, attack.role, attack.optimal_length, attack.budget) == (
        "lucena",
        Role.ATTACK,
        9,
        12,
    )
    assert attack.goal == Goal(GoalKind.PROMOTE, piece=chess.QUEEN)
    assert (attack.featured, attack.hint_key) == (True, "endgames.x.hint")
    assert attack.board == canonical(chess.Board(LUCENA))[0]
    assert defend.goal == Goal(GoalKind.HOLD, moves=20)
    assert (defend.role, defend.budget, defend.featured, defend.hint_key) == (
        Role.DEFEND,
        None,
        False,
        None,
    )
    assert grab.goal == Goal(GoalKind.CONVERT, material="KRPvK")
    assert loaded.of_role(Role.DEFEND) == (defend,)


def test_only_the_variants_in_use_are_written() -> None:
    only_hold = [candidate(DRAW, "lucena", "defend", 20, 0)]
    assert [v.theme for v in posfile.variants_of(parse_template(SPEC), only_hold)] == ["lucena"]


def test_the_payload_is_canonical_and_stores_no_moves() -> None:
    template = parse_template(SPEC)
    one = [candidate(LUCENA, "lucena", "attack", 9, 12)]
    a = posfile.encode_payload(template, 3, one)
    assert a == posfile.encode_payload(template, 3, one)
    assert a.startswith(MAGIC)
    assert len(a) < 50  # header, one variant, one position of 5 pieces and a few small numbers


# --- malformed files -----------------------------------------------------------------------

POSITION = encode_position(chess.Board(LUCENA))
PROMOTE = bytes([Role.ATTACK, GoalKind.PROMOTE, chess.QUEEN])


def varint(value: int) -> bytes:
    out = bytearray()
    write_varint(out, value)
    return bytes(out)


def string(text: str) -> bytes:
    out = bytearray()
    write_str(out, text)
    return bytes(out)


def record(
    position: bytes = POSITION, variant: int = 0, flags: int = 0, length: int = 9, budget: int = 12
) -> bytes:
    body = position + varint(variant) + bytes([flags]) + varint(length) + varint(budget)
    return varint(len(body)) + body


def payload(
    variants: bytes = string("t") + PROMOTE,
    variant_count: int = 1,
    records: tuple[bytes, ...] = (record(),),
    magic: bytes = MAGIC,
    version: int = 1,
    trailing: bytes = b"",
) -> bytes:
    return (
        magic
        + bytes([version, 0])
        + string("sample")
        + varint(1)
        + varint(variant_count)
        + variants
        + varint(len(records))
        + b"".join(records)
        + trailing
    )


def test_the_hand_built_payload_is_valid() -> None:
    loaded = decode_payload(payload())
    assert loaded.positions[0].goal == Goal(GoalKind.PROMOTE, piece=chess.QUEEN)


CASES: dict[str, bytes] = {
    "bad magic": payload(magic=b"XXXX"),
    "major version": payload(version=2),
    "trailing bytes": payload(trailing=b"\x00"),
    "truncated": payload()[:-3],
    "no variants": payload(variants=b"", variant_count=0),
    "no positions": payload(records=()),
    "empty theme": payload(variants=string("") + PROMOTE),
    "unknown role": payload(variants=string("t") + bytes([7, GoalKind.PROMOTE, chess.QUEEN])),
    "unknown goal": payload(variants=string("t") + bytes([Role.ATTACK, 9])),
    "pawn promotion": payload(
        variants=string("t") + bytes([Role.ATTACK, GoalKind.PROMOTE, chess.PAWN])
    ),
    "bad material": payload(
        variants=string("t") + bytes([Role.ATTACK, GoalKind.CONVERT]) + string("KQK")
    ),
    "hold of nothing": payload(
        variants=string("t") + bytes([Role.DEFEND, GoalKind.HOLD]) + varint(0)
    ),
    "duplicate variant": payload(variants=(string("t") + PROMOTE) * 2, variant_count=2),
    "variant out of range": payload(records=(record(variant=1),)),
    "reserved flag": payload(records=(record(flags=0x80),)),
    "hint flag without a hint": payload(records=(record(flags=0b10),)),
    "zero length": payload(records=(record(length=0, budget=0),)),
    "budget below length": payload(records=(record(length=9, budget=5),)),
    "castling rights": payload(
        records=(record(position=encode_position(chess.Board("4k2r/8/8/8/8/8/8/4K2R w Kk - 0 1"))),)
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_malformed_payloads_are_rejected(name: str) -> None:
    with pytest.raises(SetFileError):
        decode_payload(CASES[name])


CHECKED_ONLY_WHEN_PLAYED = {
    "reserved flag",
    "hint flag without a hint",
    "zero length",
    "budget below length",
    "castling rights",
}
"""What the role reader does not check: it skips the positions' content (§12.13)."""


def test_the_role_reader_reads_the_roles_without_the_positions() -> None:
    defend = string("h") + bytes([Role.DEFEND, GoalKind.HOLD]) + varint(5)
    both = payload(
        variants=string("t") + PROMOTE + defend,
        variant_count=2,
        records=(record(), record(variant=1), record()),
    )
    assert payload_roles(both) == ("sample", frozenset({Role.ATTACK, Role.DEFEND}))
    assert payload_roles(payload()) == ("sample", frozenset({Role.ATTACK}))
    unused = payload(variants=string("t") + PROMOTE + defend, variant_count=2)
    assert payload_roles(unused)[1] == {Role.ATTACK}  # a variant without positions: no role
    assert roles_of(compress(both)) == payload_roles(both)


@pytest.mark.parametrize("name", sorted(set(CASES) - CHECKED_ONLY_WHEN_PLAYED))
def test_the_role_reader_rejects_malformed_structure(name: str) -> None:
    with pytest.raises(SetFileError):
        payload_roles(CASES[name])


def test_the_role_reader_needs_one_checksummed_zstd_frame() -> None:
    with pytest.raises(ValueError):
        roles_of(b"not zstd")
    damaged = bytearray(compress(payload()))
    damaged[-1] ^= 0xFF  # the frame's checksum
    with pytest.raises(SetFileError):
        roles_of(bytes(damaged))


def test_a_file_must_be_one_checksummed_zstd_frame() -> None:
    with pytest.raises(ValueError):
        loads(b"not zstd")
    with pytest.raises(EndgameFileError):
        loads(compress(payload(records=())))
    assert loads(compress(payload())).template_id == "sample"


# --- transforms ----------------------------------------------------------------------------


def stored(fen: str, role: Role, goal: Goal | None = None) -> EndgamePosition:
    goal = goal or Goal(GoalKind.PROMOTE, piece=chess.QUEEN)
    return EndgamePosition(chess.Board(fen), "t", role, goal, 9, 12, False, None)


@pytest.mark.parametrize(
    ("flip", "swap"), [(False, False), (True, False), (False, True), (True, True)]
)
@pytest.mark.parametrize(
    ("fen", "role", "result"),
    [(LUCENA, Role.ATTACK, Result.WIN), (DRAW, Role.DEFEND, Result.DRAW)],
)
def test_transforms_preserve_the_users_result(
    tb: TablebaseService, fen: str, role: Role, result: Result, flip: bool, swap: bool
) -> None:
    picked = transform(stored(fen, role), flip=flip, swap=swap)
    assert picked.board.is_valid()
    mine = tb.result(picked.board)
    assert isinstance(mine, Result)
    assert (mine if picked.board.turn == picked.user_color else mine.opposite) is result


def test_orientation_follows_the_users_side() -> None:
    attack, defend = stored(LUCENA, Role.ATTACK), stored(DRAW, Role.DEFEND)
    assert transform(attack, flip=False, swap=False).user_color == chess.WHITE
    assert transform(attack, flip=True, swap=True).user_color == chess.BLACK
    assert transform(defend, flip=False, swap=False).user_color == chess.BLACK
    assert transform(defend, flip=True, swap=True).user_color == chess.WHITE


def test_a_swap_turns_the_position_over_and_a_flip_mirrors_the_files() -> None:
    position = stored(LUCENA, Role.ATTACK)
    swapped = transform(position, flip=False, swap=True)
    assert swapped.board.fen() == chess.Board(LUCENA).mirror().fen()
    assert swapped.board.piece_at(chess.B1) == chess.Piece(chess.KING, chess.BLACK)  # was Kb8
    flipped = transform(position, flip=True, swap=False)
    assert flipped.board.piece_at(chess.G8) == chess.Piece(chess.KING, chess.WHITE)  # was Kb8
    assert flipped.board.turn == position.board.turn
    assert position.board.fen() == LUCENA  # the stored board is untouched


def test_a_swap_writes_the_goals_material_black_side_first() -> None:
    goal = Goal(GoalKind.CONVERT, material="KQvKR")
    position = stored(LUCENA, Role.ATTACK, goal)
    assert transform(position, flip=False, swap=False).goal == goal
    assert transform(position, flip=True, swap=True).goal.material == "KRvKQ"
    assert transform(position, flip=True, swap=True).theme == "t"


def test_pick_is_seeded_and_varies_flip_and_swap() -> None:
    loaded = loads(sample_file())
    first = [pick(loaded, random.Random(5)) for _ in range(3)]
    assert first[0] == first[1] == first[2]
    seen = {(p.flipped, p.swapped) for p in (pick(loaded, random.Random(i)) for i in range(40))}
    assert seen == {(False, False), (True, False), (False, True), (True, True)}


def test_pick_can_ask_for_a_role() -> None:
    loaded = loads(sample_file())
    assert {pick(loaded, random.Random(i), Role.DEFEND).role for i in range(10)} == {Role.DEFEND}
    with pytest.raises(LookupError):
        pick([stored(LUCENA, Role.ATTACK)], random.Random(0), Role.DEFEND)


# --- bundled resources ---------------------------------------------------------------------


def test_the_index_parser_rejects_malformed_input() -> None:
    for text in [
        "not json",
        "{}",
        '{"schema_version": 9, "endgames": []}',
        '{"schema_version": 1, "endgames": [{"id": "x"}]}',
    ]:
        with pytest.raises(EndgameFileError):
            parse_index(text)


def test_bundled_endgames_load_through_the_library() -> None:
    entries = load_index()
    assert entries
    first = load_endgame(entries[0])
    assert first.template_id == entries[0].id
