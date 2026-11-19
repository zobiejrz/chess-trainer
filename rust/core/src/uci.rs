//! UCI move text in (native DESIGN §11.4): `Move.from_uci` and `Board.parse_uci`, as card
//! 02 pinned them. Lengths count characters, not bytes, like Python's `len()`.

use crate::error::{ParseUciError, UciError};
use crate::position::Position;
use crate::types::{Move, PieceType, Square};

impl Move {
    /// `Move.from_uci`: `0000` (the null move), a drop `P@e4` (piece letter in either case),
    /// or from square, to square and an optional lowercase promotion letter, `k` and `p`
    /// included. Equal from and to squares are refused.
    pub fn from_uci(uci: &str) -> Result<Move, UciError> {
        let chars: Vec<char> = uci.chars().take(6).collect();
        if uci == "0000" {
            return Ok(Move::null());
        }
        match *chars.as_slice() {
            [piece, '@', file, rank] => {
                let drop = PieceType::from_symbol(piece).ok_or(UciError::Invalid)?;
                let square = square_of(file, rank).ok_or(UciError::Invalid)?;
                Ok(Move::new(square, square, None, Some(drop)))
            }
            [from_file, from_rank, to_file, to_rank, ref promotion @ ..]
                if promotion.len() <= 1 =>
            {
                let from = square_of(from_file, from_rank).ok_or(UciError::Invalid)?;
                let to = square_of(to_file, to_rank).ok_or(UciError::Invalid)?;
                let promotion = match promotion.first() {
                    None => None,
                    Some(&c) if c.is_ascii_lowercase() => {
                        Some(PieceType::from_symbol(c).ok_or(UciError::Invalid)?)
                    }
                    Some(_) => return Err(UciError::Invalid),
                };
                if from == to {
                    return Err(UciError::SameSquare);
                }
                Ok(Move::new(from, to, promotion, None))
            }
            _ => Err(UciError::Length),
        }
    }
}

fn square_of(file: char, rank: char) -> Option<Square> {
    match (file, rank) {
        ('a'..='h', '1'..='8') => Square::from_coords(file as u8 - b'a', rank as u8 - b'1'),
        _ => None,
    }
}

impl Position {
    /// `Board.parse_uci`: the move of `from_uci`, the null move as it is, `e1h1`-style
    /// castling as the king's two-square move; refused unless legal.
    pub fn parse_uci(&self, uci: &str) -> Result<Move, ParseUciError> {
        let m = Move::from_uci(uci).map_err(ParseUciError::Invalid)?;
        if m.is_null() {
            return Ok(m);
        }
        let m = self.normalize_castling(m);
        if self.is_legal(m) {
            Ok(m)
        } else {
            Err(ParseUciError::Illegal)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepted_and_refused() {
        assert_eq!(
            Move::from_uci("e7e8k").map(|m| m.promotion),
            Ok(Some(PieceType::King))
        );
        assert_eq!(Move::from_uci("p@e4").map(Move::uci), Ok("P@e4".to_owned()));
        assert_eq!(Move::from_uci("e7e8Q"), Err(UciError::Invalid));
        assert_eq!(Move::from_uci("e7e8=q"), Err(UciError::Length));
        assert_eq!(Move::from_uci("a1a1"), Err(UciError::SameSquare));
        assert_eq!(Move::from_uci("e2e4 "), Err(UciError::Invalid));
        assert_eq!(Move::from_uci("é2e4"), Err(UciError::Invalid));
        assert_eq!(Move::from_uci("@e4"), Err(UciError::Length));
        assert_eq!(Move::from_uci("0000"), Ok(Move::null()));
    }

    #[test]
    fn castling_as_king_takes_rook() {
        let position =
            Position::from_fen("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1").unwrap_or_default();
        assert_eq!(
            position.parse_uci("e1h1").map(Move::uci),
            Ok("e1g1".to_owned())
        );
        assert_eq!(
            position.parse_uci("e1a1").map(Move::uci),
            Ok("e1c1".to_owned())
        );
        assert_eq!(position.parse_uci("e1b1"), Err(ParseUciError::Illegal));
    }
}
