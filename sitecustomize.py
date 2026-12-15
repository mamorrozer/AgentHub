# -*- coding: utf-8 -*-
"""Automatic sys.path bootstrap for AgentHub's src/ and adapters/ layout.

Python imports ``sitecustomize`` on startup whenever the repository / install
root is on ``sys.path`` (including ``cwd == root`` or ``PYTHONPATH=root``).

Crucial invariant (N01 cross-version isolation):
    Subdirectories (``src/``, ``adapters/*/src``, ``src/integration/l04_collab``)
    are inserted immediately *after* this root's own entry in ``sys.path``, NOT
    at index 0.  That preserves precedence for any foreign root placed earlier
    on ``PYTHONPATH`` so ``agenthub_runtime.doctor`` still detects cross-version
    import shadowing.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent


def _bootstrap_paths() -> None:
    root_norm = os.path.normcase(os.path.normpath(str(_ROOT)))
    candidates = [
        _ROOT / "src",
        _ROOT / "src" / "integration" / "l04_collab",
        _ROOT / "adapters" / "client_integration" / "src",
        _ROOT / "adapters" / "antigravity" / "src",
        # Legacy pre-Batch-4 fallback paths (harmless when absent)
        _ROOT / "integration" / "l04_collab",
        _ROOT / "client_integration" / "src",
        _ROOT / "antigravity" / "src",
    ]
    existing = {os.path.normcase(os.path.normpath(p)) for p in sys.path if p}
    to_add = [
        str(p) for p in candidates
        if p.is_dir() and os.path.normcase(os.path.normpath(str(p))) not in existing
    ]
    if not to_add:
        return

    # Find this root's position in sys.path (or "" when cwd == _ROOT)
    insert_at = len(sys.path)
    cwd_norm = ""
    try:
        cwd_norm = os.path.normcase(os.path.normpath(os.getcwd()))
    except OSError:
        cwd_norm = ""

    for idx, entry in enumerate(sys.path):
        if entry == "":
            if cwd_norm == root_norm:
                insert_at = idx + 1
                break
        elif os.path.normcase(os.path.normpath(entry)) == root_norm:
            insert_at = idx + 1
            break

    for offset, path_str in enumerate(to_add):
        sys.path.insert(insert_at + offset, path_str)


_bootstrap_paths()
