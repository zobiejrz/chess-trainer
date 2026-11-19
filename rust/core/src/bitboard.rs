//! Bitboards: one bit per square, bit `n` = square `n` (a1 = bit 0), as `u64` (native DESIGN
//! §11.2). Constants and helpers named like the Python API (`BB_*`, `popcount`,
//! `scan_forward`, `flip_horizontal`).

use crate::types::Square;

pub type Bitboard = u64;

pub const BB_EMPTY: Bitboard = 0;
pub const BB_ALL: Bitboard = u64::MAX;

pub const BB_A1: Bitboard = 1;
pub const BB_H1: Bitboard = 1 << 7;
pub const BB_A8: Bitboard = 1 << 56;
pub const BB_H8: Bitboard = 1 << 63;
pub const BB_CORNERS: Bitboard = BB_A1 | BB_H1 | BB_A8 | BB_H8;

pub const BB_FILE_A: Bitboard = 0x0101_0101_0101_0101;
pub const BB_FILE_H: Bitboard = BB_FILE_A << 7;
pub const BB_RANK_1: Bitboard = 0xff;
pub const BB_RANK_2: Bitboard = BB_RANK_1 << 8;
pub const BB_RANK_3: Bitboard = BB_RANK_1 << 16;
pub const BB_RANK_4: Bitboard = BB_RANK_1 << 24;
pub const BB_RANK_5: Bitboard = BB_RANK_1 << 32;
pub const BB_RANK_6: Bitboard = BB_RANK_1 << 40;
pub const BB_RANK_7: Bitboard = BB_RANK_1 << 48;
pub const BB_RANK_8: Bitboard = BB_RANK_1 << 56;
pub const BB_BACKRANKS: Bitboard = BB_RANK_1 | BB_RANK_8;

/// The squares b1, d1, … (a1 is dark).
pub const BB_LIGHT_SQUARES: Bitboard = 0x55aa_55aa_55aa_55aa;
pub const BB_DARK_SQUARES: Bitboard = !BB_LIGHT_SQUARES;

/// `BB_FILES[file]`.
#[allow(clippy::indexing_slicing, reason = "evaluated at compile time")]
pub const BB_FILES: [Bitboard; 8] = {
    let mut files = [0; 8];
    let mut i = 0;
    while i < 8 {
        files[i] = BB_FILE_A << i;
        i += 1;
    }
    files
};

/// `BB_RANKS[rank]`.
#[allow(clippy::indexing_slicing, reason = "evaluated at compile time")]
pub const BB_RANKS: [Bitboard; 8] = {
    let mut ranks = [0; 8];
    let mut i = 0;
    while i < 8 {
        ranks[i] = BB_RANK_1 << (8 * i);
        i += 1;
    }
    ranks
};

/// `BB_SQUARES[square]`.
#[allow(clippy::indexing_slicing, reason = "evaluated at compile time")]
pub const BB_SQUARES: [Bitboard; 64] = {
    let mut squares = [0; 64];
    let mut i = 0;
    while i < 64 {
        squares[i] = 1 << i;
        i += 1;
    }
    squares
};

pub const fn popcount(bb: Bitboard) -> u32 {
    bb.count_ones()
}

/// The lowest square of a non-empty bitboard.
pub const fn lsb(bb: Bitboard) -> Option<Square> {
    if bb == 0 {
        None
    } else {
        Some(Square::from_index_masked(bb.trailing_zeros()))
    }
}

/// The highest square of a non-empty bitboard.
pub const fn msb(bb: Bitboard) -> Option<Square> {
    if bb == 0 {
        None
    } else {
        Some(Square::from_index_masked(63 - bb.leading_zeros()))
    }
}

/// The squares of `bb`, ascending (python-chess's `scan_forward` and `SquareSet` order).
pub const fn scan_forward(bb: Bitboard) -> ScanForward {
    ScanForward(bb)
}

