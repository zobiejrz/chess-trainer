"""Template loading and validation (scripts/endgames/template.py, templates.json)."""

import copy
import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import chess
import pytest

from chess_puzzle_trainer.tablebase import Result
from endgames.pipeline import render_index
from endgames.template import (
    BANDS,
    DEFAULT_TEMPLATES,
    TemplateError,
    load_templates,
    parse_template,
)

ROLE: dict[str, Any] = {
    "role": "attack",
    "task_side": "white",
    "target_result": "win",
    "goal": {"kind": "promote"},
}
THEME: dict[str, Any] = {
    "id": "demo",
    "constraints": [{"name": "pawn_on_rank", "min": 2, "max": 4}],
    "roles": [ROLE],
}
BASE: dict[str, Any] = {
    "id": "demo_group",
    "band": "E",
    "material": "KPvK",
    "themes": [THEME],
    "representative_fen": "7k/8/8/P7/1K6/8/8/8 w - - 0 1",
}


def variant(**changes: Any) -> dict[str, Any]:
    spec = copy.deepcopy(BASE)
    spec.update(changes)
    return spec


def with_theme(**changes: Any) -> dict[str, Any]:
    return variant(themes=[{**copy.deepcopy(THEME), **changes}])


def test_the_bundled_catalog_loads_and_ids_are_unique() -> None:
    templates = load_templates(DEFAULT_TEMPLATES)
    assert len({t.id for t in templates}) == len(templates) >= 40
    assert all(t.band in BANDS for t in templates)
    themes = [theme.id for t in templates for theme in t.themes]
    assert len(set(themes)) == len(themes) >= 65


def test_a_minimal_template_gets_defaults() -> None:
    template = parse_template(BASE)
    assert template.material.text == "KPvK"
    theme = template.themes[0]
    assert (theme.min_optimal_moves, theme.max_optimal_moves) == (1, None)
    assert [c.name for c in theme.constraints] == ["pawn_on_rank", "side_to_move"]  # task moves
    assert template.name_key == "endgames.demo_group.name"
    assert template.roles == ("attack",)
    role = theme.roles[0]
    assert role.task_side == chess.WHITE
    assert (role.budget_factor, role.budget_slack) == (Fraction(1), 0)
    assert role.has_budget


def test_signatures_are_kept_apart_from_placement_constraints() -> None:
    template = parse_template(
        with_theme(
            constraints=[
                {"name": "pawn_on_rank", "rank": 4},
                {"name": "preserving_moves", "max": 2},
            ]
        )
    )
    theme = template.themes[0]
    assert [c.name for c in theme.constraints] == ["pawn_on_rank", "side_to_move"]
    assert [s.name for s in theme.signatures] == ["preserving_moves"]


@pytest.mark.parametrize(
    ("factor", "slack", "length", "budget"),
    [("1", 0, 7, 7), ("1.25", 2, 7, 11), ("1.2", 0, 5, 6), ("1.5", 1, 4, 7)],
)
def test_budget_is_ceil_of_optimal_times_factor_plus_slack(
    factor: str, slack: int, length: int, budget: int
) -> None:
    role = {**ROLE, "budget_factor": json.loads(factor), "budget_slack": slack}
    parsed = parse_template(with_theme(roles=[role])).themes[0].roles[0]
    assert parsed.budget(length) == budget
    assert parsed.budget_factor == Fraction(factor)


def test_a_defenders_convert_goal_is_written_task_side_first_and_has_no_budget() -> None:
    defend = {
        "role": "defend",
        "task_side": "black",
        "target_result": "draw",
        "goal": {"kind": "convert", "material": "KBvK"},
    }
    role = (
        parse_template(
            variant(
                material="KPvKB",
                themes=[{**THEME, "roles": [defend]}],
                representative_fen="3k4/8/8/3P4/8/8/6b1/4K3 w - - 0 1",
            )
        )
        .themes[0]
        .roles[0]
    )
    assert role.goal.material is not None
    assert role.goal.material.text == "KvKB"  # Black's bishop survives
    assert role.target_result is Result.DRAW
    assert not role.has_budget


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "Bad Id"},
        {"band": "Z"},
        {"material": "KQQQQQvK"},
        {"themes": []},
        {"themes": [THEME, THEME]},
        {"representative_fen": "8/8/8/8/8/8/8/K6k w - - 0 1"},  # wrong material
        {"representative_fen": "4k3/8/8/8/8/8/8/4K2P w - - 0 1"},  # pawn on rank 1: invalid
        {"surprise": True},
    ],
)
def test_malformed_templates_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(TemplateError):
        parse_template(variant(**changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "no spaces"},
        {"constraints": [{"name": "nope"}]},
        {"roles": []},
        {"roles": [ROLE, ROLE]},
        {"min_optimal_moves": 0},
        {"min_optimal_moves": 5, "max_optimal_moves": 3},
        {"featured": [{"fen": "7k/8/8/P7/1K6/8/8/8 w - - 0 1", "role": "sideways"}]},
        {"featured": [{"fen": "8/8/8/8/8/8/8/K6k w - - 0 1"}]},  # wrong material
        {"surprise": True},
    ],
)
def test_malformed_themes_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(TemplateError):
        parse_template(with_theme(**changes))


@pytest.mark.parametrize(
    "role",
    [
        {"role": "attack", "task_side": "black"},  # attack is played by white
        {"role": "defend", "task_side": "white"},
        {"target_result": "loss"},
        {"goal": {"kind": "hold"}},  # needs moves
        {"goal": {"kind": "convert", "material": "KQ"}},
        {"goal": {"kind": "teleport"}},
        {"budget_factor": 0.5},
        {"role": "defend", "task_side": "black", "target_result": "draw", "goal": {"kind": "mate"}},
    ],
)
def test_malformed_roles_are_rejected(role: dict[str, Any]) -> None:
    with pytest.raises(TemplateError):
        parse_template(with_theme(roles=[{**ROLE, **role}]))


def test_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"templates": [BASE, BASE]}), encoding="utf-8")
    with pytest.raises(TemplateError, match="duplicate"):
        load_templates(path)
    other = variant(id="other_group")  # same theme id in a second template
    path.write_text(json.dumps({"templates": [BASE, other]}), encoding="utf-8")
    with pytest.raises(TemplateError, match="theme id"):
        load_templates(path)


def test_the_index_is_ordered_by_band_then_catalog_order() -> None:
    specs = [
        variant(id="late", band="A"),
        variant(id="early_b", band="unrated"),
        variant(id="early_a", band="unrated"),
    ]
    templates = [parse_template(s) for s in specs]
    ids = [e["id"] for e in json.loads(render_index(templates))["endgames"]]
    assert ids == ["early_b", "early_a", "late"]
