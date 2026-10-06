"""The pruned table set (scripts/select_tablebases.py, SPEC §12.10)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import chess
import chess.syzygy
import pytest

import select_tablebases as st
from chess_puzzle_trainer.tablebase import load_bundled_manifest
from endgames import posfile
from endgames.generator import Candidate, canonical
from endgames.template import parse_template
from fetch_tablebases import parse_manifest

ROOT = Path(__file__).resolve().parents[2]
ROLE = {
    "role": "attack",
    "task_side": "white",
    "target_result": "win",
    "goal": {"kind": "promote"},
}


def template_for(template_id: str, material: str, fen: str) -> object:
    return parse_template(
        {
            "id": template_id,
            "band": "E",
            "material": material,
            "representative_fen": fen,
            "themes": [{"id": template_id + "_theme", "constraints": [], "roles": [ROLE]}],
        }
    )


def write_type(directory: Path, template_id: str, material: str, fen: str) -> None:
    template = template_for(template_id, material, fen)
    board, key = canonical(chess.Board(fen))
    position = Candidate(board, template_id + "_theme", "attack", 3, 5, key)
    (directory / f"{template_id}.wpend").write_bytes(posfile.dumps(template, 1, [position]))  # type: ignore[arg-type]


DEV_MANIFEST = ROOT / "scripts" / "tablebases.sha256"
DEV_NAMES = sorted({n.rsplit(".", 1)[0] for n in parse_manifest(DEV_MANIFEST.read_text("utf-8"))})
DEV_CACHE = ROOT / "data" / "syzygy"


def test_the_dev_manifest_names_every_3_4_5_table() -> None:
    assert len(DEV_NAMES) == 145
    assert all(chess.syzygy.is_tablename(n) for n in DEV_NAMES)  # canonical names


@pytest.mark.parametrize(
    ("white", "black", "name"),
    [
        ("K", "KQ", "KQvK"),
        ("KQ", "KR", "KQvKR"),
        ("KR", "KQ", "KQvKR"),  # the colour swap is the same table
        ("KP", "KRP", "KRPvKP"),
        ("KPB", "KN", "KBPvKN"),  # pieces are sorted K Q R B N P
        ("KNN", "KP", "KNNvKP"),
        ("KP", "KP", "KPvKP"),
    ],
)
def test_normalize_gives_the_canonical_syzygy_name(white: str, black: str, name: str) -> None:
    assert st.normalize(white, black) == name
    assert st.normalize(black, white) == name


def test_every_bundled_name_is_its_own_canonical_form() -> None:
    for name in DEV_NAMES:
        white, black = name.split("v")
        assert st.normalize(white, black) == name
        assert st.normalize(black, white) == name


def test_the_closure_follows_captures_promotions_and_capture_promotions() -> None:
    assert st.closure(["KPvK"]) == {"KPvK", "KQvK", "KRvK", "KBvK", "KNvK"}
    assert {"KPvK", "KQvKP", "KQvK", "KBvKB", "KNvKN"} <= st.closure(["KPvKP"])
    assert "KQvKR" in st.closure(["KPvKR"])  # promote
    assert "KRvKR" not in st.closure(["KRvK"])  # nothing is ever added to a side
    assert st.closure(["KvK"]) == set()  # there is no table for two kings
    assert st.closure(["KQvK"]) == {"KQvK"}


def test_the_closure_matches_python_chess_for_every_table() -> None:
    for name in DEV_NAMES:
        assert st.closure([name]) == set(chess.syzygy.all_dependencies([name])), name


def test_a_closure_never_leaves_the_fetched_set() -> None:
    assert st.closure(DEV_NAMES) == set(DEV_NAMES)


def test_files_are_sorted_pairs() -> None:
    assert st.table_files({"KQvK", "KPvK"}) == ["KPvK.rtbw", "KPvK.rtbz", "KQvK.rtbw", "KQvK.rtbz"]


def test_serving_lists_the_types_that_can_reach_a_table() -> None:
    types = {"KPvK": {"pawn_type"}, "KRvK": {"rook_type"}}
    served = st.serving(types, st.closure(types))
    assert served["KQvK"] == ["pawn_type"]  # a rook cannot become a queen
    assert served["KPvK"] == ["pawn_type"]
    assert served["KRvK"] == ["pawn_type", "rook_type"]  # a pawn can promote to a rook


# --- on the committed state ------------------------------------------------------------------


def test_the_committed_manifest_matches_the_endgame_files() -> None:
    """Manifest and content cannot drift apart (a fast check; no dev cache needed)."""
    selection = st.select(st.DEFAULT_ENDGAMES)
    assert st.check(selection, st.DEFAULT_OUTPUT) == []
    assert st.main(["--check"]) == 0


def test_the_bundled_manifest_loads_and_no_table_is_bundled() -> None:
    files = load_bundled_manifest()
    selection = st.select(st.DEFAULT_ENDGAMES)
    assert [f.name for f in files] == selection.files
    assert sum(f.size for f in files) > 900_000_000  # why the tables are downloaded, not bundled
    shipped = {p.name for p in st.DEFAULT_OUTPUT.iterdir()}
    assert shipped == {st.MANIFEST_NAME}


def test_the_packaging_ships_the_manifest() -> None:
    spec = (ROOT / "packaging" / "chess-puzzle-trainer.spec").read_text(encoding="utf-8")
    assert re.search(r'collect_data_files\(\s*"chess_puzzle_trainer"', spec)
    assert "tablebases" not in spec.split("excludes", 1)[0]  # nothing filters the folder out
    wheel = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'packages = ["src/chess_puzzle_trainer"]' in wheel  # hatch ships the package's files
    manifest = st.DEFAULT_OUTPUT / st.MANIFEST_NAME
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(manifest)], cwd=ROOT, check=False
    ).returncode
    assert ignored in (1, 128)  # 1: not ignored (128: not a git checkout)


# --- build, check and verify on a tiny set -----------------------------------------------------


@pytest.fixture
def tiny(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A one-type endgames directory (a pawn about to promote) and the manifest directory."""
    if not (DEV_CACHE / "KPvK.rtbz").is_file():
        pytest.skip("no dev tablebase cache: run scripts/fetch_tablebases.py")
    endgames = tmp_path / "endgames"
    endgames.mkdir()
    write_type(endgames, "tiny", "KPvK", "8/P6k/8/8/8/8/8/K7 w - - 0 1")
    return endgames, tmp_path / "manifest", DEV_CACHE


