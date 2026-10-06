"""From templates to position files and the index. See SPEC.md §12.9.

Everything is deterministic: each theme and role samples from `random.Random` seeded with
`seed/template/theme/role`, selection and output order are sorted, and the index is written in
a fixed layout. File bytes follow the zstd version, so `check` compares decompressed payloads.
"""

from __future__ import annotations

import json
import random
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import chess

from chess_puzzle_trainer.endgames.library import INDEX_NAME, INDEX_VERSION
from chess_puzzle_trainer.setfile import compress, decompress
from chess_puzzle_trainer.tablebase import TablebaseService
from endgames import posfile
from endgames.generator import (
    Candidate,
    GenerationError,
    GeneratorConfig,
    RoleResult,
    generate_role,
    verify_featured,
)
from endgames.template import BANDS, EndgameTemplate, load_templates

FILE_SUFFIX = ".wpend"


def file_name(template: EndgameTemplate) -> str:
    return template.id + FILE_SUFFIX


@dataclass(frozen=True, slots=True)
class BuiltFile:
    """One generated file: its payload, positions and what sampling found."""

    template_id: str
    positions: tuple[Candidate, ...]
    payload: bytes
    stats: tuple[RoleResult, ...]
    seconds: float = 0.0
    warnings: tuple[str, ...] = field(default=())

    def data(self) -> bytes:
        return compress(self.payload)

    def role_counts(self) -> dict[str, int]:
        return dict(Counter(p.role for p in self.positions))

    def length_range(self, role: str) -> tuple[int, int] | None:
        lengths = [p.optimal_length for p in self.positions if p.role == role]
        return (min(lengths), max(lengths)) if lengths else None


# --- selection -----------------------------------------------------------------------------


