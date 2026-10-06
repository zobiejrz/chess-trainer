"""Endgame templates: the catalog the generator works from (`templates.json`).

A template is an *endgame type*: one rating band and one material, with one position file.
It holds one or more *themes*, each a recipe: the placements that make it thematic
(`constraints`, predicates and tablebase signatures), what the user does in it (`roles`) and
how deep it must be. A drill mixes the themes of its template; each stored position records
its theme, role and goal. Adding an endgame type or theme is adding JSON, no code.

`task_side` is the side the user plays; stored positions are canonical, with the template's
White (the stronger side) on White, so an attack role (task side White, target WIN) and a
defend role (task side Black, target DRAW) are the two kinds. Goals: `mate`, `promote`
(optional `piece`, default Q), `convert` (the `material` to reach, written task side first)
and `hold` (`moves` of the user's moves). Mating, promoting and converting goals with target
WIN get a move budget `ceil(optimal * factor) + slack`; a hold goal, or a convert goal of a
defender, has none.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, cast

import chess

from chess_puzzle_trainer.tablebase import Result
from endgames.material import Material, MaterialError, parse_material, slots_of
from endgames.predicates import Predicate, PredicateError, TablebasePredicate, build_predicate

BANDS = ("unrated", "E", "D", "C", "B", "A", "expert")
"""Rating bands, easiest first: the index's display order."""

DEFAULT_TEMPLATES = Path(__file__).resolve().parent / "templates.json"
_ROLE_NAMES = ("attack", "defend")
_GOAL_KINDS = ("mate", "promote", "convert", "hold")
_PIECE_LETTERS = {"Q": chess.QUEEN, "R": chess.ROOK, "B": chess.BISHOP, "N": chess.KNIGHT}


class TemplateError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Goal:
    kind: Literal["mate", "promote", "convert", "hold"]
    moves: int = 0
    material: Material | None = None
    """For `convert`: the material to reach, canonical colours (White is the stronger side)."""
    piece: chess.PieceType = chess.QUEEN


