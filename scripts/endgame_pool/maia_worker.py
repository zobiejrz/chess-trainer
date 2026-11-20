"""Maia-3 value head and policy, in-process and batched: the pipeline's Maia server.

Runs under Maia-3's OWN Python environment (torch, maia3: never the project's .venv), started
by `maia_client.MaiaWorker` as `<maia python> -I maia_worker.py ...`, so it imports nothing from
this repository (only the standard library, python-chess, torch and maia3; torch and maia3 are
imported at run time, so the project's type checker and tests never need them).

Protocol: JSON lines. First the worker writes `{"ready": {...}}` (maia3 version, checkpoint path
and SHA-256) or `{"error": "..."}`. Then per request line
`{"op": "wdl"|"policy", "fens": [...], "self": [...], "oppo": [...]}` it answers
`{"wdl": [[win, draw, loss], ...]}` (side to move's view), with `"policy": [[[uci, p], ...]]`
(legal moves, sorted by UCI) for `op` = `policy`, or `{"error": "..."}`.

Tokenisation is the UCI front end's without history (the position repeated), as in the spike
(its `maia_lib.py`, docs/endgames/spike.md; removed in card 11) and as the app's maia3-uci sees a
FEN.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import sys
from collections import OrderedDict, deque
from collections.abc import Sequence
from typing import Any

import chess

BATCH = 1024
TOKEN_CACHE = 50_000


class Model:
    def __init__(self, model: str, revision: str, sha256: str, threads: int | None) -> None:
        self.torch: Any = importlib.import_module("torch")
        dataset: Any = importlib.import_module("maia3.dataset")
        uci: Any = importlib.import_module("maia3.uci")
        registry: Any = importlib.import_module("maia3.model_registry")
        utils: Any = importlib.import_module("maia3.utils")
        if threads:
            self.torch.set_num_threads(threads)
        self._dataset = dataset
        self._mirror = utils.mirror_move
        self.moves: list[str] = list(utils.get_all_possible_moves())
        self.move_index = {m: i for i, m in enumerate(self.moves)}
        argv = ["--model", model, "--revision", revision, "--device", "cpu", "--no-use-amp"]
        cfg = uci.parse_args([*argv, "--local-files-only"])
        cfg.checkpoint_path = registry.resolve_checkpoint_path(
            cfg.model_spec, revision=revision, local_files_only=True
        )
        with open(cfg.checkpoint_path, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if digest != sha256:
            raise RuntimeError(f"{cfg.checkpoint_path} has SHA-256 {digest}, not {sha256}")
        self.cfg = cfg
        self.checkpoint = str(cfg.checkpoint_path)
        self.sha256 = digest
        self.model = uci.load_model(cfg)
        self._tokens: OrderedDict[str, Any] = OrderedDict()

    def tokens(self, fen: str) -> Any:
        cached = self._tokens.get(fen)
        if cached is not None:
            self._tokens.move_to_end(fen)
            return cached
        board = chess.Board(fen)
        history = deque([self._dataset.tokenize_board(board)], maxlen=self.cfg.history)
        tokens = self._dataset.get_historical_tokens(history, self.cfg, 0.0, 0.0, 0.0, 0.0)
        self._tokens[fen] = tokens
        if len(self._tokens) > TOKEN_CACHE:
            self._tokens.popitem(last=False)
        return tokens

    def evaluate(
        self, fens: Sequence[str], self_elos: Sequence[int], oppo_elos: Sequence[int], policy: bool
    ) -> tuple[list[list[float]], list[list[list[object]]]]:
        torch = self.torch
        wdls: list[list[float]] = []
        policies: list[list[list[object]]] = []
        with torch.no_grad():
            for start in range(0, len(fens), BATCH):
                part = fens[start : start + BATCH]
                tokens = torch.stack([self.tokens(fen) for fen in part])
                se = torch.tensor(list(self_elos[start : start + BATCH]), dtype=torch.long)
                oe = torch.tensor(list(oppo_elos[start : start + BATCH]), dtype=torch.long)
                logits_move, logits_value, _ = self.model(tokens, se, oe)
                values = torch.softmax(logits_value.float(), dim=-1)  # [loss, draw, win]
                wdls.extend([float(v[2]), float(v[1]), float(v[0])] for v in values)
                if policy:
                    rows = zip(part, logits_move, strict=True)
                    policies.extend(self._policy(fen, row) for fen, row in rows)
        return wdls, policies

    def _policy(self, fen: str, logits: Any) -> list[list[object]]:
        torch = self.torch
        board = chess.Board(fen)
        ucis = {}
        for move in board.legal_moves:
            uci = move.uci() if board.turn == chess.WHITE else self._mirror(move.uci())
            if uci in self.move_index:
                ucis[move.uci()] = self.move_index[uci]
        if not ucis:
            return []
        indices = torch.tensor(list(ucis.values()), dtype=torch.long)
        probs = torch.softmax(logits.float()[indices], dim=-1)
        pairs = [[uci, float(p)] for uci, p in zip(ucis, probs, strict=True)]
        return sorted(pairs, key=lambda pair: str(pair[0]))


def _reply(value: object) -> None:
    sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maia-3 batch server (JSON lines)")
    parser.add_argument("--model", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--threads", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        model = Model(args.model, args.revision, args.sha256, args.threads or None)
    except Exception as exc:
        _reply({"error": f"{type(exc).__name__}: {exc}"})
        return 1
    ready = {
        "maia3": importlib.metadata.version("maia3"),
        "torch": str(model.torch.__version__),
        "checkpoint": model.checkpoint,
        "sha256": model.sha256,
        "model": args.model,
        "revision": args.revision,
    }
    _reply({"ready": ready})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            policy = request["op"] == "policy"
            wdls, policies = model.evaluate(
                request["fens"], request["self"], request["oppo"], policy
            )
            _reply({"wdl": wdls, "policy": policies} if policy else {"wdl": wdls})
        except Exception as exc:
            _reply({"error": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
