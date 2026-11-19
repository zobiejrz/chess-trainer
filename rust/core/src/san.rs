//! SAN out and in, and `variation_san` (native DESIGN §11.4), as card 02 pinned them.
//!
//! Writing: piece letter, disambiguation among the *legal* moves of that piece type to the
//! same square (file if it tells them apart, else rank, else both), `x`, target, `=Q`,
//! `O-O`/`O-O-O`, then `#` or `+`; `--` for the null move.
//!
//! Reading accepts, besides plain SAN: castling with zeros (`0-0`), one superfluous `+` or
//! `#`, a missing or superfluous `x` (`xe4` is the push `e4`), promotion with or without `=`
//! and in either case, over-disambiguation (`Ng1f3`, `Ng1-f3`), from and to square without a
//! piece letter (`e2e4`, `e2-e4`, `e1h1` castling), and `--`, `Z0`, `0000`, `@@@@` as the
//! null move.

use crate::bitboard::{BB_ALL, BB_BACKRANKS};
use crate::error::{IllegalMoveInLine, SanError};
use crate::fen::EnPassantMode;
use crate::position::Position;
use crate::types::{Move, PieceType, Square};

/// The parts of a SAN string that is not castling or a null move, per the grammar
/// `[NBKRQ]? [a-h]? [1-8]? [-x]? [a-h][1-8] (=?[nbrqkNBRQK])? [+#]?`.
struct SanParts {
    piece: Option<PieceType>,
    file: Option<u8>,
    rank: Option<u8>,
    to: Square,
    promotion: Option<PieceType>,
}

fn strip_check(san: &str) -> &str {
    san.strip_suffix(['+', '#']).unwrap_or(san)
}

fn parse_parts(san: &str) -> Option<SanParts> {
    let mut bytes = strip_check(san).as_bytes();
    let mut promotion = None;
    if let [rest @ .., last] = bytes
        && matches!(
            last,
            b'n' | b'b' | b'r' | b'q' | b'k' | b'N' | b'B' | b'R' | b'Q' | b'K'
        )
    {
        promotion = PieceType::from_symbol(char::from(*last));
        bytes = rest.strip_suffix(b"=").unwrap_or(rest);
    }
    let [rest @ .., to_file @ b'a'..=b'h', to_rank @ b'1'..=b'8'] = bytes else {
        return None;
    };
    let to = Square::from_coords(to_file - b'a', to_rank - b'1')?;
    let mut rest = rest;
    let mut take = |accept: fn(u8) -> bool| -> Option<u8> {
        let (&first, tail) = rest.split_first()?;
        accept(first).then(|| {
            rest = tail;
            first
        })
    };
    let piece = take(|b| matches!(b, b'N' | b'B' | b'K' | b'R' | b'Q'))
        .and_then(|b| PieceType::from_symbol(char::from(b)));
    let file = take(|b| matches!(b, b'a'..=b'h')).map(|b| b - b'a');
    let rank = take(|b| matches!(b, b'1'..=b'8')).map(|b| b - b'1');
    take(|b| matches!(b, b'-' | b'x'));
    rest.is_empty().then_some(SanParts {
        piece,
        file,
        rank,
        to,
        promotion,
    })
}

impl Position {
    /// The SAN of `m`, which should be legal here. A move from an empty square is written as
    /// its UCI text.
    pub fn san(&self, m: Move) -> String {
        let mut text = self.san_without_suffix(m);
        if !m.is_null() && self.piece_at(m.from).is_some() {
            let after = self.play(m);
            if after.is_check() {
                text.push(if after.has_legal_moves() { '+' } else { '#' });
            }
        }
        text
    }

    fn san_without_suffix(&self, m: Move) -> String {
        if m.is_null() {
            return "--".to_owned();
        }
        if let Some(drop) = m.drop {
            return format!("{}@{}", drop.symbol().to_ascii_uppercase(), m.to);
        }
        let Some(piece_type) = self.piece_type_at(m.from) else {
            return m.uci();
        };
        if self.is_castling(m) {
            return if m.to.file() < m.from.file() {
                "O-O-O"
            } else {
                "O-O"
            }
            .to_owned();
        }
        let capture = self.is_capture(m);
        let mut text = String::with_capacity(8);
        if piece_type == PieceType::Pawn {
            if capture {
                text.push(char::from(b'a' + m.from.file()));
            }
        } else {
            text.push(piece_type.symbol().to_ascii_uppercase());
            self.push_disambiguation(m, piece_type, &mut text);
        }
        if capture {
            text.push('x');
        }
        m.to.write_name(&mut text);
        if let Some(promotion) = m.promotion {
            text.push('=');
            text.push(promotion.symbol().to_ascii_uppercase());
        }
        text
    }

