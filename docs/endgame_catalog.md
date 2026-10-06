# Endgame catalog (DRAFT for review)

Status: **encoded** in `scripts/endgames/templates.json` (see (f) for what changed in the
encoding). This is the list of endgame groups and themes the generators produce (SPEC §12). Edit freely; ids become file names.

Band placement follows the *topic progression* of a well-known endgame course. Where the
reviewer's own copy of the book gave a placement, that placement is used (see "Placement
log" at the end). The Master band is dropped; the catalog ends with Expert. Entries the book list does
not mention keep my earlier guess and are marked in "Not covered by the book list". Only endgame names and concepts are used; no
text, diagrams or positions come from any book. Positions will be found by tablebase
search.

`[?]` marks anything I am unsure about.

## Conventions

- **One group = one band + one material = one drill = one position file.** Inside a
  group, each *theme* (an entry, `####`) is a generator recipe whose positions are tagged
  with the theme id. At run time the drill draws positions from all of its themes and
  the user is **not told which theme** a position belongs to (so a `KPvKP` drill in
  Class A could be blocked zugzwang, triangulation or outflanking). The goal and role of
  each position come from its theme and are shown with the position. Difficulty comes
  only from the band (SPEC §12.1); the same material recurs in several bands as
  different groups. SPEC §12.1 and §12.2 use the same terms.
- **At most 5 pieces, kings included.** Material is in Syzygy notation, task side first
  (so `KQvKRP` is the file `KRPvKQ`). Stored positions are canonical: task side is
  White, deduplicated under file flip and colour swap. "Files" below are therefore
  meaningful only up to a–h mirroring.
- **Ranks are counted from the pawn owner's side** ("a pawn on its 7th" is one step from
  promoting, whichever colour it is). Generators work in the canonical orientation.
- **Two kinds of position** per entry; the stored result decides which role is trainable:
  - *win set*: the task side (White) wins. Role **attack**: the user plays White,
    target result WIN.
  - *draw set*: the task side tries to win but the weaker side holds. Role **defend**:
    the user plays the weaker side, target result DRAW; the opponent plays
    `trickiest_try` (SPEC §12.7).
  Training the losing side of a lost position is never offered.
- **Goals**
  - `MATE`: deliver checkmate.
  - `PROMOTE`: promote the pawn (queen unless stated) keeping the result.
  - `CONVERT <material>`: reach that material while keeping the result.
  - `HOLD N`: keep the result for N of the user's moves (50-move rule as in §12.5).
  Winning goals get a tablebase-derived move budget (§12.6).
- **Thematic means testable.** Each entry gives geometry (ranks, files, distances, side
  to move) and, where geometry is fuzzy, a *tablebase signature* such as "result flips
  with the side to move" (mutual zugzwang) or "only k moves preserve the result".
  Signatures are the most reliable way to find the real theme.
- Every win-set position must have raw DTZ ≤ 100 (no cursed wins).
- **Yield**: a theme with few canonical positions (flagged *low yield*) is still useful
  because it only has to contribute to its group's file; the old 20–100 per file target
  now applies to the *group*, and a dry run decides whether any theme needs dropping.

---

## Unrated – 999

### Group `unrated_kqvk` — KQvK (3 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kqk_mate`, `kqk_stalemate_traps`.

#### `kqk_mate` — Queen mate
- Band Unrated · `KQvK` · 3 pieces
- Thematic: black king not already stalemated; queen and white king apart (queen ≥ 3
  squares from both kings, white king ≥ 3 from black king); White to move; mate in
  4–10 moves. Mix: ⅓ black king on an edge, ⅓ one step in, ⅓ central.
- Roles: attack → `MATE`.
- Other bands: only theme in its own right here; later it is just the end of a `PROMOTE` or `CONVERT`.

#### `kqk_stalemate_traps` — Avoiding stalemate with the queen
- Band Unrated · `KQvK` · 3 pieces
- Thematic: black king on an edge or corner with ≤ 2 flight squares; white king
  ≤ 3 squares from it; White to move; at least two natural queen moves stalemate
  (classify: ≥ 2 moves give DRAW) while a mate in 1–3 exists.
- Roles: attack → `MATE`.
- Other bands: stalemate returns as the *defender's* resource (Q vs P, K+P, B/N + rook
  pawn); here it is the attacker's pitfall.

### Group `unrated_krvk` — KRvK (3 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `krk_mate`, `krk_stalemate_traps`.

#### `krk_mate` — Rook mate
- Band Unrated · `KRvK` · 3 pieces
- Thematic: rook can cut the black king off along a rank or file; white king not yet
  in opposition; White to move; mate in 6–16 moves; black king central or on an edge.
- Roles: attack → `MATE`.
- Other bands: as `kqk_mate`.

#### `krk_stalemate_traps` — Avoiding stalemate with the rook
- Band Unrated · `KRvK` · 3 pieces
- Thematic: as above with a rook; black king in a corner or on an edge; mate in 1–3
  with ≥ 1 stalemating rook move available.
- Roles: attack → `MATE`.
- Other bands: see above. [?] may merge with `kqk_stalemate_traps`.

### Group `unrated_kqqvk` — KQQvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kqqk_mate`.

#### `kqqk_mate` — Two queens
- Band Unrated · `KQQvK` · 4 pieces
- Thematic: black king anywhere not already stalemated; both queens active; White to
  move; mate in 2–4 moves. At least half the positions contain a stalemating queen move
  (classify: ≥ 1 move gives DRAW) so that "just keep checking" is not enough.
- Roles: attack → `MATE`.
- Other bands: none; the material only trains mating with two heavy pieces.

### Group `unrated_kqrvk` — KQRvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kqrk_mate`.

#### `kqrk_mate` — Queen and rook
- Band Unrated · `KQRvK` · 4 pieces
- Thematic: as `kqqk_mate` with a queen and a rook (the rook can be taken if it is left
  unprotected next to the black king); mate in 2–5 moves.
- Roles: attack → `MATE`.
- Other bands: none.

### Group `unrated_krrvk` — KRRvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krrk_ladder_mate`.

#### `krrk_ladder_mate` — Two rooks, ladder mate
- Band Unrated · `KRRvK` · 4 pieces
- Thematic: black king anywhere; both rooks on open lines; White to move; mate in 3–8.
  Include positions where a rook can be taken unless protected.
- Roles: attack → `MATE`.
- Other bands: none; it was in Class E in the first draft and moved down with the other heavy-piece mates.

## Class E – 1000–1199

### Group `e_kpvk` — KPvK (3 pieces, 4 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kpk_simple_opposition`, `kpk_rook_pawn_corner`, `kpk_square_rule`, `kpk_escort_promotion`.

#### `kpk_simple_opposition` — Simple (direct) opposition, attacking
- Band E · `KPvK` · 3 pieces
- Thematic: pawn on its 2nd–4th rank behind or beside the white king; white king on the
  4th–5th rank; black king on the same file in front, one king step from direct
  opposition (one empty square between the kings). Win set only: White to move and
  *takes* the opposition (signature: the result flips with the side to move, and exactly
  the opposition-taking move(s) keep the win). Exclude positions where a pawn tempo
  move rescues the loser.
- Roles: attack → `PROMOTE`. (The first draft also had a defend side; your list says
  "while attacking", so it is dropped. [?])
- Other bands: D has the kings several squares apart (distant opposition, diagonal
  opposition) and kings in front of the pawn; C has the cases where *taking* the
  opposition is the wrong move.

#### `kpk_rook_pawn_corner` — Rook pawn: the corner draw
- Band E · `KPvK` · 3 pieces
- Thematic: pawn on the a- or h-file, its 4th–6th rank. Win set: the black king cannot
  reach the promotion corner (or the square in front of the pawn) in time. Draw set:
  it can.
