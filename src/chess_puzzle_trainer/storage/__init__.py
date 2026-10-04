"""SQLite event log, set library and derived metrics. See SPEC.md §4.2 and §5."""

from chess_puzzle_trainer.storage import queries
from chess_puzzle_trainer.storage.db import SCHEMA_VERSION, SchemaVersionError
from chess_puzzle_trainer.storage.events import (
    DigestMismatchError,
    Event,
    EventRejectedError,
    EventStore,
    EventType,
    KnownSet,
    NoCycleError,
    RunArchivedError,
    StorageError,
    UnknownSetError,
)
from chess_puzzle_trainer.storage.library import (
    DuplicateSetError,
    LibraryScan,
    ProblemKind,
    ProtectedSetError,
    SetEntry,
    SetLibrary,
    SetLibraryError,
    SetProblem,
    read_bundled_default,
)

__all__ = [
    "SCHEMA_VERSION",
    "DigestMismatchError",
    "DuplicateSetError",
    "Event",
    "EventRejectedError",
    "EventStore",
    "EventType",
    "KnownSet",
    "LibraryScan",
    "NoCycleError",
    "ProblemKind",
    "ProtectedSetError",
    "RunArchivedError",
    "SchemaVersionError",
    "SetEntry",
    "SetLibrary",
    "SetLibraryError",
    "SetProblem",
    "StorageError",
    "UnknownSetError",
    "queries",
    "read_bundled_default",
]
