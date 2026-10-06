"""The position generator (scripts/endgames/generator.py, pipeline.py) on the dev tablebases."""

import copy
import random
from typing import Any

import chess
import pytest
from test_templates import BASE, THEME

from chess_puzzle_trainer.tablebase import Result, TablebaseService
from endgames.generator import (
    Candidate,
    GenerationError,
    GeneratorConfig,
    RoleResult,
    Sampler,
    canonical,
    generate_role,
    is_playable,
    judge,
    optimal_length,
    task_result,
    verify_featured,
)
from endgames.pipeline import allocate, build_template, diverse, select
from endgames.template import EndgameTemplate, Theme, parse_template

SMALL = GeneratorConfig(pool_target=12, sample_cap=20_000, min_positions=4, min_per_role=2)

MATE = {
    "role": "attack",
    "task_side": "white",
    "target_result": "win",
    "goal": {"kind": "mate"},
    "budget_slack": 2,
}
KQK: dict[str, Any] = {
    "id": "kqk_group",
    "band": "unrated",
    "material": "KQvK",
    "representative_fen": "8/8/8/4k3/8/8/2Q5/K7 w - - 0 1",
    "themes": [
        {
            "id": "kqk",
            "constraints": [{"name": "king_distance", "a": "wK", "b": "bK", "op": ">=", "n": 3}],
            "roles": [MATE],
            "min_optimal_moves": 4,
        }
    ],
}
KPK_THEME: dict[str, Any] = {
    "id": "kpk",
    "constraints": [
        {"name": "pawn_file", "kind": "rook"},
        {"name": "pawn_on_rank", "min": 4, "max": 6},
    ],
    "roles": [
        {
            "role": "attack",
            "task_side": "white",
            "target_result": "win",
            "goal": {"kind": "promote"},
        },
        {
            "role": "defend",
            "task_side": "black",
            "target_result": "draw",
            "goal": {"kind": "hold", "moves": 20},
        },
    ],
    "min_optimal_moves": 2,
}
KPK: dict[str, Any] = {**BASE, "id": "kpk_group", "themes": [KPK_THEME]}


def template(spec: dict[str, Any]) -> EndgameTemplate:
    return parse_template(copy.deepcopy(spec))


def first(t: EndgameTemplate) -> Theme:
    return t.themes[0]


def pools(spec: dict[str, Any], tb: TablebaseService) -> dict[str, RoleResult]:
    t = template(spec)
    seen: set[bytes] = set()
    return {
        r.role: generate_role(t, first(t), r, tb, random.Random(f"s/{r.role}"), SMALL, seen)
        for r in first(t).roles
    }


def test_sampled_placements_satisfy_the_constraints_and_are_legal() -> None:
    t = template(KPK)
    sampler = Sampler(t, first(t), chess.WHITE)
    rng = random.Random(1)
    boards = [s[1] for _ in range(3000) if (s := sampler.sample(rng)) is not None]
    assert len(boards) > 50
    for board in boards:
        assert t.material.matches(board)
        assert is_playable(board)
        assert board.turn == chess.WHITE  # the default: the task side moves
        pawn = board.pieces(chess.PAWN, chess.WHITE).pop()
        assert chess.square_file(pawn) in (0, 7)
        assert 3 <= chess.square_rank(pawn) <= 5
        assert chess.square_distance(board.king(True) or 0, board.king(False) or 0) >= 2


def test_unplayable_boards_are_rejected() -> None:
    assert not is_playable(chess.Board("4k3/8/8/8/8/8/8/4K2P w - - 0 1"))  # pawn on rank 1
    assert not is_playable(
        chess.Board("8/8/8/4k3/8/8/1Q6/K7 w - - 0 1")
    )  # side not to move in check
    assert not is_playable(chess.Board("k7/2Q5/1K6/8/8/8/8/8 b - - 0 1"))  # checkmate
    assert not is_playable(chess.Board("k7/8/1QK5/8/8/8/8/8 b - - 0 1"))  # stalemate
    assert is_playable(chess.Board("8/8/8/4k3/8/8/2Q5/K7 w - - 0 1"))


def test_canonical_form_is_shared_by_a_position_and_its_mirror() -> None:
    board = chess.Board("7k/8/8/P7/1K6/8/8/8 w - - 0 1")
    mirrored = board.transform(chess.flip_horizontal)
    assert canonical(board)[1] == canonical(mirrored)[1]
    assert canonical(board)[0] == canonical(mirrored)[0]


