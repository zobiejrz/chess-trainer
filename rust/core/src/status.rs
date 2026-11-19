//! Position validity (native DESIGN §11.4): `status()` as python-chess's `Status` flags,
//! with their member names and bit values (card 02's `names.json`), and `is_valid()`.

use crate::bitboard::{BB_BACKRANKS, lsb, msb};
use crate::position::Position;
use crate::types::{Color, PieceType};

/// A set of `Status` flags; `bits()` is the `IntFlag` value.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Default)]
pub struct Status(u32);

impl Status {
    pub const VALID: Status = Status(0);
    pub const NO_WHITE_KING: Status = Status(1);
    pub const NO_BLACK_KING: Status = Status(1 << 1);
    pub const TOO_MANY_KINGS: Status = Status(1 << 2);
    pub const TOO_MANY_WHITE_PAWNS: Status = Status(1 << 3);
    pub const TOO_MANY_BLACK_PAWNS: Status = Status(1 << 4);
    pub const PAWNS_ON_BACKRANK: Status = Status(1 << 5);
    pub const TOO_MANY_WHITE_PIECES: Status = Status(1 << 6);
    pub const TOO_MANY_BLACK_PIECES: Status = Status(1 << 7);
    pub const BAD_CASTLING_RIGHTS: Status = Status(1 << 8);
    pub const INVALID_EP_SQUARE: Status = Status(1 << 9);
    pub const OPPOSITE_CHECK: Status = Status(1 << 10);
    pub const EMPTY: Status = Status(1 << 11);
    /// Racing-kings flags: part of the enum, never set for standard chess.
    pub const RACE_CHECK: Status = Status(1 << 12);
    pub const RACE_OVER: Status = Status(1 << 13);
    pub const RACE_MATERIAL: Status = Status(1 << 14);
    pub const TOO_MANY_CHECKERS: Status = Status(1 << 15);
    pub const IMPOSSIBLE_CHECK: Status = Status(1 << 16);

    /// Every member in definition order, with its Python name.
    pub const MEMBERS: [(&'static str, Status); 17] = [
        ("NO_WHITE_KING", Status::NO_WHITE_KING),
        ("NO_BLACK_KING", Status::NO_BLACK_KING),
        ("TOO_MANY_KINGS", Status::TOO_MANY_KINGS),
        ("TOO_MANY_WHITE_PAWNS", Status::TOO_MANY_WHITE_PAWNS),
        ("TOO_MANY_BLACK_PAWNS", Status::TOO_MANY_BLACK_PAWNS),
        ("PAWNS_ON_BACKRANK", Status::PAWNS_ON_BACKRANK),
        ("TOO_MANY_WHITE_PIECES", Status::TOO_MANY_WHITE_PIECES),
        ("TOO_MANY_BLACK_PIECES", Status::TOO_MANY_BLACK_PIECES),
        ("BAD_CASTLING_RIGHTS", Status::BAD_CASTLING_RIGHTS),
        ("INVALID_EP_SQUARE", Status::INVALID_EP_SQUARE),
        ("OPPOSITE_CHECK", Status::OPPOSITE_CHECK),
        ("EMPTY", Status::EMPTY),
        ("RACE_CHECK", Status::RACE_CHECK),
        ("RACE_OVER", Status::RACE_OVER),
        ("RACE_MATERIAL", Status::RACE_MATERIAL),
        ("TOO_MANY_CHECKERS", Status::TOO_MANY_CHECKERS),
        ("IMPOSSIBLE_CHECK", Status::IMPOSSIBLE_CHECK),
    ];

    pub const fn from_bits(bits: u32) -> Status {
        Status(bits)
    }

    pub const fn bits(self) -> u32 {
        self.0
    }

    pub const fn contains(self, other: Status) -> bool {
        self.0 & other.0 == other.0
    }

    pub const fn is_valid(self) -> bool {
        self.0 == 0
    }
}

impl std::ops::BitOr for Status {
    type Output = Status;