    /// Among the other legal moves of the same piece type to the same square: the file if no
    /// other comes from it, else the rank if no other comes from that, else both.
    fn push_disambiguation(&self, m: Move, piece_type: PieceType, text: &mut String) {
        let mut rivals = Vec::new();
        let from_mask = self.pieces_mask(piece_type, self.turn) & !m.from.bb();
        self.generate_legal(from_mask, m.to.bb(), &mut rivals);
        let rivals: Vec<Square> = rivals
            .into_iter()
            .filter(|r| !self.is_castling(*r))
            .map(|r| r.from)
            .collect();
        if rivals.is_empty() {
            return;
        }
        let same_file = rivals.iter().any(|r| r.file() == m.from.file());
        let same_rank = rivals.iter().any(|r| r.rank() == m.from.rank());
        if !same_file {
            text.push(char::from(b'a' + m.from.file()));
        } else if !same_rank {
            text.push(char::from(b'1' + m.from.rank()));
        } else {
            m.from.write_name(text);
        }
    }

    /// `Board.parse_san` (native DESIGN §11.4 has the matching rules).
    pub fn parse_san(&self, san: &str) -> Result<Move, SanError> {
        match strip_check(san) {
            "O-O" | "0-0" => return self.find_castling(true),
            "O-O-O" | "0-0-0" => return self.find_castling(false),
            _ => {}
        }
        if matches!(san, "--" | "Z0" | "0000" | "@@@@") {
            return Ok(Move::null());
        }
        let parts = parse_parts(san).ok_or(SanError::Invalid)?;
        if let (None, Some(file), Some(rank)) = (parts.piece, parts.file, parts.rank) {
            let from = Square::from_coords(file, rank).ok_or(SanError::Invalid)?;
            return self.find_by_squares(from, parts.to, parts.promotion);
        }
        let piece_type = parts.piece.unwrap_or(PieceType::Pawn);
        let mut legal = Vec::new();
        self.generate_legal(
            self.pieces_mask(piece_type, self.turn),
            parts.to.bb(),
            &mut legal,
        );
        let mut matches = legal.into_iter().filter(|&m| {
            let from_file = parts
                .file
                .or((piece_type == PieceType::Pawn).then_some(parts.to.file()));
            !self.is_castling(m)
                && from_file.is_none_or(|f| m.from.file() == f)
                && parts.rank.is_none_or(|r| m.from.rank() == r)
                && m.promotion == parts.promotion
        });
        match (matches.next(), matches.next()) {
            (Some(m), None) => Ok(m),
            (Some(_), Some(_)) => Err(SanError::Ambiguous),
            (None, _) => Err(SanError::Illegal),
        }
    }

    fn find_castling(&self, kingside: bool) -> Result<Move, SanError> {
        let king = self.pieces_mask(PieceType::King, self.turn);
        let mut legal = Vec::new();
        self.generate_legal(king, BB_ALL, &mut legal);
        legal
            .into_iter()
            .find(|&m| self.is_castling(m) && (m.to.file() > m.from.file()) == kingside)
            .ok_or(SanError::Illegal)
    }

    /// A from-square and target without a piece letter: the legal move with those squares
    /// and that promotion (the king taking its own rook as castling).
    fn find_by_squares(
        &self,
        from: Square,
        to: Square,
        promotion: Option<PieceType>,
    ) -> Result<Move, SanError> {
        let wanted = self.normalize_castling(Move::new(from, to, promotion, None));
        let mut legal = Vec::new();
        self.generate_legal(from.bb(), wanted.to.bb(), &mut legal);
        if legal.contains(&wanted) {
            return Ok(wanted);
        }
        if promotion.is_none() && legal.iter().any(|m| m.promotion.is_some()) {
            return Err(SanError::MissingPromotion);
        }
        Err(SanError::NoMatchingLegalMove {
            shown: self.shown_move(from, to, promotion),
            from,
            to,
        })
    }

