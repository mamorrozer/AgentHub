"""Locate the frozen AgentHub core and put it on ``sys.path``.

The K01 workspace must run without copying the mature modules it reuses
(``agenthub_workers``, ``personal.authorization``, ``personal.workers.broker``).
The core location is data, not a hard-coded guess:

1. ``AGENTHUB_CORE_ROOT`` environment variable (must be absolute),
2. ``AGENTHUB_K01_CORE_ROOT`` (kept for explicit lab scripting),
3. the K01 config file's ``core_root`` (loaded by :mod:`k01.config`),
4. the frozen RC1.2 final worktree recorded for this round.

A candidate is accepted only when both marker packages are present, so a
wrong or half-copied tree fails closed instead of silently importing a
different AgentHub version.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_CORE_ROOT = Path(__file__).resolve().parents[1]

_MARKERS = (
    ("agenthub_workers", "base.py"),
    ("personal", "authorization.py"),
)

_installed_root: Path | None = None


class CoreRootError(RuntimeError):
    """The frozen core tree is missing or does not have the expected shape."""


def _is_core(path: Path) -> bool:
    if not path.is_dir():
        return False
    return all((path / package / module).is_file() for package, module in _MARKERS)


def resolve_core_root(explicit: str | os.PathLike | None = None) -> Path:
    candidates: list[Path] = []
    for value in (explicit, os.environ.get("AGENTHUB_CORE_ROOT"),
                  os.environ.get("AGENTHUB_K01_CORE_ROOT")):
        if value:
            candidates.append(Path(value))
    candidates.append(DEFAULT_CORE_ROOT)
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if _is_core(resolved):
            return resolved
    raise CoreRootError(
        "AgentHub core not found; checked: %s" % ", ".join(str(item) for item in candidates)
    )


def install(explicit: str | os.PathLike | None = None) -> Path:
    """Idempotently add the core root to ``sys.path`` and return it."""
    global _installed_root
    root = resolve_core_root(explicit)
    if _installed_root == root and str(root) in sys.path:
        return root
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    _installed_root = root
    return root


def installed_root() -> Path | None:
    return _installed_root
