//! Behaviour card 05b matched to python-chess's observed outputs where card 02's fixtures do
//! not decide (native DESIGN §11.4): the castling field read and written with the king
//! off its square or several kings, castling rights cleaned by every push, an aligned double
//! check through another king, en passant on a square no double push left, and the move a
//! `NoMatchingLegalMove` message names. The expected values were recorded from python-chess
//! 1.11.2 by black-box probes (inputs in, outputs out), as card 02 recorded its fixtures.

use chesscore::bitboard::scan_forward;
use chesscore::{Board, EnPassantMode, Move, Position, SanError};

fn position(fen: &str) -> Position {
    Position::from_fen(fen).unwrap()
}

fn rights(fen: &str) -> String {
    let names: Vec<String> = scan_forward(position(fen).castling_rights())
        .map(|square| square.name())
        .collect();
    names.join(" ")
}

#[test]
fn castling_field_letters_by_where_the_king_stands() {
    // `K`: the highest rook if above the king, else the h-file corner.
    // `Q`: the lowest rook if below the king, nothing without a rook, else the a-file corner.
    for (fen, expected) in [
        ("4k3/8/8/8/8/8/8/R3K3 w K - 0 1", "h1"),
        ("4k3/8/8/8/8/8/8/4K2R w Q - 0 1", "a1"),
        ("4k3/8/8/8/8/8/8/4K3 w K - 0 1", "h1"),
        ("4k3/8/8/8/8/8/8/4K3 w Q - 0 1", ""),
        ("4k3/8/8/8/8/8/8/1R2K1R1 w KQ - 0 1", "b1 g1"),
        ("4k3/8/8/8/8/8/8/2R1KR2 w KQ - 0 1", "c1 f1"),
        ("4k3/8/8/8/8/8/8/R3K2R w QK - 0 1", "a1 h1"),
        ("4k3/8/8/8/8/8/8/R3Kr2 w K - 0 1", "h1"),
        ("4k3/8/8/8/8/8/8/r3K2r w KQ - 0 1", "h1"),
        ("r3k3/8/8/8/8/8/8/4K3 b k - 0 1", "h8"),
        ("4k2r/8/8/8/8/8/8/4K3 b q - 0 1", "a8"),
        // the king off the back rank: squares compared by number
        ("4k3/8/8/8/8/8/4K3/R7 w K - 0 1", "h1"),
        ("4k3/8/8/8/8/8/4K3/7R w Q - 0 1", "h1"),
        ("4k3/8/8/8/8/8/K7/1R6 w KQ - 0 1", "b1 h1"),
        ("4k3/8/8/8/8/8/7K/6R1 w KQ - 0 1", "g1 h1"),
        ("1r6/8/8/8/8/8/8/k7 b kq - 0 1", "a8 b8"),
        ("R7/8/8/8/8/8/8/K7 w KQ - 0 1", "h1"),
        // several kings: the highest one; no king: both corners
        ("4k3/8/8/8/8/8/8/1K1R2K1 w KQ - 0 1", "d1 h1"),
        ("4k3/8/8/8/8/8/8/2R5 w KQ - 0 1", "a1 h1"),
        ("8/8/8/8/8/8/8/R3K3 w KQkq - 0 1", "a1 h1 a8 h8"),
        ("r3k2r/8/8/8/8/8/8/8 w KQkq - 0 1", "a1 h1 a8 h8"),
    ] {
        assert_eq!(rights(fen), expected, "{fen}");
    }
}

#[test]
fn castling_field_written_with_the_king_on_the_a_file() {
    for (fen, expected) in [
        ("4k3/K7/8/8/8/8/8/R3K3 w Q - 0 1", "K"),
        ("4k3/8/8/8/8/8/K7/R3K2R w KQ - 0 1", "KA"),
        ("4k3/K7/8/8/8/8/8/R1R1K3 w Q - 0 1", "A"),
        ("4k3/K7/8/8/8/8/8/4K2R w K - 0 1", "K"),
        ("4k3/8/8/8/8/8/1K6/R3K2R w KQ - 0 1", "KQ"),
        ("4k3/8/8/8/8/8/7K/R3K3 w Q - 0 1", "Q"),
    ] {
        let written = position(fen).fen(EnPassantMode::Legal);
        assert_eq!(written.split(' ').nth(2), Some(expected), "{fen}");
    }
}

#[test]
fn every_push_cleans_the_castling_rights() {
    for (fen, uci, expected) in [
        ("4k3/8/8/8/8/8/8/1R2K3 b B - 0 1", "e8e7", ""),
        ("4k3/8/8/8/8/8/8/4K3 b K - 0 1", "e8e7", ""),
        ("4k3/8/8/8/8/8/8/5K1R b H - 0 1", "e8e7", ""),
        ("4k3/8/8/8/8/8/8/4K3 b K - 0 1", "0000", ""),
        ("r3k3/8/8/8/8/8/8/1R2K2R w BHq - 0 1", "h1h2", "a8"),
        ("r3k3/8/8/8/8/8/8/1R2K2R w Hq - 0 1", "b1b2", "h1 a8"),
    ] {
        let mut board = Board::new(position(fen));
        board.push_uci(uci).unwrap();
        let names: Vec<String> = scan_forward(board.position().castling_rights())
            .map(|square| square.name())
            .collect();
        assert_eq!(names.join(" "), expected, "{fen} {uci}");
    }
}

