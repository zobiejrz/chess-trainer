"""Write the opening-name table, `resources/eco/eco.tsv`. See SPEC.md §15.5, §9.3.

The names come from lichess-org/chess-openings (CC0-1.0), its `a.tsv` … `e.tsv` at the pinned
`COMMIT`, downloaded here. Each row's moves are played from the initial position; the table
maps the final position's EPD to `ECO<TAB>Name`, one row per position, sorted by EPD. When two
rows reach one position, the longer move list wins, then the lower ECO, then the name. Output
is deterministic (same sources, same bytes); rerun after changing `COMMIT`.

    .venv/bin/python scripts/build_eco.py
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from chess_trainer.chesscore import pgn

COMMIT = "a6189a30dc273ccb21fc2536a9a2fefd5592a67a"
BASE_URL = f"https://raw.githubusercontent.com/lichess-org/chess-openings/{COMMIT}"
FILES = ("a.tsv", "b.tsv", "c.tsv", "d.tsv", "e.tsv")
TABLE_PATH = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "chess_trainer"
    / "resources"
    / "eco"
    / "eco.tsv"
)
_TIMEOUT_S = 60


def rows(text: str) -> list[tuple[str, str, str]]:
    """`(eco, name, pgn)` of a source file, its header line skipped."""
    lines = text.splitlines()
    if not lines or lines[0].split("\t") != ["eco", "name", "pgn"]:
        raise ValueError("unexpected header")
    return [
        (eco, name, moves) for eco, name, moves in (line.split("\t") for line in lines[1:] if line)
    ]


def table(sources: list[tuple[str, str, str]]) -> str:
    best: dict[str, tuple[int, str, str]] = {}  # epd → (-plies, eco, name): smallest wins
    for eco, name, moves in sources:
        game = next(pgn.read_mainlines(moves), None)
        if game is None or game.errors:
            raise ValueError(f"unreadable moves for {eco} {name}: {moves}")
        board = game.board()
        for move in game.moves:
            board.push(move)
        key = (-board.ply(), eco, name)
        epd = board.epd()
        if epd not in best or key < best[epd]:
            best[epd] = key
    return "".join(f"{epd}\t{eco}\t{name}\n" for epd, (_, eco, name) in sorted(best.items()))


def main() -> None:
    sources: list[tuple[str, str, str]] = []
    for name in FILES:
        with urllib.request.urlopen(f"{BASE_URL}/{name}", timeout=_TIMEOUT_S) as response:
            sources.extend(rows(response.read().decode("utf-8")))
    TABLE_PATH.parent.mkdir(parents=True, exist_ok=True)
    TABLE_PATH.write_text(table(sources), encoding="utf-8", newline="\n")
    print(f"wrote {TABLE_PATH} ({len(sources)} source rows)")


if __name__ == "__main__":
    main()
