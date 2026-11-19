//! What crosses the boundary (native DESIGN §11.7, §11.10): squares and piece types as small
//! ints, colours as bools, pieces as one code, moves as one packed int, text as Python strings.

use std::borrow::Cow;

use chesscore::{Bitboard, Color, Move, Piece, PieceType, RawPosition, Square};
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

/// The decoded-set cache's 14 integers (SPEC §4.2) as a `RawPosition`: pawns … kings, white,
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
