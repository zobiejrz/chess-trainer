//! The records of a `.wpset` payload (SPEC §3.4–§3.6, native DESIGN §11.12): each puzzle's
//! position in its §3.5 bytes, the setup move and the solution as indices into the legal moves
//! sorted by `(from, to, promotion or 0)`, and the v1.1 record extension (rating and theme
//! mask). The header (magic, version, set id, name, metadata, tiers, sections, theme names) is
//! parsed by the Python caller, which passes the offset of the first record, the puzzle count
//! and the number of theme names: its strings need Unicode normalisation checks and Python's
//! `repr` in their messages (§11.12).
//!
//! Payload bytes are untrusted (invariant 5): every read is bounds-checked, nothing is
//! allocated by a length field before the bytes behind it are known to exist, and every failed
//! check is an error whose text is the Python codec's message, offsets counted from the start
//! of the payload.

use std::collections::HashMap;

use crate::bitboard::{BB_A1, BB_A8, BB_ALL, BB_H1, BB_H8, Bitboard, scan_forward};
use crate::fen::EnPassantMode;
use crate::position::Position;
use crate::status::Status;
use crate::types::{Color, Move, Piece, PieceType, Square};

/// The largest `varint` (SPEC §3.2).
pub const MAX_VARINT: u64 = 0xffff_ffff;
const MAX_VARINT_BYTES: usize = 5;
/// The most plies a solution has (SPEC §3.4).
pub const MAX_PLIES: usize = 255;
/// The fewest bytes a record takes: its length, an occupancy, a state byte, the setup move,
/// the ply count and one solution move. Bounds the records reserved for by the bytes left.
const MIN_RECORD_BYTES: usize = 13;
/// The rooks of the state byte's castling bits 1–4 (SPEC §3.5).
const CASTLING_ROOKS: [Bitboard; 4] = [BB_H1, BB_A1, BB_H8, BB_A8];

/// A failed check: what the Python codec says (`SetFileError`'s text).
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum WpsetError {
    /// Any other failed check, with its complete message.
    Message(String),
    /// The position fails `is_valid()`: `invalid position: {fen} ({repr(status)})`. The
    /// caller writes the status with Python's own `Status` flag class.
    InvalidPosition { fen: String, status: Status },
    /// Encoding: the move at `ply` (0 the setup move, then the solution's in order) is not one
    /// of the legal moves of `fen`: `illegal move {uci} in {fen}`. `uci` is `None` for a value
    /// that is not a move at all.
    IllegalMove {
        ply: usize,
        uci: Option<String>,
        fen: String,
    },
}

/// A failed check and where it is.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct RecordError {
    /// The record the check failed in, whose index prefixes the message (`puzzle 3: …`);
    /// `None` between records (a record's length prefix, bytes after the last record).
    pub puzzle: Option<usize>,
    pub error: WpsetError,
}

fn message(text: String) -> WpsetError {
    WpsetError::Message(text)
}

// --- Primitive types (SPEC §3.2) -------------------------------------------------------------

/// A bounds-checked cursor over payload bytes; every read fails with the Python reader's
/// message at the end of its bytes. Offsets are from the start of the payload.
#[derive(Clone, Copy, Debug)]
pub struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
    end: usize,
}

impl<'a> Reader<'a> {
    /// A reader over `data` from offset `start` to its end.
    pub fn new(data: &'a [u8], start: usize) -> Reader<'a> {
        Reader {
            data,
            pos: start,
            end: data.len(),
        }
    }

    pub fn offset(&self) -> usize {
        self.pos
    }

    pub fn remaining(&self) -> usize {
        self.end.saturating_sub(self.pos)
    }

    fn end_of_data(&self) -> WpsetError {
        message(format!("unexpected end of data at offset {}", self.pos))
    }

    /// The next `n` bytes.
    pub fn take(&mut self, n: usize) -> Result<&'a [u8], WpsetError> {
        if n > self.remaining() {
            return Err(self.end_of_data());
        }
        let chunk = self
            .data
            .get(self.pos..self.pos + n)
            .ok_or_else(|| self.end_of_data())?;
        self.pos += n;
        Ok(chunk)
    }

