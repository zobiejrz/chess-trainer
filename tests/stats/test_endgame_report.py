"""Grouping and sorting the endgame statistics rows (src/chess_puzzle_trainer/stats)."""

import pytest

from chess_puzzle_trainer.endgames import BANDS, EndgameAggregate, EndgameEntry, Role
from chess_puzzle_trainer.stats import EndgameColumn, build_rows, group_by_band

FEN = "8/8/8/8/8/8/8/K6k w - - 0 1"


def entry(type_id: str, band: str) -> EndgameEntry:
    return EndgameEntry(type_id, band, f"endgames.{type_id}.name", "d", FEN, f"{type_id}.wpend")


INDEX = [
    entry("kqk", "unrated"),
    entry("e_kpk", "E"),
    entry("e_kpkp", "E"),
    entry("c_krpkr", "C"),
    entry("expert_kqpkq", "expert"),
]


def aggregate(type_id: str, role: Role = Role.ATTACK, **fields: object) -> EndgameAggregate:
    base: dict[str, object] = {
        "attempts": 4,
        "completed": 3,
        "failed": 1,
        "total_ms": 80_000,
        "best_ms": 12_000,
        "correct_moves": 20,
        "attempted_moves": 24,
        "learned": 0.7,
        "last_practiced_ms": 1,
    }
    return EndgameAggregate(type_id, role, **{**base, **fields})  # type: ignore[arg-type]


def names(groups: list) -> list[tuple[str | None, list[tuple[str, str]]]]:  # type: ignore[type-arg]
    return [(g.band, [(r.type_id, r.role.name) for r in g.rows]) for g in groups]


def test_rows_know_their_name_band_and_place_in_the_catalog() -> None:
    rows = build_rows([aggregate("e_kpkp"), aggregate("kqk")], INDEX)
    by_id = {r.type_id: r for r in rows}
    assert (by_id["e_kpkp"].band, by_id["e_kpkp"].name_key) == ("E", "endgames.e_kpkp.name")
    assert by_id["e_kpkp"].catalog_position == 2 and by_id["kqk"].catalog_position == 0


def test_bands_come_in_rating_order_and_empty_bands_are_left_out() -> None:
    rows = build_rows(
        [aggregate("expert_kqpkq"), aggregate("kqk"), aggregate("c_krpkr"), aggregate("e_kpk")],
        INDEX,
    )
    groups = group_by_band(rows)
    assert [g.band for g in groups] == ["unrated", "E", "C", "expert"]  # D, B, A have no row
    assert BANDS.index("unrated") < BANDS.index("E") < BANDS.index("C") < BANDS.index("expert")


def test_a_type_missing_from_the_index_is_kept_last_under_no_band() -> None:
    rows = build_rows([aggregate("gone_type"), aggregate("e_kpk")], INDEX)
    groups = group_by_band(rows)
    assert [g.band for g in groups] == ["E", None]
    [unknown] = groups[1].rows
    assert unknown.name_key is None and unknown.type_id == "gone_type"


def test_rows_are_sorted_within_each_band_by_the_chosen_column() -> None:
    rows = build_rows(
        [
            aggregate("e_kpk", learned=0.9, attempts=2, correct_moves=9, attempted_moves=10),
            aggregate("e_kpkp", learned=0.4, attempts=9, correct_moves=5, attempted_moves=10),
            aggregate(
                "e_kpk", Role.DEFEND, learned=0.6, attempts=5, correct_moves=7, attempted_moves=10
            ),
            aggregate("c_krpkr", learned=0.1),
        ],
        INDEX,
    )
    weakest = group_by_band(rows, EndgameColumn.LEARNED)
    assert names(weakest) == [
        ("E", [("e_kpkp", "ATTACK"), ("e_kpk", "DEFEND"), ("e_kpk", "ATTACK")]),
        ("C", [("c_krpkr", "ATTACK")]),  # bands keep their order whatever the sort
    ]
    strongest = group_by_band(rows, EndgameColumn.LEARNED, descending=True)
    assert [r.type_id for r in strongest[0].rows] == ["e_kpk", "e_kpk", "e_kpkp"]
    by_attempts = group_by_band(rows, EndgameColumn.ATTEMPTS, descending=True)
    assert [r.aggregate.attempts for r in by_attempts[0].rows] == [9, 5, 2]
    by_accuracy = group_by_band(rows, EndgameColumn.ACCURACY)
    assert [round(r.aggregate.accuracy, 1) for r in by_accuracy[0].rows] == [0.5, 0.7, 0.9]


def test_sorting_by_time_puts_a_missing_time_last_either_way_round() -> None:
    rows = build_rows(
        [
            aggregate("e_kpk", total_ms=40_000, best_ms=5_000),  # average 10 s
            aggregate("e_kpk", Role.DEFEND, total_ms=100_000, best_ms=None, completed=0, failed=4),
            aggregate("e_kpkp", total_ms=20_000, best_ms=2_000),  # average 5 s
        ],
        INDEX,
    )
    average = group_by_band(rows, EndgameColumn.AVERAGE_TIME)
    assert [r.aggregate.average_ms for r in average[0].rows] == [5_000, 10_000, 25_000]
    best = group_by_band(rows, EndgameColumn.BEST_TIME)
    assert [r.aggregate.best_ms for r in best[0].rows] == [2_000, 5_000, None]  # never completed


def test_ties_keep_catalog_order_then_attack_before_defend() -> None:
    rows = build_rows(
        [
            aggregate("e_kpkp"),
            aggregate("e_kpk", Role.DEFEND),
            aggregate("e_kpk", Role.ATTACK),
        ],
        INDEX,
    )
    for column in EndgameColumn:
        if column in (EndgameColumn.NAME, EndgameColumn.ROLE):
            continue
        groups = group_by_band(rows, column)
        assert names(groups) == [
            ("E", [("e_kpk", "ATTACK"), ("e_kpk", "DEFEND"), ("e_kpkp", "ATTACK")])
        ], column


def test_names_sort_by_what_is_displayed() -> None:
    rows = build_rows([aggregate("e_kpk"), aggregate("e_kpkp")], INDEX)
    shown = {"e_kpk": "Zebra", "e_kpkp": "apple"}
    groups = group_by_band(rows, EndgameColumn.NAME, name=lambda r: shown[r.type_id])
    assert [r.type_id for r in groups[0].rows] == ["e_kpkp", "e_kpk"]  # case-insensitive


@pytest.mark.parametrize("column", list(EndgameColumn))
def test_every_column_sorts_both_ways_without_error(column: EndgameColumn) -> None:
    rows = build_rows([aggregate("e_kpk"), aggregate("e_kpkp", featured_done=("x",))], INDEX)
    assert group_by_band(rows, column) and group_by_band(rows, column, descending=True)
