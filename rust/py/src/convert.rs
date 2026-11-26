//! What crosses the boundary (native DESIGN §11.7, §11.10): squares and piece types as small
//! ints, colours as bools, pieces as one code, moves as one packed int, text as Python strings.

use std::borrow::Cow;

use chesscore::{Bitboard, Color, Move, Piece, PieceType, RawPosition, Square};
use pyo3::exceptions::{PyIndexError, PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

/// A move as the facade packs it: `from | to << 6 | promotion << 12 | drop << 15`, a missing
/// promotion or drop as 0. The null move packs as 0.
pub fn pack(m: Move) -> u32 {
    let code = |piece_type: Option<PieceType>| piece_type.map_or(0, |p| p as u32);
    m.from.to_u8() as u32
        | (m.to.to_u8() as u32) << 6
        | code(m.promotion) << 12
        | code(m.drop) << 15
}

/// The move `pack` gives `packed` for; `ValueError` for bits it never sets.
pub fn unpack(packed: u32) -> PyResult<Move> {
    if packed >> 18 != 0 {
        return Err(PyValueError::new_err("not a packed move"));
    }
    let piece_type = |code: u32| match code {
        0 => Ok(None),
        code => PieceType::from_u8(code as u8)
            .map(Some)
            .ok_or_else(|| PyValueError::new_err("not a packed move")),
    };
    Ok(Move::new(
        Square::from_index_masked(packed),
        Square::from_index_masked(packed >> 6),
        piece_type(packed >> 12 & 7)?,
        piece_type(packed >> 15 & 7)?,
    ))
}

pub fn pack_all(moves: impl IntoIterator<Item = Move>) -> Vec<u32> {
    moves.into_iter().map(pack).collect()
}

// --- int arguments ----------------------------------------------------------------------
//
// PyO3 raises `OverflowError` for an int outside a Rust integer type (a negative square, a
// huge clock), which is not the documented error (native DESIGN §11.10). The bindings take such
// arguments as Python objects and convert them here; a non-int stays PyO3's `TypeError`.

/// `value` as an `i128`, `None` if it is an int beyond even that.
fn wide_int(value: &Bound<'_, PyAny>) -> PyResult<Option<i128>> {
    match value.extract::<i128>() {
        Ok(n) => Ok(Some(n)),
        Err(error) if error.is_instance_of::<PyOverflowError>(value.py()) => Ok(None),
        Err(error) => Err(error),
    }
}

/// `value` as a `T`, `out_of_range()` when it does not fit.
fn int_in<T: TryFrom<i128>>(
    value: &Bound<'_, PyAny>,
    out_of_range: impl Fn() -> PyErr,
) -> PyResult<T> {
    wide_int(value)?
        .and_then(|n| T::try_from(n).ok())
        .ok_or_else(out_of_range)
}

fn square_error() -> PyErr {
    PyIndexError::new_err("square out of range")
}

fn piece_type_error() -> PyErr {
    PyValueError::new_err("piece type out of range")
}

/// A square number; `IndexError` unless it is 0–63 (python-chess indexes its tables with it).
pub fn square_of(index: u8) -> PyResult<Square> {
    Square::new(u32::from(index)).ok_or_else(square_error)
}

/// A square argument: any int, `IndexError` unless it is 0–63.
pub fn square_arg(value: &Bound<'_, PyAny>) -> PyResult<Square> {
    square_of(int_in(value, square_error)?)
}

pub fn piece_type_of(n: u8) -> PyResult<PieceType> {
    PieceType::from_u8(n).ok_or_else(piece_type_error)
}

/// A piece-type argument: any int, `ValueError` unless it is 1–6.
pub fn piece_type_arg(value: &Bound<'_, PyAny>) -> PyResult<PieceType> {
    piece_type_of(int_in(value, piece_type_error)?)
}

/// A piece-code argument (`piece_code`): any int, `ValueError` unless it is one.
pub fn piece_arg(value: &Bound<'_, PyAny>) -> PyResult<Piece> {
    piece_of(int_in(value, || {
        PyValueError::new_err("piece out of range")
    })?)
}

/// A clock argument: any int, `ValueError` (naming `what`) unless it is 0 to 2^64 − 1.
pub fn clock_arg(value: &Bound<'_, PyAny>, what: &str) -> PyResult<u64> {
    int_in(value, || {
        PyValueError::new_err(format!("{what} out of range"))
    })
}

/// A count argument: any int, `None` if negative, saturated at `usize::MAX` above it.
pub fn count_arg(value: &Bound<'_, PyAny>) -> PyResult<Option<usize>> {
    let negative = match wide_int(value)? {
        Some(n) => n < 0,
        None => value.lt(0)?,
    };
    Ok(if negative {
        None
    } else {
        Some(
            wide_int(value)?
                .and_then(|n| usize::try_from(n).ok())
                .unwrap_or(usize::MAX),
        )
    })
}

/// A piece as one code: its type (1–6) plus 8 for white.
pub fn piece_code(piece: Piece) -> u8 {
    piece.piece_type as u8 | if piece.color.is_white() { 8 } else { 0 }
}

pub fn piece_of(code: u8) -> PyResult<Piece> {
    Ok(Piece::new(
        piece_type_of(code & 7)?,
        Color::from_bool(code & 8 != 0),
    ))
}

/// The text of a Python string. Each lone surrogate (which UTF-8 cannot hold) becomes one
/// U+FFFD, which no FEN, SAN or UCI field accepts either, so the text has exactly the string's
/// characters and a character count in it is one in the string (native DESIGN §12.4);
/// messages quote the original string.
pub fn text<'a>(string: &'a Bound<'_, PyString>) -> Cow<'a, str> {
    string
        .to_cow()
        .unwrap_or_else(|_| Cow::Owned(replace_surrogates(string)))
}

/// `string` with each lone surrogate replaced by one U+FFFD. PyO3's `to_string_lossy` gives
/// three (one per byte of the surrogate's UTF-8 form), so the string is read here code point by
/// code point instead: UTF-32 with `surrogatepass` holds every code point as four bytes.
fn replace_surrogates(string: &Bound<'_, PyString>) -> String {
    let encoded = string
        .call_method1("encode", ("utf-32-le", "surrogatepass"))
        .and_then(|bytes| Ok(bytes.cast_into::<PyBytes>()?));
    let Ok(encoded) = encoded else {
        return string.to_string_lossy().into_owned(); // never: every str encodes so
    };
    encoded
        .as_bytes()
        .as_chunks::<4>()
        .0
        .iter()
        .map(|&unit| {
            char::from_u32(u32::from_le_bytes(unit)).unwrap_or(char::REPLACEMENT_CHARACTER)
        })
        .collect()
}

/// Python's `repr` of a string, the quoting of python-chess's messages (native DESIGN §11.5).
pub fn repr(value: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(value.repr()?.to_cow()?.into_owned())
}

/// The 14 raw integers (native DESIGN §11.2) as a `RawPosition`: pawns … kings, white,
/// black, promoted, turn (0/1), castling rights, en passant square (−1: none), half-move clock,
/// fullmove number. The error names what is out of range (`Board.from_raw`'s `ValueError`).
pub fn raw_position(values: &[i128]) -> Result<RawPosition, &'static str> {
    let &[
        p,
        n,
        b,
        r,
        q,
        k,
        white,
        black,
        promoted,
        turn,
        castling,
        ep,
        half,
        full,
    ] = values
    else {
        return Err("expected 14 integers");
    };
    let turn = match turn {
        0 => Color::Black,
        1 => Color::White,
        _ => return Err("turn out of range"),
    };
    let ep_square = match ep {
        -1 => None,
        ep => Some(
            u32::try_from(ep)
                .ok()
                .and_then(Square::new)
                .ok_or("en passant square out of range")?,
        ),
    };
    let bitboard = |value: i128| Bitboard::try_from(value).map_err(|_| "bitboard out of range");
    let clock = |value: i128| u64::try_from(value).map_err(|_| "bad clock");
    Ok(RawPosition {
        pieces: [
            bitboard(p)?,
            bitboard(n)?,
            bitboard(b)?,
            bitboard(r)?,
            bitboard(q)?,
            bitboard(k)?,
        ],
        white: bitboard(white)?,
        black: bitboard(black)?,
        promoted: bitboard(promoted)?,
        turn,
        castling_rights: bitboard(castling)?,
        ep_square,
        halfmove_clock: clock(half)?,
        fullmove_number: clock(full)?,
    })
}