/// The squares of `bb`, descending (the move generator's order, native DESIGN §11.3).
pub const fn scan_reversed(bb: Bitboard) -> ScanReversed {
    ScanReversed(bb)
}

#[derive(Clone, Debug)]
pub struct ScanForward(Bitboard);

impl Iterator for ScanForward {
    type Item = Square;

    fn next(&mut self) -> Option<Square> {
        let square = lsb(self.0)?;
        self.0 &= self.0 - 1;
        Some(square)
    }

    fn size_hint(&self) -> (usize, Option<usize>) {
        let n = self.0.count_ones() as usize;
        (n, Some(n))
    }
}

impl ExactSizeIterator for ScanForward {}

#[derive(Clone, Debug)]
pub struct ScanReversed(Bitboard);

impl Iterator for ScanReversed {
    type Item = Square;

    fn next(&mut self) -> Option<Square> {
        let square = msb(self.0)?;
        self.0 ^= square.bb();
        Some(square)
    }

    fn size_hint(&self) -> (usize, Option<usize>) {
        let n = self.0.count_ones() as usize;
        (n, Some(n))
    }
}

impl ExactSizeIterator for ScanReversed {}

/// Ranks reversed (a1 ↔ a8).
pub const fn flip_vertical(bb: Bitboard) -> Bitboard {
    bb.swap_bytes()
}

/// Files reversed (a1 ↔ h1).
pub const fn flip_horizontal(bb: Bitboard) -> Bitboard {
    let bb = ((bb >> 1) & 0x5555_5555_5555_5555) | ((bb & 0x5555_5555_5555_5555) << 1);
    let bb = ((bb >> 2) & 0x3333_3333_3333_3333) | ((bb & 0x3333_3333_3333_3333) << 2);
    ((bb >> 4) & 0x0f0f_0f0f_0f0f_0f0f) | ((bb & 0x0f0f_0f0f_0f0f_0f0f) << 4)
}

/// Mirrored at the a1–h8 diagonal (b1 ↔ a2).
pub const fn flip_diagonal(bb: Bitboard) -> Bitboard {
    let mut out = 0;
    let mut rest = bb;
    while rest != 0 {
        let i = rest.trailing_zeros();
        out |= 1 << ((i & 7) * 8 + (i >> 3));
        rest &= rest - 1;
    }
    out
}

/// Mirrored at the a8–h1 diagonal (a1 ↔ h8).
pub const fn flip_anti_diagonal(bb: Bitboard) -> Bitboard {
    flip_vertical(flip_horizontal(flip_diagonal(bb)))
}

/// One rank towards rank 8 (white's forward), bits on rank 8 dropped.
pub const fn shift_up(bb: Bitboard) -> Bitboard {
    bb << 8
}

/// One rank towards rank 1 (black's forward), bits on rank 1 dropped.
pub const fn shift_down(bb: Bitboard) -> Bitboard {
    bb >> 8
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn flips() {
        assert_eq!(flip_horizontal(BB_A1), BB_H1);
        assert_eq!(flip_vertical(BB_A1), BB_A8);
        assert_eq!(flip_diagonal(1 << 1), 1 << 8);
        assert_eq!(flip_anti_diagonal(BB_A1), BB_H8);
        assert_eq!(flip_horizontal(BB_LIGHT_SQUARES), BB_DARK_SQUARES);
        assert_eq!(BB_LIGHT_SQUARES & BB_A1, 0);
    }

    #[test]
    fn scans() {
        let bb = BB_CORNERS;
        let up: Vec<usize> = scan_forward(bb).map(Square::index).collect();
        let down: Vec<usize> = scan_reversed(bb).map(Square::index).collect();
        assert_eq!(up, [0, 7, 56, 63]);
        assert_eq!(down, [63, 56, 7, 0]);
        assert_eq!(scan_forward(0).count(), 0);
        assert_eq!(lsb(0), None);
        assert_eq!(msb(BB_ALL).map(Square::index), Some(63));
    }
}