- Roles: attack → `PROMOTE`; defend → `HOLD 20` (the draw is "never promote").
- Other bands: D `kpk_kings_in_front_rook_pawn` (both kings in front of a rook pawn); C `krpkb_wrong_bishop` has the wrong bishop against rook and pawn.

#### `kpk_square_rule` — The pawn races the king (square of the pawn)
- Band E · `KPvK` · 3 pieces
- Thematic: pawn on its 2nd–6th rank, files b–g; the white king does *not* help (behind
  the pawn or ≥ 3 files away); the black king is inside the pawn's square (draw set) or
  just outside it (win set). Include borderline cases where the side to move decides
  and the double step from the 2nd rank.
- Roles: attack (win) → `PROMOTE`; defend (draw) → `CONVERT KvK` (catch the pawn).
- Other bands: from D the white king takes part (kings in front of the pawn); C
  `kpk_opposition_is_wrong` is the exception to the opposition rule.

#### `kpk_escort_promotion` — Escorting the pawn without stalemate
- Band E · `KPvK` · 3 pieces
- Thematic: pawn on its 5th–7th rank, files b–g; white king on the 6th–7th rank next to
  or in front of the pawn; black king on the 8th (or 7th) rank in front; the win needs
  the right order, and ≥ 1 natural pawn push or king move stalemates or releases the
  black king (classify: ≥ 1 move gives DRAW).
- Roles: attack → `PROMOTE`.
- Other bands: D has the kings-in-front-of-the-pawn themes, where the same stalemate pitfalls decide win vs draw.

## Class D – 1200–1399

### Group `d_kpvk` — KPvK (3 pieces, 5 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kpk_distant_opposition`, `kpk_diagonal_opposition`, `kpk_magic_rectangle`, `kpk_kings_in_front`, `kpk_kings_in_front_rook_pawn`.

#### `kpk_distant_opposition` — Distant opposition
- Band D · `KPvK` · 3 pieces
- Thematic: kings on the same file (or rank) with 3 or 5 empty squares between; pawn
  behind the white king. Signature: result flips with the side to move; the mover wins
  or draws by restoring odd parity with the right step. [?] pawn tempo moves must not
  break the signature (reject positions where a pawn move rescues the loser).
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: E has direct opposition (one empty square); `kpk_diagonal_opposition` and `kpk_magic_rectangle` are its siblings in this band.

#### `kpk_diagonal_opposition` — Diagonal opposition
- Band D · `KPvK` · 3 pieces
- Thematic: kings on the same diagonal with one or three empty squares between them;
  pawn behind the white king. Signature: the result flips with the side to move, and the
  mover keeps the result only by stepping to restore the diagonal relation (or by the
  one king step that gains a direct opposition). Reject positions a pawn tempo move
  rescues.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: E has direct (same file) opposition; D distant opposition is on the file or
  rank with 3 or 5 gaps.

#### `kpk_magic_rectangle` — Magic rectangle
- Band D · `KPvK` · 3 pieces
- Thematic: the white king is far from the pawn (≥ 3 files or ranks); the question is
  whether it can reach a key square in time while the black king heads for the pawn's
  square. [?] I know the name but not the geometry; I would encode it by signature
  (White wins only with a king move that approaches the pawn *inside* a bounded region).
  *Low yield; candidate to merge with `kpk_distant_opposition`.*
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: refines `kpk_square_rule` (E), which ignores the white king.

#### `kpk_kings_in_front` — Both kings in front of the pawn
- Band D · `KPvK` · 3 pieces
- Thematic: pawn on its 2nd–5th rank, files b–g; white king ahead of the pawn (on a
  higher rank), black king further ahead, facing it, within 3 files. Key squares are
  derived from the tablebase (squares from which a white king wins with either side to
  move, black king far); win set: White reaches one by the right route (opposition,
  or a sidestep); draw set: Black gets there first or takes the opposition.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: E has the pawn race and direct opposition with a clear geometry; C has the
  positions where *taking* the opposition is a mistake.

#### `kpk_kings_in_front_rook_pawn` — Both kings in front of a rook pawn
- Band D · `KPvK` · 3 pieces
- Thematic: pawn on the a- or h-file, its 2nd–5th rank; white king ahead of or beside
  the pawn (on the b/g file or the pawn file), black king in front of it on the pawn
  file or in the corner area. Mostly draw sets (the defender reaches or keeps the
  corner); win sets when the white king gets to the 7th rank next to the pawn first.
  [?] how this differs from `kpk_rook_pawn_corner` (E): there the white king is not in
  the picture; here both kings fight for the squares in front of the pawn.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: E has the king-free corner race.

### Group `d_krvkp` — KRvKP (4 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `krkp_rook_wins_pawn`, `krkp_defending_king_near`.

#### `krkp_rook_wins_pawn` — Rook vs a pawn that cannot be saved
- Band D · `KRvKP` · 4 pieces
- Thematic: pawn on its 3rd–5th rank, black king ≥ 3 squares from the pawn (not
  supporting it); the rook can reach the pawn or its path in time; White to move.
- Roles: attack → `CONVERT KRvK`.
- Other bands: the defending king is close in `krkp_defending_king_near` (this band).

#### `krkp_defending_king_near` — Rook vs pawn with the defending king close
- Band D · `KRvKP` · 4 pieces
- Thematic: pawn on its 6th or 7th rank; the defending king is next to or in front of the
  pawn, nearer than the white king; the rook must cut the king off, skewer, or hit the
  pawn from the side. Mixed win and draw sets by tablebase (the rook and bishop pawns
  differ). Merges the first draft's "pawn on its 6th" (C) and "pawn on its 7th" (B).
- Roles: attack → `CONVERT KRvK`; defend → `HOLD 20`.
- Other bands: only D has KRvKP in your list; the far-king case is `krkp_rook_wins_pawn`.

## Class C – 1400–1599

### Group `c_kpvk` — KPvK (3 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kpk_opposition_is_wrong`.

#### `kpk_opposition_is_wrong` — When taking the opposition is not best
- Band C · `KPvK` · 3 pieces
- Thematic: a position where White's natural opposition-taking move only draws, while a
  different king move (one that gets in front of the pawn / to a key square by another
  route) wins. Signature: White to move; classify gives DRAW for every move that takes
  direct, distant or diagonal opposition, and WIN for ≥ 1 other move. Pawn on its
  3rd–5th rank, files b–g, kings within 4 files of each other.
- Roles: attack → `PROMOTE` (the win set is exactly these positions). [?] a draw set
  (Black to move must *not* take the opposition) is possible by symmetry; leave out until
  a dry run shows the yield.
- Other bands: E, D teach "take the opposition"; this is the exception.

### Group `c_kpvkp` — KPvKP (4 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kpkp_trebuchet`, `kpkp_pawn_race`.

#### `kpkp_trebuchet` — Trebuchet
- Band C · `KPvKP` · 4 pieces
- Thematic: mutual zugzwang: each king attacks the *enemy* pawn and cannot move without
  releasing its own; pawns on adjacent files [?], far from queening; kings on the
  5th–6th ranks. Signature: result flips with the side to move (the side to move
  loses its pawn and the game). Win set: one waiting move before the mutual zugzwang
  arises. Draw set: Black must avoid stepping into it.
- Roles: attack → `CONVERT KPvK` (win the pawn); defend → `HOLD 15`.
- Other bands: C `kpkp_pawn_race` is the unblocked race; A has blocked pawns and corresponding squares.

#### `kpkp_pawn_race` — Pawn race
- Band C · `KPvKP` · 4 pieces
- Thematic: both pawns passed, on files ≥ 2 apart, each king outside the other's pawn
  square, result decided by counting (who queens first, whether the new queen checks
  or wins the other pawn). Include double-step tempo cases.