#[test]
fn a_double_check_aligned_through_another_king_is_impossible() {
    let aligned = "R2N3N/4K3/k1QK1K1P/6n1/Pb3B~N1/3N3r/6k1/1P6 b - - 69 49";
    assert_eq!(position(aligned).status().bits(), 65572);
    let not_aligned = "R2N3N/4K3/k1QK1K1P/6n1/Pb1k1B~N1/3N3r/8/1P6 b - - 69 49";
    assert_eq!(position(not_aligned).status().bits(), 36);
}

#[test]
fn en_passant_needs_only_an_empty_square_on_the_sixth_rank_and_a_capturer() {
    // No pawn in front of e6 (or an own pawn, or a knight), the origin square taken or not:
    // the capture is generated, takes whatever stands on e5, and `fen()` keeps e6.
    for front in ["", "P", "n"] {
        for origin in ["8", "4n3"] {
            let rank5 = match front {
                "" => "3P1P2".to_owned(),
                piece => format!("3P{piece}P2"),
            };
            let fen = format!("7k/{origin}/8/{rank5}/8/8/8/K7 w - e6 0 1");
            let p = position(&fen);
            assert_eq!(p.status().bits(), 512, "{fen}");
            assert!(
                p.has_pseudo_legal_en_passant() && p.has_legal_en_passant(),
                "{fen}"
            );
            assert_eq!(p.fen(EnPassantMode::Legal).split(' ').nth(3), Some("e6"));
            let ep: Vec<String> = p
                .legal_ep(u64::MAX, u64::MAX)
                .into_iter()
                .map(Move::uci)
                .collect();
            assert_eq!(ep, ["f5e6", "d5e6"], "{fen}");
            let mut board = Board::new(p);
            board.push_uci("d5e6").unwrap();
            assert_eq!(
                board
                    .position()
                    .piece_at(chesscore::Square::new(36).unwrap()),
                None
            );
        }
    }
    // with a rook along the rank the capture would expose the king: not legal
    let pinned = position("7k/8/8/K2Pn2r/8/8/8/8 w - e6 0 1");
    assert!(pinned.has_pseudo_legal_en_passant() && !pinned.has_legal_en_passant());
    // an occupied square or the wrong rank: none
    assert!(!position("7k/8/4n3/3P4/8/8/8/K7 w - e6 0 1").has_pseudo_legal_en_passant());
    assert!(!position("7k/8/8/8/8/4P3/3P4/K7 w - e3 0 1").has_pseudo_legal_en_passant());
}

#[test]
fn the_move_a_no_matching_legal_move_message_names() {
    for (fen, san, shown, given) in [
        // a pawn's move to the last rank without a promotion: as a queen promotion
        (
            "2k4r/ppp1r1pp/3p3n/4p3/2B5/8/PP3PPP/1Q3RK1 w - - 0 1",
            "b2g8",
            "b2g8q",
            "b2 g8",
        ),
        (
            "2k4r/ppp1r1pp/3p3n/4p3/2B5/8/PP3PPP/1Q3RK1 w - - 0 1",
            "h2h1",
            "h2h1q",
            "h2 h1",
        ),
        (
            "2k4r/ppp1r1pp/3p3n/4p3/2B5/8/PP3PPP/1Q3RK1 w - - 0 1",
            "b2g8=N",
            "b2g8n",
            "b2 g8",
        ),
        (
            "2k4r/ppp1r1pp/3p3n/4p3/2B5/8/PP3PPP/1Q3RK1 w - - 0 1",
            "a1a8",
            "a1a8",
            "a1 a8",
        ),
        // a king's move from e1/e8 to a corner of its rank: as castling, any colours
        (
            "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
            "e8a8",
            "e8c8",
            "e8 a8",
        ),
        ("8/8/8/8/8/8/8/K3k3 w - - 0 1", "e1h1", "e1g1", "e1 h1"),
        ("r3q2r/8/8/8/8/8/8/R3Q2R w - - 0 1", "e1a1", "e1a1", "e1 a1"),
        ("r3k2r/8/8/8/8/8/8/R3K2R w - - 0 1", "e1a8", "e1a8", "e1 a8"),
        (
            "r3k2r/8/8/8/8/8/8/R3K2R w - - 0 1",
            "e8a8q",
            "e8a8q",
            "e8 a8",
        ),
    ] {
        match position(fen).parse_san(san) {
            Err(SanError::NoMatchingLegalMove { shown: m, from, to }) => {
                assert_eq!(m.uci(), shown, "{fen} {san}");
                assert_eq!(
                    format!("{} {}", from.name(), to.name()),
                    given,
                    "{fen} {san}"
                );
            }
            other => panic!("{fen} {san}: {other:?}"),
        }
    }
}
