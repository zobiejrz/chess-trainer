"""Spike: in-process, batched Maia-3 evaluation (runs in the maia3 venv).

Root WDL from the value head for the side to move at (self_elo, oppo_elo), and the
legal-move policy. Same tokenization as maia3.uci with --use-uci-history off (the
current position repeated to fill the history).
"""

from __future__ import annotations

import os
from collections import deque

os.environ.setdefault("HF_HOME", os.path.expanduser("~/.local/share/maia3-spike/hf"))

import chess
import torch

from maia3.dataset import get_historical_tokens, get_legal_moves_mask, tokenize_board
from maia3.uci import load_model, parse_args
from maia3.model_registry import resolve_checkpoint_path
from maia3.utils import get_all_possible_moves, mirror_move

ALL_MOVES = get_all_possible_moves()
MOVE_INDEX = {m: i for i, m in enumerate(ALL_MOVES)}


class Maia:
    def __init__(self, model: str = "5m", threads: int | None = None) -> None:
        if threads:
            torch.set_num_threads(threads)
        cfg = parse_args(["--model", model, "--device", "cpu", "--no-use-amp", "--local-files-only"])
        cfg.checkpoint_path = resolve_checkpoint_path(cfg.model_spec, local_files_only=True)
        self.cfg = cfg
        self.model = load_model(cfg)

    def _tokens(self, board: chess.Board) -> torch.Tensor:
        h = deque([tokenize_board(board)], maxlen=self.cfg.history)
        return get_historical_tokens(h, self.cfg, 0.0, 0.0, 0.0, 0.0)

    @torch.no_grad()
    def evaluate(
        self,
        boards: list[chess.Board],
        self_elos: list[int],
        oppo_elos: list[int],
        want_policy: bool = False,
        tokens: list[torch.Tensor] | None = None,
    ) -> tuple[list[tuple[float, float, float]], list[dict[chess.Move, float]] | None]:
        """WDL (win, draw, loss) for the side to move; optional legal-move policy."""
        toks = torch.stack(tokens if tokens is not None else [self._tokens(b) for b in boards])
        se = torch.tensor(self_elos, dtype=torch.long)
        oe = torch.tensor(oppo_elos, dtype=torch.long)
        logits_move, logits_value, _ = self.model(toks, se, oe)
        p = torch.softmax(logits_value.float(), dim=-1)  # [loss, draw, win]
        wdls = [(float(r[2]), float(r[1]), float(r[0])) for r in p]
        if not want_policy:
            return wdls, None
        pols = []
        for b, lm in zip(boards, logits_move):
            mask = get_legal_moves_mask(b, MOVE_INDEX)
            probs = torch.softmax(lm.float().masked_fill(~mask, float("-inf")), dim=-1)
            pol = {}
            for mv in b.legal_moves:
                u = mv.uci() if b.turn == chess.WHITE else mirror_move(mv.uci())
                if u in MOVE_INDEX:
                    pol[mv] = float(probs[MOVE_INDEX[u]])
            pols.append(pol)
        return wdls, pols

    def tokens(self, board: chess.Board) -> torch.Tensor:
        return self._tokens(board)
