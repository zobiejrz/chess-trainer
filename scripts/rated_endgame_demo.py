"""Play rated endgames in the terminal against the real engines, for development. See SPEC.md
§12.15; docs/endgames/DESIGN.md §9-§12.

    .venv/bin/python scripts/rated_endgame_demo.py                     # Normal, from rating 1000
    .venv/bin/python scripts/rated_endgame_demo.py --mode practice --rating 1600
    .venv/bin/python scripts/rated_endgame_demo.py --auto --count 5    # Stockfish plays for you
    .venv/bin/python scripts/rated_endgame_demo.py --maia ~/maia3/.venv/bin/maia3-uci

Engines, tables and the threshold come from the app's settings (`CHESS_TRAINER_DATA_ROOT`
honoured) unless given as flags. Positions come from the small test pool unless --pool names
another. Attempts and the rating are kept in memory: nothing is written to the app's data.

At the prompt: a move (SAN or UCI), `hint`, `back` (take back, after a failure), `next`,
`retry`, `board`, `quit`.
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
import random
import sys
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.clock import SystemClock
from chess_trainer.endgames import rating as glicko
from chess_trainer.endgames.attempt import Attempt, Phase, Serving
from chess_trainer.endgames.picker import (
    History,
    draw_seed,
    pick,
    practice_rating,
    target_rating,
)
from chess_trainer.endgames.pool import Pool, Target, read_pool
from chess_trainer.endgames.turn import SessionEngines, TurnRequest, TurnResult
from chess_trainer.engines import EngineProblem
from chess_trainer.engines.maia import MAIA_EXECUTABLE, MaiaProcessLauncher
from chess_trainer.engines.status import count_tables, find_executable, syzygy_folder
from chess_trainer.engines.stockfish import STOCKFISH_EXECUTABLE, JudgeConfig, start_judge
from chess_trainer.settings import AppPaths, Settings
from chess_trainer.settings.model import load_settings
from chess_trainer.settings.paths import data_root
from chess_trainer.storage.endgame_attempts import EndgameAttempt, Mode, Outcome
from chess_trainer.tablebase import TablebaseService

ROOT = Path(__file__).resolve().parent.parent
SMALL_POOL = ROOT / "tests" / "data" / "endgame_pool" / "small.wpend"
MODES = {m.value: m for m in (Mode.NORMAL, Mode.HARD, Mode.HARDER, Mode.PRACTICE)}


def _now_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class Session:
    """A demo session: picks, plays and rates attempts in memory."""

    def __init__(
        self, pool: Pool, engines: SessionEngines, args: argparse.Namespace, threshold: int
    ) -> None:
        self.pool = pool
        self.engines = engines
        self.mode: Mode = MODES[args.mode]
        self.practice = practice_rating(args.rating)
        self.auto: bool = args.auto
        self.threshold = threshold
        self.rng = random.Random(args.seed)
        self.rating = glicko.Rating(rating=float(args.rating))
        self.rows: list[EndgameAttempt] = []
        self.origin = uuid.uuid4()
        self.clock = SystemClock()
        self.next_seed: int | None = None

    # --- serving ---------------------------------------------------------------------------

    def serve(self) -> Serving:
        user_rating = self.practice if self.mode is Mode.PRACTICE else self.rating.serving
        target = (
            user_rating if self.mode is Mode.PRACTICE else target_rating(self.mode, user_rating)
        )
        today = self.clock.now().local_day()
        found = pick(
            self.pool, History.of(self.rows), target, self.rng, today=today, seed=self.next_seed
        )
        assert found is not None, "empty pool"
        self.next_seed = None
        return Serving.from_pool(
            self.pool,
            found.index,
            orientation=found.orientation,
            seed=found.seed,
            mode=self.mode,
            user_rating=user_rating,
            threshold=self.threshold,
        )

    # --- one attempt -------------------------------------------------------------------------

    def play(self, serving: Serving) -> str:
        """Play one attempt; returns "next", "retry" or "quit"."""
        problem = self.engines.begin(serving.seed, serving.user_rating)
        if problem is not None:
            raise SystemExit(f"Maia: {problem.kind}: {problem.detail}")
        attempt = Attempt(serving, _now_ms)
        colour = "White" if serving.user_color == chesscore.WHITE else "Black"
        task = "win" if serving.target is Target.WIN else "hold the draw"
        played_at = f"position {serving.position_rating}, you play {serving.user_rating}"
        print(f"\n=== {serving.mode.value}: {colour} to {task} ({played_at}) ===")
        self.run(attempt, attempt.start())
        while True:
            self.show(attempt)
            self.keep(attempt)
            command = self.ask(attempt)
            if command in ("next", "retry", "quit"):
                if command == "next" and not attempt.next():
                    print("Next is offered after completion (or the decision).")
                    continue
                if command != "next":
                    attempt.leave()
                self.keep(attempt)
                return command
            if command == "hint":
                print(f"hint: {_san(attempt, attempt.hint())}")
            elif command == "back":
                print(
                    "taken back" if attempt.take_back() else "no take-back (only after a failure)"
                )
            elif command == "board":
                continue
            else:
                self.move(attempt, command)

    def ask(self, attempt: Attempt) -> str:
        if self.auto:
            if attempt.can_next or attempt.phase is Phase.GAME_OVER:
                return "next"
            check = attempt.check
            best = None if check is None else check.best
            return "next" if best is None else best.uci()
        try:
            return input("> ").strip()
        except EOFError:
            return "quit"

    def move(self, attempt: Attempt, text: str) -> None:
        board = attempt.board
        try:
            move = board.parse_san(text)
        except ValueError:
            try:
                move = chesscore.Move.from_uci(text)
            except ValueError:
                print("not a move or command")
                return
        if attempt.phase is not Phase.USER_TO_MOVE or not board.is_legal(move):
            print("not playable now")
            return
        print(f"you: {board.san(move)}")
        request = attempt.play(move)
        if request is not None:
            self.run(attempt, request)

    def run(self, attempt: Attempt, request: TurnRequest) -> None:
        started = time.perf_counter()
        found = self.engines.turn(request)
        if isinstance(found, EngineProblem):
            attempt.abandon()
            raise SystemExit(f"engine failure: {found.kind}: {found.detail}")
        if not request.start:
            assert found.after_move is not None
            print(f"  judge: {_score(found.after_move.score)}", end="")
        board = request.board
        attempt.apply(found)
        _print_reply(board, found, time.perf_counter() - started)
        if attempt.decision is not None:
            self.next_seed = draw_seed(self.rng)
            self.engines.prepare(self.next_seed)  # the warm spare (DESIGN §5.1)

    def show(self, attempt: Attempt) -> None:
        board = attempt.board
        print(board.unicode(invert_color=False, borders=False, orientation=attempt.user_color))
        chance = "—" if attempt.chance is None else f"{attempt.chance / 10:.1f}%"
        line = [f"chance {chance} (threshold {attempt.serving.threshold}%)"]
        if attempt.target is Target.DRAW:
            line.append(f"held {attempt.held} of 10")
        if attempt.stall_warning:
            line.append(f"no progress for {attempt.moves_without_progress} moves")
        if attempt.last_move_mistake:
            line.append("MISTAKE")
        if attempt.completed is not None and attempt.decision is None:
            line.append(f"complete ({attempt.completed.value}): next, or play on")
        if attempt.decision is not None:
            line.append(f"{attempt.decision.outcome.value} ({attempt.decision.reason.value})")
        if attempt.game_end is not None:
            line.append(f"game over: {attempt.game_end.ending.value}")
        print(" · ".join(line))

    def keep(self, attempt: Attempt) -> None:
        """Keep a decided attempt's row in memory and update the rating as the app would."""
        result = attempt.record()
        if result is None:
            return
        now = self.clock.now()
        seq = len(self.rows) + 1
        columns = {f.name: getattr(result, f.name) for f in dataclasses.fields(result)}
        self.rows.append(
            EndgameAttempt(
                origin=self.origin,
                origin_seq=seq,
                ord=seq,
                ts_ms=now.ts_ms,
                utc_offset_s=now.utc_offset_s,
                rated=result.rated,
                **columns,
            )
        )
        success = result.outcome is Outcome.SUCCESS
        if not result.rated:
            print(f"recorded: {result.outcome.value} (unrated)")
            return
        before = self.rating.shown
        self.rating = glicko.update(self.rating, result.position_rating, success, days_idle=0)
        mark = "?" if self.rating.provisional else ""
        change = self.rating.shown - before
        print(f"recorded: {result.outcome.value} · {self.rating.shown}{mark} ({change:+d})")