    /// A reader over the next `n` bytes, which this one skips.
    pub fn sub(&mut self, n: usize) -> Result<Reader<'a>, WpsetError> {
        if n > self.remaining() {
            return Err(self.end_of_data());
        }
        let sub = Reader {
            data: self.data,
            pos: self.pos,
            end: self.pos + n,
        };
        self.pos += n;
        Ok(sub)
    }

    pub fn u8(&mut self) -> Result<u8, WpsetError> {
        let byte = self.take(1)?.first().copied();
        byte.ok_or_else(|| self.end_of_data())
    }

    pub fn u64le(&mut self) -> Result<u64, WpsetError> {
        let bytes = <[u8; 8]>::try_from(self.take(8)?).map_err(|_| self.end_of_data())?;
        Ok(u64::from_le_bytes(bytes))
    }

    /// Minimal unsigned LEB128 of at most 5 bytes and at most `MAX_VARINT`.
    pub fn varint(&mut self) -> Result<u64, WpsetError> {
        let start = self.pos;
        let mut value = 0u64;
        for i in 0..MAX_VARINT_BYTES {
            let byte = self.u8()?;
            value |= u64::from(byte & 0x7f) << (7 * i);
            if byte & 0x80 == 0 {
                if byte == 0 && i > 0 {
                    return Err(message(format!("non-minimal varint at offset {start}")));
                }
                if value > MAX_VARINT {
                    return Err(message(format!("varint out of range at offset {start}")));
                }
                return Ok(value);
            }
        }
        Err(message(format!(
            "varint longer than {MAX_VARINT_BYTES} bytes at offset {start}"
        )))
    }
}

/// Appends `value` as minimal unsigned LEB128.
pub fn write_varint(out: &mut Vec<u8>, mut value: u64) {
    while value >= 0x80 {
        out.push((value & 0x7f) as u8 | 0x80);
        value >>= 7;
    }
    out.push(value as u8);
}

// --- Positions (SPEC §3.5) -------------------------------------------------------------------

/// A piece's 4-bit code: its type, plus 8 for black.
fn piece_code(piece: Piece) -> u8 {
    piece.piece_type as u8 | if piece.color.is_white() { 0 } else { 8 }
}

/// The piece of a code: 1–6 white, 9–14 black; 0, 7, 8 and 15 are none.
fn piece_of_code(code: u8) -> Option<Piece> {
    let color = if code & 8 == 0 {
        Color::White
    } else {
        Color::Black
    };
    PieceType::from_u8(code & 7).map(|piece_type| Piece::new(piece_type, color))
}

/// The en passant candidates (SPEC §3.5): the squares a pawn of the side not to move skipped
/// if it just double-pushed next to a pawn of the side to move, by file ascending.
pub fn en_passant_candidates(position: &Position) -> Vec<Square> {
    let us = position.turn();
    let (pawn_rank, skipped_rank, origin_rank) = if us.is_white() { (4, 5, 6) } else { (3, 2, 1) };
    let ours = position.pieces_mask(PieceType::Pawn, us);
    let theirs = position.pieces_mask(PieceType::Pawn, us.other());
    let occupied = position.occupied();
    let at = |file: u8, rank: u8| Square::from_coords(file, rank).map_or(0, Square::bb);
    (0..8u8)
        .filter(|&file| {
            theirs & at(file, pawn_rank) != 0
                && occupied & (at(file, skipped_rank) | at(file, origin_rank)) == 0
                && ours & (at(file.wrapping_sub(1), pawn_rank) | at(file + 1, pawn_rank)) != 0
        })
        .filter_map(|file| Square::from_coords(file, skipped_rank))
        .collect()
}

