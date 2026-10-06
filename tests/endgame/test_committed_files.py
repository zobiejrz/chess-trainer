"""Schema validation of every committed position file and the index (SPEC.md §12.9)."""

import itertools
from collections import Counter
from collections.abc import Iterator
from importlib import resources

import chess
import pytest

from chess_puzzle_trainer.endgames import (
    EndgameEntry,
    EndgamePosition,
    GoalKind,
    Role,
    load_endgame,
    load_index,
)
from chess_puzzle_trainer.tablebase import TablebaseService
from endgames.generator import canonical, task_result
from endgames.material import slots_of
from endgames.pipeline import FILE_SUFFIX, render_index
from endgames.posfile import file_goal
from endgames.predicates import Placement
from endgames.template import BANDS, DEFAULT_TEMPLATES, EndgameTemplate, Theme, load_templates

ENTRIES = load_index()
TEMPLATES = {t.id: t for t in load_templates(DEFAULT_TEMPLATES)}
ids = lambda e: e.id  # noqa: E731


def theme_of(template: EndgameTemplate, position: EndgamePosition) -> Theme:
    return next(t for t in template.themes if t.id == position.theme)


def role_of(theme: Theme, position: EndgamePosition):  # type: ignore[no-untyped-def]
    return next(r for r in theme.roles if r.role == position.role.name.lower())


def placements(
    board: chess.Board, template: EndgameTemplate, task: chess.Color
) -> Iterator[Placement]:
    """Every way to assign the board's pieces to the template's slots (twins swap)."""
    slots = slots_of(template.material)
    groups: dict[chess.Piece, list[str]] = {}
    for slot, piece in slots.items():
        groups.setdefault(piece, []).append(slot)
    options = []
    for piece, names in groups.items():
        squares = list(board.pieces(piece.piece_type, piece.color))
        options.append(
            [dict(zip(names, order, strict=True)) for order in itertools.permutations(squares)]
        )
    for combination in itertools.product(*options):
        merged: dict[str, chess.Square] = {}
        for part in combination:
            merged.update(part)
        yield Placement(merged, board.turn, task)


def test_the_index_matches_the_templates_exactly() -> None:
    text = (
        resources.files("chess_puzzle_trainer")
        .joinpath("resources", "endgames", "index.json")
        .read_text(encoding="utf-8")
    )
    assert text == render_index(list(TEMPLATES.values())), "run scripts/generate_endgames.py"


def test_the_index_is_ordered_by_band_then_catalog_order() -> None:
    catalog = list(TEMPLATES)
    order = [(BANDS.index(e.band), catalog.index(e.id)) for e in ENTRIES]
    assert order == sorted(order)


def test_every_index_entry_has_a_file_and_every_file_an_entry() -> None:
    root = resources.files("chess_puzzle_trainer").joinpath("resources", "endgames")
    names = sorted(item.name for item in root.iterdir() if item.name != "__init__.py")
    assert names == sorted(["index.json", *(e.file for e in ENTRIES)])
    assert all(e.file == e.id + FILE_SUFFIX for e in ENTRIES)
    assert [e.id for e in ENTRIES if e.id not in TEMPLATES] == []
    assert len(ENTRIES) == len(TEMPLATES)


@pytest.mark.parametrize("entry", ENTRIES, ids=ids)
def test_an_entry_is_well_formed(entry: EndgameEntry) -> None:
    template = TEMPLATES[entry.id]
    assert entry.band == template.band
    assert (entry.name_key, entry.description_key) == (template.name_key, template.description_key)
    assert template.material.matches(chess.Board(entry.representative_fen))


@pytest.mark.parametrize("entry", ENTRIES, ids=ids)
def test_a_file_has_the_promised_shape(entry: EndgameEntry) -> None:
    template = TEMPLATES[entry.id]
    loaded = load_endgame(entry)
    positions = loaded.positions
    assert 20 <= len(positions) <= 100
    roles = Counter(p.role for p in positions)
    assert set(roles) == {Role[r.upper()] for r in template.roles}
    assert min(roles.values()) >= 10
    assert set(loaded.themes) == {t.id for t in template.themes}  # no theme went silent
    featured = [p.featured for p in positions]
    assert featured == sorted(featured, reverse=True)  # featured positions come first
    assert sum(featured) == sum(len(t.featured) for t in template.themes)
    for p in positions:
        assert template.material.matches(p.board)
        assert p.board.is_valid()
        assert not p.board.castling_rights
        assert any(True for _ in p.board.generate_legal_moves())
        assert (p.hint_key is not None) <= p.featured
    assert len({canonical(p.board)[1] for p in positions}) == len(positions)  # unique up to flip
    assert all(canonical(p.board)[0] == p.board for p in positions)  # stored canonically


@pytest.mark.parametrize("entry", ENTRIES, ids=ids)
def test_goals_and_budgets_follow_the_themes_roles(entry: EndgameEntry) -> None:
    template = TEMPLATES[entry.id]
    for p in load_endgame(entry).positions:
        theme = theme_of(template, p)
        spec = role_of(theme, p)
        assert p.goal == file_goal(spec.goal)
        if spec.has_budget:
            assert p.budget == spec.budget(p.optimal_length)
        else:
            assert p.budget is None
        if p.goal.kind is GoalKind.HOLD:
            assert p.optimal_length == spec.goal.moves
        else:
            assert p.optimal_length >= theme.min_optimal_moves
            assert theme.max_optimal_moves is None or p.optimal_length <= theme.max_optimal_moves


@pytest.mark.parametrize("entry", ENTRIES, ids=ids)
def test_every_position_satisfies_its_themes_constraints(entry: EndgameEntry) -> None:
    template = TEMPLATES[entry.id]
    for p in load_endgame(entry).positions:
        theme = theme_of(template, p)
        task = role_of(theme, p).task_side
        # A constraint set is symmetric under the file flip the canonical form may apply,
        # and twin pieces (wP1, wP2) are interchangeable: one assignment must satisfy all.
        ok = any(
            all(c.test(pl) for c in theme.constraints) for pl in placements(p.board, template, task)
        )
        assert ok, f"{p.theme}: {p.board.fen()}"


@pytest.mark.parametrize("entry", ENTRIES, ids=ids)
def test_every_position_has_its_roles_target_result_and_signatures(
    tb: TablebaseService, entry: EndgameEntry
) -> None:
    template = TEMPLATES[entry.id]
    for p in load_endgame(entry).positions:
        theme = theme_of(template, p)
        spec = role_of(theme, p)
        assert task_result(tb, p.board, spec.task_side) is spec.target_result, p.board.fen()
        for signature in theme.signatures:
            assert signature.check(p.board, tb, spec.task_side), (
                f"{signature.name}: {p.board.fen()}"
            )
