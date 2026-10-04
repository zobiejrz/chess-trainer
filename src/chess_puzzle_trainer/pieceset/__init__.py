"""Piece-set folder discovery and manifest validation. See SPEC.md §9.2."""

from chess_puzzle_trainer.pieceset.folder import (
    DEFAULT_PIECE_SET,
    PIECE_KEYS,
    ImageFormat,
    PieceImage,
    PieceSet,
    PieceSetError,
    PieceSetProblem,
    PieceSetScan,
    bundled_piece_set,
    is_valid_id,
    load_piece_set,
    piece_key,
    scan_piece_sets,
)

__all__ = [
    "DEFAULT_PIECE_SET",
    "PIECE_KEYS",
    "ImageFormat",
    "PieceImage",
    "PieceSet",
    "PieceSetError",
    "PieceSetProblem",
    "PieceSetScan",
    "bundled_piece_set",
    "is_valid_id",
    "load_piece_set",
    "piece_key",
    "scan_piece_sets",
]
