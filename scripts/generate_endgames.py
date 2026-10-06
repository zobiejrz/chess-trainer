"""Pregenerate the bundled endgame position files and index. See SPEC.md §12.9.

    .venv/bin/python scripts/generate_endgames.py            # all templates
    .venv/bin/python scripts/generate_endgames.py --only e_kpvk --jobs 4
    .venv/bin/python scripts/generate_endgames.py --check    # verify, write nothing

Needs the dev tablebase cache (scripts/fetch_tablebases.py). Output is deterministic and does
not depend on `--jobs`: bump `GENERATOR_VERSION` when the generator's behaviour changes, `SEED`
to resample. Progress goes to stderr, a markdown report (positions per role, acceptance,
optimal-length range, time per endgame type and per theme) to stdout.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from chess_puzzle_trainer.endgames.library import INDEX_NAME
from endgames.generator import GeneratorConfig
from endgames.pipeline import (
    BuiltFile,
    build_many,
    check_index,
    check_template,
    file_name,
    render_index,
)
from endgames.template import DEFAULT_TEMPLATES, EndgameTemplate, TemplateError, load_templates

SEED = 20261005
GENERATOR_VERSION = 1

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TABLEBASES = ROOT / "data" / "syzygy"
DEFAULT_OUTPUT = ROOT / "src" / "chess_puzzle_trainer" / "resources" / "endgames"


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


def report(templates: Sequence[EndgameTemplate], built: dict[str, BuiltFile]) -> str:
    """Markdown: one row per endgame type, then one per theme and role."""
    lines = [
        "| type | band | positions | attack | defend | optimal length (attack) | time |",
        "|---|---|---|---|---|---|---|",
    ]
    for t in templates:
        b = built.get(t.id)
        if b is None:
            continue
        counts = b.role_counts()
        span = b.length_range("attack")
        lines.append(
            f"| `{t.id}` | {t.band} | {len(b.positions)} | {counts.get('attack', 0)} | "
            f"{counts.get('defend', 0)} | {f'{span[0]}-{span[1]}' if span else '-'} | "
            f"{b.seconds:.0f}s |"
        )
    lines += [
        "",
        "| type | theme | role | selected | accepted/judged | acceptance | legal/sampled | "
        "optimal length |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for t in templates:
        b = built.get(t.id)
        if b is None:
            continue
        for r in b.stats:
            lengths = [
                p.optimal_length for p in b.positions if (p.theme, p.role) == (r.theme, r.role)
            ]
            theme_span = f"{min(lengths)}-{max(lengths)}" if lengths else "-"
            lines.append(
                f"| `{t.id}` | `{r.theme}` | {r.role} | {r.selected} | "
                f"{r.accepted}/{r.judged} | {r.acceptance:.1%} | {r.legal}/{r.samples} | "
                f"{theme_span} |"
            )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--only", action="append", metavar="ID", help="only this template")
    parser.add_argument("--check", action="store_true", help="verify the files, write nothing")
    parser.add_argument("--jobs", type=int, default=1, help="processes (default 1)")
    parser.add_argument("--templates", type=Path, default=DEFAULT_TEMPLATES)
    parser.add_argument("--tablebases", type=Path, default=DEFAULT_TABLEBASES)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    try:
        templates = load_templates(args.templates)
    except TemplateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    chosen: Sequence[EndgameTemplate] = templates
    if args.only:
        unknown = set(args.only) - {t.id for t in templates}
        if unknown:
            print(f"error: unknown template(s) {sorted(unknown)}", file=sys.stderr)
            return 2
        chosen = [t for t in templates if t.id in args.only]
    if not args.tablebases.is_dir():
        print(
            f"error: no tablebase cache at {args.tablebases}: run fetch_tablebases.py",
            file=sys.stderr,
        )
        return 2

    problems: list[str] = []
    done: dict[str, BuiltFile] = {}
    args.output.mkdir(parents=True, exist_ok=True)
    results = build_many(
        args.templates,
        [t.id for t in chosen],
        args.tablebases,
        SEED,
        GENERATOR_VERSION,
        GeneratorConfig(),
        args.jobs,
    )
    for template_id, outcome in results:
        if isinstance(outcome, str):
            problems.append(outcome)
            print(f"FAILED {outcome}", file=sys.stderr)
            continue
        done[template_id] = outcome
        print(
            f"{template_id}: {len(outcome.positions)} positions in {outcome.seconds:.0f}s",
            file=sys.stderr,
        )
        for warning in outcome.warnings:
            print(f"  warning: {warning}", file=sys.stderr)
        if args.check:
            if (why := check_template(outcome, args.output)) is not None:
                problems.append(why)
        else:
            template = next(t for t in templates if t.id == template_id)
            _write_atomic(args.output / file_name(template), outcome.data())
    if args.check:
        if not args.only and (why := check_index(templates, args.output)) is not None:
            problems.append(why)
    elif not problems:
        _write_atomic(args.output / INDEX_NAME, render_index(templates).encode("utf-8"))
    print(report(chosen, done))
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