/// Reads one position and checks it as the Python reader does, in its order: the piece
/// bytes and their padding nibble, each piece code, clean castling rights, the en passant
/// index, then `is_valid()`. The clocks are 0 and 1.
pub fn read_position(reader: &mut Reader<'_>) -> Result<Position, WpsetError> {
    let occupancy = reader.u64le()?;
    let count = occupancy.count_ones() as usize;
    let packed = reader.take(count.div_ceil(2))?;
    if count % 2 == 1 && packed.last().is_some_and(|&last| last >> 4 != 0) {
        return Err(message("non-zero padding nibble in position".to_owned()));
    }
    let mut position = Position::empty();
    for (i, square) in scan_forward(occupancy).enumerate() {
        let byte = packed.get(i / 2).copied().unwrap_or(0);
        let code = if i % 2 == 0 { byte & 0x0f } else { byte >> 4 };
        let piece = piece_of_code(code)
            .ok_or_else(|| message(format!("invalid piece code {code} on {square}")))?;
        position.set_piece_at(square, piece, false);
    }

    let state = reader.u8()?;
    position.set_turn(if state & 1 == 0 {
        Color::White
    } else {
        Color::Black
    });
    let mut rights = 0;
    for (bit, rook) in CASTLING_ROOKS.iter().enumerate() {
        if state & (2 << bit) != 0 {
            rights |= rook;
        }
    }
    position.set_castling_rights(rights);
    if rights != position.clean_castling_rights() {
        let fen = position.fen(EnPassantMode::Legal);
        return Err(message(format!("castling rights are not clean: {fen}")));
    }
    let ep_index = state >> 5;
    if ep_index != 0 {
        let candidates = en_passant_candidates(&position);
        let Some(&square) = candidates.get(usize::from(ep_index - 1)) else {
            let fen = position.fen(EnPassantMode::Legal);
            return Err(message(format!(
                "en passant index {ep_index} out of range: {fen}"
            )));
        };
        position.set_ep_square(Some(square));
    }
    check_valid(&position)?;
    Ok(position)
}

fn check_valid(position: &Position) -> Result<(), WpsetError> {
    let status = position.status();
    if status.is_valid() {
        Ok(())
    } else {
        Err(WpsetError::InvalidPosition {
            fen: position.fen(EnPassantMode::Legal),
            status,
        })
    }
}

/// Appends the §3.5 bytes of `position`, refused unless it is valid. The en passant square
/// is written only if an en passant capture is pseudo-legal.
pub fn write_position(position: &Position, out: &mut Vec<u8>) -> Result<(), WpsetError> {
    check_valid(position)?;
    let occupied = position.occupied();
    out.extend_from_slice(&occupied.to_le_bytes());
    let mut low = None;
    for square in scan_forward(occupied) {
        let code = position.piece_at(square).map_or(0, piece_code);
        match low.take() {
            None => low = Some(code),
            Some(first) => out.push(first | code << 4),
        }
    }
    if let Some(first) = low {
        out.push(first);
    }

    let mut state = u8::from(position.turn() == Color::Black);
    for (bit, rook) in CASTLING_ROOKS.iter().enumerate() {
        if position.castling_rights() & rook != 0 {
            state |= 2 << bit;
        }
    }
    if let Some(ep) = position.ep_square()
        && position.has_pseudo_legal_en_passant()
    {
        let candidates = en_passant_candidates(position);
        let index = candidates
            .iter()
            .position(|&square| square == ep)
            .and_then(|index| u8::try_from(index + 1).ok())
            .filter(|&index| index < 8);
        let Some(index) = index else {
            let fen = position.fen(EnPassantMode::Legal);
            return Err(message(format!(
                "en passant square is not a candidate: {fen}"
            )));
        };
        state |= index << 5;
    }
    out.push(state);
    Ok(())
}

// --- Moves (SPEC §3.6) -----------------------------------------------------------------------

/// The legal moves of `position` sorted by from-square, to-square and promotion piece type
/// (0 for none), ascending: the order move indices count in.
pub fn sorted_legal_moves(position: &Position, out: &mut Vec<Move>) {
    out.clear();
    position.generate_legal(BB_ALL, BB_ALL, out);
    out.sort_unstable_by_key(|m| {
        (
            m.from.to_u8(),
            m.to.to_u8(),
            m.promotion.map_or(0, |p| p as u8),
        )
    });
}

fn decode_move(position: &Position, index: u8, legal: &mut Vec<Move>) -> Result<Move, WpsetError> {
    sorted_legal_moves(position, legal);
    legal.get(usize::from(index)).copied().ok_or_else(|| {
        message(format!(
            "move index {index} out of range ({} legal) in {}",
            legal.len(),
            position.fen(EnPassantMode::Legal)
        ))
    })
}

fn encode_move(
    position: &Position,
    m: Option<Move>,
    ply: usize,
    legal: &mut Vec<Move>,
) -> Result<u8, WpsetError> {
    sorted_legal_moves(position, legal);
    m.and_then(|m| legal.iter().position(|&l| l == m))
        .and_then(|index| u8::try_from(index).ok())
        .ok_or_else(|| WpsetError::IllegalMove {
            ply,
            uci: m.map(Move::uci),
            fen: position.fen(EnPassantMode::Legal),
        })
}

