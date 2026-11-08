"""Build the rated-endgames position pool. See SPEC.md §12.7 and docs/endgames/DESIGN.md §4.4.

Steps (all by default, or one with --step):

  mine     stream the pinned Lichess months of inputs.json (or read them from --inputs DIR),
           verify their SHA-256, keep the entry points: data/endgame_pool/<profile>/mined/
  engines  Maia screen, Stockfish labels, Maia r50 search, in sampling-key order until every
           band holds 2 x quota candidates: writes the committed candidates.jsonl.zst.
           Checkpoints after each of the 256 shards in data/endgame_pool/<profile>/engines/;
           rerunning the step resumes there (remove that folder to start over)
  select   apply offsets.json, the drops and the quotas; write the pool and print a report

--check redoes `select` from the committed candidates and offsets and compares the payload
with the committed pool: no engines, no game files (tests/test_content_sync.py runs it).

Profiles: `main` = scripts/endgame_pool/ -> src/chess_trainer/resources/endgames/pool.wpend
(the full build, WP 3b: days of CPU); `small` = tests/data/endgame_pool/ -> small.wpend (the
test pool of WP 3/4's tests: a 4 MiB prefix of one month, minutes).

Engines (the `engines` step only; never the app's own settings):

  Stockfish  --stockfish PATH (default `stockfish` on PATH), 1 thread per job, 50,000 nodes,
             Syzygy from --syzygy DIR (default data/syzygy, scripts/fetch_tablebases.py).
  Maia-3     runs IN-PROCESS in its own Python environment (torch, maia3), never this
             project's .venv: scripts/endgame_pool/maia_worker.py is started with that Python.
             --maia-python PATH, else $MAIA3_PYTHON, else ~/.local/share/maia3-spike/venv if
             present. Its Hugging Face cache: $HF_HOME, else ~/.local/share/maia3-spike/hf if
             present. The checkpoint must be the pinned 5M one (revision b6559de2..., SHA-256
             ba14208b...); the worker never downloads. Set it up once:

               git clone https://github.com/CSSLab/maia3.git
               python3 -m venv maia3-venv
               maia3-venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch
               maia3-venv/bin/pip install ./maia3
               maia3-venv/bin/maia3-cache --model 5m \\
                   --revision b6559de2398d7140b985f28fd2c19fb5e47ddabe
               export MAIA3_PYTHON=$PWD/maia3-venv/bin/python

             (Linux needs the CPU index URL: the default torch wheel is a multi-GB CUDA build.)
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from endgame_pool.candidates import CandidatesError, read_candidates, write_candidates
from endgame_pool.common import DEV_SYZYGY, PROFILES, Profile
from endgame_pool.engine_phase import run_engines
from endgame_pool.inputs import InputError, load_inputs
from endgame_pool.label import StockfishPool
from endgame_pool.maia_client import MaiaError, MaiaWorker, default_python
from endgame_pool.mine import mine_month, read_done
from endgame_pool.offsets import OffsetsError, load_offsets
from endgame_pool.selection import build_payload, check_pool, report, write_pool

STEPS = ("mine", "engines", "select")


def _jobs() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        epilog="\n".join((__doc__ or "").splitlines()[2:]),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--profile", choices=sorted(PROFILES), default="main")
    parser.add_argument("--step", choices=(*STEPS, "all"), default="all")
    parser.add_argument("--check", action="store_true", help="verify the committed pool only")
    parser.add_argument("--inputs", type=Path, help="folder holding the month files (else stream)")
    parser.add_argument("--jobs", type=int, default=_jobs(), help="mining / Stockfish processes")
    parser.add_argument("--stockfish", default="stockfish", help="Stockfish executable")
    parser.add_argument("--syzygy", type=Path, default=DEV_SYZYGY, help="Syzygy tables folder")
    parser.add_argument("--maia-python", type=Path, help="Python of the Maia-3 environment")
    parser.add_argument("--maia-threads", type=int, default=0, help="torch threads (0: torch's)")
    return parser


def _mine(profile: Profile, inputs_dir: Path | None, jobs: int) -> None:
    for month in load_inputs(profile.inputs_file):
        mine_month(month, profile.work_dir, inputs_dir, jobs)


def _engines(profile: Profile, args: argparse.Namespace) -> dict[str, float]:
    months = load_inputs(profile.inputs_file)
    missing = [m.month for m in months if read_done(profile.work_dir, m) is None]
    if missing:
        raise InputError(f"not mined yet: {', '.join(missing)} (run --step mine)")
    offsets = load_offsets(profile.offsets_file)
    python = args.maia_python or default_python()
    if python is None:
        raise MaiaError("no Maia-3 Python: pass --maia-python or set MAIA3_PYTHON (see --help)")
    maia = MaiaWorker(python, args.maia_threads)
    print(f"Maia: {maia.info['checkpoint']} (maia3 {maia.info['maia3']})")
    stockfish = StockfishPool(args.stockfish, args.syzygy, args.jobs)
    print(f"Stockfish: {stockfish.name}, {args.jobs} jobs, Syzygy {stockfish.syzygy or 'none'}")
    try:
        run = run_engines(
            profile,
            months,
            offsets,
            maia,
            maia.info,
            stockfish,
            stockfish.name,
            checkpoint_dir=profile.work_dir / "engines",
        )
    finally:
        stockfish.close()
        maia.close()
    write_candidates(profile.candidates_file, run.header, run.candidates)
    print(f"wrote {profile.candidates_file}: {len(run.candidates):,} candidates")
    return run.seconds


def _select(profile: Profile, check: bool, seconds: dict[str, float]) -> int:
    header, rows = read_candidates(profile.candidates_file)
    offsets = load_offsets(profile.offsets_file)
    start = time.perf_counter()
    payload, selection = build_payload(header, rows, offsets, profile.quota)
    if check:
        if problem := check_pool(profile, payload):
            print(f"error: {problem}", file=sys.stderr)
            return 1
        print(f"{profile.pool_file.name} is up to date: {len(selection.positions):,} positions")
        return 0
    write_pool(profile, payload)
    seconds = {**seconds, "select": time.perf_counter() - start}
    print(f"wrote {profile.pool_file}: {len(selection.positions):,} positions\n")
    print(report(selection, header, seconds))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    profile = PROFILES[args.profile]
    try:
        if args.check:
            return _select(profile, True, {})
        steps = STEPS if args.step == "all" else (args.step,)
        seconds: dict[str, float] = {}
        if "mine" in steps:
            start = time.perf_counter()
            _mine(profile, args.inputs, args.jobs)
            seconds["mine"] = time.perf_counter() - start
        if "engines" in steps:
            seconds.update({f"engines.{k}": v for k, v in _engines(profile, args).items()})
        if "select" in steps:
            return _select(profile, False, seconds)
        return 0
    except (InputError, OffsetsError, CandidatesError, MaiaError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