def test_every_candidate_has_the_target_result_and_a_consistent_budget(
    tb: TablebaseService,
) -> None:
    t = template(KPK)
    found = pools(KPK, tb)
    for role in first(t).roles:
        result = found[role.role]
        assert len(result.candidates) == result.accepted == SMALL.pool_target
        for c in result.candidates:
            assert task_result(tb, c.board, role.task_side) is role.target_result
            assert c.board.is_valid()
            assert c.theme == "kpk"
            if role.has_budget:
                assert c.budget == role.budget(c.optimal_length) >= c.optimal_length
                assert c.optimal_length >= first(t).min_optimal_moves
            else:
                assert (c.optimal_length, c.budget) == (20, 0)
            assert canonical(c.board)[1] == c.key


def test_generation_is_deterministic_for_a_fixed_seed(tb: TablebaseService) -> None:
    t = template(KPK)
    one = build_template(t, tb, seed=7, generator_version=1, config=SMALL)
    two = build_template(t, tb, seed=7, generator_version=1, config=SMALL)
    other = build_template(t, tb, seed=8, generator_version=1, config=SMALL)
    assert one.payload == two.payload
    assert one.data() == two.data()
    assert one.payload != other.payload


def test_positions_are_unique_under_the_horizontal_flip(tb: TablebaseService) -> None:
    built = build_template(template(KPK), tb, seed=3, generator_version=1, config=SMALL)
    keys = [canonical(p.board)[1] for p in built.positions]
    assert len(set(keys)) == len(keys)


def test_trivial_positions_are_rejected(tb: TablebaseService) -> None:
    t = template({**BASE, "themes": [{**THEME, "min_optimal_moves": 3}]})
    role = first(t).roles[0]
    assert judge(tb, first(t), role, chess.Board("8/P6k/8/8/8/8/8/K7 w - - 0 1")) is None  # at once
    assert judge(tb, first(t), role, chess.Board("7k/8/8/P7/1K6/8/8/8 w - - 0 1")) is not None


def test_an_immediate_capture_that_converts_is_trivial(tb: TablebaseService) -> None:
    convert = {**MATE, "goal": {"kind": "convert", "material": "KQvK"}}
    t = template(
        {
            **KQK,
            "material": "KQvKR",
            "representative_fen": "8/8/8/3k4/8/2r5/8/KQ6 w - - 0 1",
            "themes": [{**KQK["themes"][0], "roles": [convert], "min_optimal_moves": 1}],
        }
    )
    role = first(t).roles[0]
    fork = chess.Board("8/8/8/8/6k1/8/8/KQ2r3 w - - 0 1")
    assert optimal_length(tb, fork, role) == (1, True)  # Qxe1
    assert judge(tb, first(t), role, fork) is None
    # The fastest win here mates with the rook still on the board: no budget exists.
    board = chess.Board("8/8/8/3k4/8/2r5/8/KQ6 w - - 0 1")
    assert task_result(tb, board, chess.WHITE) is Result.WIN
    assert optimal_length(tb, board, role) is None


def test_optimal_length_is_the_users_moves_to_mate(tb: TablebaseService) -> None:
    role = first(template(KQK)).roles[0]
    assert optimal_length(tb, chess.Board("k7/8/1K6/8/8/8/8/6Q1 w - - 0 1"), role) == (1, False)
    # DTZ 13 plies to mate with White to move: 7 white moves.
    assert optimal_length(tb, chess.Board("4k3/8/8/8/8/8/8/KQ6 w - - 0 1"), role) == (7, False)


def test_the_maximum_length_rejects_long_wins(tb: TablebaseService) -> None:
    long_win = chess.Board("4k3/8/8/8/8/8/8/KQ6 w - - 0 1")
    for maximum, accepted in ((6, False), (7, True)):
        t = template({**KQK, "themes": [{**KQK["themes"][0], "max_optimal_moves": maximum}]})
        assert (judge(tb, first(t), first(t).roles[0], long_win) is not None) is accepted


