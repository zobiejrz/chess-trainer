import uuid
from pathlib import Path

import pytest
import zstandard

from chess_trainer.setbuild.cli import main
from chess_trainer.setfile import decompress, read_set

CSV = """PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags
t1,4k3/8/8/8/8/8/8/4K2R b K - 0 1,e8d8 e1g1 d8e8 f1f8,2100,75,90,100,castling,,
t2,r3k3/8/8/8/8/8/8/4K3 w q - 0 1,e1d1 e8c8,1200,75,90,100,castling,,
t3,4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1,d7d5 e5d6,1600,75,90,100,enPassant,,
bad,4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 1,d7d5 e5e6 e8d8,1600,75,90,100,,,
t4,8/8/8/8/k6K/8/1p6/2N5 w - - 0 1,h4h5 b2c1r,1300,75,90,100,promotion,,
"""

PGN = """[Event "Endgames: Back rank"]
[FEN "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"]
[SetUp "1"]
[StudyName "Endgames"]
[ChapterName "Back rank"]
[Orientation "white"]

1. Rd8# *

[Event "Endgames: Castle"]
[FEN "r3k3/8/8/8/8/8/8/4K3 w q - 0 1"]
[SetUp "1"]
[StudyName "Endgames"]
[ChapterName "Castle"]
[Orientation "black"]

1. Kd1 O-O-O+ *
"""

SET_ID = "6f1c2a8e-3d4b-4e5f-8a9b-0c1d2e3f4a5b"


@pytest.fixture
def csv_file(tmp_path: Path) -> Path:
    path = tmp_path / "lichess_sample.csv"
    path.write_text(CSV, encoding="utf-8")
    return path


