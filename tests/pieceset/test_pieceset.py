import json
import logging
import re
import shutil
import struct
import zlib
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.pieceset import (
    DEFAULT_PIECE_SET,
    PIECE_KEYS,
    ImageFormat,
    PieceSetError,
    PieceSetScan,
    bundled_piece_set,
    load_piece_set,
    piece_key,
    scan_piece_sets,
)
from chess_trainer.pieceset.folder import MAX_IMAGE_BYTES, bundled_pieces_root
from chess_trainer.settings import Settings, load_settings, save_settings

BUNDLED = ["cburnett", "celtic", "chessnut", "kiwen-suwi", "rhosgfx", "spatial"]

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 45 45"><circle r="9"/></svg>'


def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    rows = b"".join(b"\0" + b"\0" * 4 * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def make_set(root: Path, piece_set_id: str = "mine", /, **manifest: object) -> Path:
    folder = root / piece_set_id
    folder.mkdir(parents=True)
    content = {"format": 1, "name": "Mine", "license": "CC0-1.0", **manifest}
    (folder / "manifest.json").write_text(json.dumps(content), encoding="utf-8")
    for key in PIECE_KEYS:
        (folder / f"{key}.svg").write_bytes(SVG)
    return folder


def test_piece_key() -> None:
    assert piece_key(chesscore.Piece(chesscore.KNIGHT, chesscore.WHITE)) == "wN"
    assert piece_key(chesscore.Piece(chesscore.KING, chesscore.BLACK)) == "bK"
    assert PIECE_KEYS == ("wP", "wN", "wB", "wR", "wQ", "wK", "bP", "bN", "bB", "bR", "bQ", "bK")


def test_bundled_cburnett() -> None:
    piece_set = bundled_piece_set()
    assert piece_set.id == DEFAULT_PIECE_SET == "cburnett"
    assert piece_set.bundled
    assert "BSD-3-Clause" in piece_set.license
    assert set(piece_set.images) == set(PIECE_KEYS)
    assert all(image.format is ImageFormat.SVG for image in piece_set.images.values())
    assert piece_set.image(chesscore.Piece(chesscore.QUEEN, chesscore.BLACK)).file_name == "bQ.svg"


@pytest.mark.parametrize("piece_set_id", BUNDLED)
def test_bundled_set_has_licence_file(piece_set_id: str) -> None:
    piece_set = bundled_piece_set(piece_set_id)
    assert piece_set.author and piece_set.source
    text = bundled_pieces_root().joinpath(piece_set_id, "LICENSE.md").read_text(encoding="utf-8")
    assert piece_set.name in text
    for key in PIECE_KEYS:
        assert f"`{key}.svg`" in text


def test_bundled_sets_are_all_svg() -> None:
    sets = scan_piece_sets(None).sets
    assert list(sets) == BUNDLED
    for piece_set in sets.values():
        assert piece_set.bundled and set(piece_set.images) == set(PIECE_KEYS)
        assert all(image.format is ImageFormat.SVG for image in piece_set.images.values())


def test_load_user_set_with_files_mapping(tmp_path: Path) -> None:
    folder = make_set(tmp_path, author="Me", source="https://example.org", files={"wK": "king.png"})
    (folder / "king.png").write_bytes(png(128, 128))
    piece_set = load_piece_set(folder)
    assert (piece_set.id, piece_set.name, piece_set.author) == ("mine", "Mine", "Me")
    assert not piece_set.bundled
    assert piece_set.images["wK"].format is ImageFormat.PNG
    assert piece_set.images["wK"].file_name == "king.png"


def test_unknown_manifest_keys_are_ignored(tmp_path: Path) -> None:
    load_piece_set(make_set(tmp_path, extra={"anything": 1}))


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ({"format": 2}, "unsupported manifest format 2"),
        ({"format": True}, "unsupported manifest format True"),
        ({"format": None}, "unsupported manifest format None"),
        ({"name": " "}, "'name' is required"),
        ({"license": None}, "'license' is required"),
        ({"author": 3}, "'author' must be a string"),
        ({"files": []}, "'files' must be an object"),
        ({"files": {"wX": "x.svg"}}, "unknown piece key 'wX'"),
        ({"files": {"wK": "../wK.svg"}}, "plain file name"),
        ({"files": {"wK": "sub\\wK.svg"}}, "plain file name"),
        ({"files": {"wK": ".hidden.svg"}}, "plain file name"),
        ({"files": {"wK": "wK.gif"}}, "not an .svg or .png file"),
        ({"files": {"wK": "absent.svg"}}, "wK: 'absent.svg' is missing"),
    ],
)
def test_invalid_manifest(tmp_path: Path, manifest: dict[str, object], message: str) -> None:
    folder = make_set(tmp_path, **manifest)
    with pytest.raises(PieceSetError, match=re.escape(message)):
        load_piece_set(folder)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<svg", "not well-formed XML"),
        (b"<html/>", "root element is not <svg>"),
        (b"x" * (MAX_IMAGE_BYTES + 1), "larger than"),
    ],
)
def test_invalid_svg(tmp_path: Path, data: bytes, message: str) -> None:
    folder = make_set(tmp_path)
    (folder / "bN.svg").write_bytes(data)
    with pytest.raises(PieceSetError, match=f"bN: 'bN.svg'.*{message}"):
        load_piece_set(folder)


