"""The decoded-set cache (SPEC §4.2): exact round trips, misses, and use by the library."""

import copy
import dataclasses
import json
import logging
import os
import time
import uuid
from pathlib import Path

import chess
import pytest

from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    content_digest,
    decode_payload,
    decompress,
    dumps,
    normalize_board,
)
from chess_trainer.storage import EventStore, SetLibrary
from chess_trainer.storage.library import read_bundled_default
from chess_trainer.storage.set_cache import MAX_AGE_DAYS, DecodedSetCache

SET_ID = uuid.UUID("5e7cac4e-0000-4000-8000-000000000001")


def puzzle(fen: str, setup: str, *solution: str) -> Puzzle:
    return Puzzle(
        normalize_board(chess.Board(fen)),
        chess.Move.from_uci(setup),
        tuple(chess.Move.from_uci(uci) for uci in solution),
    )


EDGE_CASES = PuzzleSet(
    SET_ID,
    "Edge cases ✓",
    ("Easy", "Hard"),
    (Section("Easy", 0, 2), Section("Hard", 1, 2)),
    (
        # an en passant square whose capture is illegal (it would expose the king to the
        # rook) is kept: the default FEN would drop it
        puzzle("8/8/8/8/k2pP2R/8/8/4K3 b - e3 0 1", "a4b5", "h4h8"),
        # castling rights on both sides, and the castle itself; a rating and themes
        dataclasses.replace(
            puzzle("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "a1b1", "e8g8"),
            rating=1500,
            themes=("castling", "quietMove"),
        ),
        # an under-promotion; themes without a rating
        dataclasses.replace(
            puzzle("k7/6P1/8/8/8/8/8/2K5 b - - 0 1", "a8b7", "g7g8n"),
            themes=("castling", "quietMove"),
        ),
        dataclasses.replace(puzzle(chess.STARTING_FEN, "e2e4", "d7d5", "e4d5", "d8d5"), rating=0),
    ),
    {"source": "tests", "opening.side": "black"},
)


def decoded(pset: PuzzleSet) -> tuple[PuzzleSet, bytes]:
    payload = decompress(dumps(pset))
    return decode_payload(payload), content_digest(payload)


@pytest.mark.parametrize("source", ["edge cases", "bundled"])
def test_round_trip_is_exact(tmp_path: Path, source: str) -> None:
    if source == "bundled":
        payload = decompress(read_bundled_default())
        pset, digest = decode_payload(payload), content_digest(payload)
    else:
        pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    assert cache.get(digest) is None
    cache.put(digest, pset)
    cached = cache.get(digest)
    assert cached == pset
    assert cached is not None
    for mine, theirs in zip(cached.puzzles, pset.puzzles, strict=True):
        assert mine.position.ep_square == theirs.position.ep_square
        assert mine.position.castling_rights == theirs.position.castling_rights
        assert mine.position.fen(en_passant="fen") == theirs.position.fen(en_passant="fen")
    if source == "edge cases":
        assert cached.puzzles[0].position.ep_square == chess.E3
        assert cached.puzzles[1].themes is cached.puzzles[2].themes  # shared, like decoding


@pytest.mark.parametrize(
    "damage",
    [
        "not json",
        lambda d: {**d, "digest": "00" * 32},
        lambda d: {**d, "puzzles": [[*d["puzzles"][0][:3], "x", []], *d["puzzles"][1:]]},
        lambda d: {**d, "puzzles": [["not a fen", 12, []], *d["puzzles"][1:]]},
        lambda d: _board(d, 0, 1 << 64),  # pawns beyond the board
        lambda d: _board(d, 1, 1),  # a knight on a pawn's square... of no colour
        lambda d: _board(d, 6, 0),  # White's pieces without a colour
        lambda d: _board(d, 9, 2),  # side to move
        lambda d: _board(d, 11, 64),  # en passant square
        lambda d: _board(d, 13, 0),  # fullmove number
        lambda d: {**d, "puzzles": [[d["puzzles"][0][0][:-1], *d["puzzles"][0][1:]]]},
        lambda d: _move(d, "e2e4"),  # UCI is no longer a cached move
        lambda d: _move(d, 12 | 28 << 6 | chess.KING << 12),  # promotion to a king
        lambda d: _move(d, True),
        lambda d: {**d, "puzzles": d["puzzles"][1:]},  # sections no longer cover them
        lambda d: {**d, "metadata": {"key": 1}},
    ],
)
def test_unusable_entries_are_misses(
    tmp_path: Path, damage: object, caplog: pytest.LogCaptureFixture
) -> None:
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)
    path = tmp_path / f"{digest.hex()}.json"
    if isinstance(damage, str):
        path.write_text(damage, encoding="utf-8")
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(damage(data)), encoding="utf-8")  # type: ignore[operator]
    with caplog.at_level(logging.WARNING):
        assert cache.get(digest) is None
    assert "cached set" in caplog.text