@dataclass(frozen=True, slots=True)
class RoleSpec:
    role: Literal["attack", "defend"]
    task_side: chess.Color
    target_result: Result
    goal: Goal
    budget_factor: Fraction = Fraction(1)
    budget_slack: int = 0

    @property
    def has_budget(self) -> bool:
        return self.goal.kind != "hold" and self.target_result is Result.WIN

    def budget(self, optimal_length: int) -> int:
        """The user's move limit: `ceil(optimal * factor) + slack`."""
        scaled = optimal_length * self.budget_factor
        return -(-scaled.numerator // scaled.denominator) + self.budget_slack


@dataclass(frozen=True, slots=True)
class Featured:
    """A hand-picked position, verified by the generator (legal, target result, not trivial)."""

    fen: str
    hint_key: str | None = None
    role: str | None = None


@dataclass(frozen=True, slots=True)
class Theme:
    id: str
    constraints: tuple[Predicate, ...]
    signatures: tuple[TablebasePredicate, ...]
    roles: tuple[RoleSpec, ...]
    min_optimal_moves: int
    max_optimal_moves: int | None
    featured: tuple[Featured, ...]


@dataclass(frozen=True, slots=True)
class EndgameTemplate:
    id: str
    band: str
    material: Material
    themes: tuple[Theme, ...]
    representative_fen: str

    @property
    def name_key(self) -> str:
        return f"endgames.{self.id}.name"

    @property
    def description_key(self) -> str:
        return f"endgames.{self.id}.description"

    @property
    def roles(self) -> tuple[str, ...]:
        """The kinds of role any theme offers, attack first."""
        kinds = {r.role for theme in self.themes for r in theme.roles}
        return tuple(r for r in _ROLE_NAMES if r in kinds)


# --- loading -------------------------------------------------------------------------------


def _expect(spec: dict[str, Any], allowed: set[str], where: str) -> None:
    extra = set(spec) - allowed
    if extra:
        raise TemplateError(f"{where}: unknown keys {sorted(extra)}")


def _board_for(fen: str, material: Material, where: str) -> chess.Board:
    try:
        board = chess.Board(fen)
    except ValueError as exc:
        raise TemplateError(f"{where}: bad FEN {fen!r}: {exc}") from None
    if board.castling_rights or not board.is_valid():
        raise TemplateError(f"{where}: {fen!r} is not a legal castling-free position")
    if not material.matches(board):
        raise TemplateError(f"{where}: {fen!r} does not have the material {material.text}")
    return board


def _goal(spec: dict[str, Any], task_side: chess.Color, where: str) -> Goal:
    _expect(spec, {"kind", "moves", "material", "piece"}, where)
    kind = spec.get("kind")
    if kind not in _GOAL_KINDS:
        raise TemplateError(f"{where}: goal kind must be one of {_GOAL_KINDS}")
    if kind == "hold":
        moves = spec.get("moves")
        if type(moves) is not int or not 1 <= moves <= 100:
            raise TemplateError(f"{where}: hold needs 'moves' in 1..100")
        return Goal("hold", moves=moves)
    if kind == "convert":
        try:
            target = parse_material(str(spec.get("material")))
        except MaterialError as exc:
            raise TemplateError(f"{where}: {exc}") from None
        if task_side == chess.BLACK:  # written task side first; stored with White first
            target = Material(target.black, target.white)
        return Goal("convert", material=target)
    if kind == "promote":
        letter = spec.get("piece", "Q")
        if letter not in _PIECE_LETTERS:
            raise TemplateError(f"{where}: piece must be one of {sorted(_PIECE_LETTERS)}")
        return Goal("promote", piece=_PIECE_LETTERS[letter])
    return Goal("mate")


def _role(spec: dict[str, Any], where: str) -> RoleSpec:
    _expect(
        spec,
        {"role", "task_side", "target_result", "goal", "budget_factor", "budget_slack"},
        where,
    )
    role = spec.get("role")
    if role not in _ROLE_NAMES:
        raise TemplateError(f"{where}: role must be one of {_ROLE_NAMES}")
    task_side = {"white": chess.WHITE, "black": chess.BLACK}.get(str(spec.get("task_side")))
    if task_side is None or task_side != (role == "attack"):
        raise TemplateError(f"{where}: an attack role is played by white, a defend role by black")
    target = {"win": Result.WIN, "draw": Result.DRAW}.get(str(spec.get("target_result")))
    if target is None:
        raise TemplateError(f"{where}: target_result must be 'win' or 'draw'")
    goal = _goal(spec.get("goal", {}), task_side, f"{where}.goal")
    if goal.kind in ("mate", "promote") and target is not Result.WIN:
        raise TemplateError(f"{where}: a {goal.kind} goal needs target_result 'win'")
    factor = Fraction(str(spec.get("budget_factor", 1)))
    slack = spec.get("budget_slack", 0)
    if factor < 1 or type(slack) is not int or slack < 0:
        raise TemplateError(f"{where}: budget_factor must be >= 1 and budget_slack >= 0")
    return RoleSpec(cast(Any, role), task_side, target, goal, factor, slack)


def _theme(spec: dict[str, Any], material: Material, where: str) -> Theme:
    theme_id = spec.get("id")
    if not isinstance(theme_id, str) or not theme_id.replace("_", "").isalnum():
        raise TemplateError(f"{where}: bad theme id {theme_id!r}")
    where = f"{where}.{theme_id}"
    _expect(
        spec,
        {"id", "constraints", "roles", "min_optimal_moves", "max_optimal_moves", "featured"},
        where,
    )
    slots = slots_of(material)
    try:
        built = [build_predicate(c, slots) for c in spec.get("constraints", [])]
    except PredicateError as exc:
        raise TemplateError(f"{where}: {exc}") from None
    constraints = tuple(c for c in built if isinstance(c, Predicate))
    signatures = tuple(c for c in built if isinstance(c, TablebasePredicate))
    if not any(c.name == "side_to_move" for c in constraints):
        default = build_predicate({"name": "side_to_move"}, slots)
        assert isinstance(default, Predicate)
        constraints += (default,)

    roles = tuple(_role(r, f"{where}.roles") for r in spec.get("roles", []))
    if not roles or len({r.role for r in roles}) != len(roles):
        raise TemplateError(f"{where}: needs one or two roles, each of a different kind")
    minimum = spec.get("min_optimal_moves", 1)
    maximum = spec.get("max_optimal_moves")
    if type(minimum) is not int or minimum < 1:
        raise TemplateError(f"{where}: min_optimal_moves must be a positive integer")
    if maximum is not None and (type(maximum) is not int or maximum < minimum):
        raise TemplateError(f"{where}: max_optimal_moves must be an integer >= the minimum")

    featured = []
    for index, raw in enumerate(spec.get("featured", [])):
        _expect(raw, {"fen", "hint_key", "role"}, f"{where}.featured[{index}]")
        _board_for(str(raw.get("fen")), material, f"{where}.featured[{index}]")
        if raw.get("role") not in (None, *_ROLE_NAMES):
            raise TemplateError(f"{where}.featured[{index}]: unknown role")
        featured.append(Featured(raw["fen"], raw.get("hint_key"), raw.get("role")))
    return Theme(theme_id, constraints, signatures, roles, minimum, maximum, tuple(featured))


def parse_template(spec: dict[str, Any]) -> EndgameTemplate:
    template_id = spec.get("id")
    if not isinstance(template_id, str) or not template_id.replace("_", "").isalnum():
        raise TemplateError(f"bad template id {template_id!r}")
    where = f"template {template_id}"
    _expect(spec, {"id", "band", "material", "themes", "representative_fen"}, where)
    band = spec.get("band")
    if band not in BANDS:
        raise TemplateError(f"{where}: band must be one of {BANDS}")
    try:
        material = parse_material(str(spec.get("material")))
    except MaterialError as exc:
        raise TemplateError(f"{where}: {exc}") from None
    themes = tuple(_theme(t, material, where) for t in spec.get("themes", []))
    if not themes:
        raise TemplateError(f"{where}: needs at least one theme")
    if len({t.id for t in themes}) != len(themes):
        raise TemplateError(f"{where}: duplicate theme id")
    representative = _board_for(str(spec.get("representative_fen")), material, where)
    return EndgameTemplate(template_id, band, material, themes, representative.fen())


def load_templates(path: Path = DEFAULT_TEMPLATES) -> tuple[EndgameTemplate, ...]:
    """The catalog, in file order; any problem is a `TemplateError` naming the template."""
    data = json.loads(path.read_text(encoding="utf-8"))
    templates = tuple(parse_template(spec) for spec in data["templates"])
    ids = [t.id for t in templates]
    if len(set(ids)) != len(ids):
        raise TemplateError("duplicate template id")
    themes = [t.id for template in templates for t in template.themes]
    if len(set(themes)) != len(themes):
        raise TemplateError("a theme id is used by two templates")
    return templates
