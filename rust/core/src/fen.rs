//! FEN in and out, and a text diagram (native DESIGN §11.4, §11.6). FEN reading has python-chess's
//! leniency as card 02 pinned it:
//! one to six fields (missing ones default to `w - - 0 1`), any whitespace between them, `~`
//! promoted marks, Shredder/X-FEN castling letters, an en passant square on any square.
//!
//! The clocks go through a pluggable parser: Python's `int()` accepts Unicode decimal digits
//! the default ASCII parser does not, so the bindings pass one that calls `int()`.

use crate::bitboard::{BB_RANK_1, BB_RANK_8, lsb, msb};
use crate::error::FenError;
use crate::position::Position;
use crate::types::{Color, Piece, PieceType, Square};

/// When `fen()` and `epd()` write the en passant square (python-chess's `en_passant=`).
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum EnPassantMode {
    /// Only if a legal en passant capture exists (the default).
    #[default]
    Legal,
    /// Whenever it is set, even where no pawn could take or on an impossible square.
    Fen,
    /// Only if a pseudo-legal en passant capture exists.
    Xfen,
}

/// A clock field as a clock parser reads it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ClockValue {
    Value(u64),
    /// An integer below zero.
    Negative,
    /// Not an integer, or one above `u64::MAX`.
    Invalid,
}

/// Python's whitespace for `str.split()`: Unicode White_Space plus U+001C–U+001F.
pub fn is_python_whitespace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// The ASCII part of Python's `int()`: an optional sign, then digits with single underscores
/// between them (`+3`, `-0`, `1_0`, `007`).
pub fn parse_clock_ascii(text: &str) -> ClockValue {
    let (negative, digits) = match text.as_bytes() {
        [b'+', rest @ ..] => (false, rest),
        [b'-', rest @ ..] => (true, rest),
        rest => (false, rest),
    };
    let mut value: Option<u64> = Some(0);
    let mut nonzero = false;
    let mut after_digit = false;
    for &byte in digits {
        match byte {
            b'_' if after_digit => after_digit = false,
            b'0'..=b'9' => {
                let digit = u64::from(byte - b'0');
                nonzero |= digit != 0;
                value = value
                    .and_then(|v| v.checked_mul(10))
                    .and_then(|v| v.checked_add(digit));
                after_digit = true;
            }
            _ => return ClockValue::Invalid,
        }
    }
    if !after_digit {
        return ClockValue::Invalid; // empty, or a trailing underscore
    }
    match (negative && nonzero, value) {
        (true, _) => ClockValue::Negative,
        (false, Some(v)) => ClockValue::Value(v),
        (false, None) => ClockValue::Invalid,
    }
}

fn is_castling_field(part: &str) -> bool {
    if part == "-" {
        return true;
    }
    let bytes = part.as_bytes();
    let upper = bytes
        .iter()
        .take_while(|b| matches!(b, b'K' | b'Q' | b'A'..=b'H'))
        .count();
    let lower = bytes.get(upper..).unwrap_or_default();
    upper <= 2 && lower.len() <= 2 && lower.iter().all(|b| matches!(b, b'k' | b'q' | b'a'..=b'h'))
}

impl Position {
    /// `Board(fen)` with the ASCII clock parser.
    pub fn from_fen(fen: &str) -> Result<Position, FenError> {
        Position::from_fen_with(fen, parse_clock_ascii)
    }