    fn bitor(self, other: Status) -> Status {
        Status(self.0 | other.0)
    }
}

impl std::ops::BitOrAssign for Status {
    fn bitor_assign(&mut self, other: Status) {
        self.0 |= other.0;
    }
}

impl Position {
    /// What makes the position impossible in standard chess (`Status.VALID` if nothing):
    ///
    /// - kings: none of a colour, or more than two in all;
    /// - more than 8 pawns or 16 pieces of a colour; a pawn on rank 1 or 8;
    /// - raw castling rights that differ from the clean ones;
    /// - an en passant square a double push cannot have left (wrong rank, occupied, no pawn in
    ///   front of it, or the square behind it occupied);
    /// - the side not to move in check;
    /// - no pieces at all;
    /// - the side to move checked by more than two pieces (`TOO_MANY_CHECKERS` and
    ///   `IMPOSSIBLE_CHECK`), by two on one line through one of its kings (`king()` or, in an
    ///   invalid position, another), or, after a double push
    ///   (valid en passant square), by a piece that is neither the pushed pawn nor uncovered
    ///   by it (`IMPOSSIBLE_CHECK`). Two pawns giving check is valid.
    pub fn status(&self) -> Status {
        let mut status = Status::VALID;
        let occupied = self.occupied();
        if occupied == 0 {
            status |= Status::EMPTY;
        }
        let kings = self.by_type(PieceType::King);
        let white = self.occupied_co(Color::White);
        let black = self.occupied_co(Color::Black);
        if kings & white == 0 {
            status |= Status::NO_WHITE_KING;
        }
        if kings & black == 0 {
            status |= Status::NO_BLACK_KING;
        }
        if kings.count_ones() > 2 {
            status |= Status::TOO_MANY_KINGS;
        }
        let pawns = self.by_type(PieceType::Pawn);
        if (pawns & white).count_ones() > 8 {
            status |= Status::TOO_MANY_WHITE_PAWNS;
        }
        if (pawns & black).count_ones() > 8 {
            status |= Status::TOO_MANY_BLACK_PAWNS;
        }
        if pawns & BB_BACKRANKS != 0 {
            status |= Status::PAWNS_ON_BACKRANK;
        }
        if white.count_ones() > 16 {
            status |= Status::TOO_MANY_WHITE_PIECES;
        }
        if black.count_ones() > 16 {
            status |= Status::TOO_MANY_BLACK_PIECES;
        }
        if self.castling_rights != self.clean_castling_rights() {
            status |= Status::BAD_CASTLING_RIGHTS;
        }
        let ep_pawn = self.valid_ep_pawn();
        if self.ep_square.is_some() && ep_pawn.is_none() {
            status |= Status::INVALID_EP_SQUARE;
        }
        if let Some(their_king) = self.king(self.turn.other())
            && self.is_attacked_by(self.turn, their_king)
        {
            status |= Status::OPPOSITE_CHECK;
        }
        if let Some(king) = self.king(self.turn) {
            let checkers = self.attackers_mask(self.turn.other(), king);
            if checkers.count_ones() > 2 {
                status |= Status::TOO_MANY_CHECKERS | Status::IMPOSSIBLE_CHECK;
            } else if let (2, Some(a), Some(b)) =
                (checkers.count_ones(), lsb(checkers), msb(checkers))
                && crate::attacks::line(a, b) & kings & self.occupied_co(self.turn) != 0
            {
                status |= Status::IMPOSSIBLE_CHECK;
            }
            if let (Some(pushed), Some(ep)) = (ep_pawn, self.ep_square) {
                // The square the pushed pawn came from: a check through it was uncovered.
                let origin = if self.turn.is_white() {
                    ep.offset(8)
                } else {
                    ep.offset(-8)
                };
                let uncovered = |checker| {
                    origin.is_some_and(|o| crate::attacks::between(king, checker) & o.bb() != 0)
                };
                if crate::bitboard::scan_forward(checkers).any(|c| c != pushed && !uncovered(c)) {
                    status |= Status::IMPOSSIBLE_CHECK;
                }
            }
        }
        status
    }

    pub fn is_valid(&self) -> bool {
        self.status().is_valid()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn status(fen: &str) -> u32 {
        Position::from_fen(fen).map_or(u32::MAX, |p| p.status().bits())
    }

    #[test]
    fn flags() {
        assert_eq!(status("8/8/8/8/8/8/8/8 w - - 0 1"), 2051);
        assert_eq!(status("4k3/8/8/8/8/8/8/r3K2r w - - 0 1"), 65536);
        assert_eq!(status("4k3/8/8/8/8/3n1n2/8/4K2r w - - 0 1"), 98304);
        assert_eq!(status("4k3/8/8/8/8/3p1p2/4K3/8 w - - 0 1"), 0);
        assert_eq!(status("4k3/8/8/3pP3/8/8/8/r3K3 w - d6 0 2"), 65536);
        assert_eq!(status("QQQQQQQQ/QQQQQQQQ/8/8/8/8/8/k6K w KQ e3 0 1"), 1856);
    }
}
