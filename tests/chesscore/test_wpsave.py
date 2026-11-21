"""The native events codec of `.wpsave` files through the facade (native DESIGN §14.7, card
13b): the calls, their order, their errors, and what crosses. `tests/savefile/
test_native_events.py` holds it against `savefile.format`'s Python line reader."""

import pytest

from chess_trainer import chesscore
from chess_trainer.storage.events import EventType

O1 = 0x00112233445566778899AABBCCDDEEFF
SET = 0x0F0E0D0C0B0A09080706050403020100
SHOWN = (
    b'{"c":1,"i":0,"o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836801000,"s":2,'
    b'"set":"0f0e0d0c0b0a09080706050403020100","t":"puzzle_shown","ts":1793836801000}'
)
HINT = (
    b'{"c":1,"d":{"hint":1},"i":0,"m":"g1f3","o":"00112233445566778899aabbccddeeff","off":3600,'
    b'"ok":0,"ord":1793836809000,"p":2,"s":4,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,'
    b'"t":"move_attempted","ts":1793836808990}'
)
HINT_VIEW = (1793836809000, O1, 4, SET, 1, 0, "move_attempted", 2)
SHOWN_FIELDS = (O1, 2, 1793836801000, "puzzle_shown", 1793836801000, 3600, SET, 1, 0, None, None)


def test_the_event_types_are_the_logs() -> None:
    assert sorted(chesscore.EVENT_TYPES) == sorted(t.value for t in EventType)


def test_a_member_is_read_with_its_pending_lines_given_back() -> None:
    content = SHOWN + b"\n" + HINT + b"\n"
    table = chesscore.decode_events(content)
    assert len(table) == 2
    lines = table.pending()
    number, start, end = next(lines)
    assert (number, content[start:end]) == (2, HINT)
    table.add(HINT_VIEW)
    assert list(lines) == []
    assert table.check([(SET, 10)], [], []) == ([(O1, 4)], [(SET, 2, 0)])
    ids = table.ids()
    assert ids == [O1, SET]
    types = list(chesscore.EVENT_TYPES)
    row = table.rows(["origin", "set"], types, 0, 10)
    fields = ("origin", 2, 1793836801000, "puzzle_shown", 1793836801000, 3600, "set", 1, 0)
    assert row == [(*fields, None, None, None, None, None)]


def test_calls_out_of_order_are_refused() -> None:
    table = chesscore.decode_events(HINT + b"\n")
    with pytest.raises(ValueError, match="no pending line"):
        table.add(HINT_VIEW)
    with pytest.raises(ValueError, match="not every line"):
        table.check([], [], [])
    lines = table.pending()
    next(lines)
    with pytest.raises(ValueError, match="was not added"):
        next(lines)
    with pytest.raises(ValueError, match="one object per id"):
        table.rows([], [], 0, 1)


@pytest.mark.parametrize(
    ("content", "kind", "line", "message"),
    [
        (SHOWN, chesscore.EventsError.FRAMING, 1, "does not end in a newline"),
        (SHOWN + b"\n\n", chesscore.EventsError.FRAMING, 2, "empty line"),
        (b"x" * (2**20 + 1) + b"\n", chesscore.EventsError.LIMIT, 1, "line above 1048576 bytes"),
    ],
)
def test_framing_errors(content: bytes, kind: int, line: int, message: str) -> None:
    with pytest.raises(chesscore.EventsError) as caught:
        chesscore.decode_events(content)
    error = caught.value
    assert (error.kind, error.member, error.line, str(error)) == (
        kind,
        chesscore.EventsError.EVENTS,
        line,
        message,
    )


def test_cross_check_errors_name_their_member() -> None:
    table = chesscore.decode_events(SHOWN + b"\n")
    assert list(table.pending()) == []
    with pytest.raises(chesscore.EventsError) as caught:
        table.check([(SET, 10)], [], [(5, O1, 2)])
    error = caught.value
    assert (error.kind, error.member, error.line) == (
        chesscore.EventsError.RECORD,
        chesscore.EventsError.ENDGAME_ATTEMPTS,
        1,
    )
    assert error.message == 'repeats "o", "s" 00112233445566778899aabbccddeeff 2'


def test_lines_are_written_from_fields_with_d_spliced_in() -> None:
    hint = (O1, 4, 1793836809000, "move_attempted", 1793836808990, 3600, SET, 1, 0, 2, 2)
    rows: list[chesscore.EventFields] = [(*SHOWN_FIELDS, None, None), (*hint, "g1f3", False)]
    assert chesscore.encode_events(rows, [(1, b'{"hint":1}')]) == SHOWN + b"\n" + HINT + b"\n"
    assert chesscore.encode_events([], []) == b""
    long = [(0, b'"' + b"x" * 2**20 + b'"')]
    with pytest.raises(chesscore.EventsError) as caught:
        chesscore.encode_events(rows[:1], long, first_line=8193)  # a part of a member
    assert caught.value.line == 8193


def test_the_encoder_refuses_what_no_valid_record_holds() -> None:
    row = (*SHOWN_FIELDS, None, None)
    with pytest.raises(chesscore.EventsError) as caught:
        chesscore.encode_events([row, row], [(1, b'"' + b"x" * 2**20 + b'"')])
    assert (caught.value.kind, caught.value.line) == (chesscore.EventsError.LIMIT, 2)
    for bad in (
        (*SHOWN_FIELDS[:3], "no_type", *SHOWN_FIELDS[4:], None, None),
        (*SHOWN_FIELDS, "e2e9", None),
        (*SHOWN_FIELDS, None, 1),
        (*SHOWN_FIELDS[:1], 2**63, *SHOWN_FIELDS[2:], None, None),
        (-1, *SHOWN_FIELDS[1:], None, None),
        SHOWN_FIELDS,
    ):
        with pytest.raises((TypeError, ValueError, OverflowError)):
            chesscore.encode_events([bad], [])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="by index"):
        chesscore.encode_events([row], [(1, b"{}")])


def test_a_panic_is_a_native_panic_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def panic(*args: object) -> object:
        chesscore._panic_for_tests("codec panic")
        raise AssertionError("unreachable")

    table = chesscore.decode_events(SHOWN + b"\n")
    monkeypatch.setattr(table, "_table", type("Broken", (), {"next_pending": panic})())
    with pytest.raises(chesscore.NativePanicError, match=r"^codec panic$"):
        list(table.pending())
