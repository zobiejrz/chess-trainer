"""Writer of endgame position files (`.wpend`); the reader ships in the app. SPEC.md §12.9."""

from __future__ import annotations

from collections.abc import Sequence

import chess

from chess_puzzle_trainer.endgames.codec import (
    FLAG_FEATURED,
    FLAG_HINT,
    MAGIC,
    MAX_POSITIONS,
    VERSION_MAJOR,
    VERSION_MINOR,
    Goal,
    GoalKind,
    Role,
    Variant,
)
from chess_puzzle_trainer.setfile import compress, encode_position
from chess_puzzle_trainer.setfile.binary import write_str, write_varint
from endgames.generator import Candidate
from endgames.template import EndgameTemplate
from endgames.template import Goal as TemplateGoal

_ROLES = {"attack": Role.ATTACK, "defend": Role.DEFEND}


def file_goal(goal: TemplateGoal) -> Goal:
    if goal.kind == "mate":
        return Goal(GoalKind.MATE)
    if goal.kind == "promote":
        return Goal(GoalKind.PROMOTE, piece=goal.piece)
    if goal.kind == "hold":
        return Goal(GoalKind.HOLD, moves=goal.moves)
    assert goal.material is not None
    return Goal(GoalKind.CONVERT, material=goal.material.text)


def variants_of(template: EndgameTemplate, positions: Sequence[Candidate]) -> list[Variant]:
    """The (theme, role) pairs the positions use, in catalog order."""
    used = {(p.theme, p.role) for p in positions}
    variants = []
    for theme in template.themes:
        for role in theme.roles:
            if (theme.id, role.role) in used:
                variants.append(Variant(theme.id, _ROLES[role.role], file_goal(role.goal)))
    return variants


def _write_variant(out: bytearray, variant: Variant) -> None:
    write_str(out, variant.theme)
    out += bytes([variant.role, variant.goal.kind])
    if variant.goal.kind is GoalKind.PROMOTE:
        out.append(variant.goal.piece)
    elif variant.goal.kind is GoalKind.CONVERT:
        assert variant.goal.material is not None
        write_str(out, variant.goal.material)
    elif variant.goal.kind is GoalKind.HOLD:
        write_varint(out, variant.goal.moves)


def encode_payload(
    template: EndgameTemplate, generator_version: int, positions: Sequence[Candidate]
) -> bytes:
    """The canonical (decompressed) payload: header, variants, then one record per position."""
    if not 1 <= len(positions) <= MAX_POSITIONS:
        raise ValueError(f"position count out of range: {len(positions)}")
    variants = variants_of(template, positions)
    index = {(v.theme, v.role): i for i, v in enumerate(variants)}
    out = bytearray(MAGIC)
    out += bytes([VERSION_MAJOR, VERSION_MINOR])
    write_str(out, template.id)
    write_varint(out, generator_version)
    write_varint(out, len(variants))
    for variant in variants:
        _write_variant(out, variant)
    write_varint(out, len(positions))
    for position in positions:
        board: chess.Board = position.board
        record = bytearray(encode_position(board))
        write_varint(record, index[(position.theme, _ROLES[position.role])])
        record.append(
            (FLAG_FEATURED if position.featured else 0) | (FLAG_HINT if position.hint_key else 0)
        )
        write_varint(record, position.optimal_length)
        write_varint(record, position.budget)
        if position.hint_key:
            write_str(record, position.hint_key)
        write_varint(out, len(record))
        out += record
    return bytes(out)


def dumps(
    template: EndgameTemplate, generator_version: int, positions: Sequence[Candidate]
) -> bytes:
    return compress(encode_payload(template, generator_version, positions))
