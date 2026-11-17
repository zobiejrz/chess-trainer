"""Puzzle-set discovery: the bundled sets plus user `.wpset` files. See SPEC.md §4.2.

Every set that loads is registered in `known_sets`, which enforces §3.7 (same id, same
content). A user file that cannot be read or decoded, for whatever reason, becomes a
`SetProblem`; it never stops the scan or the app. Removal goes through an injected `trash`
function so this module stays Qt-free; the UI passes one built on `QFile.moveToTrash`.
The same library, with the bundled openings and an `accept` check, loads the openings (§14.2).
"""

from __future__ import annotations

import logging
import os
import tempfile
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from pathlib import Path

from chess_trainer.setfile import (
    PuzzleSet,
    SetFileError,
    compress,
    content_digest,
    decode_payload,
    decompress,
    encode_payload,
    read_file,
)
from chess_trainer.storage.events import DigestMismatchError, EventStore
from chess_trainer.storage.set_cache import DecodedSetCache

SET_SUFFIX = ".wpset"
MAX_SET_NAME_LENGTH = 100
"""The longest set name the app writes (characters, before any " (2)" numbering)."""
FORBIDDEN_NAME_CHARACTERS = frozenset('<>:"/\\|?*')
"""Characters no set name may contain (not allowed in a Windows file name, or a separator)."""
RESERVED_FILE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{n}" for n in range(1, 10)]
    + [f"LPT{n}" for n in range(1, 10)]
)
"""Device names Windows reserves, whatever the extension."""

_log = logging.getLogger(__name__)


BUNDLED_SET_FILES = ("default.wpset", "hard_endgames.wpset")
"""The bundled puzzle sets in `resources/sets`, in home-screen order: the default set first."""


def _read_bundled(name: str) -> bytes:
    return resources.files("chess_trainer.resources").joinpath("sets", name).read_bytes()


def read_bundled_default() -> bytes:
    """The bundled default set's file bytes, read through `importlib.resources` (§4.1)."""
    return _read_bundled(BUNDLED_SET_FILES[0])


def read_bundled_sets() -> tuple[bytes, ...]:
    """Every bundled puzzle set's file bytes, the default set first (§4.2)."""
    return tuple(_read_bundled(name) for name in BUNDLED_SET_FILES)


class ProblemKind(StrEnum):
    INVALID = "invalid"
    """Unreadable, or fails a §3 check."""
    CHANGED = "changed"
    """Same set id as a set seen before, different lines (§3.7)."""
    DUPLICATE = "duplicate"
    """Same set id as a set that won the collision (§4.2)."""


@dataclass(frozen=True, slots=True)
class SetEntry:
    """A loadable set."""

    puzzle_set: PuzzleSet
    digest: bytes
    path: Path | None
    """File in the user sets folder; `None` for a bundled set."""
    size: int | None = None
    """A bundled set's file size in bytes (a user file's is read from disk, §14.10)."""

    @property
    def set_id(self) -> uuid.UUID:
        return self.puzzle_set.set_id

    @property
    def name(self) -> str:
        return self.puzzle_set.name

    @property
    def bundled(self) -> bool:
        return self.path is None


@dataclass(frozen=True, slots=True)
class SetProblem:
    """A file in the user sets folder that is not loaded, and why."""

    path: Path
    kind: ProblemKind
    message: str
    set_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class LibraryScan:
    sets: tuple[SetEntry, ...]
    """The bundled sets first (the default set, if the library has one), then user sets in
    file-name order."""
    problems: tuple[SetProblem, ...]
    listed: bool = True
    """Whether the sets folder could be listed; if not, the scan has no user sets at all."""

    @property
    def default(self) -> SetEntry:
        return self.sets[0]

    def get(self, set_id: uuid.UUID) -> SetEntry | None:
        return next((entry for entry in self.sets if entry.set_id == set_id), None)


class SetLibraryError(Exception):
    """A library operation was refused."""


class ProtectedSetError(SetLibraryError):
    """A bundled set cannot be removed."""


