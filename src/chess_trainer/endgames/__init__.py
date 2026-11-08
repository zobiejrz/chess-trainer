"""Rated endgames, Qt-free. See SPEC.md §12; docs/endgames/DESIGN.md.

Import the submodules directly: `pool` (the bundled position pool), `judge`, `opponent`,
`attempt` and `turn` (one attempt and its engine work), `rating` (Glicko-2), `picker` (selection)
and `stats` (the statistics page's figures). The package itself imports nothing, so loading one
submodule does not load the others (§8 Startup).
"""