- Roles: attack (win: White queens first and wins) → `PROMOTE`; defend (draw: both queen
  with equal chances) → `HOLD 15`. [?] draw sets may be rare.
- Other bands: A has blocked pawns; `kpkp_trebuchet` (this band) has mutual attacks.

### Group `c_kppvk` — KPPvK (4 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kppk_doubled_pawns`, `kppk_connected_pawns`.

#### `kppk_doubled_pawns` — Doubled pawns (not rook pawns) vs king
- Band C · `KPPvK` · 4 pieces
- Thematic: two white pawns on the same file, files b–g only, 2nd–5th ranks; the white
  king helps (beside or ahead). Win set: the extra tempo moves of the front pawn decide.
  Draw set: the black king reaches a blockading square in front of both pawns before
  the white king arrives.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: doubled *rook* pawns are left out as you listed only non-rook files in C;
  `kppk_connected_pawns` (this band) wins easily; B has the triangulation and outflanking versions.

#### `kppk_connected_pawns` — Connected passed pawns vs king
- Band C · `KPPvK` · 4 pieces
- Thematic: two white pawns on adjacent files, side by side or one rank apart, on their
  4th–6th ranks; black king in front or beside; white king far. Win set: the pair
  advances together to the 6th rank. Draw set: the black king blockades or wins a pawn
  first.
- Roles: attack → `PROMOTE`; defend → `HOLD 20`.
- Other bands: first appearance of KPPvK in your list is C (doubled pawns); B has the triangulation and outflanking versions.

### Group `c_kppvkp` — KPPvKP (5 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kppkp_outside_passed_pawn`, `kppkp_fox_in_henhouse`.

#### `kppkp_outside_passed_pawn` — Outside passed pawn
- Band C · `KPPvKP` · 5 pieces
- Thematic: White has a distant passed pawn (a/b or g/h file) plus a pawn near the
  centre; Black's lone pawn is on the other wing or blocked; the white king is nearer
  the centre, the black king nearer the passed pawn. Win by decoying the black king.
  Draw set: the passed pawn is not distant enough.
- Roles: attack → `CONVERT KPPvK` (win the black pawn) [?]; defend → `HOLD 25`.
- Other bands: B `kppkp_create_passed_pawn` (majority, no passed pawn yet).

#### `kppkp_fox_in_henhouse` — Fox in the henhouse (5-piece shadow)
- Band C · `KPPvKP` · 5 pieces
- Thematic: white king already on its 5th–6th rank behind or beside Black's pawn,
  attacking it; black king ≥ 4 squares away, tied to White's passed pawn; White's pawns
  hold the front. Win set only.
- Roles: attack → `CONVERT KPPvK`.
- Other bands: the real theme (king raiding a pawn mass) needs ≥ 3 enemy pawns, so this
  is a weak 5-piece version. [?] *Low yield; may be dropped.*

### Group `c_krpvkb` — KRPvKB (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krpkb_wrong_bishop`.

#### `krpkb_wrong_bishop` — Rook and pawn vs a wrong-coloured bishop
- Band C · `KRPvKB` · 5 pieces
- Thematic: White has a rook and a pawn fighting for promotion; Black has a bishop of
  the colour that does *not* control the promotion square, so it can only harass (checks,
  blocking, or sacrificing itself for the pawn) and the black king must do the work.
  Pawn on its 5th–7th rank, the black king within 3 squares of the promotion square.
  Win set: White promotes (the rook cuts the king off or shields the pawn). Draw set:
  the rare fortress where bishop and king blockade, usually with a rook pawn and corner
  stalemate resources. [?] draw sets may be very rare; this replaces the first draft's
  `kbpk_wrong_bishop` (K+B+rook pawn vs K) because you confirmed the material is KRPvKB.
- Roles: attack → `PROMOTE`; defend (draw set) → `HOLD 30`.
- Other bands: A `kbpkp_bishop_up_fortress` is the bishop-side fortress; E has the king-only
  corner draw (`kpk_rook_pawn_corner`).

### Group `c_krpvkr` — KRPvKR (5 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `krpkr_lucena`, `krpkr_philidor`.

#### `krpkr_lucena` — Lucena position
- Band C · `KRPvKR` · 5 pieces
- Thematic: pawn on its 7th rank, files b–g [?] c and f need checking; white king on the
  8th rank in front of the pawn; black king cut off by ≥ 1 file; white rook able to
  build the "bridge" on the 4th rank; black rook giving checks; White to move. Win in
  15–40 plies with ≤ 3 winning first moves.
- Roles: attack → `PROMOTE`.
- Other bands: the drawing counterpart `krpkr_philidor` is also here [?]; A has Lucena with a rook pawn and rook in front of the 7th-rank pawn; Expert compares Philidor with Lucena.

#### `krpkr_philidor` — Philidor position
- Band C · `KRPvKR` · 5 pieces
- Thematic: pawn on its 5th rank, files b–g; white king in front on the 6th–7th rank;
  black king in front of the pawn on the 8th rank; black rook on the 6th rank until the
  pawn moves, then checking from behind. Draw set only.
- Roles: defend → `HOLD 30`.
- Other bands: Expert `krpkr_philidor_vs_lucena` mixes the two; A has the 4th/5th-rank pawn endings. [?] your list only places Lucena in C; I kept Philidor beside it.

### Group `c_kqvkp` — KQvKP (4 pieces, 3 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kqkp_central_pawn_win`, `kqkp_bishop_pawn_draw`, `kqkp_rook_pawn_draw`.

#### `kqkp_central_pawn_win` — Queen vs pawn on the 7th (b, d, e, g files)
- Band C · `KQvKP` · 4 pieces
- Thematic: black pawn on its 7th rank on files b, d, e or g; black king next to it or
  near the queening square; white king ≥ 4 squares away; White to move; win by forcing
  the black king in front of the pawn with checks (DTZ ≥ 10 plies).
- Roles: attack → `CONVERT KQvK`.
- Other bands: files a, c, f, h are the drawing variants (`kqkp_*_pawn_draw`, this band) and the king-near winning variants (A).

#### `kqkp_bishop_pawn_draw` — Q vs bishop pawn on the 7th: drawing trick
- Band C · `KQvKP` · 4 pieces
- Thematic: pawn on its 7th rank on the c- or f-file; black king next to the queening
  square so stalemate tricks exist; white king ≥ 5 squares from the pawn. Draw set only.
- Roles: defend → `HOLD 25`.
- Other bands: A has the same pawn with the king near (`kqkp_bishop_pawn_win`).

#### `kqkp_rook_pawn_draw` — Q vs rook pawn on the 7th: drawing trick
- Band C · `KQvKP` · 4 pieces
- Thematic: pawn on its 7th rank on the a- or h-file; black king in the corner area or
  on the adjacent file; white king far. Draw set only.
- Roles: defend → `HOLD 25`.
- Other bands: A has the same pawn with the king near (`kqkp_rook_pawn_win`); the rook pawn gives the defender even more stalemate room.

### Group `c_kpvkb` — KPvKB (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kpkb_bishop_stops_pawn`.

#### `kpkb_bishop_stops_pawn` — Pawn vs bishop
- Band C · `KPvKB` · 4 pieces
- Thematic: white pawn on its 4th–6th rank; Black's bishop must control the queening
  square or the pawn's path; the bishop's colour relative to the queening square decides.
  Win set: the bishop cannot stop it (wrong colour, or the king cuts it off). Draw set:
  it can.
- Roles: attack → `PROMOTE`; defend → `CONVERT KBvK` (capture the pawn).
- Other bands: none.

### Group `c_kpvkn` — KPvKN (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kpkn_knight_stops_pawn`.

