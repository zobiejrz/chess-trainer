"""Select the tablebases the endgame trainer needs and write their manifest. See SPEC.md §12.10.

    .venv/bin/python scripts/select_tablebases.py            # manifest, staged copy, verification
    .venv/bin/python scripts/select_tablebases.py --check    # is the committed manifest current?
    .venv/bin/python scripts/select_tablebases.py --verify   # only the empirical verification

The set is the closure, under captures and promotions, of the materials of the positions in
`resources/endgames/*.wpend` (the files themselves are read, not the templates). The app does not
bundle the tables (about 950 MB): it bundles `resources/tablebases/manifest.json` (file, size,
SHA-256) and the user downloads the files once. The files come from the dev cache
(`scripts/fetch_tablebases.py`) and are linked into a staging directory, `data/syzygy-pruned/`,
which the verification uses: the service sees only the selected tables there. A gap exits
non-zero, and the fix is in the closure, never a table added by hand. `--check` needs no dev
cache: it compares the manifest with the selection and the committed `scripts/tablebases.sha256`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.syzygy

from chess_puzzle_trainer.endgames import read_file
from chess_puzzle_trainer.tablebase import TablebaseService, Unsupported
from fetch_tablebases import FetchError, parse_manifest

ROOT = Path(__file__).resolve().parent.parent
RESOURCES = ROOT / "src" / "chess_puzzle_trainer" / "resources"
DEFAULT_ENDGAMES = RESOURCES / "endgames"
DEFAULT_OUTPUT = RESOURCES / "tablebases"
DEFAULT_STAGE = ROOT / "data" / "syzygy-pruned"
DEFAULT_DEV_CACHE = ROOT / "data" / "syzygy"
DEV_MANIFEST = Path(__file__).resolve().parent / "tablebases.sha256"

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
SUFFIXES = (".rtbw", ".rtbz")
PLAYOUTS = 50
MAX_PLIES = 300
PROMOTIONS = "QRBN"

__all__ = [
    "closure",
    "materials_of",
    "normalize",
    "serving",
    "table_files",
]


# --- materials -----------------------------------------------------------------------------


def normalize(white: str, black: str) -> str:
    """The canonical Syzygy table name: stronger side first, pieces in the order K Q R B N P."""
    return chess.syzygy.normalize_tablename(f"{white}v{black}")


def materials_of(endgames: Path) -> dict[str, set[str]]:
    """Canonical material of every stored position -> the endgame types holding it."""
    files = sorted(endgames.glob("*.wpend"))
    if not files:
        raise SystemExit(f"error: no .wpend files in {endgames}")
    found: dict[str, set[str]] = defaultdict(set)
    for path in files:
        loaded = read_file(path)
        for position in loaded.positions:
            found[chess.syzygy.normalize_tablename(chess.syzygy.calc_key(position.board))].add(
                loaded.template_id
            )
    return dict(found)


def _successors(name: str) -> set[str]:
    """Materials one capture, promotion or capture-promotion away (kings are never taken)."""
    white, black = name.split("v")
    out: set[str] = set()

    def without(side: str, piece: str) -> str:
        return side.replace(piece, "", 1)

    for mine, theirs, flip in ((white, black, False), (black, white, True)):
        captures = [without(theirs, p) for p in set(theirs) - {"K"}]
        for taken in captures:  # `mine` captures one of `theirs`
            out.add(normalize(*_ordered(mine, taken, flip)))
        if "P" in mine:
            for piece in PROMOTIONS:
                promoted = mine.replace("P", piece, 1)
                out.add(normalize(*_ordered(promoted, theirs, flip)))
                for taken in captures:  # capture-promotion
                    out.add(normalize(*_ordered(promoted, taken, flip)))
    return out


def _ordered(mine: str, theirs: str, flip: bool) -> tuple[str, str]:
    """(white, black) from the side that moves and its opponent."""
    return (theirs, mine) if flip else (mine, theirs)


def closure(materials: Iterable[str]) -> set[str]:
    """Every material reachable from `materials` by captures and promotions, themselves
    included, as canonical table names. `KvK` has no table and is left out."""
    seen: set[str] = set()
    open_list = [chess.syzygy.normalize_tablename(m) for m in materials]
    while open_list:
        name = open_list.pop()
        if name in seen or name == "KvK":
            continue
        seen.add(name)
        open_list.extend(_successors(name))
    return seen


def table_files(names: Iterable[str]) -> list[str]:
    return sorted(name + suffix for name in names for suffix in SUFFIXES)


def serving(types: dict[str, set[str]], tables: Iterable[str]) -> dict[str, list[str]]:
    """For each table, the endgame types whose positions can reach it."""
    reach = {material: closure([material]) for material in types}
    return {
        table: sorted({t for m, holders in types.items() if table in reach[m] for t in holders})
        for table in tables
    }


# --- files ---------------------------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def render_manifest(selection: Selection, sizes: dict[str, int], digests: dict[str, str]) -> str:
    entries = [{"file": n, "size": sizes[n], "sha256": digests[n]} for n in selection.files]
    return json.dumps({"schema_version": MANIFEST_VERSION, "tables": entries}, indent=2) + "\n"


def _dev_hashes(path: Path = DEV_MANIFEST) -> dict[str, str]:
    try:
        return parse_manifest(path.read_text(encoding="utf-8"))
    except (OSError, FetchError) as exc:
        raise SystemExit(f"error: cannot read the dev manifest {path}: {exc}") from None


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass(slots=True)
class Selection:
    types: dict[str, set[str]]
    tables: list[str]
    files: list[str]


def select(endgames: Path) -> Selection:
    types = materials_of(endgames)
    tables = sorted(closure(types), key=lambda n: (len(n), n))
    return Selection(types, tables, table_files(tables))


def _require_dev_files(selection: Selection, dev_cache: Path) -> None:
    missing = [f for f in selection.files if not (dev_cache / f).is_file()]
    if missing:
        raise SystemExit(f"error: not in the dev cache {dev_cache}: {', '.join(missing)}")


def build(selection: Selection, dev_cache: Path, output: Path) -> list[str]:
    """Write `manifest.json` into `output` from the dev cache's files and remove everything
    else there (stale tables from a time they were bundled). Returns what was done."""
    expected = _dev_hashes()
    _require_dev_files(selection, dev_cache)
    output.mkdir(parents=True, exist_ok=True)
    log = []
    for stale in sorted(p for p in output.iterdir() if p.name != MANIFEST_NAME):
        if stale.suffix.startswith(".rtb") or stale.suffix == ".part":
            stale.unlink()
            log.append(f"removed {stale.name}")
    sizes, digests = {}, {}
    for name in selection.files:
        digests[name] = sha256_of(dev_cache / name)
        if name in expected and expected[name] != digests[name]:
            raise SystemExit(f"error: {name} in the dev cache does not match the dev manifest")
        sizes[name] = (dev_cache / name).stat().st_size
    _write_atomic(
        output / MANIFEST_NAME, render_manifest(selection, sizes, digests).encode("utf-8")
    )
    log.append(f"wrote {MANIFEST_NAME}: {len(selection.files)} files")
    return log


def stage(selection: Selection, dev_cache: Path, directory: Path) -> None:
    """A directory with exactly the selected files (hard links where possible)."""
    _require_dev_files(selection, dev_cache)
    directory.mkdir(parents=True, exist_ok=True)
    wanted = set(selection.files)
    for other in directory.iterdir():
        if other.name not in wanted:
            other.unlink()
    for name in selection.files:
        target = directory / name
        if target.exists() and target.stat().st_size == (dev_cache / name).stat().st_size:
            continue
        target.unlink(missing_ok=True)
        try:
            os.link(dev_cache / name, target)
        except OSError:
            shutil.copyfile(dev_cache / name, target)


def check(selection: Selection, output: Path, dev_cache: Path | None = None) -> list[str]:
    """Why the committed manifest differs from what `build` would write. File sizes are only
    compared when a dev cache is at hand."""
    problems = []
    manifest_path = output / MANIFEST_NAME
    for stray in sorted(p.name for p in output.iterdir()) if output.is_dir() else []:
        if stray != MANIFEST_NAME:
            problems.append(f"{stray} must not be bundled: the tables are downloaded")
    if not manifest_path.is_file():
        return [*problems, f"{MANIFEST_NAME} is missing"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = {e["file"]: e for e in manifest["tables"]}
        if manifest["schema_version"] != MANIFEST_VERSION:
            problems.append(f"{MANIFEST_NAME}: unsupported version")
    except (ValueError, KeyError, TypeError) as exc:
        return [*problems, f"{MANIFEST_NAME} is malformed: {exc}"]
    wanted = set(selection.files)
    for name in sorted(set(entries) - wanted):
        problems.append(f"{MANIFEST_NAME} lists {name}, which is not needed")
    for name in sorted(wanted - set(entries)):
        problems.append(f"{MANIFEST_NAME} lacks {name}")
    if list(entries) != sorted(entries):
        problems.append(f"{MANIFEST_NAME} is not sorted by file name")
    dev = _dev_hashes()
    for name in sorted(wanted & set(entries)):
        if name not in dev:
            problems.append(f"{name} is not in the dev manifest, so it cannot be verified")
        elif dev[name] != entries[name]["sha256"]:
            problems.append(f"{name}: the manifest's sha256 differs from the dev manifest")
        cached = dev_cache / name if dev_cache is not None else None
        if (
            cached is not None
            and cached.is_file()
            and cached.stat().st_size != entries[name]["size"]
        ):
            problems.append(f"{name}: the manifest's size differs from the dev cache file")
    return problems


# --- empirical verification ----------------------------------------------------------------


@dataclass(slots=True)
class Findings:
    positions: int = 0
    children: int = 0
    playouts: int = 0
    plies: int = 0
    capped: int = 0
    gaps: list[str] = field(default_factory=list)
    touched: set[str] = field(default_factory=set)

    def merge(self, other: Findings) -> None:
        self.positions += other.positions
        self.children += other.children
        self.playouts += other.playouts
        self.plies += other.plies
        self.capped += other.capped
        self.gaps += other.gaps
        self.touched |= other.touched


_SERVICE: dict[str, TablebaseService] = {}


def _init_worker(directory: Path) -> None:
    _SERVICE["tb"] = TablebaseService(directory)


def _gap(findings: Findings, what: str, board: chess.Board, problem: Unsupported | bool) -> None:
    detail = f"{problem.reason.value} {problem.detail}" if isinstance(problem, Unsupported) else ""
    findings.gaps.append(f"{what}: {board.fen()} {detail}".strip())


def verify_position(
    tb: TablebaseService, label: str, board: chess.Board, playouts: int, findings: Findings
) -> None:
    findings.positions += 1
    if not tb.supports(board):
        _gap(findings, f"{label}: unsupported", board, tb.unsupported(board) or True)
        return
    evaluations = tb.classify_moves(board)
    if isinstance(evaluations, Unsupported):
        _gap(findings, f"{label}: classify_moves", board, evaluations)
        return
    for evaluation in evaluations:
        child = board.copy(stack=False)
        child.push(evaluation.move)
        findings.children += 1
        if not tb.supports(child):
            _gap(
                findings,
                f"{label}: child {evaluation.move} unsupported",
                child,
                tb.unsupported(child) or True,
            )
            continue
        if any(True for _ in child.generate_legal_moves()):
            result = tb.classify_moves(child)
            if isinstance(result, Unsupported):
                _gap(findings, f"{label}: classify_moves after {evaluation.move}", child, result)
    for number in range(playouts):
        rng = random.Random(f"{label}/{number}")
        play = board.copy(stack=False)
        plies = 0
        while not play.is_game_over() and plies < MAX_PLIES:
            if not tb.supports(play):
                _gap(
                    findings,
                    f"{label}: playout {number} ply {plies}",
                    play,
                    tb.unsupported(play) or True,
                )
                break
            if rng.random() < 0.5:
                chosen = tb.best_defense(play, rng)
                if isinstance(chosen, Unsupported):
                    _gap(findings, f"{label}: playout {number} best play", play, chosen)
                    break
                if chosen is None:
                    break
                move = chosen.move
            else:
                move = rng.choice(list(play.legal_moves))
            play.push(move)
            plies += 1
        findings.plies += plies
        findings.playouts += 1
        findings.capped += plies >= MAX_PLIES


def _verify_chunk(args: tuple[Path, int, int, int]) -> Findings:
    path, start, stop, playouts = args
    tb = _SERVICE["tb"]
    loaded = read_file(path)
    findings = Findings()
    for index in range(start, stop):
        board = loaded.positions[index].board.copy(stack=False)
        verify_position(tb, f"{loaded.template_id}#{index}", board, playouts, findings)
    for table_set in (getattr(tb._tablebase, "wdl", {}), getattr(tb._tablebase, "dtz", {})):
        findings.touched |= {str(k) for k in table_set}
    return findings


def verify(
    endgames: Path, output: Path, jobs: int = 1, playouts: int = PLAYOUTS, chunk: int = 10
) -> Findings:
    """Service on `output` only: every stored position supported and classifiable, every child
    too, and seeded playouts mixing best play and random moves to the end."""
    work = []
    for path in sorted(endgames.glob("*.wpend")):
        count = len(read_file(path).positions)
        work += [(path, i, min(i + chunk, count), playouts) for i in range(0, count, chunk)]
    total = Findings()
    if jobs <= 1:
        _init_worker(output)
        results: Iterable[Findings] = map(_verify_chunk, work)
        for found in results:
            total.merge(found)
        return total
    with ProcessPoolExecutor(
        max_workers=jobs, initializer=_init_worker, initargs=(output,)
    ) as pool:
        for found in pool.map(_verify_chunk, work):
            total.merge(found)
    return total


# --- report --------------------------------------------------------------------------------


def report(selection: Selection, output: Path) -> str:
    manifest = json.loads((output / MANIFEST_NAME).read_text(encoding="utf-8"))
    sizes = {e["file"]: e["size"] for e in manifest["tables"]}
    per_table = {t: sizes[t + ".rtbw"] + sizes[t + ".rtbz"] for t in selection.tables}
    served = serving(selection.types, selection.tables)
    total = sum(per_table.values())
    lines = [
        f"{len(selection.tables)} tables ({len(selection.files)} files), {total / 1e6:.1f} MB "
        f"from {len(selection.types)} stored materials",
        "",
        "| table | size | .rtbw | .rtbz | serves |",
        "|---|---|---|---|---|",
    ]
    for table in sorted(selection.tables, key=lambda t: -per_table[t]):
        lines.append(
            f"| `{table}` | {per_table[table] / 1e6:.2f} MB | "
            f"{sizes[table + '.rtbw'] / 1e6:.2f} | {sizes[table + '.rtbz'] / 1e6:.2f} | "
            f"{', '.join(served[table])} |"
        )
    exclusive: dict[str, int] = defaultdict(int)
    for table, holders in served.items():
        if len(holders) == 1:
            exclusive[holders[0]] += per_table[table]
    lines += ["", "| endgame type | tables only it needs |", "|---|---|"]
    for holder, size in sorted(exclusive.items(), key=lambda kv: -kv[1]):
        lines.append(f"| `{holder}` | {size / 1e6:.1f} MB |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify the manifest, write nothing")
    mode.add_argument("--verify", action="store_true", help="only the empirical verification")
    parser.add_argument("--no-verify", action="store_true", help="write the manifest only")
    parser.add_argument("--jobs", type=int, default=1, help="processes for verification")
    parser.add_argument("--playouts", type=int, default=PLAYOUTS, help="playouts per position")
    parser.add_argument("--endgames", type=Path, default=DEFAULT_ENDGAMES)
    parser.add_argument("--dev-cache", type=Path, default=DEFAULT_DEV_CACHE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="manifest directory")
    parser.add_argument("--stage", type=Path, default=DEFAULT_STAGE, help="staging directory")
    args = parser.parse_args(argv)

    selection = select(args.endgames)
    if args.check:
        problems = check(selection, args.output, args.dev_cache)
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        if not problems:
            print(f"ok: {len(selection.tables)} tables, the manifest matches", file=sys.stderr)
        return 1 if problems else 0

    if not args.verify:
        for line in build(selection, args.dev_cache, args.output):
            print(line, file=sys.stderr)
    if not args.no_verify:
        stage(selection, args.dev_cache, args.stage)
        print(f"verifying with only the selected tables ({args.stage})...", file=sys.stderr)
        found = verify(args.endgames, args.stage, args.jobs, args.playouts)
        touched = {t.removesuffix(".rtbw").removesuffix(".rtbz") for t in found.touched}
        print(
            f"{found.positions} positions, {found.children} children, {found.playouts} playouts "
            f"({found.plies} plies, {found.capped} cut at {MAX_PLIES}); "
            f"{len(touched & set(selection.tables))} of {len(selection.tables)} tables probed",
            file=sys.stderr,
        )
        if found.gaps:
            for gap in found.gaps[:50]:
                print(f"GAP {gap}", file=sys.stderr)
            print(
                f"error: {len(found.gaps)} gaps: fix the closure, do not add tables",
                file=sys.stderr,
            )
            return 1
    print(report(selection, args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
