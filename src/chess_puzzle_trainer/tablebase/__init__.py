"""Syzygy tablebase service for endgame training (Qt-free). See SPEC.md §12."""

from chess_puzzle_trainer.tablebase.manifest import (
    ManifestError,
    TableFile,
    load_bundled_manifest,
    parse_manifest,
)
from chess_puzzle_trainer.tablebase.service import (
    MoveEval,
    Result,
    TablebaseService,
    Unsupported,
    UnsupportedReason,
)
from chess_puzzle_trainer.tablebase.store import (
    DownloadCancelled,
    DownloadError,
    NotEnoughSpace,
    Progress,
    TablebaseStore,
)

__all__ = [
    "DownloadCancelled",
    "DownloadError",
    "ManifestError",
    "MoveEval",
    "NotEnoughSpace",
    "Progress",
    "Result",
    "TableFile",
    "TablebaseService",
    "TablebaseStore",
    "Unsupported",
    "UnsupportedReason",
    "load_bundled_manifest",
    "parse_manifest",
]
