"""The decoded-set cache (SPEC §4.2): exact round trips, misses, and use by the library."""

import dataclasses
import json
import logging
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
from chess_trainer.storage.set_cache import DecodedSetCache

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
        '{"format": 1}',
        lambda d: {**d, "digest": "00" * 32},
        lambda d: {**d, "format": 1},  # written before ratings and themes
        lambda d: {**d, "format": 3},
        lambda d: {**d, "puzzles": [[*d["puzzles"][0][:3], "x", []], *d["puzzles"][1:]]},
        lambda d: {**d, "puzzles": [["not a fen", "e2e4", []], *d["puzzles"][1:]]},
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
    first = SetLibrary(sets_dir, store, bundled=lambda: data, cache=cache).scan()
    assert [entry.name for entry in first.sets] == ["Edge cases ✓"]  # the duplicate id is
    assert len(first.problems) == 1  # the user file, which also decoded from the cache

    def no_decoding(payload: bytes) -> PuzzleSet:
        raise AssertionError("decoded again")

    monkeypatch.setattr("chess_trainer.storage.library.decode_payload", no_decoding)
    again = SetLibrary(sets_dir, store, bundled=lambda: data, cache=cache).scan()
    assert again.sets[0].puzzle_set == first.sets[0].puzzle_set
    assert again.sets[0].digest == first.sets[0].digest