def _board(data: dict[str, object], index: int, value: int) -> dict[str, object]:
    """`data` with value `index` of the first puzzle's board replaced."""
    puzzles = copy.deepcopy(data["puzzles"])
    assert isinstance(puzzles, list)
    puzzles[0][0][index] = value
    return {**data, "puzzles": puzzles}


def _move(data: dict[str, object], value: object) -> dict[str, object]:
    """`data` with the first puzzle's setup move replaced."""
    puzzles = copy.deepcopy(data["puzzles"])
    assert isinstance(puzzles, list)
    puzzles[0][1] = value
    return {**data, "puzzles": puzzles}


def test_entries_hold_boards_and_moves_as_integers(tmp_path: Path) -> None:
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)
    data = json.loads((tmp_path / f"{digest.hex()}.json").read_text(encoding="utf-8"))
    assert data["format"] == 3
    board, setup, solution, _rating, _themes = data["puzzles"][2]
    assert all(isinstance(v, int) for v in board) and len(board) == 14
    assert setup == chess.A8 | chess.B7 << 6
    assert solution == [chess.G7 | chess.G8 << 6 | chess.KNIGHT << 12]  # the under-promotion


def _age(path: Path, days: float) -> None:
    then = time.time() - days * 86_400
    os.utime(path, (then, then))


def test_entries_unread_for_long_are_pruned(tmp_path: Path) -> None:
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)
    entry = tmp_path / f"{digest.hex()}.json"
    old = tmp_path / f"{'ab' * 32}.json"  # an older version of a set
    old.write_text("{}", encoding="utf-8")
    tmp = tmp_path / ".left-over.tmp"
    tmp.write_text("", encoding="utf-8")
    other = tmp_path / "notes.txt"  # not the cache's: kept
    other.write_text("", encoding="utf-8")
    for path in (entry, old, tmp, other):
        _age(path, MAX_AGE_DAYS + 1)
    assert cache.get(digest) is not None  # read: used again
    assert entry.stat().st_mtime > time.time() - 60
    assert cache.prune() == 2
    assert entry.exists() and other.exists()
    assert not old.exists() and not tmp.exists()
    assert DecodedSetCache(tmp_path / "missing").prune() == 0


def test_a_recent_read_does_not_touch_the_entry(tmp_path: Path) -> None:
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)
    entry = tmp_path / f"{digest.hex()}.json"
    _age(entry, 0.5)
    before = entry.stat().st_mtime
    assert cache.get(digest) is not None
    assert entry.stat().st_mtime == before  # no write on every start


@pytest.mark.parametrize("other", [1, 2, 4])
def test_an_entry_of_another_format_is_a_quiet_miss(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, other: int
) -> None:
    """After an update every entry is of the old format: read again, one info line each."""
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)
    path = tmp_path / f"{digest.hex()}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "format": other}), encoding="utf-8")
    with caplog.at_level(logging.INFO):
        assert cache.get(digest) is None
    assert [r.levelno for r in caplog.records] == [logging.INFO]


def test_unwritable_cache_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "taken").write_text("a file, not a folder", encoding="utf-8")
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path / "taken")
    with caplog.at_level(logging.WARNING):
        cache.put(digest, pset)
    assert "cannot write" in caplog.text and cache.get(digest) is None


def test_library_decodes_each_payload_once(
    tmp_path: Path, store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = dumps(EDGE_CASES)
    sets_dir = tmp_path / "sets"
    sets_dir.mkdir()
    (sets_dir / "edge.wpset").write_bytes(data)
    cache = DecodedSetCache(tmp_path / "cache")
    first = SetLibrary(sets_dir, store, bundled=lambda: (data,), cache=cache).scan()
    assert [entry.name for entry in first.sets] == ["Edge cases ✓"]  # the duplicate id is
    assert len(first.problems) == 1  # the user file, which also decoded from the cache

    def no_decoding(payload: bytes) -> PuzzleSet:
        raise AssertionError("decoded again")

    monkeypatch.setattr("chess_trainer.storage.library.decode_payload", no_decoding)
    again = SetLibrary(sets_dir, store, bundled=lambda: (data,), cache=cache).scan()
    assert again.sets[0].puzzle_set == first.sets[0].puzzle_set
    assert again.sets[0].digest == first.sets[0].digest
