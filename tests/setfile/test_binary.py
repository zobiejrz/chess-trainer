import uuid

import pytest

from chess_puzzle_trainer.setfile import SetFileError
from chess_puzzle_trainer.setfile.binary import Reader, write_str, write_varint


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        (0, "00"),
        (1, "01"),
        (127, "7f"),
        (128, "8001"),
        (300, "ac02"),
        (16383, "ff7f"),
        (16384, "808001"),
        (2**32 - 1, "ffffffff0f"),
    ],
)
def test_varint_round_trip(value: int, encoded: str) -> None:
    out = bytearray()
    write_varint(out, value)
    assert out.hex() == encoded
    reader = Reader(bytes(out))
    assert reader.varint() == value
    assert reader.remaining == 0


@pytest.mark.parametrize("value", [-1, 2**32])
def test_varint_write_rejects_out_of_range(value: int) -> None:
    with pytest.raises(SetFileError):
        write_varint(bytearray(), value)


@pytest.mark.parametrize(
    "encoded",
    [
        "8000",  # 0 with a redundant continuation byte
        "ff00",  # 127, non-minimal
        "80808000",
        "ffffffff1f",  # 2**33 - 1: five bytes but above 2**32 - 1
        "ffffffff8f01",  # six bytes
        "80",  # truncated
        "",
    ],
)
def test_varint_read_rejects(encoded: str) -> None:
    with pytest.raises(SetFileError):
        Reader(bytes.fromhex(encoded)).varint()


def test_str_round_trip() -> None:
    out = bytearray()
    write_str(out, "Café ♞")
    write_str(out, "")
    reader = Reader(bytes(out))
    assert reader.str() == "Café ♞"
    assert reader.str() == ""
    assert reader.remaining == 0


@pytest.mark.parametrize(
    "value",
    [
        "Café",  # NFD
        "a\x00b",
        "x" * 4097,
        "\ud800",  # lone surrogate
    ],
)
def test_str_write_rejects(value: str) -> None:
    with pytest.raises(SetFileError):
        write_str(bytearray(), value)


def test_str_max_length_allowed() -> None:
    out = bytearray()
    write_str(out, "x" * 4096)
    assert Reader(bytes(out)).str() == "x" * 4096


@pytest.mark.parametrize(
    "data",
    [
        b"\x02\xc3\x28",  # invalid UTF-8
        b"\x01\x00",  # U+0000
        b"\x06Cafe\xcc\x81",  # NFD
        b"\x05abc",  # truncated
        b"\x81\x20" + b"x" * 4097,  # longer than 4096 bytes
    ],
)
def test_str_read_rejects(data: bytes) -> None:
    with pytest.raises(SetFileError):
        Reader(data).str()


def test_reader_fixed_width_and_bounds() -> None:
    set_id = uuid.uuid4()
    reader = Reader(b"\x07" + (2**63 + 5).to_bytes(8, "little") + set_id.bytes)
    assert reader.u8() == 7
    assert reader.u64le() == 2**63 + 5
    assert reader.uuid() == set_id
    with pytest.raises(SetFileError):
        reader.u8()


def test_sub_reader_is_bounded() -> None:
    reader = Reader(b"\x01\x02\x03\x04")
    sub = reader.sub(2)
    assert sub.take(2) == b"\x01\x02"
    with pytest.raises(SetFileError):
        sub.u8()
    assert reader.take(2) == b"\x03\x04"
    with pytest.raises(SetFileError):
        Reader(b"\x01").sub(2)