    /// The move a `NoMatchingLegalMove` message names for these squares (python-chess's text,
    /// native DESIGN §11.5): given without a promotion, a pawn's move to rank 1 or 8 as a queen
    /// promotion, and a king's move from e1 or e8 to a corner of its rank as castling (`e1c1`),
    /// whatever the colours and the corner's piece; otherwise as given.
    fn shown_move(&self, from: Square, to: Square, promotion: Option<PieceType>) -> Move {
        let on_from = self.piece_type_at(from);
        let castling = [Square::E1, Square::E8].contains(&from)
            && to.rank() == from.rank()
            && matches!(to.file(), 0 | 7);
        match (promotion, on_from) {
            (None, Some(PieceType::Pawn)) if BB_BACKRANKS & to.bb() != 0 => {
                Move::promoting(from, to, PieceType::Queen)
            }
            (None, Some(PieceType::King)) if castling => {
                let file = if to.file() == 0 { 2 } else { 6 };
                Move::normal(from, Square::from_coords(file, to.rank()).unwrap_or(to))
            }
            _ => Move::new(from, to, promotion, None),
        }
    }

    /// `variation_san`: the moves as SAN with move numbers (`1. e4 e5 2. Nf3`, `1...e5` when
    /// black starts), each checked for legality where it is played.
    pub fn variation_san(&self, moves: &[Move]) -> Result<String, IllegalMoveInLine> {
        let mut position = *self;
        let mut text = String::new();
        for (index, &m) in moves.iter().enumerate() {
            if !position.is_legal(m) {
                return Err(IllegalMoveInLine {
                    index,
                    mv: m,
                    fen: position.fen(EnPassantMode::Legal),
                });
            }
            if !text.is_empty() {
                text.push(' ');
            }
            if position.turn.is_white() {
                text.push_str(&format!("{}. ", position.fullmove_number));
            } else if index == 0 {
                text.push_str(&format!("{}...", position.fullmove_number));
            }
            text.push_str(&position.san(m));
            position.play_unchecked(m);
        }
        Ok(text)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn position(fen: &str) -> Position {
        Position::from_fen(fen).unwrap_or_default()
    }

    #[test]
    fn writing() {
        let start = Position::starting();
        let moves = start.legal_moves();
        assert_eq!(moves.first().map(|&m| start.san(m)).as_deref(), Some("Nh3"));
        assert_eq!(start.san(Move::null()), "--");
        let queens = position("4k3/8/8/1Q1Q4/8/1Q6/8/4K3 w - - 0 1");
        let b5c4 = queens.parse_san("Qb5c4");
        assert_eq!(b5c4.map(|m| queens.san(m)), Ok("Qb5c4".to_owned()));
    }

    #[test]
    fn reading() {
        let start = Position::starting();
        assert_eq!(start.parse_san("e4").map(Move::uci), Ok("e2e4".to_owned()));
        assert_eq!(start.parse_san("xe4").map(Move::uci), Ok("e2e4".to_owned()));
        assert_eq!(
            start.parse_san("Ng1-f3").map(Move::uci),
            Ok("g1f3".to_owned())
        );
        assert_eq!(start.parse_san("e4!"), Err(SanError::Invalid));
        assert_eq!(start.parse_san("O-O"), Err(SanError::Illegal));
        assert!(matches!(
            start.parse_san("e3e4"),
            Err(SanError::NoMatchingLegalMove { .. })
        ));
        let promotion = position("1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1");
        assert_eq!(promotion.parse_san("a7a8"), Err(SanError::MissingPromotion));
        assert_eq!(
            promotion.parse_san("a8q").map(Move::uci),
            Ok("a7a8q".to_owned())
        );
        assert_eq!(promotion.parse_san("a8=P"), Err(SanError::Invalid));
        let knights = position("4k3/8/8/8/8/2N3N1/8/4K3 w - - 0 1");
        assert_eq!(knights.parse_san("Ne4"), Err(SanError::Ambiguous));
    }

    #[test]
    fn variations() {
        let start = Position::starting();
        let line: Vec<Move> = ["e2e4", "e7e5", "g1f3"]
            .iter()
            .filter_map(|u| Move::from_uci(u).ok())
            .collect();
        assert_eq!(start.variation_san(&line).as_deref(), Ok("1. e4 e5 2. Nf3"));
        let with_null = [Move::null()];
        assert!(start.variation_san(&with_null).is_err());
    }
}