class DuplicateSetError(SetLibraryError):
    """A set with the same id is already in the library."""


class SetNameProblem(StrEnum):
    """Why a name cannot be a set's file name (§4.2)."""

    INVALID_CHARACTER = "invalid_character"
    """One of `FORBIDDEN_NAME_CHARACTERS`, or a control character."""
    RESERVED = "reserved"
    """A Windows device name (`RESERVED_FILE_NAMES`)."""
    TRAILING_DOT = "trailing_dot"
    TOO_LONG = "too_long"


class SetNameError(ValueError):
    """A name refused by `set_file_name`; `problem` says why."""

    def __init__(self, problem: SetNameProblem, name: str) -> None:
        super().__init__(f"{problem.value}: {name!r}")
        self.problem = problem
        self.name = name


def forbidden_in_name(char: str) -> bool:
    """Whether a set name may never hold `char`: `FORBIDDEN_NAME_CHARACTERS` or a control
    character."""
    return char in FORBIDDEN_NAME_CHARACTERS or unicodedata.category(char) == "Cc"


def set_file_name(text: str, default: str) -> str:
    """The file name (`<stem>.wpset`) for the set name `text` the user typed (§4.2).

    Surrounding white space and leading dots are dropped and a `.wpset` suffix (any case) is
    taken off; what is left empty means `default` (checked the same way). Raises
    `SetNameError` for a forbidden or control character, a Windows device name, a trailing
    dot, or a name longer than `MAX_SET_NAME_LENGTH`.
    """
    stem = _name_stem(text)
    if not stem:
        stem = _name_stem(default)
    if not stem:
        raise ValueError("the default set name is empty")
    for char in stem:
        if forbidden_in_name(char):
            raise SetNameError(SetNameProblem.INVALID_CHARACTER, stem)
    if stem.split(".")[0].rstrip(" ").upper() in RESERVED_FILE_NAMES:
        raise SetNameError(SetNameProblem.RESERVED, stem)
    if stem.endswith("."):
        raise SetNameError(SetNameProblem.TRAILING_DOT, stem)
    if len(stem) > MAX_SET_NAME_LENGTH:
        raise SetNameError(SetNameProblem.TOO_LONG, stem)
    return stem + SET_SUFFIX


def _name_stem(text: str) -> str:
    stem = unicodedata.normalize("NFC", text).strip()
    if stem.lower().endswith(SET_SUFFIX):
        stem = stem[: -len(SET_SUFFIX)].rstrip()
    return stem.lstrip(".").lstrip()


@dataclass(frozen=True, slots=True)
class _Loaded:
    stamp: tuple[int, int]  # (size, mtime_ns)
    result: tuple[PuzzleSet, bytes] | str  # decoded set and digest, or the error message


def _parse(data: bytes, cache: DecodedSetCache | None = None) -> tuple[PuzzleSet, bytes]:
    """Decode file bytes; any failure is a `SetFileError`, even one the decoder did not expect.

    Corrupt files are expected (§4.2): an unexpected exception from the decoder or its
    libraries must make the file invalid, not take the app down. With `cache`, a payload that
    decoded before is read from its cached entry instead (§4.2).
    """
    try:
        payload = decompress(data)
        digest = content_digest(payload)
        cached = cache.get(digest) if cache is not None else None
        if cached is not None:
            return cached, digest
        pset = decode_payload(payload)
        if cache is not None:
            cache.put(digest, pset)
        return pset, digest
    except SetFileError:
        raise
    except Exception as exc:
        _log.exception("unexpected error while decoding a puzzle set")
        raise SetFileError(f"cannot be decoded ({type(exc).__name__}: {exc})") from exc


