"""
EpisodeTrace: first-class JSONL trace writer for FSM episodes.

Each episode -> one .jsonl file under traces/.
Each line is a serialized FSMStepLog (with the BeliefDiff side-channel).
This is the BeliefFlow equivalent of CaP-Agent0's run logs and feeds the
future replay/visualization tools.
"""

from __future__ import annotations
import os
import json
import time
from pathlib import Path
from typing import Optional

from ..core.schemas import FSMStepLog


class EpisodeTrace:
    """Append-only JSONL writer for one FSM episode."""

    def __init__(self, root: str | os.PathLike = "traces", tag: Optional[str] = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        suffix = f"_{tag}" if tag else ""
        self.path = self.root / f"episode_{ts}{suffix}.jsonl"
        self._fp = open(self.path, "w", encoding="utf-8")

    def write(self, step_log: FSMStepLog):
        line = step_log.model_dump_json()
        self._fp.write(line + "\n")
        self._fp.flush()

    def close(self):
        if not self._fp.closed:
            self._fp.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
