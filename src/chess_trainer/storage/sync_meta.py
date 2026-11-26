"""This device's identity in `sync_meta`: its id, name and sequence counter. SPEC.md §16.1.

`device_id` is made by migration 6 and never changes; `next_seq` is the `origin_seq` of the
device's next event or tombstone and never decreases; `device_name` labels the device in save
files and is written when the store opens a database without one; `merged:<device id>` records
the newest save file of another device that was merged (§16.12). Callers group writes in their
own transaction (`storage.db.transaction`).
"""

from __future__ import annotations

import platform
import sqlite3
import unicodedata
import uuid

DEVICE_ID = "device_id"
DEVICE_NAME = "device_name"
NEXT_SEQ = "next_seq"
MERGED_PREFIX = "merged:"

DEVICE_NAME_MAX = 64
"""Characters of a device name, after trimming."""
FALLBACK_DEVICE_NAME = "This computer"
"""The default name when the computer's own is empty or not a valid name (§16.1)."""


class DeviceNameError(ValueError):
    """Not a valid device name: 1 to 64 characters after trimming, no control character or lone
    surrogate."""


def _get(conn: sqlite3.Connection, key: str) -> object:
    row = conn.execute("SELECT value FROM sync_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def _set(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute("INSERT OR REPLACE INTO sync_meta (key, value) VALUES (?, ?)", (key, value))


def device_id(conn: sqlite3.Connection) -> uuid.UUID:
    value = _get(conn, DEVICE_ID)
    if not isinstance(value, bytes) or len(value) != 16:
        raise sqlite3.DatabaseError("sync_meta holds no valid device_id")
    return uuid.UUID(bytes=value)


def next_seq(conn: sqlite3.Connection) -> int:
    value = _get(conn, NEXT_SEQ)
    if not isinstance(value, int) or value < 1:
        raise sqlite3.DatabaseError("sync_meta holds no valid next_seq")
    return value


def take_seq(conn: sqlite3.Connection) -> int:
    """The next `origin_seq`, counted as used (`next_seq` + 1). Call inside the transaction of
    the append that uses it."""
    seq = next_seq(conn)
    _set(conn, NEXT_SEQ, seq + 1)
    return seq


def raise_next_seq(conn: sqlite3.Connection, at_least: int) -> int:
    """Make `next_seq` at least `at_least`, never lowering it (a restore, §16.11); returns the
    new value. Call inside the transaction that stores the rows it accounts for."""
    seq = next_seq(conn)
    if at_least > seq:
        _set(conn, NEXT_SEQ, at_least)
        return at_least
    return seq


def device_name(conn: sqlite3.Connection) -> str | None:
    value = _get(conn, DEVICE_NAME)
    return value if isinstance(value, str) else None


def check_device_name(name: str) -> str:
    """`name` trimmed, if it is a valid device name; else raises `DeviceNameError`."""
    trimmed = name.strip()
    if not 1 <= len(trimmed) <= DEVICE_NAME_MAX:
        raise DeviceNameError(f"a device name has 1 to {DEVICE_NAME_MAX} characters: {name!r}")
    if any(unicodedata.category(char) == "Cc" for char in trimmed):
        raise DeviceNameError(f"a device name has no control character: {name!r}")
    if any(unicodedata.category(char) == "Cs" for char in trimmed):
        # not valid Unicode: it could not be written to a save file or a file name (§16.4)
        raise DeviceNameError(f"a device name has no lone surrogate: {name!r}")
    return trimmed


def default_device_name(node: str | None = None) -> str:
    """The computer's name (`platform.node()` unless `node` is given) without surrounding white
    space, cut to 64 characters; `This computer` if that is empty or not a valid name."""
    cut = (platform.node() if node is None else node).strip()[:DEVICE_NAME_MAX]
    try:
        return check_device_name(cut)
    except DeviceNameError:
        return FALLBACK_DEVICE_NAME


def set_device_name(conn: sqlite3.Connection, name: str) -> str:
    """Store `name` (trimmed) as this device's name; raises `DeviceNameError` if invalid."""
    trimmed = check_device_name(name)
    _set(conn, DEVICE_NAME, trimmed)
    return trimmed


def ensure_device_name(conn: sqlite3.Connection, default: str) -> str:
    """This device's name, writing `default` first if the database has none (§16.1)."""
    current = device_name(conn)
    if current is not None:
        return current
    conn.execute(
        "INSERT OR IGNORE INTO sync_meta (key, value) VALUES (?, ?)",
        (DEVICE_NAME, check_device_name(default)),
    )
    stored = device_name(conn)
    assert stored is not None
    return stored


def _merged_key(device: uuid.UUID) -> str:
    return f"{MERGED_PREFIX}{device.hex}"


def merged(conn: sqlite3.Connection, device: uuid.UUID) -> int | None:
    """The `created_ms` of the newest save file of `device` merged, or found to hold nothing
    new (§16.12, §16.14); `None` if none was."""
    value = _get(conn, _merged_key(device))
    return value if isinstance(value, int) else None


def record_merged(conn: sqlite3.Connection, device: uuid.UUID, created_ms: int) -> None:
    """Remember a save file of `device` created at `created_ms` as merged; an older one than
    already recorded changes nothing."""
    known = merged(conn, device)
    if known is None or created_ms > known:
        _set(conn, _merged_key(device), created_ms)
