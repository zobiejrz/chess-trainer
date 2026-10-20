"""SQLite event log, set library and derived metrics. See SPEC.md §4.2 and §5."""

from chess_trainer.storage import queries
from chess_trainer.storage.db import SCHEMA_VERSION, SchemaVersionError
from chess_trainer.storage.events import (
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
from chess_trainer.storage.library import (
    DuplicateSetError,
    LibraryScan,
    ProblemKind,
    ProtectedSetError,
    SetEntry,
    SetLibrary,
    SetLibraryError,
    SetNameError,
    SetNameProblem,
    SetProblem,
    read_bundled_default,
    set_file_name,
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
    "SetNameError",
    "SetNameProblem",
    "SetProblem",
    "StorageError",
    "UnknownSetError",
    "queries",
    "read_bundled_default",
    "set_file_name",
]