// --- Records (SPEC §3.4) ---------------------------------------------------------------------

/// One decoded record.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct DecodedRecord {
    /// The pre-setup position, clocks 0 and 1.
    pub position: Position,
    pub setup: Move,
    pub solution: Vec<Move>,
    /// The rating (the extension's value less 1), `None` without one.
    pub rating: Option<u64>,
    /// The index of the record's theme mask in `DecodedRecords::masks`.
    pub mask: usize,
}

/// The decoded records and their distinct theme masks.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct DecodedRecords<'a> {
    pub records: Vec<DecodedRecord>,
    /// Each distinct non-zero theme mask once, as its bytes in the payload, first seen first,
    /// after the empty slice at index 0, which stands for no themes (no extension, or a zero
    /// mask).
    pub masks: Vec<&'a [u8]>,
}

/// Decodes the `count` records that start at offset `start` of `payload` and checks that the
/// payload ends after them; `minor` is the payload's minor version (extensions are read from 1
/// on) and `theme_count` the number of names in its `themes` key (0 without one). Stops at the
/// first failed check, as the Python reader does.
pub fn decode_records(
    payload: &[u8],
    start: usize,
    count: usize,
    minor: u8,
    theme_count: usize,
) -> Result<DecodedRecords<'_>, RecordError> {
    let between = |error| RecordError {
        puzzle: None,
        error,
    };
    let mut reader = Reader::new(payload, start);
    let mut records = Vec::with_capacity(count.min(reader.remaining() / MIN_RECORD_BYTES));
    let none: &[u8] = &[];
    let mut masks = vec![none];
    let mut seen: HashMap<&[u8], usize> = HashMap::new();
    let mut legal = Vec::with_capacity(64);
    for index in 0..count {
        let length = reader.varint().map_err(between)?;
        let length = usize::try_from(length).unwrap_or(usize::MAX);
        let mut body = reader.sub(length).map_err(between)?;
        let (mut record, mask) =
            read_record(&mut body, minor, theme_count, &mut legal).map_err(|error| {
                RecordError {
                    puzzle: Some(index),
                    error,
                }
            })?;
        if let Some(mask) = mask {
            record.mask = *seen.entry(mask).or_insert_with(|| {
                masks.push(mask);
                masks.len() - 1
            });
        }
        records.push(record);
    }
    if reader.remaining() > 0 {
        let trailing = reader.remaining();
        return Err(between(message(format!(
            "{trailing} trailing bytes after last record"
        ))));
    }
    Ok(DecodedRecords { records, masks })
}

/// One record's body; the mask is `None` without themes.
fn read_record<'a>(
    body: &mut Reader<'a>,
    minor: u8,
    theme_count: usize,
    legal: &mut Vec<Move>,
) -> Result<(DecodedRecord, Option<&'a [u8]>), WpsetError> {
    let position = read_position(body)?;
    let mut board = position;
    let setup = decode_move(&board, body.u8()?, legal)?;
    board.play_unchecked(setup);
    let plies = body.u8()?;
    if plies % 2 == 0 {
        return Err(message(format!("ply count must be odd and ≥ 1: {plies}")));
    }
    let mut solution = Vec::with_capacity(usize::from(plies));
    for _ in 0..plies {
        let m = decode_move(&board, body.u8()?, legal)?;
        board.play_unchecked(m);
        solution.push(m);
    }
    let mut record = DecodedRecord {
        position,
        setup,
        solution,
        rating: None,
        mask: 0,
    };
    if minor < 1 || body.remaining() == 0 {
        return Ok((record, None)); // a v1.0 extension is ignored (§3.8)
    }
    let rating = body.varint()?;
    let mask = body.take(theme_count.div_ceil(8))?;
    let spare = theme_count % 8;
    if spare != 0 && mask.last().is_some_and(|&last| last >> spare != 0) {
        return Err(message(
            "theme mask has bits beyond the theme list".to_owned(),
        ));
    }
    let themed = mask.iter().any(|&byte| byte != 0);
    if rating == 0 && !themed && body.remaining() == 0 {
        return Err(message(
            "an extension without rating and themes must be empty".to_owned(),
        ));
    }
    // Remaining bytes are fields of later minor versions (§3.8); a 1.1 reader ignores them.
    record.rating = rating.checked_sub(1);
    Ok((record, themed.then_some(mask)))
}

