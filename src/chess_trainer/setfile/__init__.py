"""Puzzle-set `.wpset` reader/writer. See SPEC.md §3."""

from chess_trainer.setfile.codec import (
    compress,
    content_digest,
    decode_payload,
    decompress,
    dumps,
    encode_payload,
    lines_digest,
    loads,
    read_file,
    read_set,
    theme_table,
    write_set,
)
from chess_trainer.setfile.errors import SetFileError
from chess_trainer.setfile.model import Puzzle, PuzzleSet, Section
from chess_trainer.setfile.moves import decode_move, encode_move, sorted_legal_moves
from chess_trainer.setfile.position import (
    decode_position,
    en_passant_candidates,
    encode_position,
    normalize_board,
)

__all__ = [
    "Puzzle",
    "PuzzleSet",
    "Section",
    "SetFileError",
    "compress",
    "content_digest",
    "decode_move",
    "decode_payload",
    "decode_position",
    "decompress",
    "dumps",
    "en_passant_candidates",
    "encode_move",
    "encode_payload",
    "encode_position",
    "lines_digest",
    "loads",
    "normalize_board",
    "read_file",
    "read_set",
    "sorted_legal_moves",
    "theme_table",
    "write_set",
]
