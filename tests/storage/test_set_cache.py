"""The decoded-set cache (SPEC §4.2): exact round trips, misses, and use by the library."""

import copy
import dataclasses
import json
import logging
import os
import time
import uuid
from pathlib import Path

import pytest

from chess_trainer import chesscore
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
        normalize_board(chesscore.Board(fen)),
        chesscore.Move.from_uci(setup),
        tuple(chesscore.Move.from_uci(uci) for uci in solution),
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
        dataclasses.replace(
            puzzle(chesscore.STARTING_FEN, "e2e4", "d7d5", "e4d5", "d8d5"), rating=0
        ),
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
        assert cached.puzzles[0].position.ep_square == chesscore.E3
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
        lambda d: _move(d, 12 | 28 << 6 | chesscore.KING << 12),  # promotion to a king
        lambda d: _move(d, True),
        lambda d: {**d, "puzzles": d["puzzles"][1:]},  # sections no longer cover them
        lambda d: {**d, "metadata": {"key": 1}},
        # well-formed JSON, but not a valid set (§3.3, §3.4): a wrong type or a broken invariant
        lambda d: {**d, "set_id": 123},  # `uuid.UUID(123)` raises AttributeError
        lambda d: {**d, "set_id": "not a uuid"},
        lambda d: {**d, "set_id": SET_ID.hex},  # not as written
        lambda d: {**d, "name": ""},
        lambda d: {**d, "name": None},
        lambda d: {**d, "version_minor": True},
        lambda d: {**d, "tiers": []},
        lambda d: {**d, "tiers": "EH"},  # two "tiers", the characters
        lambda d: {**d, "tiers": ["Easy", 2]},
        lambda d: {**d, "sections": [["Easy", 0, 2], ["Hard", 2, 2]]},  # no tier 2
        lambda d: {**d, "sections": [["Easy", 0, 4], ["Hard", 1, 0]]},  # an empty section
        lambda d: {**d, "sections": [["Easy", 0, 2], ["Hard", 1, "2"]]},
        lambda d: {**d, "sections": []},
        lambda d: _solution(d, 3, d["puzzles"][3][2][:2]),  # even: the solver needs it odd
        lambda d: _solution(d, 0, []),
        lambda d: _solution(d, 0, d["puzzles"][0][2] * 257),  # longer than 255 plies
        lambda d: _field(d, 1, 3, -1),  # rating
        lambda d: _field(d, 1, 3, "1500"),
        lambda d: _field(d, 1, 3, True),
        lambda d: _field(d, 1, 4, ["quietMove", "castling"]),  # themes not sorted
        lambda d: _field(d, 1, 4, ["castling", "castling"]),  # nor unique
        lambda d: _field(d, 0, 4, [""]),
        lambda d: _field(d, 0, 4, ["two words"]),
        lambda d: _field(d, 0, 4, [1]),
        lambda d: _field(d, 0, 4, [[]]),  # unhashable
        lambda d: _field(d, 0, 4, "fork"),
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
    return _field(data, 0, 1, value)


def _solution(data: dict[str, object], puzzle: int, moves: object) -> dict[str, object]:
    """`data` with puzzle `puzzle`'s solution replaced."""
    return _field(data, puzzle, 2, moves)


def _field(data: dict[str, object], puzzle: int, index: int, value: object) -> dict[str, object]:
    """`data` with field `index` (board, setup, solution, rating, themes) of puzzle `puzzle`
    replaced."""
    puzzles = copy.deepcopy(data["puzzles"])
    assert isinstance(puzzles, list)
    puzzles[puzzle][index] = value
    return {**data, "puzzles": puzzles}


def test_entries_hold_boards_and_moves_as_integers(tmp_path: Path) -> None:
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)
    data = json.loads((tmp_path / f"{digest.hex()}.json").read_text(encoding="utf-8"))
    assert data["format"] == 3
    board, setup, solution, _rating, _themes = data["puzzles"][2]
    assert all(isinstance(v, int) for v in board) and len(board) == 14
    assert setup == chesscore.A8 | chesscore.B7 << 6
    assert solution == [
        chesscore.G7 | chesscore.G8 << 6 | chesscore.KNIGHT << 12
    ]  # the under-promotion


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


@pytest.mark.parametrize("source", ["bundled", "user"])
def test_an_unusable_entry_is_rewritten_and_never_fails_the_set(
    tmp_path: Path,
    store: EventStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: str,
) -> None:
    """A wrong type in an entry used to escape as an unexpected error: the valid file was then
    invalid on every scan (the bundled default set: the app did not start, and reinstalling
    left the cache in place)."""
    data = read_bundled_default()
    sets_dir = tmp_path / "sets"
    sets_dir.mkdir()
    if source == "user":
        (sets_dir / "mine.wpset").write_bytes(data)
    bundled = (data,) if source == "bundled" else ()
    cache_dir = tmp_path / "cache"

    def scan() -> PuzzleSet:
        library = SetLibrary(
            sets_dir, store, bundled=lambda: bundled, cache=DecodedSetCache(cache_dir)
        )
        result = library.scan()
        assert not result.problems
        [entry] = result.sets
        return entry.puzzle_set

    pset = scan()
    [entry] = cache_dir.iterdir()
    damaged = json.loads(entry.read_text(encoding="utf-8"))
    entry.write_text(json.dumps({**damaged, "set_id": 123}), encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert scan() == pset  # decoded again
    assert "bad set id" in caplog.text
    assert json.loads(entry.read_text(encoding="utf-8"))["set_id"] == str(pset.set_id)

    def no_decoding(payload: bytes) -> PuzzleSet:
        raise AssertionError("decoded again")

    monkeypatch.setattr("chess_trainer.storage.library.decode_payload", no_decoding)
    assert scan() == pset  # the rewritten entry is read


def test_any_error_reading_an_entry_is_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Not only the errors `set_from_json` is known to raise: a check it lacks never fails the
    set."""
    pset, digest = decoded(EDGE_CASES)
    cache = DecodedSetCache(tmp_path)
    cache.put(digest, pset)

    def broken(values: object) -> chesscore.Board:
        raise AttributeError("unexpected")

    monkeypatch.setattr("chess_trainer.storage.set_cache.board_from_json", broken)
    with caplog.at_level(logging.WARNING):
        assert cache.get(digest) is None
    assert "AttributeError: unexpected" in caplog.text


def test_a_set_that_cannot_be_cached_still_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pset, digest = decoded(EDGE_CASES)

    def broken(pset: PuzzleSet, digest: bytes) -> dict[str, object]:
        raise RuntimeError("unexpected")

    monkeypatch.setattr("chess_trainer.storage.set_cache.set_to_json", broken)
    cache = DecodedSetCache(tmp_path)
    with caplog.at_level(logging.WARNING):
        cache.put(digest, pset)  # nothing raised
    assert "cannot write" in caplog.text and cache.get(digest) is None