/// `Ok(n)` if a solution of `n` plies can be written: odd, 1 to 255.
pub fn check_plies(n: usize) -> Result<u8, WpsetError> {
    match u8::try_from(n) {
        Ok(plies) if plies % 2 == 1 => Ok(plies),
        _ => Err(message(format!(
            "solution must have an odd number of plies in 1..{MAX_PLIES}: {n}"
        ))),
    }
}

/// The line of one record (position, setup move, ply count, solution: everything before the
/// extension, SPEC §3.4), checked as the Python writer does, in its order: the ply count, the
/// position, then each move legal where it is played. `None` in place of a move is a value
/// that is no move; it is never legal.
pub fn encode_line(
    position: &Position,
    setup: Option<Move>,
    solution: &[Option<Move>],
) -> Result<Vec<u8>, WpsetError> {
    let plies = check_plies(solution.len())?;
    let mut out = Vec::with_capacity(28 + solution.len());
    write_position(position, &mut out)?;
    let mut legal = Vec::with_capacity(64);
    let mut board = *position;
    out.push(encode_move(&board, setup, 0, &mut legal)?);
    if let Some(m) = setup {
        board.play_unchecked(m);
    }
    out.push(plies);
    for (i, &m) in solution.iter().enumerate() {
        out.push(encode_move(&board, m, i + 1, &mut legal)?);
        if let Some(m) = m {
            board.play_unchecked(m);
        }
    }
    Ok(out)
}

// --- Games (`.wpgames`, SPEC §13.4) ----------------------------------------------------------

/// The moves of a game from the initial position as move indices (SPEC §3.6), one byte per
/// ply, as a `.wpgames` record stores them (SPEC §13.4). `None` in place of a move is never
/// legal; the first illegal move is `IllegalMove` with its ply (0 for the game's first).
pub fn encode_game(moves: &[Option<Move>]) -> Result<Vec<u8>, WpsetError> {
    let mut board = Position::starting();
    let mut legal = Vec::with_capacity(64);
    let mut out = Vec::with_capacity(moves.len());
    for (ply, &m) in moves.iter().enumerate() {
        out.push(encode_move(&board, m, ply, &mut legal)?);
        if let Some(m) = m {
            board.play_unchecked(m);
        }
    }
    Ok(out)
}

/// The moves of a game from the initial position whose move indices (SPEC §3.6) are
/// `indices`; the first index out of range is the error the Python reader reports.
pub fn decode_game(indices: &[u8]) -> Result<Vec<Move>, WpsetError> {
    let mut board = Position::starting();
    let mut legal = Vec::with_capacity(64);
    let mut out = Vec::with_capacity(indices.len());
    for &index in indices {
        let m = decode_move(&board, index, &mut legal)?;
        board.play_unchecked(m);
        out.push(m);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn varints_as_the_python_reader_reads_them() {
        let read = |bytes: &[u8]| Reader::new(bytes, 0).varint();
        assert_eq!(read(&[0]), Ok(0));
        assert_eq!(read(&[0xdd, 0x0b]), Ok(1501));
        assert_eq!(read(&[0xff, 0xff, 0xff, 0xff, 0x0f]), Ok(MAX_VARINT));
        let error = |text: &str| Err(WpsetError::Message(text.to_owned()));
        assert_eq!(read(&[0x81, 0x00]), error("non-minimal varint at offset 0"));
        assert_eq!(
            read(&[0xff, 0xff, 0xff, 0xff, 0x1f]),
            error("varint out of range at offset 0")
        );
        assert_eq!(
            read(&[0x80, 0x80, 0x80, 0x80, 0x80, 0x00]),
            error("varint longer than 5 bytes at offset 0")
        );
        assert_eq!(read(&[0x80]), error("unexpected end of data at offset 1"));
        for value in [0, 1, 127, 128, 1501, 16_383, 16_384, MAX_VARINT] {
            let mut out = Vec::new();
            write_varint(&mut out, value);
            assert_eq!(read(&out), Ok(value));
        }
    }

    #[test]
    fn a_reader_past_its_end_reads_nothing() {
        let mut reader = Reader::new(&[1, 2, 3], 5);
        assert_eq!(reader.remaining(), 0);
        assert!(reader.take(0).is_err());
        assert!(reader.u8().is_err());
    }
}