def allocate(available: dict[str, int], total: int) -> dict[str, int]:
    """Split up to `total` evenly; a short key leaves its share to the others."""
    quota = dict.fromkeys(available, 0)
    left = total
    open_keys = sorted(available)
    while left and open_keys:
        share = max(1, left // len(open_keys))
        for key in list(open_keys):
            give = min(share, available[key] - quota[key], left)
            quota[key] += give
            left -= give
            if quota[key] == available[key]:
                open_keys.remove(key)
    return quota


def _features(candidate: Candidate) -> tuple[object, ...]:
    board = candidate.board
    pawns = board.pieces(chess.PAWN, chess.WHITE) or board.pieces(chess.PAWN, chess.BLACK)
    file = chess.square_file(min(pawns)) if pawns else 0
    pawn_file = min(file, 7 - file) if pawns else -1

    def bucket(color: chess.Color) -> int:
        square = board.king(color)
        assert square is not None
        return chess.square_file(square) // 2 * 4 + chess.square_rank(square) // 2

    return (pawn_file, bucket(chess.WHITE), bucket(chess.BLACK), candidate.optimal_length)


def diverse(pool: Sequence[Candidate], count: int) -> list[Candidate]:
    """`count` candidates spread over pawn file, king placements and optimal length.

    Greedy: each pick maximises the summed rarity of its feature values among those chosen.
    """
    if len(pool) <= count:
        return list(pool)
    features = [_features(c) for c in pool]
    seen: list[Counter[object]] = [Counter() for _ in features[0]]
    remaining = list(range(len(pool)))
    chosen: list[Candidate] = []
    while len(chosen) < count:
        best = max(
            remaining,
            key=lambda i: (sum(1 / (1 + seen[f][v]) for f, v in enumerate(features[i])), -i),
        )
        remaining.remove(best)
        chosen.append(pool[best])
        for f, value in enumerate(features[best]):
            seen[f][value] += 1
    return chosen


def select(
    template: EndgameTemplate,
    featured: Sequence[Candidate],
    results: Sequence[RoleResult],
    config: GeneratorConfig,
) -> list[Candidate]:
    """Featured positions plus a diverse selection, in output order.

    At most `max_positions`, split evenly over the roles, then over the themes of a role; a
    short share goes to the others. Fails naming the template when it is too small.
    """
    pools = {(r.theme, r.role): r for r in results}
    have = Counter((f.theme, f.role) for f in featured)
    by_role: dict[str, dict[str, int]] = {}
    for (theme, role), result in pools.items():
        by_role.setdefault(role, {})[theme] = len(result.candidates) + have[(theme, role)]
    role_quota = allocate(
        {role: sum(v.values()) for role, v in by_role.items()}, config.max_positions
    )
    chosen = list(featured)
    for role, themes in by_role.items():
        theme_quota = allocate(themes, role_quota[role])
        for theme, quota in theme_quota.items():
            result = pools[(theme, role)]
            picked = diverse(result.candidates, max(quota - have[(theme, role)], 0))
            result.selected = len(picked) + have[(theme, role)]
            chosen += picked
    per_role = Counter(c.role for c in chosen)
    per_theme = Counter(c.theme for c in chosen)
    silent = [t.id for t in template.themes if not per_theme[t.id]]
    short = [role for role in template.roles if per_role[role] < config.min_per_role]
    if len(chosen) < config.min_positions or short or silent:
        detail = "; ".join(r.describe() for r in results)
        raise GenerationError(
            f"{template.id}: {len(chosen)} positions ({dict(per_role)}), need "
            f"{config.min_positions} and {config.min_per_role} per role"
            + (f"; themes with none: {silent}" if silent else "")
            + f". Acceptance: {detail}. The constraints are probably too tight or wrong."
        )
    order = {theme.id: i for i, theme in enumerate(template.themes)}
    chosen.sort(key=lambda c: (not c.featured, c.role, order[c.theme], c.optimal_length, c.key))
    return chosen


# --- build ---------------------------------------------------------------------------------


def build_template(
    template: EndgameTemplate,
    tb: TablebaseService,
    seed: int,
    generator_version: int,
    config: GeneratorConfig | None = None,
) -> BuiltFile:
    config = config or GeneratorConfig()
    started = time.monotonic()
    seen: set[bytes] = set()
    featured = verify_featured(tb, template, seen)
    results: list[RoleResult] = []
    for theme in template.themes:
        for role in theme.roles:
            rng = random.Random(f"{seed}/{template.id}/{theme.id}/{role.role}")
            results.append(generate_role(template, theme, role, tb, rng, config, seen))
    positions = select(template, featured, results, config)
    warnings = tuple(
        f"{r.theme}/{r.role}: nothing accepted ({r.judged} judged)"
        for r in results
        if not r.accepted
    )
    payload = posfile.encode_payload(template, generator_version, positions)
    for result in results:
        result.candidates = []  # the pools are not needed after selection
    return BuiltFile(
        template.id, tuple(positions), payload, tuple(results), time.monotonic() - started, warnings
    )


_WORKER: dict[str, object] = {}


def _init_worker(templates_path: Path, tablebases: Path) -> None:
    _WORKER["templates"] = {t.id: t for t in load_templates(templates_path)}
    _WORKER["tb"] = TablebaseService(tablebases)


def _build_in_worker(args: tuple[str, int, int, GeneratorConfig]) -> tuple[str, BuiltFile | str]:
    template_id, seed, version, config = args
    templates = _WORKER["templates"]
    tb = _WORKER["tb"]
    assert isinstance(templates, dict)
    assert isinstance(tb, TablebaseService)
    try:
        return template_id, build_template(templates[template_id], tb, seed, version, config)
    except GenerationError as exc:
        return template_id, str(exc)


def build_many(
    templates_path: Path,
    ids: Sequence[str],
    tablebases: Path,
    seed: int,
    generator_version: int,
    config: GeneratorConfig | None = None,
    jobs: int = 1,
) -> Iterator[tuple[str, BuiltFile | str]]:
    """Build the named templates, in `jobs` processes; yields `(id, result or error text)`
    as each finishes. The output of a template does not depend on `jobs`."""
    config = config or GeneratorConfig()
    work = [(i, seed, generator_version, config) for i in ids]
    if jobs <= 1:
        _init_worker(templates_path, tablebases)
        for item in work:
            yield _build_in_worker(item)
        return
    with ProcessPoolExecutor(
        max_workers=jobs, initializer=_init_worker, initargs=(templates_path, tablebases)
    ) as pool:
        yield from pool.map(_build_in_worker, work)


def render_index(templates: Sequence[EndgameTemplate]) -> str:
    """index.json: the endgame types ordered by band, then catalog order."""
    ordered = sorted(templates, key=lambda t: BANDS.index(t.band))  # stable
    entries = [
        {
            "id": t.id,
            "band": t.band,
            "name_key": t.name_key,
            "description_key": t.description_key,
            "representative_fen": t.representative_fen,
            "file": file_name(t),
        }
        for t in ordered
    ]
    document = {"schema_version": INDEX_VERSION, "endgames": entries}
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def check_template(built: BuiltFile, directory: Path) -> str | None:
    """None if the file on disk holds exactly this payload, else why not."""
    path = directory / (built.template_id + FILE_SUFFIX)
    if not path.is_file():
        return f"{path.name}: missing"
    try:
        existing = decompress(path.read_bytes())
    except ValueError as exc:
        return f"{path.name}: unreadable ({exc})"
    same = existing == built.payload
    return None if same else f"{path.name}: differs from what would be generated"


def check_index(templates: Sequence[EndgameTemplate], directory: Path) -> str | None:
    path = directory / INDEX_NAME
    if not path.is_file():
        return f"{INDEX_NAME}: missing"
    same = path.read_text(encoding="utf-8") == render_index(templates)
    return None if same else f"{INDEX_NAME}: differs from what would be generated"