class SetLibrary:
    """The bundled sets plus every `*.wpset` file in `sets_dir`."""

    def __init__(
        self,
        sets_dir: Path,
        store: EventStore,
        *,
        bundled: Callable[[], Sequence[bytes]] | None = read_bundled_sets,
        accept: Callable[[PuzzleSet], None] | None = None,
        allow_append: bool = False,
        cache: DecodedSetCache | None = None,
    ) -> None:
        """`bundled` reads the bundled sets' bytes, the default set first; `None`: none.
        `accept` may refuse a decoded user file by raising `SetFileError` (a listed problem).
        `allow_append` accepts a file whose lines extend a known version's (openings, §3.7).
        `cache` keeps decoded sets between runs (§4.2); `None` decodes every time."""
        self.sets_dir = sets_dir
        self._decoded = cache
        self._store = store
        self._read_bundled = bundled
        self._accept = accept
        self._allow_append = allow_append
        self._bundled: tuple[SetEntry, ...] | None = None
        self._cache: dict[Path, _Loaded] = {}

    def scan(self) -> LibraryScan:
        """(Re)scan the sets folder. Decoded files are cached by size and mtime.

        Raises if a bundled set itself cannot be loaded (a broken install).
        """
        sets: list[SetEntry] = []
        winners: dict[uuid.UUID, SetEntry] = {}
        for entry in self.bundled_entries():
            if entry.set_id not in winners:
                sets.append(entry)
                winners[entry.set_id] = entry
        problems: list[SetProblem] = []
        listed = self._user_files()
        files = listed or []
        for path in files:
            try:
                pset, digest = self._load(path)
            except (SetFileError, OSError) as exc:
                problems.append(SetProblem(path, ProblemKind.INVALID, str(exc)))
                continue
            winner = winners.get(pset.set_id)
            if winner is not None:
                where = "a bundled set" if winner.path is None else winner.path.name
                problems.append(
                    SetProblem(
                        path,
                        ProblemKind.DUPLICATE,
                        f"same set id as {where} ({winner.name!r}), which is loaded instead",
                        pset.set_id,
                    )
                )
                continue
            try:
                self._register(pset, digest)
            except DigestMismatchError as exc:
                problems.append(SetProblem(path, ProblemKind.CHANGED, str(exc), pset.set_id))
                continue
            entry = SetEntry(pset, digest, path)
            winners[pset.set_id] = entry
            sets.append(entry)
        self._cache = {path: self._cache[path] for path in files if path in self._cache}
        return LibraryScan(tuple(sets), tuple(problems), listed is not None)

    def add(self, source: Path) -> SetEntry:
        """Validate `source` fully, then copy it into the sets folder (§4.2).

        Raises `SetFileError` for an invalid file, `DuplicateSetError` if the set is already in
        the library, or `DigestMismatchError` if its id was seen with other content. Nothing is
        copied on error.
        """
        data = read_file(source)
        pset, digest = _parse(data, self._decoded)
        if self._accept is not None:
            self._accept(pset)
        existing = self.scan().get(pset.set_id)
        if existing is not None:
            where = "a bundled set" if existing.path is None else existing.path.name
            raise DuplicateSetError(f"{pset.name!r} is already in the library as {where}")
        self._register(pset, digest)
        destination = self._free_name(source)
        self._write(destination, data)
        return SetEntry(pset, digest, destination)

    def create(self, file_name: str, build: Callable[[str], PuzzleSet]) -> SetEntry:
        """Write a new set into the sets folder as `file_name` (from `set_file_name`), numbered
        `name (2).wpset`, … if that name is taken (case-insensitively, as `add`) (§4.2).

        `build(stem)` makes the set for the final file stem, so its name is the file's. The
        file is written atomically. Raises `DuplicateSetError` if the set's id is already in
        the library, `DigestMismatchError` if it was seen with other content, `SetFileError`
        if it does not encode, `OSError` if it cannot be written; nothing is written on error.
        """
        self.sets_dir.mkdir(parents=True, exist_ok=True)
        destination = self._free_name(Path(file_name))
        pset = build(destination.name[: -len(SET_SUFFIX)])
        payload = encode_payload(pset)
        digest = content_digest(payload)
        if self.scan().get(pset.set_id) is not None:
            raise DuplicateSetError(f"{pset.name!r} is already in the library")
        self._register(pset, digest)
        self._write(destination, compress(payload))
        return SetEntry(pset, digest, destination)

    def remove(self, target: SetEntry | SetProblem, trash: Callable[[Path], None]) -> None:
        """Remove a user set (or a problem file) with `trash`; history is kept (§4.2)."""
        if target.path is None:
            raise ProtectedSetError("a bundled set cannot be removed")
        trash(target.path)
        self._cache.pop(target.path, None)

    # --- helpers -------------------------------------------------------------------------

    def first_seen_ms(self, set_id: uuid.UUID) -> int | None:
        """When the set was first loaded (epoch ms, `known_sets`); `None` if never (§14.10)."""
        return self._store.first_seen_ms(set_id)

    def default_entry(self) -> SetEntry:
        """The bundled default set (registered); raises `SetFileError` for a broken install."""
        bundled = self.bundled_entries()
        if not bundled:
            raise SetLibraryError("this library has no bundled set")
        return bundled[0]

    def bundled_entries(self) -> tuple[SetEntry, ...]:
        """The bundled sets (registered), as `bundled` lists them; raises `SetFileError` for a
        broken install: a bundled set that does not decode or that `accept` refuses."""
        if self._bundled is None:
            entries = []
            for data in () if self._read_bundled is None else self._read_bundled():
                pset, digest = _parse(data, self._decoded)
                if self._accept is not None:
                    self._accept(pset)
                entries.append(SetEntry(pset, digest, None, len(data)))
            self._bundled = tuple(entries)
        for entry in self._bundled:
            self._register(entry.puzzle_set, entry.digest)
        return self._bundled

    def _register(self, pset: PuzzleSet, digest: bytes) -> None:
        self._store.register_set(
            pset.set_id,
            digest,
            pset.name,
            len(pset.puzzles),
            lines=pset.puzzles,
            allow_append=self._allow_append,
        )

    def _user_files(self) -> list[Path] | None:
        """The set files in the folder, in name order; `None` if it cannot be listed."""
        try:
            self.sets_dir.mkdir(parents=True, exist_ok=True)
            files = [
                path
                for path in self.sets_dir.iterdir()
                if not path.name.startswith(".")
                and path.suffix.lower() == SET_SUFFIX
                and path.is_file()
            ]
        except OSError as exc:
            _log.warning("cannot list the sets folder %s: %s", self.sets_dir, exc)
            return None
        return sorted(files, key=lambda path: path.name)

    def _load(self, path: Path) -> tuple[PuzzleSet, bytes]:
        stat = path.stat()
        stamp = (stat.st_size, stat.st_mtime_ns)
        loaded = self._cache.get(path)
        if loaded is None or loaded.stamp != stamp:
            result: tuple[PuzzleSet, bytes] | str
            try:
                parsed = _parse(read_file(path), self._decoded)
                if self._accept is not None:
                    self._accept(parsed[0])
                result = parsed
            except SetFileError as exc:
                result = str(exc)
            loaded = self._cache[path] = _Loaded(stamp, result)
        if isinstance(loaded.result, str):
            raise SetFileError(loaded.result)
        return loaded.result

    def _write(self, destination: Path, data: bytes) -> None:
        """`data` into `destination` atomically (a hidden temp file, then `os.replace`)."""
        fd, tmp = tempfile.mkstemp(dir=self.sets_dir, prefix=".", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, destination)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _free_name(self, source: Path) -> Path:
        """`<stem>.wpset` in the sets folder, numbered if taken (compared case-insensitively)."""
        name = source.name
        stem = name[: -len(SET_SUFFIX)] if name.lower().endswith(SET_SUFFIX) else name
        stem = stem.lstrip(".") or "set"  # dot files are ignored by the scan
        taken = {path.name.casefold() for path in self.sets_dir.iterdir()}
        candidate, n = f"{stem}{SET_SUFFIX}", 1
        while candidate.casefold() in taken:
            n += 1
            candidate = f"{stem} ({n}){SET_SUFFIX}"
        return self.sets_dir / candidate