def test_build_writes_only_the_manifest_and_check_agrees(tiny: tuple[Path, Path, Path]) -> None:
    endgames, output, dev = tiny
    selection = st.select(endgames)
    assert selection.tables == ["KBvK", "KNvK", "KPvK", "KQvK", "KRvK"]
    output.mkdir()
    (output / "KQQvK.rtbw").write_bytes(b"stale")  # a table from when they were bundled
    (output / "keep.txt").write_bytes(b"x")
    log = st.build(selection, dev, output)
    assert "removed KQQvK.rtbw" in log
    assert sorted(p.name for p in output.iterdir()) == ["keep.txt", st.MANIFEST_NAME]
    manifest = json.loads((output / st.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert [e["file"] for e in manifest["tables"]] == selection.files
    assert all(
        e["size"] == (dev / e["file"]).stat().st_size
        and e["sha256"] == st.sha256_of(dev / e["file"])
        for e in manifest["tables"]
    )
    (output / "keep.txt").unlink()
    assert st.check(selection, output, dev) == []
    assert st.check(selection, output) == []  # no dev cache needed


def test_check_reports_every_kind_of_drift(tiny: tuple[Path, Path, Path]) -> None:
    endgames, output, dev = tiny
    selection = st.select(endgames)
    st.build(selection, dev, output)
    manifest_path = output / st.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["tables"][0]["sha256"] = "0" * 64  # a wrong hash
    manifest["tables"][1]["size"] += 1  # a wrong size
    del manifest["tables"][2]  # a missing file
    manifest["tables"].append({"file": "KQQvK.rtbw", "size": 1, "sha256": "1" * 64})  # unneeded
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (output / "KPvK.rtbz").write_bytes(b"a table must not be bundled")
    problems = st.check(selection, output, dev)
    assert any("sha256 differs" in p and "KBvK.rtbw" in p for p in problems)
    assert any("size differs" in p and "KBvK.rtbz" in p for p in problems)
    assert any("lacks KNvK.rtbw" in p for p in problems)
    assert any("lists KQQvK.rtbw" in p for p in problems)
    assert any("KPvK.rtbz must not be bundled" in p for p in problems)
    assert any("not sorted" in p for p in problems)
    manifest_path.unlink()
    assert any("manifest.json is missing" in p for p in st.check(selection, output))


def test_a_changed_endgame_set_changes_the_selection(tiny: tuple[Path, Path, Path]) -> None:
    endgames, output, dev = tiny
    st.build(st.select(endgames), dev, output)
    write_type(endgames, "other", "KRvKP", "8/8/8/4k3/8/8/p7/K1R5 w - - 0 1")
    bigger = st.select(endgames)
    assert "KRvKP" in bigger.tables
    problems = st.check(bigger, output)
    assert any("lacks KRvKP.rtbw" in p for p in problems)


def test_staging_links_exactly_the_selected_files(
    tiny: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    endgames, _, dev = tiny
    selection = st.select(endgames)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "KQQvK.rtbw").write_bytes(b"left over")
    st.stage(selection, dev, stage)
    assert sorted(p.name for p in stage.iterdir()) == selection.files
    assert all((stage / f).stat().st_size == (dev / f).stat().st_size for f in selection.files)


def test_verification_passes_with_the_closure_and_finds_a_gap_without_it(
    tiny: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    endgames, _, dev = tiny
    stage = tmp_path / "stage"
    st.stage(st.select(endgames), dev, stage)
    found = st.verify(endgames, stage, jobs=1, playouts=5)
    assert found.gaps == []
    assert (found.positions, found.playouts) == (1, 5)
    assert found.children > 5
    for suffix in st.SUFFIXES:  # the pawn can underpromote to a knight
        (stage / ("KNvK" + suffix)).unlink()
    broken = st.verify(endgames, stage, jobs=1, playouts=5)
    assert broken.gaps
    assert any("KNvK" in gap for gap in broken.gaps)
    shutil.rmtree(stage)
