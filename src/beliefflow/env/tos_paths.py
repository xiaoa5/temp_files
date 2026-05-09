"""
Helpers for locating the external Theory-of-Space checkout.

Supported layouts:
1. beliefflow/Theory-of-Space
2. ../Theory-of-Space   (sibling checkout, as described in README)
"""

from __future__ import annotations

import sys
from pathlib import Path


def candidate_tos_roots(anchor: str | Path) -> list[Path]:
    anchor_path = Path(anchor).resolve()
    repo_root = _repo_root(anchor_path)
    return [
        repo_root / "Theory-of-Space",
        repo_root.parent / "Theory-of-Space",
    ]


def resolve_tos_root(anchor: str | Path) -> Path | None:
    for candidate in candidate_tos_roots(anchor):
        if candidate.exists():
            return candidate
    return None


def install_tos_sys_path(anchor: str | Path) -> Path:
    tos_root = resolve_tos_root(anchor)
    if tos_root is None:
        raise ModuleNotFoundError(missing_tos_message(anchor))

    base_path = str(tos_root)
    spatial_base_path = str(tos_root / "vagen" / "env" / "spatial" / "Base")
    if base_path not in sys.path:
        sys.path.insert(0, base_path)
    if spatial_base_path not in sys.path:
        sys.path.insert(0, spatial_base_path)
    return tos_root


def missing_tos_message(anchor: str | Path) -> str:
    candidates = candidate_tos_roots(anchor)
    formatted = "\n".join(f"  - {path}" for path in candidates)
    return (
        "Theory-of-Space checkout not found. BeliefFlow expects the upstream repo "
        "either inside this repo as `Theory-of-Space` or as a sibling directory.\n"
        f"Searched:\n{formatted}\n"
        "Clone https://github.com/Zhi2025/Theory-of-Space into one of those locations "
        "and ensure its Python dependencies are installed."
    )


def _repo_root(anchor_path: Path) -> Path:
    for current in [anchor_path] + list(anchor_path.parents):
        if (current / ".git").exists():
            return current
    if anchor_path.is_file():
        return anchor_path.parent
    return anchor_path