def test_a_defenders_convert_goal_is_searched(tb: TablebaseService) -> None:
    """Black's king inside the pawn's square can catch it."""
    defend = {
        "role": "defend",
        "task_side": "black",
        "target_result": "draw",
        "goal": {"kind": "convert", "material": "KvK"},
    }
    t = template({**BASE, "themes": [{**THEME, "roles": [defend], "min_optimal_moves": 1}]})
    role = first(t).roles[0]
    caught = chess.Board("8/8/8/8/4k3/8/3P4/7K b - - 0 1")
    assert task_result(tb, caught, chess.BLACK) is Result.DRAW
    found = optimal_length(tb, caught, role)
    assert found is not None
    assert found[0] >= 2
    assert judge(tb, first(t), role, caught) == (found[0], 0)  # no budget for a defender
    escaped = chess.Board("8/8/8/7k/8/8/P7/7K b - - 0 1")  # the king is too far: White wins
    assert task_result(tb, escaped, chess.BLACK) is Result.LOSS
    assert judge(tb, first(t), role, escaped) is None


def test_hold_goals_need_something_to_get_wrong(tb: TablebaseService) -> None:
    t = template(KPK)
    defend = first(t).roles[1]
    drawn = chess.Board("8/2K5/8/Pk6/8/8/8/8 b - - 0 1")  # some king moves lose
    assert task_result(tb, drawn, chess.BLACK) is Result.DRAW
    assert judge(tb, first(t), defend, drawn) == (20, 0)
    assert judge(tb, first(t), defend, chess.Board("7k/8/8/P7/1K6/8/8/8 w - - 0 1")) is None  # won
    assert judge(tb, first(t), defend, chess.Board("1k6/8/8/P7/1K6/8/8/8 b - - 0 1")) is None


def test_signatures_filter_positions(tb: TablebaseService) -> None:
    """Mutual zugzwang: the result must change when the other side is to move."""
    flips = {"name": "result_flips_with_side_to_move"}
    plain = template({**BASE, "themes": [{**THEME, "constraints": []}]})
    signed = template({**BASE, "themes": [{**THEME, "constraints": [flips]}]})
    role = first(plain).roles[0]
    wins = chess.Board("4k3/8/4K3/4P3/8/8/8/8 w - - 0 1")  # White wins with either side to move
    assert judge(tb, first(plain), role, wins) is not None
    assert judge(tb, first(signed), role, wins) is None
    zugzwang = chess.Board("8/8/8/4k3/8/4K3/4P3/8 w - - 0 1")  # White to move only draws...
    assert task_result(tb, zugzwang, chess.WHITE) is Result.DRAW
    other = zugzwang.copy()
    other.turn = chess.BLACK  # ... while with Black to move White wins
    assert task_result(tb, other, chess.WHITE) is Result.WIN
    assert judge(tb, first(signed), role, other) is not None  # the result does flip
    assert judge(tb, first(signed), role, zugzwang) is None  # not the target result


def test_featured_positions_are_verified(tb: TablebaseService) -> None:
    lucena = "1K1k4/1P6/8/8/8/8/r7/2R5 w - - 0 1"
    spec = {
        **BASE,
        "id": "luc",
        "material": "KRPvKR",
        "representative_fen": lucena,
        "themes": [
            {
                **THEME,
                "constraints": [],
                "min_optimal_moves": 3,
                "featured": [{"fen": lucena, "hint_key": "endgames.luc.hint"}],
            }
        ],
    }
    featured = verify_featured(tb, template(spec), set())
    assert [(c.featured, c.hint_key, c.role, c.theme) for c in featured] == [
        (True, "endgames.luc.hint", "attack", "demo")
    ]
    assert featured[0].optimal_length >= 3
    spec["themes"][0]["min_optimal_moves"] = 99
    with pytest.raises(GenerationError, match="featured"):
        verify_featured(tb, template(spec), set())


def test_a_too_tight_template_fails_naming_it_and_its_acceptance(tb: TablebaseService) -> None:
    tight = copy.deepcopy(KQK)
    tight["id"] = "tight_one"
    tight["themes"][0]["constraints"] = [
        {"name": "king_distance", "a": "wK", "b": "bK", "op": "==", "n": 7},
        {"name": "king_distance", "a": "wQ", "b": "bK", "op": "==", "n": 7},
    ]
    with pytest.raises(GenerationError, match=r"tight_one.*Acceptance.*kqk/attack"):
        build_template(template(tight), tb, 1, 1, GeneratorConfig(pool_target=5, sample_cap=500))


