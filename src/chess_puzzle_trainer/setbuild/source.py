"""Common types for puzzle importers. See SPEC.md §10."""

from __future__ import annotations

import io
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import zstandard

from chess_puzzle_trainer.setfile import Puzzle, SetFileError
from chess_puzzle_trainer.setfile.codec import encode_record


@dataclass(frozen=True, slots=True)
class SourcePuzzle:
    """A converted puzzle plus where it came from."""

    puzzle: Puzzle
    ref: str
    """Human-readable origin, e.g. ``puzzles.csv:12 (00sHx)``."""
    group: str
    """Grouping key for default sections: input file stem or study name."""
    rating: int | None = None
    synthetic_setup: bool = False


class ConversionError(ValueError):
    """One source entry could not be converted; carries its `ref`."""

    def __init__(self, ref: str, message: str) -> None:
        super().__init__(f"{ref}: {message}")
        self.ref = ref
        self.message = message


type ImportResult = SourcePuzzle | ConversionError


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def checked(puzzle: Puzzle, ref: str) -> Puzzle:
    """Raise `ConversionError` unless `puzzle` can be written to a set (SPEC §3.4)."""
    try:
        encode_record(puzzle)
    except SetFileError as exc:
        raise ConversionError(ref, str(exc)) from None
    return puzzle


@contextmanager
def open_text(path: Path) -> Iterator[TextIO]:
    """Open a UTF-8 text file, transparently decompressing `*.zst`."""
    with path.open("rb") as raw:
        if path.suffix.lower() == ".zst":
            reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
            binary: io.BufferedReader = io.BufferedReader(reader)
        else:
            binary = raw
        with io.TextIOWrapper(binary, encoding="utf-8-sig") as text:
            yield text
