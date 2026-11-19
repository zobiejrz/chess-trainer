//! Behaviour decided for the core where it does not follow python-chess (native DESIGN §2,
//! §11.4): a king marked promoted (`K~` in a FEN) is an ordinary king for every query. The
//! user approved this exception to invariant 2 on 2026-11-19; python-chess treats such a king
//! inconsistently (not the king for `king()`, check and castling, yet the king for its move
//! generator), and the mark arises only from hand-typed FEN.

use chesscore::{Color, EnPassantMode, Move, Position, Square};

fn position(fen: &str) -> Position {
    Position::from_fen(fen).unwrap()
}

fn square(name: &str) -> Square {
    Square::parse(name).unwrap()
}

fn ucis(p: &Position) -> Vec<String> {
    p.legal_moves().into_iter().map(Move::uci).collect()
}

#[test]
fn a_promoted_king_is_the_king() {
    let p = position("4k3/8/8/8/8/8/8/4K~3 w - - 0 1");
    assert_eq!(p.king(Color::White), Some(square("e1")));
    assert_eq!(p.promoted(), square("e1").bb());
    assert_eq!(p.status().bits(), 0);
    assert_eq!(p.fen(EnPassantMode::Legal), "4k3/8/8/8/8/8/8/4K3 w - - 0 1");
    assert_eq!(p.board_fen(true), "4k3/8/8/8/8/8/8/4K~3");
    assert!(p.board_eq(&position("4k3/8/8/8/8/8/8/4K3 w - - 0 1")));
    assert_eq!(p.mirror().board_fen(true), "4k~3/8/8/8/8/8/8/4K3");
}

#[test]
fn a_promoted_king_on_its_square_castles() {
    let p = position("r3k2r/8/8/8/8/8/8/R3K~2R w KQkq - 0 1");
    assert_eq!(p.clean_castling_rights(), p.castling_rights());
    assert_eq!(p.status().bits(), 0);
    let legal = ucis(&p);
    assert!(legal.contains(&"e1g1".to_owned()) && legal.contains(&"e1c1".to_owned()));
    assert_eq!(
        p.fen(EnPassantMode::Legal),
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
    );
}

#[test]
fn a_promoted_king_is_checked() {
    let p = position("k7/8/8/8/8/8/8/K~5r1 w - - 0 1");
    assert!(p.is_check());
    assert_eq!(ucis(&p), ["a1b2", "a1a2"]);
    // the side not to move in check, and three checkers
    let opposite = position("k7/8/8/8/8/8/8/K~5r1 b - - 0 1");
    assert_eq!(opposite.status().bits(), 1024);
    let rook_h1 = Move::normal(square("g1"), square("h1"));
    assert_eq!(opposite.san(rook_h1), "Rh1+");
    assert_eq!(
        position("k7/8/8/8/8/1n6/2n5/K~6r w - - 0 1")
            .status()
            .bits(),
        98304
    );
    // it may not step into check
    let queen = position("k7/8/8/8/8/8/1q6/K~7 w - - 0 1");
    assert!(queen.is_check());
    assert!(!queen.is_legal(Move::normal(square("a1"), square("b1"))));
    assert!(queen.is_legal(Move::normal(square("a1"), square("b2"))));
}

#[test]
fn en_passant_may_not_expose_a_promoted_king() {
    let p = position("4k3/8/8/K~2pP2r/8/8/8/8 w - d6 0 2");
    assert!(p.has_pseudo_legal_en_passant() && !p.has_legal_en_passant());
    assert_eq!(
        p.fen(EnPassantMode::Legal),
        "4k3/8/8/K2pP2r/8/8/8/8 w - - 0 2"
    );
    assert!(p.board_eq(&position("4k3/8/8/K2pP2r/8/8/8/8 w - d6 0 2")));
}
