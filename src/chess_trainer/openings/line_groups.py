"""The line selector's groups: lines grouped where they branch, their shared moves shown once.
See SPEC.md §14.5.

A group's lines share their start position and their first moves (the group's *moves*); each line
is labelled with the moves after them. A group's *branch* is its moves from where they leave the
previous group's, so a list of groups reads like an outline of the move tree.

Grouping starts with every line in one group and splits a group at the first move where its lines
differ, the largest group first, while a group has more than `SPLIT_ABOVE` lines and the split
keeps the number of groups at most `MAX_GROUPS`.
"""

from __future__ import annotations

import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import Puzzle

MAX_GROUPS = 12
"""Groups the selector splits the lines into at most."""
SPLIT_ABOVE = 8
"""A group is split only while it has more lines than this."""
MOVE_NUMBER = re.compile(r"\d+\.")
"""A word of the SAN here that starts a move number (`12.`, `12...Nf6`): where a label may wrap."""


@dataclass(frozen=True, slots=True)
class LineLabel:
    """One line in the selector: its index in the set and its moves after the group's."""

    index: int
    moves: str


@dataclass(frozen=True, slots=True)
class LineGroup:
    """Lines sharing a start position and first moves, in set order. `moves` is the shared moves
    in SAN with move numbers (`""` when the lines share no move); `branch` is them from the first
    move that differs from the previous group's moves (all of `moves` when the group starts from
    another position, shares no move with the previous group or has none of its own)."""

    moves: str
    branch: str
    lines: tuple[LineLabel, ...]


@dataclass(frozen=True, slots=True)
class _Line:
    index: int
    start: chesscore.Board
    moves: tuple[chesscore.Move, ...]
    tokens: tuple[Hashable, ...]  # the start position, then the moves


@dataclass(frozen=True, slots=True)
class _Group:
    lines: tuple[_Line, ...]
    shared: int  # the tokens shown once for the group (start position included)


def line_groups(puzzles: Sequence[Puzzle]) -> tuple[LineGroup, ...]:
    """The selector's groups for an opening's lines (`puzzles`, in set order), ordered by their
    first line; every line is in exactly one group."""
    lines = []
    for index, puzzle in enumerate(puzzles):
        start, moves = line_start(puzzle)
        tokens = (start.epd(), *moves)
        lines.append(_Line(index, start, tuple(moves), tokens))
    if not lines:
        return ()
    groups = [_group(tuple(lines), None)]
    while True:
        best: tuple[int, list[_Group]] | None = None
        for position, group in enumerate(groups):
            if len(group.lines) <= SPLIT_ABOVE:
                continue
            if best is not None and len(group.lines) <= len(groups[best[0]].lines):
                continue
            children = _split(group)
            if children and len(groups) - 1 + len(children) <= MAX_GROUPS:
                best = (position, children)
        if best is None:
            break
        position, children = best
        groups[position : position + 1] = children
    groups.sort(key=lambda group: group.lines[0].index)
    return tuple(
        _labelled(group, groups[at - 1] if at else None) for at, group in enumerate(groups)
    )


def _common(lines: Sequence[_Line]) -> int:
    """The number of leading tokens every line shares."""
    first = lines[0].tokens
    shared = len(first)
    for line in lines[1:]:
        shared = min(shared, len(line.tokens))
        for at in range(shared):
            if line.tokens[at] != first[at]:
                shared = at
                break
    return shared


def _group(lines: tuple[_Line, ...], split_at: int | None) -> _Group:
    """A group of `lines`, split from its parent at token `split_at` (`None`: the first group).
    Every line keeps at least one move of its own."""
    shared = _common(lines) if len(lines) > 1 else 0 if split_at is None else split_at + 1
    return _Group(lines, min(shared, min(len(line.tokens) for line in lines) - 1))


def _split(group: _Group) -> list[_Group]:
    """The groups `group` splits into where its lines first differ; empty when they never do."""
    at = _common(group.lines)
    branches: dict[Hashable, list[_Line]] = {}
    for line in group.lines:
        branches.setdefault(line.tokens[at] if at < len(line.tokens) else None, []).append(line)
    if len(branches) < 2:
        return []
    return [_group(tuple(lines), at) for lines in branches.values()]


def _labelled(group: _Group, previous: _Group | None) -> LineGroup:
    shared = max(group.shared - 1, 0)  # moves, without the start position
    labels = tuple(
        LineLabel(line.index, _san(line, shared, len(line.moves))) for line in group.lines
    )
    first = group.lines[0]
    moves = _san(first, 0, shared)
    if previous is None:
        return LineGroup(moves, moves, labels)
    common = _common((first, previous.lines[0]))
    branch_at = min(common, group.shared, previous.shared) - 1  # moves shared with `previous`
    branch = _san(first, branch_at, shared) if 0 < branch_at < shared else moves
    return LineGroup(moves, branch, labels)


def _san(line: _Line, start: int, stop: int) -> str:
    """`line`'s moves `start` to `stop` in SAN with move numbers."""
    board = line.start.copy(stack=False)
    for move in line.moves[:start]:
        board.push(move)
    return board.variation_san(line.moves[start:stop])