#### `kpkn_knight_stops_pawn` — Pawn vs knight
- Band C · `KPvKN` · 4 pieces
- Thematic: as `kpkb_bishop_stops_pawn`; knight stops the pawn by a fork or direct
  blockade; rook pawns favour the knight less. [?] may merge with the bishop entry.
- Roles: attack → `PROMOTE`; defend → `CONVERT KNvK`.
- Other bands: none.

## Class B – 1600–1799

### Group `b_kpvk` — KPvK (3 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kpk_triangulation`, `kpk_outflanking`.

#### `kpk_triangulation` — Triangulation
- Band B · `KPvK` · 3 pieces
- Thematic: kings in opposition on the 5th–6th rank, pawn on its 4th–5th rank, White to
  move in a position that is a mutual zugzwang for the *wrong* side; White wins only by a
  three-move king manoeuvre that loses a tempo. Signature: result flips with the side to
  move and only the first triangle step preserves the win.
- Roles: attack → `PROMOTE`.
- Other bands: the same idea with more pawns: `kppk_triangulation` (B), `kpkp_triangulation` (A), `kppkp_triangulation` (Expert).

#### `kpk_outflanking` — Outflanking
- Band B · `KPvK` · 3 pieces
- Thematic: kings on the same rank, not file, white king to move; White must step
  around the black king rather than straight at it; pawn on its 3rd–4th rank behind the
  kings. Signature: only 1–2 king moves preserve the win.
- Roles: attack → `PROMOTE`; defend (Black has the one sidestep that holds) → `HOLD 20`.
- Other bands: D has distant and diagonal opposition (the same family); the same idea with more pawns: `kppk_outflanking` (B), `kpkp_outflanking` (A), `kppkp_outflanking` (Expert).

### Group `b_kppvk` — KPPvK (4 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kppk_triangulation`, `kppk_outflanking`.

#### `kppk_triangulation` — Triangulation with two pawns vs king
- Band B · `KPPvK` · 4 pieces
- Thematic: two white pawns (connected, doubled, or on different wings) restrict the
  black king, and the win needs White to lose a tempo with a three-move king triangle
  to reach a position where Black is in zugzwang. Signature: result flips with the
  side to move in the zugzwang position, White to move at the start, and only the first
  step of the triangle keeps the win; waiting pawn moves are not available (they would
  advance into the king).
- Roles: attack → `PROMOTE`.
- Other bands: `kpk_triangulation` (B) has one pawn. [?] placement follows your answer
  "attach wherever possible"; no band is given for these in your list.

#### `kppk_outflanking` — Outflanking with two pawns vs king
- Band B · `KPPvK` · 4 pieces
- Thematic: the kings stand on the same rank (or with the pawns blocking direct
  opposition) and the white king must step *around* the black king to reach the squares
  in front of the pawns; two pawns provide the blocking targets. Signature: only 1–2
  king moves preserve the win; the straight-at-the-king moves give DRAW.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: `kpk_outflanking` (B) has one pawn.

### Group `b_kbbvk` — KBBvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbbk_mate`.

#### `kbbk_mate` — Two bishops
- Band B · `KBBvK` · 4 pieces
- Thematic: bishops on opposite colours; black king not yet in a corner; white king
  within 3 squares; mate in up to ~19 moves (DTZ ≤ 40).
- Roles: attack → `MATE`.
- Other bands: Unrated has the heavy-piece mates; `kbnk_mate` (this band) is the harder
  bishop mate.

### Group `b_kbnvk` — KBNvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbnk_mate`.

#### `kbnk_mate` — Bishop and knight mate
- Band B · `KBNvK` · 4 pieces
- Thematic: black king not yet in the correct corner (the one the bishop controls);
  White to move; mate in 15–33 moves (DTZ up to ~66). Mix with the black king in the
  wrong corner (the essence: driving it across).
- Roles: attack → `MATE`.
- Other bands: `kbbk_mate` (this band) is the easier bishop mate. [?] not in your list; placed beside KBBvK, could be A.

### Group `b_kqvkr` — KQvKR (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kqkr_win_technique`.

#### `kqkr_win_technique` — Queen vs rook: forks and skewers
- Band B · `KQvKR` · 4 pieces
- Thematic: White to move; rook and king separated (rook unprotected) or the king
  next to it; win via a chain of checks ending in a fork or skewer. DTZ 10–40 plies,
  ≥ 1 position with an immediate fork and ≥ 1 with a long defended rook (≥ 25 plies).
- Roles: attack → `CONVERT KQvK`.
- Other bands: A has the fortress draw.

### Group `b_kppvkp` — KPPvKP (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kppkp_create_passed_pawn`.

#### `kppkp_create_passed_pawn` — Majority: creating a passed pawn
- Band B · `KPPvKP` · 5 pieces
- Thematic: two white pawns vs one black pawn on the same wing; no passed pawn yet;
  win needs a pawn lever within the first 5 moves. Draw set when the black king gets in
  front.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: C outside passed pawn (the passed pawn already exists).

### Group `b_kbpvkb` — KBPvKB (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbpkb_opposite_bishops`.

#### `kbpkb_opposite_bishops` — Opposite-coloured bishops
- Band B · `KBPvKB` · 5 pieces
- Thematic: one pawn on its 5th–6th rank; bishops on opposite colours; black king in
  front of the pawn on a square of its bishop's colour; defending bishop covers the
  pawn's path on a diagonal. Mostly draw sets; win sets when the white king can invade
  or the black king is cut off by ≥ 2 files.
- Roles: defend → `HOLD 30`; attack → `PROMOTE`.
- Other bands: A has same-coloured bishops (the draw is no longer the rule).

### Group `b_knpvk` — KNPvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `knpk_rook_pawn`.

#### `knpk_rook_pawn` — Knight and rook pawn
- Band B · `KNPvK` · 4 pieces
- Thematic: pawn on the a- or h-file, its 6th–7th rank; black king in the corner or next
  to it. Win set: the knight can lose a tempo or cover the stalemate. Draw set:
  stalemate resources survive.
- Roles: attack → `PROMOTE`; defend → `HOLD 25`.
- Other bands: C `krpkb_wrong_bishop` has the wrong bishop against rook and pawn.

## Class A – 1800–1999

### Group `a_kpvkp` — KPvKP (4 pieces, 4 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kpkp_blocked_zugzwang`, `kpkp_corresponding_squares`, `kpkp_triangulation`, `kpkp_outflanking`.

#### `kpkp_blocked_zugzwang` — Blocked pawns: reciprocal zugzwang
- Band A · `KPvKP` · 4 pieces
- Thematic: pawns on the same file blocking each other; kings on the 4th–6th ranks;
  result flips with the side to move; the mover must give way and the other king
  invades.
- Roles: attack → `CONVERT KPvK` (win the pawn); defend → `HOLD 25`.
- Other bands: C has the trebuchet and the pawn race; `kpkp_corresponding_squares` (this band) is the map version.

#### `kpkp_corresponding_squares` — Corresponding squares
- Band A · `KPvKP` · 4 pieces
- Thematic: blocked pawns on the same file (pawn on its 4th–5th rank), kings far apart,
  no immediate zugzwang; each square of one king has one matching square for the other.
  Signature: ≤ 2 moves preserve the result for the first 3 plies.
- Roles: attack → `CONVERT KPvK`; defend → `HOLD 30`.
- Other bands: `kpkp_blocked_zugzwang` (this band) is the single-zugzwang case.

#### `kpkp_triangulation` — Triangulation with a pawn each
- Band A · `KPvKP` · 4 pieces
- Thematic: blocked or fixed pawns, kings facing in the centre, the side to move is in
  zugzwang; the other side loses a tempo by triangulating (three king moves) to hand the
  move over. Signature: result flips with the side to move, and the triangle's first
  step is the only winning move.