    /// `Board(fen)`, reading the clock fields with `clock`. The checks run in python-chess's
    /// order: empty, turn, castling, en passant, half-move clock, fullmove number, extra
    /// fields, and last the position part. A fullmove number of 0 becomes 1.
    pub fn from_fen_with(
        fen: &str,
        mut clock: impl FnMut(&str) -> ClockValue,
    ) -> Result<Position, FenError> {
        let mut parts = fen
            .split(is_python_whitespace)
            .filter(|part| !part.is_empty());
        let board_part = parts.next().ok_or(FenError::Empty)?;
        let turn = match parts.next() {
            None | Some("w") => Color::White,
            Some("b") => Color::Black,
            Some(_) => return Err(FenError::Turn),
        };
        let castling_part = parts.next().unwrap_or("-");
        if !is_castling_field(castling_part) {
            return Err(FenError::Castling);
        }
        let ep_square = match parts.next() {
            None | Some("-") => None,
            Some(part) => Some(Square::parse(part).ok_or(FenError::EnPassant)?),
        };
        let halfmove_clock = match parts.next().map(&mut clock) {
            None => 0,
            Some(ClockValue::Value(value)) => value,
            Some(ClockValue::Negative) => return Err(FenError::HalfmoveNegative),
            Some(ClockValue::Invalid) => return Err(FenError::HalfmoveInvalid),
        };
        let fullmove_number = match parts.next().map(&mut clock) {
            None => 1,
            Some(ClockValue::Value(value)) => value.max(1),
            Some(ClockValue::Negative) => return Err(FenError::FullmoveNegative),
            Some(ClockValue::Invalid) => return Err(FenError::FullmoveInvalid),
        };
        if parts.next().is_some() {
            return Err(FenError::TooManyParts);
        }
        let mut position = Position::empty();
        position.set_board_fen(board_part)?;
        position.turn = turn;
        position.castling_rights = position.castling_from_fen(castling_part);
        position.ep_square = ep_square;
        position.halfmove_clock = halfmove_clock;
        position.fullmove_number = fullmove_number;
        Ok(position)
    }

    /// Replaces the pieces with those of a FEN position part (ranks 8 to 1, `/` between them,
    /// digits 1–8 for empty squares, `~` after a piece marks it promoted).
    pub fn set_board_fen(&mut self, board_part: &str) -> Result<(), FenError> {
        let rows: Vec<&str> = board_part.split('/').take(9).collect();
        if rows.len() != 8 {
            return Err(FenError::Rows);
        }
        let mut placed = Position::empty();
        for (row, text) in (0u8..8).rev().zip(rows) {
            let mut file: u32 = 0;
            let mut last: Option<Square> = None;
            let mut previous_digit = false;
            for c in text.chars() {
                if let Some(digit) = c.to_digit(10).filter(|d| (1..=8).contains(d)) {
                    if previous_digit {
                        return Err(FenError::SubsequentDigits);
                    }
                    file = file.saturating_add(digit);
                    previous_digit = true;
                    last = None;
                } else if c == '~' {
                    let square = last.take().ok_or(FenError::InvalidCharacter)?;
                    placed.promoted |= square.bb();
                    previous_digit = false;
                } else if let Some(piece) = Piece::from_symbol(c) {
                    last = u8::try_from(file)
                        .ok()
                        .and_then(|f| Square::from_coords(f, row));
                    if let Some(square) = last {
                        placed.set_piece_at(square, piece, false);
                    }
                    file = file.saturating_add(1);
                    previous_digit = false;
                } else {
                    return Err(FenError::InvalidCharacter);
                }
            }
            if file != 8 {
                return Err(FenError::Columns);
            }
        }
        self.by_type = placed.by_type;
        self.by_color = placed.by_color;
        self.promoted = placed.promoted;
        Ok(())
    }

    /// The rook squares a valid castling field names on this board (native DESIGN §11.4), for
    /// white with its rooks on rank 1 and its king where it stands (the highest, if several),
    /// squares compared by number:
    /// - `K`: the highest rook if it stands above the king, else h1 (no rook, no king, or the
    ///   highest rook below the king);
    /// - `Q`: the lowest rook if it stands below the king; nothing if there is no rook; else
    ///   a1 (the lowest rook above the king, or no king at all);
    /// - `A`–`H`: the square of that file on rank 1 whatever stands there;
    ///
    /// lowercase the same for black on rank 8.
    fn castling_from_fen(&self, part: &str) -> u64 {
        let mut rights = 0;
        for c in part.chars().filter(|&c| c != '-') {
            let color = Color::from_bool(c.is_ascii_uppercase());
            let (back, rank) = if color.is_white() {
                (BB_RANK_1, 0)
            } else {
                (BB_RANK_8, 7)
            };
            let rooks = self.pieces_mask(PieceType::Rook, color) & back;
            let king = self.king(color);
            let square = match c.to_ascii_lowercase() {
                'k' => msb(rooks)
                    .filter(|&rook| king.is_some_and(|king| rook > king))
                    .or(Square::from_coords(7, rank)),
                'q' => match (king, lsb(rooks)) {
                    (Some(_), None) => None,
                    (Some(king), Some(rook)) if rook < king => Some(rook),
                    _ => Square::from_coords(0, rank),
                },
                file @ 'a'..='h' => Square::from_coords(file as u8 - b'a', rank),
                _ => None,
            };
            rights |= square.map_or(0, Square::bb);
        }
        rights
    }

