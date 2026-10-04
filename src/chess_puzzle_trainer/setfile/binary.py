"""Primitive types of the `.wpset` payload. See SPEC.md §3.2."""

from __future__ import annotations

import unicodedata
import uuid

from chess_puzzle_trainer.setfile.errors import SetFileError

MAX_VARINT = 2**32 - 1
MAX_VARINT_BYTES = 5
MAX_STR_BYTES = 4096


def write_varint(out: bytearray, value: int) -> None:
    """Append `value` as minimal unsigned LEB128."""
    if not 0 <= value <= MAX_VARINT:
        raise SetFileError(f"varint out of range: {value}")
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)


def check_str(value: str) -> bytes:
    """Validate a `str` field and return its UTF-8 bytes."""
    if "\x00" in value:
        raise SetFileError("string contains U+0000")
    if not unicodedata.is_normalized("NFC", value):
        raise SetFileError(f"string is not NFC-normalised: {value!r}")
    try:
        data = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SetFileError(f"string is not valid Unicode: {value!r}") from exc
    if len(data) > MAX_STR_BYTES:
        raise SetFileError(f"string longer than {MAX_STR_BYTES} bytes")
    return data


def write_str(out: bytearray, value: str) -> None:
    data = check_str(value)
    write_varint(out, len(data))
    out += data


class Reader:
    """Bounds-checked cursor over payload bytes; every read raises `SetFileError` on EOF."""

    __slots__ = ("_data", "_end", "pos")

    def __init__(self, data: bytes, start: int = 0, end: int | None = None) -> None:
        self._data = data
        self._end = len(data) if end is None else end
        self.pos = start

    @property
    def remaining(self) -> int:
        return self._end - self.pos

    def take(self, n: int) -> bytes:
        if n > self.remaining:
            raise SetFileError(f"unexpected end of data at offset {self.pos}")
        chunk = self._data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def sub(self, n: int) -> Reader:
        """Return a reader over the next `n` bytes and skip past them."""
        if n > self.remaining:
            raise SetFileError(f"unexpected end of data at offset {self.pos}")
        reader = Reader(self._data, self.pos, self.pos + n)
        self.pos += n
        return reader

    def u8(self) -> int:
        return self.take(1)[0]

    def u64le(self) -> int:
        return int.from_bytes(self.take(8), "little")

    def varint(self) -> int:
        start = self.pos
        value = 0
        for i in range(MAX_VARINT_BYTES):
            byte = self.u8()
            value |= (byte & 0x7F) << (7 * i)
            if not byte & 0x80:
                if byte == 0 and i > 0:
                    raise SetFileError(f"non-minimal varint at offset {start}")
                if value > MAX_VARINT:
                    raise SetFileError(f"varint out of range at offset {start}")
                return value
        raise SetFileError(f"varint longer than {MAX_VARINT_BYTES} bytes at offset {start}")

    def str(self) -> str:
        start = self.pos
        length = self.varint()
        if length > MAX_STR_BYTES:
            raise SetFileError(f"string longer than {MAX_STR_BYTES} bytes at offset {start}")
        try:
            value = self.take(length).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SetFileError(f"invalid UTF-8 at offset {start}") from exc
        check_str(value)
        return value

    def uuid(self) -> uuid.UUID:
        return uuid.UUID(bytes=self.take(16))
