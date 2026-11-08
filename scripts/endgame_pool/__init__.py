"""Build-time pipeline of the rated-endgames pool (SPEC §12.7, DESIGN §4.4).

Driven by `scripts/build_endgame_pool.py`: mine (`mine`, `pgn`, `inputs`), screen + label +
rate (`engine_phase`, `label`, `rate`, `maia_client` with `maia_worker` running under Maia-3's
own Python), the committed intermediate (`candidates`), selection + writing (`selection`,
`offsets`). `sim` plays the attempt rules for `scripts/fit_endgame_offsets.py`. None of it ships.
"""