    /// The position part: `rnbqkbnr/pppppppp/8/…`, with `~` after promoted pieces if
    /// `promoted`.
    pub fn board_fen(&self, promoted: bool) -> String {
        let mut text = String::with_capacity(72);
        for rank in (0u8..8).rev() {
            let mut empty = 0u8;
            for file in 0u8..8 {
                let Some(square) = Square::from_coords(file, rank) else {
                    continue;
                };
                match self.piece_at(square) {
                    None => empty += 1,
                    Some(piece) => {
                        if empty > 0 {
                            text.push(char::from(b'0' + empty));
                            empty = 0;
                        }
                        text.push(piece.symbol());
                        if promoted && self.promoted & square.bb() != 0 {
                            text.push('~');
                        }
                    }
                }
            }
            if empty > 0 {
                text.push(char::from(b'0' + empty));
            }
            if rank > 0 {
                text.push('/');
            }
        }
        text
    }

    /// The castling field from the clean castling rights: `KQkq`, a subset, or `-`. With
    /// several kings of a colour (an invalid position) `king()` may stand on the a-file; then
    /// the a-file corner counts as on the king's side: `K` if it is that colour's highest rook
    /// on its back rank, else its file letter (`A`), after `K` for the h-file corner (native
    /// DESIGN §11.4).
    pub fn castling_fen(&self) -> String {
        let clean = self.clean_castling_rights();
        let mut text = String::new();
        for (color, back, kingside, queenside) in [
            (Color::White, BB_RANK_1, Square::H1, Square::A1),
            (Color::Black, BB_RANK_8, Square::H8, Square::A8),
        ] {
            let letter = |c: char| {
                if color.is_white() {
                    c.to_ascii_uppercase()
                } else {
                    c
                }
            };
            if clean & kingside.bb() != 0 {
                text.push(letter('k'));
            }
            if clean & queenside.bb() != 0 {
                let rooks = self.pieces_mask(PieceType::Rook, color) & back;
                text.push(match self.king(color) {
                    Some(king) if king.file() == 0 && msb(rooks) == Some(queenside) => letter('k'),
                    Some(king) if king.file() == 0 => letter('a'),
                    _ => letter('q'),
                });
            }
        }
        if text.is_empty() {
            "-".to_owned()
        } else {
            text
        }
    }

    fn ep_for(&self, mode: EnPassantMode) -> Option<Square> {
        match mode {
            EnPassantMode::Legal => self.legal_ep_square(),
            EnPassantMode::Fen => self.ep_square,
            EnPassantMode::Xfen => self
                .ep_square
                .filter(|_| self.has_pseudo_legal_en_passant()),
        }
    }

    /// The first four FEN fields (`epd()`).
    pub fn epd(&self, mode: EnPassantMode) -> String {
        let mut text = self.board_fen(false);
        text.push(' ');
        text.push(if self.turn.is_white() { 'w' } else { 'b' });
        text.push(' ');
        text.push_str(&self.castling_fen());
        text.push(' ');
        match self.ep_for(mode) {
            Some(square) => square.write_name(&mut text),
            None => text.push('-'),
        }
        text
    }

