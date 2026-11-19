//! What crosses the boundary (native DESIGN §11.7, §11.10): squares and piece types as small
//! ints, colours as bools, pieces as one code, moves as one packed int, text as Python strings.

use std::borrow::Cow;

use chesscore::{Color, Move, Piece, PieceType, Square};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;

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

/// A square number; `IndexError` unless it is 0–63 (python-chess indexes its tables with it).
pub fn square_of(index: u8) -> PyResult<Square> {
    Square::new(u32::from(index)).ok_or_else(|| PyIndexError::new_err("square out of range"))
}

pub fn piece_type_of(n: u8) -> PyResult<PieceType> {
    PieceType::from_u8(n).ok_or_else(|| PyValueError::new_err("piece type out of range"))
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

/// The text of a Python string. A lone surrogate (which UTF-8 cannot hold) becomes U+FFFD,
/// which no FEN, SAN or UCI field accepts either; messages quote the original string.
pub fn text<'a>(string: &'a Bound<'_, PyString>) -> Cow<'a, str> {
    string.to_cow().unwrap_or_else(|_| string.to_string_lossy())
}

/// Python's `repr` of a string, the quoting of python-chess's messages (native DESIGN §11.5).
pub fn repr(value: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(value.repr()?.to_cow()?.into_owned())
}