- Roles: attack → `CONVERT KPvK` (win the pawn); defend → `HOLD 30`.
- Other bands: `kpkp_blocked_zugzwang` has the zugzwang without the tempo manoeuvre;
  `kppkp_triangulation` (Expert) adds a pawn.

#### `kpkp_outflanking` — Outflanking with a pawn each
- Band A · `KPvKP` · 4 pieces
- Thematic: blocked pawns on the same file, kings on the same rank in opposition-like
  positions; the king that steps *around* the opposing king reaches an entry square
  while the straight-at-the-king move gives only a draw. Signature: ≤ 2 moves preserve
  the win.
- Roles: attack → `CONVERT KPvK`; defend → `HOLD 30`.
- Other bands: `kpk_outflanking` (B) has no black pawn.

### Group `a_krpvkr` — KRPvKR (5 pieces, 3 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `krpkr_lucena_rook_pawn`, `krpkr_rook_blocks_seventh_pawn`, `krpkr_pawn_fourth_fifth`.

#### `krpkr_lucena_rook_pawn` — Lucena with a rook pawn
- Band A · `KRPvKR` · 5 pieces
- Thematic: pawn on the a- or h-file on its 7th rank, white king in front on the 8th
  rank (or the adjacent corner), black king cut off on the far side, rooks active.
  Mostly draw sets (the bridge does not work with a rook pawn); win sets when the black
  king is cut off by ≥ 2 files or the black rook is misplaced. Signature: ≥ 90 % of the
  "Lucena-like" first moves give DRAW.
- Roles: attack (win set) → `PROMOTE`; defend → `HOLD 30`.
- Other bands: C has the standard Lucena with a non-rook pawn. This replaces the first
  draft's `krpkr_rook_pawn_checks`.

#### `krpkr_rook_blocks_seventh_pawn` — The same, with a black rook
- Band A · `KRPvKR` · 5 pieces
- Thematic: as `krpk_rook_blocks_seventh_pawn` but Black also has a rook that checks or
  blockades from the side or behind; the white king stands beside the pawn. Win set:
  White unblocks with tempo or with a king step that blocks the checks. Draw set: the
  black rook keeps checking and the white king cannot shelter.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: C `krpkr_lucena` has the standard bridge; this is the blocked-rook variant.

#### `krpkr_pawn_fourth_fifth` — Rook and pawn (on the 4th/5th rank) vs rook
- Band A · `KRPvKR` · 5 pieces
- Thematic: pawn on its 4th or 5th rank on any file b–g; kings and rooks placed so that
  the position is on the border between win and draw (the defending king on the short
  side with the rook checking from the long side is the classic draw; cut-off king or
  active white rook is the win). Signature: ≤ 2 moves preserve the result for each side.
  The first draft's `krpkr_short_side_defense` is folded in here as the draw set.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: C has the Lucena/Philidor extremes (pawn on 7th/5th with fixed king
  placement); Expert `krpkr_philidor_vs_lucena` asks which of the two a position is.

### Group `a_krpvk` — KRPvK (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krpk_rook_blocks_seventh_pawn`.

#### `krpk_rook_blocks_seventh_pawn` — The rook in front of its own 7th-rank pawn
- Band A · `KRPvK` · 4 pieces
- Thematic: White pawn on its 7th rank with the white rook on the promotion square in
  front of it (e.g. rook on b8, pawn on b7), so the rook blocks the pawn; the black king
  is close enough to threaten the pawn or the rook, and the white king is far or on the
  wrong side. Win set: White clears the file with tempo (a rook move that checks or
  attacks) and promotes. Draw set: the natural rook move leaves the pawn to be captured
  or stalemates. Signature: White to move, ≥ 1 rook move gives WIN and ≥ 1 gives DRAW.
- Roles: attack → `PROMOTE`.
- Other bands: C `krpkr_lucena` has the rook behind or beside the pawn; the 5-piece
  version with a black rook is `krpkr_rook_blocks_seventh_pawn`. [?] reading of "b8 rook
  and b7 pawn blocked by it, so KRPvK".

### Group `a_kbpvkp` — KBPvKP (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbpkp_bishop_up_fortress`.

#### `kbpkp_bishop_up_fortress` — Bishop up, but a fortress
- Band A · `KBPvKP` · 5 pieces
- Thematic: White is a bishop up (bishop + pawn vs pawn) yet the defender holds a
  fortress: the black king in front of the white pawn (typically a rook or
  wrong-bishop corner pawn) with the black pawn blocking or untouchable. Draw set
  predominates; win set when the fortress is one tempo short. [?] "fortresses in bishop
  up endgames" read as this; with 5 pieces only one pawn per side fits.
- Roles: defend → `HOLD 35`; attack (win set) → `CONVERT KBPvK`.
- Other bands: C `krpkb_wrong_bishop` is the rook-and-pawn side of the same colour problem.

### Group `a_kqvkp` — KQvKP (4 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kqkp_bishop_pawn_win`, `kqkp_rook_pawn_win`.

#### `kqkp_bishop_pawn_win` — Q vs bishop pawn on the 7th: how to win
- Band A · `KQvKP` · 4 pieces
- Thematic: black pawn on its 7th rank on the c- or f-file with the black king at the
  queening square; white king close enough (≤ 3 squares from the pawn) for the win;
  DTZ 20–30 plies; ≥ 2 natural queen moves throw it away by stalemate. Win set only.
- Roles: attack → `CONVERT KQvK`.
- Other bands: C has the drawing trick when the white king is far.

#### `kqkp_rook_pawn_win` — Q vs rook pawn on the 7th: how to win
- Band A · `KQvKP` · 4 pieces
- Thematic: black pawn on its 7th rank on the a- or h-file; the white king very close
  (≤ 2 squares from the pawn, the win is rare for a rook pawn); win set only, with
  stalemate pitfalls. [?] winning chances with a rook pawn are slim, so yield may be low.
- Roles: attack → `CONVERT KQvK`.
- Other bands: C has the draws when the white king is not close.

### Group `a_kqvkr` — KQvKR (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kqkr_fortress_draw`.

#### `kqkr_fortress_draw` — Queen vs rook: fortress
- Band A · `KQvKR` · 4 pieces
- Thematic: rook protected by or adjacent to its king, both on an edge, rook on the
  king's line; tablebase draw although Black is a queen down.
- Roles: defend → `HOLD 40`.
- Other bands: B has the winning technique when the rook is loose.

### Group `a_krvkb` — KRvKB (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krkb_defense`.

#### `krkb_defense` — Rook vs bishop
- Band A · `KRvKB` · 4 pieces
- Thematic: black king and bishop in a corner area, bishop within 1 square of its
  king; white rook and king try skewers and cut-offs. Draw set; win set only when the
  pieces are uncoordinated.
- Roles: defend → `HOLD 40`; attack (win set) → `CONVERT KRvK`.
- Other bands: see `krkn_defense`.

### Group `a_krvkn` — KRvKN (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krkn_defense`.

#### `krkn_defense` — Rook vs knight
- Band A · `KRvKN` · 4 pieces
- Thematic: as `krkb_defense`; knight forks are the defender's resource.
- Roles: defend → `HOLD 40`; attack → `CONVERT KRvK`.
- Other bands: see above.

### Group `a_kbpvkb` — KBPvKB (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbpkb_same_color`.

#### `kbpkb_same_color` — Same-coloured bishops
- Band A · `KBPvKB` · 5 pieces
- Thematic: bishops on the same colour; pawn on its 4th–5th rank; black king in front.
  Win set: deflect the defending bishop or drive the king away. Draw set: stable
  blockade.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: B has opposite-coloured bishops.

### Group `a_knpvkn` — KNPvKN (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `knpkn_knight_endings`.