    /// The board as text, one rank per line, squares separated by spaces (the scripts'
    /// `str(board)` and `unicode(borders=False)`): letters and `.` for empty squares, or with
    /// `unicode` chess symbols (colours swapped if `invert_color`) and `⭘`; rank 8 at the top
    /// unless `orientation` is black, which also reverses the files.
    pub fn diagram(&self, unicode: bool, invert_color: bool, orientation: Color) -> String {
        let mut text = String::with_capacity(if unicode { 400 } else { 128 });
        let ranks: Vec<u8> = if orientation.is_white() {
            (0..8).rev().collect()
        } else {
            (0..8).collect()
        };
        let files: Vec<u8> = if orientation.is_white() {
            (0..8).collect()
        } else {
            (0..8).rev().collect()
        };
        for (row, &rank) in ranks.iter().enumerate() {
            if row > 0 {
                text.push('\n');
            }
            for (column, &file) in files.iter().enumerate() {
                if column > 0 {
                    text.push(' ');
                }
                let piece =
                    Square::from_coords(file, rank).and_then(|square| self.piece_at(square));
                text.push(match (piece, unicode) {
                    (None, false) => '.',
                    (None, true) => '\u{2b58}',
                    (Some(piece), false) => piece.symbol(),
                    (Some(piece), true) => {
                        let white = piece.color.is_white() != invert_color;
                        let base = if white { 0x2654 } else { 0x265a };
                        let offset = match piece.piece_type {
                            PieceType::King => 0,
                            PieceType::Queen => 1,
                            PieceType::Rook => 2,
                            PieceType::Bishop => 3,
                            PieceType::Knight => 4,
                            PieceType::Pawn => 5,
                        };
                        char::from_u32(base + offset).unwrap_or('?')
                    }
                });
            }
        }
        text
    }

    /// The FEN (`fen(en_passant=mode)`): `epd` plus the half-move clock and fullmove number.
    pub fn fen(&self, mode: EnPassantMode) -> String {
        format!(
            "{} {} {}",
            self.epd(mode),
            self.halfmove_clock,
            self.fullmove_number
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const START: &str = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

    #[test]
    fn start_round_trip() {
        let position = Position::from_fen(START);
        assert_eq!(position, Ok(Position::starting()));
        assert_eq!(Position::starting().fen(EnPassantMode::Legal), START);
    }

    #[test]
    fn diagrams() {
        let start = Position::starting();
        let ascii = start.diagram(false, false, Color::White);
        assert!(ascii.starts_with("r n b q k b n r\np p p p p p p p\n. . . ."));
        assert!(
            start
                .diagram(false, false, Color::Black)
                .starts_with("R N B K Q B N R\n")
        );
        assert!(
            start
                .diagram(true, false, Color::White)
                .starts_with("\u{265c} \u{265e}")
        );
        assert!(
            start
                .diagram(true, true, Color::White)
                .starts_with("\u{2656} \u{2658}")
        );
    }

    #[test]
    fn clocks() {
        assert_eq!(parse_clock_ascii("+3"), ClockValue::Value(3));
        assert_eq!(parse_clock_ascii("1_0"), ClockValue::Value(10));
        assert_eq!(parse_clock_ascii("-0"), ClockValue::Value(0));
        assert_eq!(parse_clock_ascii("-1"), ClockValue::Negative);
        assert_eq!(
            parse_clock_ascii("-99999999999999999999999"),
            ClockValue::Negative
        );
        assert_eq!(
            parse_clock_ascii("99999999999999999999999"),
            ClockValue::Invalid
        );
        for bad in [
            "", "+", "_1", "1_", "1__0", "0.5", "x", "1;", "\u{ff10}", "\u{b9}",
        ] {
            assert_eq!(parse_clock_ascii(bad), ClockValue::Invalid, "{bad:?}");
        }
    }

    #[test]
    fn errors_in_order() {
        assert_eq!(Position::from_fen("not a fen"), Err(FenError::Turn));
        assert_eq!(Position::from_fen("nonsense"), Err(FenError::Rows));
        assert_eq!(Position::from_fen(" \t "), Err(FenError::Empty));
        assert_eq!(
            Position::from_fen("8/8/8/8/8/8/8/8 w - - 0 1 x"),
            Err(FenError::TooManyParts)
        );
        assert_eq!(
            Position::from_fen("8/8/8/8/8/8/8/8 w qkQK"),
            Err(FenError::Castling)
        );
        assert_eq!(
            Position::from_fen("8/8/8/8/8/8/8/8 w - E3"),
            Err(FenError::EnPassant)
        );
        assert_eq!(
            Position::from_fen("8/8/8/8/8/8/8/~7 w - - 0 1"),
            Err(FenError::InvalidCharacter)
        );
    }
}
