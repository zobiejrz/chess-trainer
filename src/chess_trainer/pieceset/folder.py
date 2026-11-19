"""Piece-set folders: manifest validation, image checks and discovery. See SPEC.md §9.2.

Images are read eagerly (twelve small files per set), so a loaded `PieceSet` does not depend
on the folder or package resource staying available. Whether Qt can actually render an SVG is
checked in the UI layer (`ui.pieces.render_problems`); this module only checks the container.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from chess_trainer import chesscore

PIECE_KEYS: tuple[str, ...] = tuple(color + kind for color in "wb" for kind in "PNBRQK")
"""The twelve piece keys, `[wb][PNBRQK]`."""

DEFAULT_PIECE_SET = "cburnett"
"""Id of the bundled piece set used when the configured one is unavailable."""

MANIFEST_NAME = "manifest.json"
MANIFEST_FORMAT = 1
MAX_IMAGE_BYTES = 1 << 20
MIN_PNG_SIZE = 128

_ID_RE = re.compile(r"[a-z0-9_-]+")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SVG_TAGS = ("svg", "{http://www.w3.org/2000/svg}svg")


class PieceSetError(Exception):
    """A piece-set folder is invalid."""


class ImageFormat(StrEnum):
    SVG = "svg"
    PNG = "png"


@dataclass(frozen=True, slots=True)
class PieceImage:
    file_name: str
    format: ImageFormat
    data: bytes


@dataclass(frozen=True, slots=True)
class PieceSet:
    """A validated piece set with all twelve images loaded."""

    id: str
    name: str
    license: str
    """SPDX licence expression."""
    author: str | None
    source: str | None
    images: Mapping[str, PieceImage]
    """One image per key in `PIECE_KEYS`."""
    bundled: bool

    def image(self, piece: chesscore.Piece) -> PieceImage:
        return self.images[piece_key(piece)]


def piece_key(piece: chesscore.Piece) -> str:
    """The manifest key for `piece`, e.g. `wN` for a white knight."""
    return ("w" if piece.color == chesscore.WHITE else "b") + piece.symbol().upper()


def is_valid_id(piece_set_id: str) -> bool:
    return _ID_RE.fullmatch(piece_set_id) is not None


def _optional_str(manifest: Mapping[str, object], key: str) -> str | None:
    value = manifest.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise PieceSetError(f"manifest {key!r} must be a string")
    return value


def _required_str(manifest: Mapping[str, object], key: str) -> str:
    value = _optional_str(manifest, key)
    if value is None or not value.strip():
        raise PieceSetError(f"manifest {key!r} is required")
    return value


def _file_names(manifest: Mapping[str, object]) -> dict[str, str]:
    files = manifest.get("files", {})
    if not isinstance(files, dict):
        raise PieceSetError("manifest 'files' must be an object")
    names = {key: f"{key}.svg" for key in PIECE_KEYS}
    for key, name in files.items():
        if key not in names:
            raise PieceSetError(f"manifest 'files' has unknown piece key {key!r}")
        if (
            not isinstance(name, str)
            or name in ("", ".", "..")
            or "/" in name
            or "\\" in name
            or name.startswith(".")
        ):
            raise PieceSetError(f"manifest 'files' entry for {key} must be a plain file name")
        names[key] = name
    return names


_SVG_VERDICTS: dict[bytes, str | None] = {}
"""`_check_svg`'s verdict (the error, or `None`) by file content: a rescan (the About dialog,
the settings) parses only images it has not seen. Keyed by content, so an edit is never missed."""
_MAX_VERDICTS = 4096


def _check_svg(data: bytes) -> None:
    if data not in _SVG_VERDICTS:
        if len(_SVG_VERDICTS) >= _MAX_VERDICTS:
            _SVG_VERDICTS.clear()
        _SVG_VERDICTS[data] = _svg_error(data)
    error = _SVG_VERDICTS[data]
    if error is not None:
        raise PieceSetError(error)


def _svg_error(data: bytes) -> str | None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        return f"not well-formed XML ({exc})"
    if root.tag not in _SVG_TAGS:
        return "root element is not <svg>"
    return None


def _check_png(data: bytes) -> None:
    if not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise PieceSetError("not a PNG file")
    width = int.from_bytes(data[16:20])
    height = int.from_bytes(data[20:24])
    if width != height:
        raise PieceSetError(f"PNG is {width}x{height}, must be square")
    if width < MIN_PNG_SIZE:
        raise PieceSetError(f"PNG is {width}x{height}, must be at least {MIN_PNG_SIZE} px")


def _is_file(entry: Traversable) -> bool:
    """`entry.is_file()`, with an unreadable folder (e.g. no permission) a `PieceSetError`."""
    try:
        return entry.is_file()
    except OSError as exc:
        raise PieceSetError(f"cannot be read ({exc})") from None


def _load_image(folder: Traversable, key: str, file_name: str) -> PieceImage:
    suffix = file_name.rpartition(".")[2].lower()
    try:
        image_format = ImageFormat(suffix)
    except ValueError:
        raise PieceSetError(f"{key}: {file_name!r} is not an .svg or .png file") from None
    entry = folder.joinpath(file_name)
    if not _is_file(entry):
        raise PieceSetError(f"{key}: {file_name!r} is missing")
    try:
        data = entry.read_bytes()
    except OSError as exc:
        raise PieceSetError(f"{key}: cannot read {file_name!r} ({exc})") from None
    if len(data) > MAX_IMAGE_BYTES:
        raise PieceSetError(f"{key}: {file_name!r} is larger than {MAX_IMAGE_BYTES} bytes")
    try:
        if image_format is ImageFormat.SVG:
            _check_svg(data)
        else:
            _check_png(data)
    except PieceSetError as exc:
        raise PieceSetError(f"{key}: {file_name!r}: {exc}") from None
    return PieceImage(file_name, image_format, data)


def load_piece_set(folder: Traversable, *, bundled: bool = False) -> PieceSet:
    """Validate and load one piece-set folder; its name is the piece-set id.

    Raises `PieceSetError` describing the first problem found. Unknown manifest keys are
    ignored.
    """
    piece_set_id = folder.name
    if not is_valid_id(piece_set_id):
        raise PieceSetError(f"folder name {piece_set_id!r} is not a valid id ([a-z0-9_-]+)")
    manifest_file = folder.joinpath(MANIFEST_NAME)
    if not _is_file(manifest_file):
        raise PieceSetError(f"{MANIFEST_NAME} is missing")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PieceSetError(f"cannot read {MANIFEST_NAME} ({exc})") from None
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PieceSetError(f"{MANIFEST_NAME} is not valid UTF-8 JSON ({exc})") from None
    if not isinstance(manifest, dict):
        raise PieceSetError(f"{MANIFEST_NAME} must contain a JSON object")
    manifest_format = manifest.get("format")
    if type(manifest_format) is not int or manifest_format != MANIFEST_FORMAT:
        raise PieceSetError(f"unsupported manifest format {manifest_format!r}")
    name = _required_str(manifest, "name")
    license_ = _required_str(manifest, "license")
    author = _optional_str(manifest, "author")
    source = _optional_str(manifest, "source")
    images = {
        key: _load_image(folder, key, file_name) for key, file_name in _file_names(manifest).items()
    }
    return PieceSet(piece_set_id, name, license_, author, source, images, bundled)


def bundled_pieces_root() -> Traversable:
    return resources.files("chess_trainer.resources").joinpath("pieces")


def bundled_piece_set(piece_set_id: str = DEFAULT_PIECE_SET) -> PieceSet:
    """Load one bundled piece set by id."""
    return load_piece_set(bundled_pieces_root().joinpath(piece_set_id), bundled=True)


@dataclass(frozen=True, slots=True)
class PieceSetProblem:
    """A piece-set folder that was skipped, and why."""

    name: str
    """Folder name."""
    folder: Path | None
    """The user folder; `None` for a bundled folder."""
    message: str


@dataclass(frozen=True, slots=True)
class PieceSetScan:
    sets: Mapping[str, PieceSet]
    """Loadable sets by id: bundled sets first, then user sets, each in id order."""
    problems: tuple[PieceSetProblem, ...]

    def resolve(self, piece_set_id: str | None) -> PieceSet:
        """The set with `piece_set_id`, falling back to the bundled default (§9.2)."""
        if piece_set_id is not None and piece_set_id in self.sets:
            return self.sets[piece_set_id]
        try:
            return self.sets[DEFAULT_PIECE_SET]
        except KeyError:
            raise PieceSetError(f"bundled piece set {DEFAULT_PIECE_SET!r} is missing") from None


def _folders(root: Traversable) -> list[Traversable]:
    if not root.is_dir():
        return []
    entries = (entry for entry in root.iterdir() if entry.is_dir())
    visible = (entry for entry in entries if not entry.name.startswith("."))
    return sorted(visible, key=lambda entry: entry.name)


def scan_piece_sets(user_dir: Path | None) -> PieceSetScan:
    """Load every bundled piece set and every folder in `user_dir` (if given).

    Folders whose names start with `.` are ignored. On an id collision the bundled set wins
    and the user folder is reported as a problem.
    """
    sets: dict[str, PieceSet] = {}
    problems: list[PieceSetProblem] = []
    for folder in _folders(bundled_pieces_root()):
        try:
            sets[folder.name] = load_piece_set(folder, bundled=True)
        except PieceSetError as exc:
            problems.append(PieceSetProblem(folder.name, None, str(exc)))
    if user_dir is not None:
        try:
            user_folders = _folders(user_dir)
        except OSError as exc:
            user_folders = []
            problems.append(PieceSetProblem(user_dir.name, user_dir, f"cannot be listed ({exc})"))
        for folder in user_folders:
            path = user_dir / folder.name
            if folder.name in sets:
                message = f"id {folder.name!r} is already used by a bundled piece set"
                problems.append(PieceSetProblem(folder.name, path, message))
                continue
            try:
                sets[folder.name] = load_piece_set(folder)
            except PieceSetError as exc:
                problems.append(PieceSetProblem(folder.name, path, str(exc)))
    return PieceSetScan(sets, tuple(problems))