# --- selection (no tablebases) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("available", "total", "expected"),
    [
        ({"attack": 150}, 100, {"attack": 100}),
        ({"attack": 150, "defend": 150}, 100, {"attack": 50, "defend": 50}),
        ({"attack": 150, "defend": 30}, 100, {"attack": 70, "defend": 30}),
        ({"attack": 12, "defend": 7}, 100, {"attack": 12, "defend": 7}),
        ({"a": 80, "b": 80, "c": 5}, 50, {"a": 23, "b": 22, "c": 5}),
    ],
)
def test_allocation_splits_evenly_and_hands_a_short_shares_on(
    available: dict[str, int], total: int, expected: dict[str, int]
) -> None:
    assert allocate(available, total) == expected


def fake(role: str, file: int, length: int, index: int, theme: str = "kpk") -> Candidate:
    board = chess.Board(None)
    board.set_piece_at(chess.A1 + index % 6, chess.Piece(chess.KING, chess.WHITE))
    board.set_piece_at(chess.H8, chess.Piece(chess.KING, chess.BLACK))
    board.set_piece_at(chess.square(file, 3), chess.Piece(chess.PAWN, chess.WHITE))
    return Candidate(board, theme, role, length, length, bytes([index % 256, index // 256]))


def result(theme: str, role: str, found: list[Candidate]) -> RoleResult:
    return RoleResult(theme, role, found, len(found), 10, len(found))


def test_diversity_spreads_over_pawn_files_and_lengths() -> None:
    pool = [fake("attack", 0, 10, i) for i in range(60)]  # a crowd of near-identical ones
    pool += [fake("attack", f, 10 + f, 100 + f) for f in (1, 2, 3)]
    chosen = diverse(pool, 6)
    assert {chess.square_file(next(iter(c.board.pieces(chess.PAWN, True)))) for c in chosen} >= {
        0,
        1,
        2,
        3,
    }
    assert diverse(pool, 6) == chosen  # deterministic
    assert diverse(pool[:4], 6) == pool[:4]


def test_selection_mixes_themes_and_roles_featured_first_and_enforces_minimums() -> None:
    t = template({**KPK, "themes": [KPK_THEME, {**KPK_THEME, "id": "kpk_two"}], "id": "two_themes"})
    config = GeneratorConfig(max_positions=16, min_positions=6, min_per_role=3)
    results = [
        result("kpk", "attack", [fake("attack", i % 4, 5 + i, i) for i in range(20)]),
        result("kpk", "defend", [fake("defend", i % 4, 20, 50 + i, "kpk") for i in range(20)]),
        result(
            "kpk_two",
            "attack",
            [fake("attack", i % 4, 5 + i, 100 + i, "kpk_two") for i in range(3)],
        ),
        result(
            "kpk_two", "defend", [fake("defend", i % 4, 20, 150 + i, "kpk_two") for i in range(20)]
        ),
    ]
    star = Candidate(chess.Board(), "kpk", "defend", 20, 0, b"\xff", featured=True)
    chosen = select(t, [star], results, config)
    assert chosen[0] is star
    assert len(chosen) == 16
    counts = {(c.theme, c.role) for c in chosen}
    assert counts == {
        ("kpk", "attack"),
        ("kpk", "defend"),
        ("kpk_two", "attack"),
        ("kpk_two", "defend"),
    }
    assert sum(1 for c in chosen if c.role == "attack") == 8  # split evenly between roles
    assert sum(1 for c in chosen if c.theme == "kpk_two" and c.role == "attack") == 3  # all it has
    assert sum(1 for c in chosen if c.theme == "kpk" and c.role == "attack") == 5  # rest goes on
    assert [r.selected for r in results] == [5, 4, 3, 4]  # the featured one counts for kpk/defend


def test_selection_fails_on_a_short_role_or_a_silent_theme() -> None:
    t = template({**KPK, "themes": [KPK_THEME, {**KPK_THEME, "id": "kpk_two"}], "id": "g"})
    config = GeneratorConfig(max_positions=16, min_positions=6, min_per_role=3)
    with pytest.raises(GenerationError, match="themes with none"):
        select(
            t,
            [],
            [
                result("kpk", "attack", [fake("attack", 0, 5 + i, i) for i in range(9)]),
                result("kpk", "defend", [fake("defend", 0, 20, 50 + i) for i in range(9)]),
                result("kpk_two", "attack", []),
                result("kpk_two", "defend", []),
            ],
            config,
        )
    with pytest.raises(GenerationError, match=r"only|positions"):
        select(t, [], [result("kpk", "attack", [fake("attack", 0, 5, 1)])], config)
