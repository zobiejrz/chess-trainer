"""Try the endgame session view on the dev tablebases. See SPEC.md §12.11.

    .venv/bin/python scripts/endgame_demo.py                    # a random type, attack
    .venv/bin/python scripts/endgame_demo.py e_kpvk defend      # one type and role
    .venv/bin/python scripts/endgame_demo.py --list

Uses `data/syzygy/` (scripts/fetch_tablebases.py) instead of the downloaded tables, keeps the
statistics in memory and plays no sounds.
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from chess_puzzle_trainer.clock import SystemClock
from chess_puzzle_trainer.endgames import PositionSelector, Role, load_index
from chess_puzzle_trainer.pieceset import scan_piece_sets
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.storage import EventStore
from chess_puzzle_trainer.tablebase import TablebaseService
from chess_puzzle_trainer.ui.endgame_session_view import EndgameSessionView
from chess_puzzle_trainer.ui.sound import SoundService

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TABLEBASES = ROOT / "data" / "syzygy"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("type_id", nargs="?", help="an endgame type id (see --list)")
    parser.add_argument("role", nargs="?", choices=["attack", "defend"], default="attack")
    parser.add_argument("--list", action="store_true", help="list the endgame types")
    parser.add_argument("--tablebases", type=Path, default=DEFAULT_TABLEBASES)
    args = parser.parse_args(argv)
    index = load_index()
    if args.list:
        for entry in index:
            print(f"{entry.id:16} {entry.band:8} {entry.name_key}")
        return 0
    if not args.tablebases.is_dir():
        print(
            f"error: no tablebases at {args.tablebases}: run fetch_tablebases.py", file=sys.stderr
        )
        return 2
    type_id = args.type_id or random.choice(index).id
    app = QApplication(sys.argv[:1])
    settings = SettingsStore(None)
    store = EventStore.open(":memory:", SystemClock())
    view = EndgameSessionView(
        lambda: TablebaseService(args.tablebases),
        PositionSelector(store.is_featured_done),
        store.record_endgame_attempt,
        settings,
        SoundService(lambda: settings.current),
        scan_piece_sets(None),
    )
    view.back_requested.connect(app.quit)
    view.resize(1100, 700)
    view.setWindowTitle(type_id)
    view.show()
    view.start(type_id, Role[args.role.upper()])
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