def test_rescans_reuse_verdicts_but_see_edits(tmp_path: Path) -> None:
    """Images are validated once per content: a bad one stays bad on every scan, an edited
    one is judged afresh."""
    folder = make_set(tmp_path)
    (folder / "bN.svg").write_bytes(b"<svg")
    for _ in range(2):
        with pytest.raises(PieceSetError, match="not well-formed XML"):
            load_piece_set(folder)
    (folder / "bN.svg").write_bytes(SVG.replace(b"9", b"8"))  # same size, new content
    assert load_piece_set(folder).images["bN"].data == SVG.replace(b"9", b"8")
    (folder / "bN.svg").write_bytes(b"<html/>")
    with pytest.raises(PieceSetError, match="root element"):
        load_piece_set(folder)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (SVG, "not a PNG file"),
        (png(128, 130), "128x130, must be square"),
        (png(64, 64), "at least 128 px"),
    ],
)
def test_invalid_png(tmp_path: Path, data: bytes, message: str) -> None:
    folder = make_set(tmp_path, files={"bN": "bN.png"})
    (folder / "bN.png").write_bytes(data)
    with pytest.raises(PieceSetError, match=message):
        load_piece_set(folder)


def test_missing_or_broken_manifest(tmp_path: Path) -> None:
    folder = make_set(tmp_path)
    (folder / "manifest.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(PieceSetError, match="JSON object"):
        load_piece_set(folder)
    (folder / "manifest.json").write_bytes(b"{\xff")
    with pytest.raises(PieceSetError, match="not valid UTF-8 JSON"):
        load_piece_set(folder)
    (folder / "manifest.json").unlink()
    with pytest.raises(PieceSetError, match=r"manifest\.json is missing"):
        load_piece_set(folder)


def test_invalid_folder_id(tmp_path: Path) -> None:
    with pytest.raises(PieceSetError, match="not a valid id"):
        load_piece_set(make_set(tmp_path, "My Set"))


def test_scan(tmp_path_factory: pytest.TempPathFactory, tmp_path: Path) -> None:
    make_set(tmp_path, "mine")
    make_set(tmp_path, "broken", format=9)
    make_set(tmp_path, ".hidden")
    shutil.copytree(make_set(tmp_path_factory.mktemp("elsewhere")), tmp_path / DEFAULT_PIECE_SET)
    (tmp_path / "stray.txt").write_text("not a folder", encoding="utf-8")

    scan = scan_piece_sets(tmp_path)

    assert list(scan.sets) == [*BUNDLED, "mine"]
    assert scan.sets["cburnett"].bundled
    problems = {problem.name: problem for problem in scan.problems}
    assert set(problems) == {"broken", "cburnett"}
    assert problems["broken"].folder == tmp_path / "broken"
    assert "unsupported manifest format" in problems["broken"].message
    assert "already used by a bundled piece set" in problems["cburnett"].message


def test_scan_without_user_dir(tmp_path: Path) -> None:
    assert list(scan_piece_sets(None).sets) == BUNDLED
    assert list(scan_piece_sets(tmp_path / "absent").sets) == BUNDLED


def test_resolve_falls_back_to_default(tmp_path: Path) -> None:
    make_set(tmp_path, "mine")
    scan = scan_piece_sets(tmp_path)
    assert scan.resolve("mine").id == "mine"
    assert scan.resolve("gone").id == DEFAULT_PIECE_SET
    assert scan.resolve(None).id == DEFAULT_PIECE_SET
    with pytest.raises(PieceSetError, match="missing"):
        PieceSetScan({}, ()).resolve(None)


def test_a_setting_naming_the_removed_mpchess_set_falls_back(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """mpchess (GPL) is no longer bundled: a settings file that names it loads as it is, with
    no warning and no problem, and the default set is used in its place (§9.1, §9.2)."""
    path = tmp_path / "settings.json"
    save_settings(path, Settings(piece_set="mpchess"))
    written = path.read_bytes()
    with caplog.at_level(logging.WARNING):
        settings = load_settings(path)
    assert settings.piece_set == "mpchess" and not caplog.records
    scan = scan_piece_sets(tmp_path / "pieces")
    assert "mpchess" not in scan.sets and scan.problems == ()
    resolved = scan.resolve(settings.piece_set)
    assert resolved.id == DEFAULT_PIECE_SET == "cburnett" and resolved.bundled
    assert path.read_bytes() == written  # the setting is kept, not rewritten


def test_a_user_folder_named_mpchess_loads_as_a_user_set(tmp_path: Path) -> None:
    """With no bundled mpchess, a user folder of that id is no longer a collision: it loads as
    a user set and the setting resolves to it (§9.2)."""
    make_set(tmp_path, "mpchess", name="MPChess")
    scan = scan_piece_sets(tmp_path)
    assert list(scan.sets) == [*BUNDLED, "mpchess"] and scan.problems == ()
    piece_set = scan.resolve("mpchess")
    assert (piece_set.id, piece_set.name, piece_set.bundled) == ("mpchess", "MPChess", False)


def test_unreadable_files_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_set(tmp_path, "locked")
    make_set(tmp_path, "nomanifest")
    real_read_bytes, real_read_text = Path.read_bytes, Path.read_text

    def read_bytes(self: Path) -> bytes:
        if self.parent.name == "locked" and self.name == "wQ.svg":
            raise PermissionError("denied")
        return real_read_bytes(self)

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.parent.name == "nomanifest":
            raise PermissionError("denied")
        return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    scan = scan_piece_sets(tmp_path)
    assert DEFAULT_PIECE_SET in scan.sets and "locked" not in scan.sets
    messages = {problem.name: problem.message for problem in scan.problems}
    assert "wQ: cannot read 'wQ.svg'" in messages["locked"]
    assert "cannot read manifest.json" in messages["nomanifest"]


def test_unenterable_set_folder_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder without permission to look inside (stat fails with EACCES, which `is_file`
    does not swallow) is a problem, not an exception that stops the app from starting."""
    make_set(tmp_path, "locked")
    make_set(tmp_path, "imagelocked")
    real_is_file = Path.is_file

    def is_file(self: Path, *, follow_symlinks: bool = True) -> bool:
        if self.parent.name == "locked" or (
            self.parent.name == "imagelocked" and self.name == "bK.svg"
        ):
            raise PermissionError("denied")
        return real_is_file(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "is_file", is_file)
    scan = scan_piece_sets(tmp_path)
    assert DEFAULT_PIECE_SET in scan.sets
    assert "locked" not in scan.sets and "imagelocked" not in scan.sets
    messages = {problem.name: problem.message for problem in scan.problems}
    assert "cannot be read" in messages["locked"]
    assert "cannot be read" in messages["imagelocked"]


def test_unlistable_user_folder_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_dir = tmp_path / "pieces"
    user_dir.mkdir()
    real_iterdir = Path.iterdir

    def iterdir(self: Path) -> object:
        if self == user_dir:
            raise PermissionError("denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    scan = scan_piece_sets(user_dir)
    assert DEFAULT_PIECE_SET in scan.sets
    (problem,) = scan.problems
    assert problem.folder == user_dir and "cannot be listed" in problem.message
