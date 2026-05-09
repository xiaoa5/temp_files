from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from beliefflow.env.tos_paths import candidate_tos_roots, resolve_tos_root


def test_candidate_tos_roots_checks_repo_and_sibling_layouts(tmp_path: Path):
    repo_root = tmp_path / "beliefflow"
    anchor = repo_root / "src" / "beliefflow" / "env" / "adapter.py"
    anchor.parent.mkdir(parents=True)
    anchor.write_text("", encoding="utf-8")
    (repo_root / ".git").mkdir()

    candidates = candidate_tos_roots(anchor)

    assert candidates[0] == repo_root / "Theory-of-Space"
    assert candidates[1] == repo_root.parent / "Theory-of-Space"


def test_resolve_tos_root_prefers_repo_checkout_then_sibling(tmp_path: Path):
    repo_root = tmp_path / "beliefflow"
    anchor = repo_root / "demo_fsm.py"
    repo_root.mkdir()
    anchor.write_text("", encoding="utf-8")
    (repo_root / ".git").mkdir()

    sibling_tos = repo_root.parent / "Theory-of-Space"
    sibling_tos.mkdir()
    assert resolve_tos_root(anchor) == sibling_tos

    in_repo_tos = repo_root / "Theory-of-Space"
    in_repo_tos.mkdir()
    assert resolve_tos_root(anchor) == in_repo_tos