def _score(score: int) -> str:
    if abs(score) >= 90_000:
        return f"{'+' if score > 0 else '-'}M"
    return f"{score / 100:+.2f}"


def _san(attempt: Attempt, move: chesscore.Move | None) -> str:
    return "none" if move is None else attempt.board.san(move)


def _print_reply(board: chesscore.Board, found: TurnResult, seconds: float) -> None:
    reply = found.reply
    if reply is None:
        print(f"  ({found.judge_calls} checks, {seconds:.2f} s)")
        return
    chance = "—" if reply.chance is None else f"{reply.chance / 10:.1f}%"
    print(
        f"  opponent: {board.san(reply.move)} ({reply.source.value}, {reply.vetoes} vetoes,"
        f" chance {chance}; {found.judge_calls} checks, {seconds:.2f} s)"
    )


def _engines(args: argparse.Namespace, settings: Settings, paths: AppPaths) -> SessionEngines:
    stockfish = find_executable(args.stockfish or settings.stockfish_path, STOCKFISH_EXECUTABLE)
    maia = find_executable(args.maia or settings.maia_path, MAIA_EXECUTABLE)
    for name, found in (("Stockfish", stockfish), ("Maia-3", maia)):
        if isinstance(found, EngineProblem):
            raise SystemExit(f"{name}: {found.kind}: {found.detail}")
    assert isinstance(stockfish, Path) and isinstance(maia, Path)
    folder = args.syzygy or syzygy_folder(settings.syzygy_path, paths.tablebases_dir)
    tables = folder if count_tables(folder).tables else None
    config = JudgeConfig(
        settings.judge_threads, settings.judge_hash_mb, settings.judge_nodes, tables
    )
    judge = start_judge(str(stockfish), config)
    if isinstance(judge, EngineProblem):
        raise SystemExit(f"Stockfish: {judge.kind}: {judge.detail}")
    print(f"judge: {judge.name}, {config.nodes:,} nodes, tables: {tables or 'none'}")
    launcher = MaiaProcessLauncher(str(maia), judge_threads=config.threads)
    service = TablebaseService(tables) if tables is not None else None
    return SessionEngines(judge, launcher, service)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join((__doc__ or "").splitlines()[2:]),
    )
    parser.add_argument("--pool", type=Path, default=SMALL_POOL)
    parser.add_argument("--mode", choices=sorted(MODES), default="normal")
    parser.add_argument("--rating", type=int, default=1000, help="start / practice rating")
    parser.add_argument("--threshold", type=int, help="percent (default: the settings')")
    parser.add_argument("--count", type=int, default=0, help="stop after N attempts (0: never)")
    parser.add_argument("--auto", action="store_true", help="play the judge's best moves")
    parser.add_argument("--seed", type=int, help="seed of the selection and opponent seeds")
    parser.add_argument("--stockfish", help="Stockfish executable (default: settings, PATH)")
    parser.add_argument("--maia", help="maia3-uci executable (default: settings, PATH)")
    parser.add_argument("--syzygy", type=Path, help="Syzygy folder (default: settings)")
    args = parser.parse_args(argv)
    logging.getLogger("chess_trainer.chesscore.engine").setLevel(logging.ERROR)  # engine chatter
    root = data_root(os.environ)
    paths = AppPaths.under(root) if root is not None else AppPaths.default()
    settings = load_settings(paths.settings_file)
    pool = read_pool(args.pool)
    engines = _engines(args, settings, paths)
    session = Session(pool, engines, args, args.threshold or settings.endgame_threshold)
    try:
        played = 0
        serving = session.serve()
        while True:
            command = session.play(serving)
            played += 1
            if command == "quit" or (args.count and played >= args.count):
                break
            serving = serving.retry(session.threshold) if command == "retry" else session.serve()
    except KeyboardInterrupt:
        print()
    finally:
        engines.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