#### `knpkn_knight_endings` — Knights with a pawn
- Band A · `KNPvKN` · 5 pieces
- Thematic: one pawn on its 4th–5th rank; the black knight blockades or attacks it
  from behind; white king supports. Win/draw by tablebase; ideas: tempo moves with
  the knight and forks on the queening square. [?] weak definition.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: none (the two-knights endings were dropped with the Master band).

### Group `a_kbpvkn` — KBPvKN (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbpkn_bishop_vs_knight`.

#### `kbpkn_bishop_vs_knight` — Bishop and pawn vs knight
- Band A · `KBPvKN` · 5 pieces
- Thematic: pawn on the rook file (bad bishop) or in the centre; knight blockades on a
  square of the pawn's colour. Draw set: knight blockades with the king behind. Win set:
  the bishop skewers the knight. [?]
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: see `knpkn_knight_endings`.

## Expert – 2000–2199

### Group `expert_krpvkr` — KRPvKR (5 pieces, 3 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `krpkr_philidor_vs_lucena`, `krpkr_vancura`, `krpkr_bishop_pawn_exception`.

#### `krpkr_philidor_vs_lucena` — Philidor or Lucena?
- Band Expert · `KRPvKR` · 5 pieces
- Thematic: a pawn on its 5th–7th rank in a position that is *either* a Philidor draw
  or a Lucena win, separated by a single detail (the defending king one file nearer, the
  black rook one square off the 6th rank, the white king one step from the 8th rank).
  Matched pairs: generate a drawn and a won position that differ by one piece placement.
- Roles: attack (win set) → `PROMOTE`; defend (draw set) → `HOLD 30`.
- Other bands: C holds the two standard positions separately; `krpkr_vancura` (this band) is the third drawing/winning pattern.

#### `krpkr_vancura` — Vancura position
- Band Expert · `KRPvKR` · 5 pieces
- Thematic: rook pawn on its 5th–6th rank; defender's rook checks from the side along
  the pawn's rank (long distance); attacker's king in front of or beside the pawn;
  defender's king cut off or on the far side. Draw set only. [?] exact king
  placement uncertain; rely on signature (≥ 90 % of the defender's rook moves lose
  the draw).
- Roles: defend → `HOLD 30`.
- Other bands: A has the 4th/5th-rank rook endings and Lucena with a rook pawn. Placed in Expert on your instruction.

#### `krpkr_bishop_pawn_exception` — c/f-pawn exceptions
- Band Expert · `KRPvKR` · 5 pieces
- Thematic: c- or f-file pawn on its 7th rank; looks like the Lucena but the result
  depends on how far the defending king is cut off. Win set: the bridge works. Draw
  set: the king is not cut off enough. [?] exact exceptions to be read off the
  tablebase.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: C `krpkr_lucena`.

### Group `expert_kbppvk` — KBPPvK (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kbppk_centurini`.

#### `kbppk_centurini` — Bishop and pawns vs king, Centurini-type
- Band Expert · `KBPPvK` · 5 pieces
- Thematic: bishop plus two pawns vs a lone king where the pawns (or their promotion
  squares) are on the same colour as the bishop, so the bishop does not control the
  squares in front of them; the black king blockades or stands near a rook-pawn corner.
  Win set: the pawns can be advanced or the second pawn creates a second front. Draw
  set: the blockade holds. [?] you told me this phrase describes a Centurini position; I
  know the name but not the position, so the geometry is still my guess. 5 pieces allow
  at most two pawns.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: C `krpkb_wrong_bishop` has the colour problem against rook and pawn.

### Group `expert_kqvkrp` — KQvKRP (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kqkrp_blockade`.

#### `kqkrp_blockade` — Queen vs rook and pawn: the blockade
- Band Expert · `KQvKRP` (file `KRPvKQ`) · 5 pieces
- Thematic: black rook and pawn stand blockaded by the white queen and king, or the
  rook defends the pawn from behind with its king in front; White's aim is to break the
  blockade, Black's to keep the pawn alive and the rook protected. Mostly draw sets;
  win sets when the rook can be forked.
- Roles: attack → `CONVERT KQvKR` (win the pawn); defend → `HOLD 40`.
- Other bands: A `kqkr_fortress_draw`. Your list's "QP vs RPP" blockade needs 7 pieces and is out of scope.

### Group `expert_kqpvkq` — KQPvKQ (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kqpkq_checks_and_escapes`.

#### `kqpkq_checks_and_escapes` — Queen and pawn vs queen
- Band Expert · `KQPvKQ` · 5 pieces
- Thematic: white pawn on its 6th–7th rank; white king sheltering behind it; black
  queen with perpetual-check chances. Win set: White's king has a route out of the
  checks (DTZ ≥ 20). Draw set: perpetual is available (bishop or rook file).
- Roles: attack → `PROMOTE`; defend → `HOLD 35`.
- Other bands: none; the rook-pawn fortress version was dropped with the Master band.

### Group `expert_kpvkp` — KPvKP (4 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `kpkp_reti_manoeuvre`.

#### `kpkp_reti_manoeuvre` — Réti manoeuvre
- Band Expert · `KPvKP` · 4 pieces
- Thematic: the white king is far from a black passed pawn that is outside its reach,
  while White's own pawn is also outside the black king's reach on the other side;
  diagonal king steps serve two purposes (approach the enemy pawn and the own pawn).
  Signature: exactly one king step per move preserves the draw. Draw set only
  (the user is the king-side defender, the pawn side is "stronger" on the board).
- Roles: defend → `HOLD 20`.
- Other bands: C `kpkp_pawn_race` has the same material without the double-duty king. *Low yield.*

### Group `expert_kppvkp` — KPPvKP (5 pieces, 2 themes)

Themes (mixed in one drill; the user is not told which theme a position is): `kppkp_triangulation`, `kppkp_outflanking`.

#### `kppkp_triangulation` — Triangulation, two pawns vs one
- Band Expert · `KPPvKP` · 5 pieces
- Thematic: as `kpkp_triangulation` but White has an extra pawn (a majority or a spare
  pawn) that gives the side to move no spare tempo moves; the king triangle is the only
  way to pass the move. Signature: result flips with the side to move; ≤ 1 move
  preserves the win.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: A has one pawn each. [?] likely low yield.

#### `kppkp_outflanking` — Outflanking, two pawns vs one
- Band Expert · `KPPvKP` · 5 pieces
- Thematic: as `kpkp_outflanking` with White's extra pawn; the outflanking king move
  also supports a pawn lever. Signature: ≤ 2 moves preserve the win.
- Roles: attack → `PROMOTE`; defend → `HOLD 30`.
- Other bands: A has one pawn each. [?] likely low yield.

### Group `expert_krbvkr` — KRBvKR (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krbkr_defense`.

#### `krbkr_defense` — Rook and bishop vs rook
- Band Expert · `KRBvKR` · 5 pieces
- Thematic: black king and rook protect each other on the edge (long-side setups);
  black king in a corner or next to the bishop's blind square. Mostly draw sets with
  ≥ 20-move defences; win sets when the black king is cut off in the middle.
- Roles: defend → `HOLD 40`; attack → `CONVERT KRvK`.
- Other bands: none.

### Group `expert_krnvkr` — KRNvKR (5 pieces, 1 theme)

Themes (mixed in one drill; the user is not told which theme a position is): `krnkr_defense`.

#### `krnkr_defense` — Rook and knight vs rook
- Band Expert · `KRNvKR` · 5 pieces
- Thematic: as `krbkr_defense`; knight forks for both sides.
- Roles: defend → `HOLD 40`; attack → `CONVERT KRvK`.
- Other bands: none.

---

## (a) Out of scope (needs 6+ pieces)

Items from the book list that exceed the 5-piece limit, with the band the book puts them in:

- **KRPPvKR, rook and two connected pawns vs rook** (Class B): 6 pieces.
- **KRPPvKRP, rook and two vs rook and one, with connected passed pawns** (Expert): 7.
- **Rook and three vs rook and two; rook and four vs rook and three** (Expert): 9 and 11.
- **Queen and pawn vs rook and two pawns, QP vs RPP blockades** (Expert): 7.
- **The principle of two weaknesses** (Master in the book; the Master band is dropped from
  this catalog): needs several pawns.
- **Tactical bombs and other ideas for entering the square** (cut on your instruction).
- **Lucena or Philidor with a second pawn; pawn breakthroughs (3 v 3 and larger);
  protected passed pawn with extra pawns; multi-pawn corresponding squares; the real fox
  in the henhouse**: ≥ 6 pieces.
- **Queen vs two minor pieces, rook vs two minors, bishop vs knight with several
  pawns**: ≥ 6 pieces.
- **Two knights alone** (KNNvK): no forced mate exists.

## (b) Groups and materials

| Group | Band | Material | Pieces | Themes |
|---|---|---|---|---|
| `unrated_kqvk` | Unrated | `KQvK` | 3 | 2: `kqk_mate`, `kqk_stalemate_traps` |
| `unrated_krvk` | Unrated | `KRvK` | 3 | 2: `krk_mate`, `krk_stalemate_traps` |
| `unrated_kqqvk` | Unrated | `KQQvK` | 4 | 1: `kqqk_mate` |
| `unrated_kqrvk` | Unrated | `KQRvK` | 4 | 1: `kqrk_mate` |
| `unrated_krrvk` | Unrated | `KRRvK` | 4 | 1: `krrk_ladder_mate` |
| `e_kpvk` | E | `KPvK` | 3 | 4: `kpk_simple_opposition`, `kpk_rook_pawn_corner`, `kpk_square_rule`, `kpk_escort_promotion` |
| `d_kpvk` | D | `KPvK` | 3 | 5: `kpk_distant_opposition`, `kpk_diagonal_opposition`, `kpk_magic_rectangle`, `kpk_kings_in_front`, `kpk_kings_in_front_rook_pawn` |
| `d_krvkp` | D | `KRvKP` | 4 | 2: `krkp_rook_wins_pawn`, `krkp_defending_king_near` |
| `c_kpvk` | C | `KPvK` | 3 | 1: `kpk_opposition_is_wrong` |
| `c_kpvkp` | C | `KPvKP` | 4 | 2: `kpkp_trebuchet`, `kpkp_pawn_race` |
| `c_kppvk` | C | `KPPvK` | 4 | 2: `kppk_doubled_pawns`, `kppk_connected_pawns` |
| `c_kppvkp` | C | `KPPvKP` | 5 | 2: `kppkp_outside_passed_pawn`, `kppkp_fox_in_henhouse` |
| `c_krpvkb` | C | `KRPvKB` | 5 | 1: `krpkb_wrong_bishop` |
| `c_krpvkr` | C | `KRPvKR` | 5 | 2: `krpkr_lucena`, `krpkr_philidor` |
| `c_kqvkp` | C | `KQvKP` | 4 | 3: `kqkp_central_pawn_win`, `kqkp_bishop_pawn_draw`, `kqkp_rook_pawn_draw` |
| `c_kpvkb` | C | `KPvKB` | 4 | 1: `kpkb_bishop_stops_pawn` |
| `c_kpvkn` | C | `KPvKN` | 4 | 1: `kpkn_knight_stops_pawn` |
| `b_kpvk` | B | `KPvK` | 3 | 2: `kpk_triangulation`, `kpk_outflanking` |
| `b_kppvk` | B | `KPPvK` | 4 | 2: `kppk_triangulation`, `kppk_outflanking` |
| `b_kbbvk` | B | `KBBvK` | 4 | 1: `kbbk_mate` |
| `b_kbnvk` | B | `KBNvK` | 4 | 1: `kbnk_mate` |
| `b_kqvkr` | B | `KQvKR` | 4 | 1: `kqkr_win_technique` |
| `b_kppvkp` | B | `KPPvKP` | 5 | 1: `kppkp_create_passed_pawn` |
| `b_kbpvkb` | B | `KBPvKB` | 5 | 1: `kbpkb_opposite_bishops` |
| `b_knpvk` | B | `KNPvK` | 4 | 1: `knpk_rook_pawn` |
| `a_kpvkp` | A | `KPvKP` | 4 | 4: `kpkp_blocked_zugzwang`, `kpkp_corresponding_squares`, `kpkp_triangulation`, `kpkp_outflanking` |
| `a_krpvkr` | A | `KRPvKR` | 5 | 3: `krpkr_lucena_rook_pawn`, `krpkr_rook_blocks_seventh_pawn`, `krpkr_pawn_fourth_fifth` |
| `a_krpvk` | A | `KRPvK` | 4 | 1: `krpk_rook_blocks_seventh_pawn` |
| `a_kbpvkp` | A | `KBPvKP` | 5 | 1: `kbpkp_bishop_up_fortress` |
| `a_kqvkp` | A | `KQvKP` | 4 | 2: `kqkp_bishop_pawn_win`, `kqkp_rook_pawn_win` |
| `a_kqvkr` | A | `KQvKR` | 4 | 1: `kqkr_fortress_draw` |
| `a_krvkb` | A | `KRvKB` | 4 | 1: `krkb_defense` |
| `a_krvkn` | A | `KRvKN` | 4 | 1: `krkn_defense` |
| `a_kbpvkb` | A | `KBPvKB` | 5 | 1: `kbpkb_same_color` |
| `a_knpvkn` | A | `KNPvKN` | 5 | 1: `knpkn_knight_endings` |
| `a_kbpvkn` | A | `KBPvKN` | 5 | 1: `kbpkn_bishop_vs_knight` |
| `expert_krpvkr` | Expert | `KRPvKR` | 5 | 3: `krpkr_philidor_vs_lucena`, `krpkr_vancura`, `krpkr_bishop_pawn_exception` |
| `expert_kbppvk` | Expert | `KBPPvK` | 5 | 1: `kbppk_centurini` |
| `expert_kqvkrp` | Expert | `KQvKRP` | 5 | 1: `kqkrp_blockade` |
| `expert_kqpvkq` | Expert | `KQPvKQ` | 5 | 1: `kqpkq_checks_and_escapes` |
| `expert_kpvkp` | Expert | `KPvKP` | 4 | 1: `kpkp_reti_manoeuvre` |
| `expert_kppvkp` | Expert | `KPPvKP` | 5 | 2: `kppkp_triangulation`, `kppkp_outflanking` |
| `expert_krbvkr` | Expert | `KRBvKR` | 5 | 1: `krbkr_defense` |
| `expert_krnvkr` | Expert | `KRNvKR` | 5 | 1: `krnkr_defense` |

Total: 44 groups (drills), 71 themes, 31 distinct materials.

The tables to bundle are the closure of these materials under captures and promotions
(SPEC §12.1 item 1); the pruning step will compute the exact set. Promotions pull in many
extra tables (every pawn entry reaches the queen, rook, bishop and knight versions).

## (c) Placement log

Moves made because of the book list (**list**), your later answers (**answer**), or
reasoned from the list (**reasoned**), relative to the first draft:

| Entry | From | To | Basis |
|---|---|---|---|
| `krrk_ladder_mate` | E | Unrated | list: KRRvK in Unrated |
| `kqqk_mate`, `kqrk_mate` | – | Unrated | list: KQQvK, KQRvK (new) |
| `kpk_square_rule` | Unrated | E | list: E has the pawn racing the king; Unrated is mates only |
| `kpk_escort_promotion` | Unrated | E | reasoned: Unrated is mates only; basic K+P technique |
| `kpk_simple_opposition` | E | E | list: "while attacking"; defend side dropped |
| `kpk_key_squares` | E | removed | reasoned: folded into D `kpk_kings_in_front` |
| `kpk_diagonal_opposition` | – | D | list (new) |
| `kpk_kings_in_front`, `..._rook_pawn` | – | D | list (new) |
| `krkp_*` (3 entries) | D, C, B | D (2 entries) | list: KRvKP only in D; 6th/7th merged |
| `kpk_outflanking`, `kpk_triangulation` | D | B | list |
| `kppk_triangulation`, `kppk_outflanking` | – | B | answer: attach wherever possible (KPPvK) |
| `kpkp_triangulation`, `kpkp_outflanking` | – | A | answer (KPvKP; list puts KPvKP in A) |
| `kppkp_triangulation`, `kppkp_outflanking` | – | Expert | answer (KPPvKP; reasoned band, [?]) |
| `kppk_connected_pawns` | D | C | reasoned: first KPPvK in the list is C |
| `kppk_doubled_pawns` | C | C | list: non-rook files only |
| `kpk_opposition_is_wrong` | – | C | list (new) |
| `kpk_entering_the_square` | – | removed | answer: skipped |
| `kppk_tactical_bombs` | – | removed | answer: skipped |
| `kbpk_wrong_bishop` | D | removed | answer: the material is KRPvKB, so replaced by `krpkb_wrong_bishop` (C) |
| `kqkp_central_pawn_win` | E | C | list: KQvKP in C |
| `kqkp_bishop_pawn_draw`, `kqkp_rook_pawn_draw` | D | C | list |
| `kqkp_king_close_win` | C | A (split in two) | list: ways to win in KQvKRP / KQvKBP in A |
| `kpkp_pawn_race` | E | C | reasoned: KPvKP first appears at C |
| `kpkp_blocked_zugzwang` | B | A | reasoned: list's KPvKP is in A |
| `kbbk_mate` | E | B | list |
| `kbnk_mate` | C | B | reasoned: harder than KBBvK |
| `krpkr_pawn_fourth_fifth` | – (short-side folded in) | A | list |
| `krpkr_lucena_rook_pawn` | – | A | list (new) |
| `krpk_rook_blocks_seventh_pawn`, `krpkr_rook_blocks_seventh_pawn` | – | A | answer: KRPvK with more pieces potentially |
| `krpkr_vancura` | B | Expert | answer: include Vancura in Expert |
| `kbpkp_bishop_up_fortress` | – | A | list (interpretation) |
| `krpkr_philidor_vs_lucena` | – | Expert | list (new) |
| `kbppk_centurini` | – | Expert | list + answer: Centurini position |
| `kqkrp_blockade` | Master | Expert | list + answer: QvRP is KQvKRP |
| Master band (`kppkp_two_weaknesses`, `knnkp_troitsky`, `kbbkn_two_bishops_vs_knight`, `kqpkq_rook_pawn_fortress`) | Master | removed | answer: remove Master, end with Expert |

## (d) Not covered by the book list

These keep my earlier guess; none is contradicted by the list, but none is supported by
it either. Candidates to cut or move after you check the book:

- **C**: `kppkp_fox_in_henhouse` (weak 5-piece shadow), `kpkb_bishop_stops_pawn`,
  `kpkn_knight_stops_pawn`, `krpkr_philidor`.
- **B**: `kqkr_win_technique`, `kppkp_create_passed_pawn`, `kbpkb_opposite_bishops`,
  `knpk_rook_pawn`, `kbnk_mate`.
- **A**: `kqkr_fortress_draw`, `krkb_defense`, `krkn_defense`, `kbpkb_same_color`,
  `knpkn_knight_endings`, `kbpkn_bishop_vs_knight`, and the KPvKP triangulation/outflanking
  entries.
- **Expert**: `krpkr_bishop_pawn_exception`, `kqpkq_checks_and_escapes`,
  `kpkp_reti_manoeuvre`, `krbkr_defense`, `krnkr_defense`, and the KPPvKP
  triangulation/outflanking entries (likely low yield).

## (e) Open questions

1. `krpkb_wrong_bishop`: is the pawn any pawn, or a rook pawn? And is the user the
   attacker (win set) or the defender (draw set), or both?
2. `kbppk_centurini`: tell me one defining feature of the Centurini position and I will
   replace my guessed geometry.
3. `krpk_rook_blocks_seventh_pawn`: is a win/draw split right, or is the point always a
   win by the right unblocking move?

## (f) Encoding notes (`scripts/endgames/templates.json`)

One template per group, one theme per entry above. Geometry is written with the predicate
vocabulary of SPEC §12.9; "signature" lines became tablebase signatures. Where the tablebases
disagreed with a catalog statement, the encoding follows the tablebases.

**Not encoded or dropped** (no predicate makes them thematic, so they were not forced):

- `kpk_magic_rectangle`: the geometry is unspecified `[?]`.
- `kpk_outflanking`, `kppk_outflanking`: the only KPvK / KPPvK positions where every straight
  king step along the shared rank loses the win have both kings on the pawn's rank, which is
  not outflanking. The KPvKP and KPPvKP versions do work and are encoded.
- `krpkr_philidor_vs_lucena`: encoded as the mixed Philidor/Lucena region (pawn on the 5th-7th
  rank, kings in front); the *matched pairs* (a won and a drawn position differing by one
  placement) are not generated.
- `kbppk_centurini`: the geometry is still the guess in this catalog (bishop on the wrong
  colour for both pawns, black king near a pawn); unverified.

**Signatures that do not hold in the tablebases:**

- "result flips with the side to move" is false for triangulation (White wins with either
  side to move). Replaced by `triangulation`: a king triangle of three result-preserving king
  moves that returns to the position with Black to move. `kpkp_triangulation` and the
  two-pawn versions use the same signature.
- Distant opposition (`kpk_distant_opposition`) in KPvK: the result flips with the side to
  move and only king moves win in about ten placements in the whole space (the strict
  signature is kept, so the attack side has 5 positions and the defend side 13).
- Lucena: "at most 3 winning first moves" is false even for the textbook position (12 of 14
  rook moves keep the win under the 50-move rule); dropped. The optimal length to promotion
  is 5-9 moves for the black-rook-behind positions kept (minimum 5), not the 15-40 plies of
  the draft.
- `kqkp_bishop_pawn_win`: the goal (win the pawn) is complete after 1-6 moves, not DTZ 20-30
  plies; minimum 3 moves.

**Changed constraints:**

- `kppkp_fox_in_henhouse`: the white king is two steps from the black pawn (adjacent would
  be an immediate capture, a trivial position).
- `kpk_simple_opposition`: the kings are one king step from direct opposition (two squares
  between them), and every winning move takes the opposition (no pawn tempo move wins).
- `kpkp_reti_manoeuvre`: both kings outside the other pawn's square, and every saving move is a
  diagonal king step.
- `krbkr_defense`, `krnkr_defense` attack goals: `CONVERT KRBvK` / `KRNvK` (win the rook), since
  `KRvK` would need the bishop to disappear too.
- `kpk_kings_in_front_rook_pawn`: the black king may stand two files from the pawn, so that win
  sets exist at all (about 3% of the positions the constraints allow).
- `kppkp_outside_passed_pawn`: the white king within three squares of the black pawn.

**Not enforced** (a theme cannot express a fraction of its positions): the "one third on an
edge / one step in / central" mixes, "at least half contain a stalemating move"
(`kqqk_mate` requires one in every position), the mixed immediate-fork and long-defended-rook
positions of `kqkr_win_technique`, and the wrong-corner mix of `kbnk_mate`. Selection spreads
king placements and optimal lengths instead (SPEC §12.9).