def test_from_lichess(csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out.wpset"
    status = main(
        [
            "from-lichess",
            str(csv_file),
            "-o",
            str(out),
            "--set-id",
            SET_ID,
            "--rating-tiers",
            "Easy:1500,Hard",
            "--license",
            "CC0-1.0",
            "--meta",
            "x-note=hello",
        ]
    )
    assert status == 0
    pset = read_set(out)
    assert pset.set_id == uuid.UUID(SET_ID)
    assert pset.name == "lichess_sample"
    assert pset.tiers == ("Easy", "Hard")
    assert [(s.label, s.count) for s in pset.sections] == [("Easy", 2), ("Hard", 2)]
    assert [p.setup_move.uci() for p in pset.puzzles] == ["e1d1", "h4h5", "e8d8", "d7d5"]
    assert [p.rating for p in pset.puzzles] == [1200, 1300, 2100, 1600]
    assert [p.themes for p in pset.puzzles] == [
        ("castling",),
        ("promotion",),
        ("castling",),
        ("enPassant",),
    ]
    assert pset.version_minor == 1
    assert pset.metadata == {"license": "CC0-1.0", "x-note": "hello"}
    captured = capsys.readouterr()
    assert "4 puzzles" in captured.out
    assert "bytes/puzzle" in captured.out
    assert "1 entries skipped" in captured.out
    assert "lichess_sample.csv:5 (bad)" in captured.err


def test_from_lichess_zst_and_limit(csv_file: Path, tmp_path: Path) -> None:
    zst = tmp_path / "puzzles.csv.zst"
    zst.write_bytes(zstandard.ZstdCompressor().compress(csv_file.read_bytes()))
    out = tmp_path / "out.wpset"
    assert main(["from-lichess", str(zst), "-o", str(out), "--limit", "2", "--name", "Two"]) == 0
    pset = read_set(out)
    assert len(pset.puzzles) == 2
    assert pset.name == "Two"
    assert pset.tiers == ("Puzzles",)


def test_strict_fails_on_bad_row(csv_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.wpset"
    assert main(["from-lichess", str(csv_file), "-o", str(out), "--strict"]) == 1
    assert not out.exists()


def test_build_is_deterministic(csv_file: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.wpset", tmp_path / "b.wpset"
    for out in (a, b):
        assert main(["from-lichess", str(csv_file), "-o", str(out), "--set-id", SET_ID]) == 0
    assert decompress(a.read_bytes()) == decompress(b.read_bytes())


def test_from_pgn(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pgn = tmp_path / "study.pgn"
    pgn.write_text(PGN, encoding="utf-8")
    out = tmp_path / "out.wpset"
    assert main(["from-pgn", str(pgn), "-o", str(out), "--section-size", "1"]) == 0
    pset = read_set(out)
    assert pset.name == "Endgames"
    assert [(s.label, s.count) for s in pset.sections] == [("Puzzles 1", 1), ("Puzzles 2", 1)]
    assert "1 puzzles got a synthesised setup move" in capsys.readouterr().out


def test_info(csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out.wpset"
    main(["from-lichess", str(csv_file), "-o", str(out), "--author", "Me"])
    capsys.readouterr()
    assert main(["info", str(out), "--list"]) == 0
    text = capsys.readouterr().out
    assert "puzzles   4 in 1 sections, 1 tiers" in text
    assert "version   1.1" in text
    assert "meta      author = Me" in text
    assert "ratings   1200-2100 (4 puzzles rated)" in text
    assert "themes    3: castling enPassant promotion" in text
    assert "e8d8 | e1g1 d8e8 f1f8  [2100]  castling" in text

    broken = tmp_path / "broken.wpset"
    broken.write_bytes(b"nope")
    assert main(["info", str(broken)]) == 1
    assert "invalid" in capsys.readouterr().out

    missing = tmp_path / "missing.wpset"
    assert main(["info", str(missing), str(out)]) == 1  # carries on with the next file
    text = capsys.readouterr().out
    assert f"{missing}: cannot read" in text and "puzzles   4 in 1 sections" in text


@pytest.mark.parametrize(
    "extra",
    [
        ["--rating-tiers", "Easy:1500,Hard", "--tier", "X"],
        ["--section-size", "0"],
        ["--limit", "0"],
        ["--meta", "novalue"],
    ],
)
def test_bad_options(csv_file: Path, tmp_path: Path, extra: list[str]) -> None:
    with pytest.raises(SystemExit):
        main(["from-lichess", str(csv_file), "-o", str(tmp_path / "o.wpset"), *extra])


def test_bad_rating_tiers(csv_file: Path, tmp_path: Path) -> None:
    args = ["from-lichess", str(csv_file), "-o", str(tmp_path / "o.wpset")]
    assert main([*args, "--rating-tiers", "Easy,Hard"]) == 2


def test_unreadable_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "o.wpset"
    assert main(["from-lichess", str(tmp_path / "missing.csv"), "-o", str(out)]) == 1
    latin1 = tmp_path / "latin1.csv"
    latin1.write_bytes("PuzzleId,FEN,Moves\nx,caf\xe9,\n".encode("latin-1"))
    assert main(["from-lichess", str(latin1), "-o", str(out)]) == 1
    assert capsys.readouterr().err.count("error:") == 2


# --- rebuilding over an existing file keeps its set id (§3.7, §10.1) -----------------------


def build(csv_file: Path, out: Path, *extra: str) -> int:
    return main(["from-lichess", str(csv_file), "-o", str(out), *extra])


def test_rebuild_with_ratings_keeps_the_set_id_of_a_file_without(
    csv_file: Path, tmp_path: Path
) -> None:
    unrated = tmp_path / "unrated.csv"
    rows = [line.split(",") for line in CSV.splitlines()]
    unrated.write_text("\n".join(",".join(r[:3]) for r in rows) + "\n", encoding="utf-8")
    out = tmp_path / "out.wpset"
    assert build(unrated, out) == 0
    first = read_set(out)
    assert first.version_minor == 0 and all(p.rating is None for p in first.puzzles)
    assert build(csv_file, out) == 0
    rebuilt = read_set(out)
    assert rebuilt.set_id == first.set_id and rebuilt.version_minor == 1
    assert [p.rating for p in rebuilt.puzzles] == [2100, 1200, 1600, 1300]


def test_rebuild_keeps_the_set_id_of_the_existing_file(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out.wpset"
    assert build(csv_file, out, "--name", "Tactics") == 0
    first = read_set(out)
    capsys.readouterr()
    assert build(csv_file, out, "--name", "Tactics, renamed", "--author", "Me") == 0
    rebuilt = read_set(out)
    assert rebuilt.set_id == first.set_id and rebuilt.name == "Tactics, renamed"
    assert f"set id    {first.set_id} (kept from the existing file)" in capsys.readouterr().out


def test_new_id_and_set_id_override_the_existing_file(csv_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.wpset"
    assert build(csv_file, out) == 0
    first = read_set(out).set_id
    assert build(csv_file, out, "--new-id") == 0
    assert read_set(out).set_id != first
    assert build(csv_file, out, "--set-id", SET_ID) == 0
    assert read_set(out).set_id == uuid.UUID(SET_ID)
    with pytest.raises(SystemExit):
        build(csv_file, out, "--new-id", "--set-id", SET_ID)


def test_changed_lines_are_refused_without_new_id(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out.wpset"
    assert build(csv_file, out) == 0
    before = out.read_bytes()
    header, *rows = CSV.splitlines()
    swapped = tmp_path / "swapped.csv"
    swapped.write_text("\n".join([header, rows[1], rows[0], *rows[2:]]) + "\n", encoding="utf-8")
    capsys.readouterr()
    assert build(swapped, out) == 1
    error = capsys.readouterr().err
    assert "different lines (line 1 differs)" in error and "--new-id" in error
    assert out.read_bytes() == before  # nothing written

    assert build(csv_file, out, "--limit", "2") == 1
    assert "line 3 was removed" in capsys.readouterr().err
    assert build(swapped, out, "--new-id") == 0


def test_only_an_opening_may_append_lines(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    puzzles = tmp_path / "puzzles.wpset"
    assert build(csv_file, puzzles, "--limit", "3") == 0
    capsys.readouterr()
    assert build(csv_file, puzzles) == 1
    assert "only an opening's lines can grow" in capsys.readouterr().err

    opening = tmp_path / "opening.wpset"
    assert build(csv_file, opening, "--limit", "3", "--meta", "opening.side=white") == 0
    first = read_set(opening)
    capsys.readouterr()
    assert build(csv_file, opening, "--meta", "opening.side=white") == 0
    grown = read_set(opening)
    assert grown.set_id == first.set_id and grown.puzzles[:3] == first.puzzles
    assert len(grown.puzzles) == 4
    assert "1 lines appended" in capsys.readouterr().out


def test_an_unreadable_existing_file_gets_a_new_id(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out.wpset"
    out.write_bytes(b"not a set")
    assert build(csv_file, out) == 0
    assert "not a readable set" in capsys.readouterr().err
    assert len(read_set(out).puzzles) == 4
