# -*- coding: utf-8 -*-
"""Runtime bootstrap for the N04 workflow layer.

N04 is a *thin workflow layer* on top of the existing L04 collaboration
runtime.  It never starts a second scheduler and never starts a real model
request: every task workspace is executed by
``l04_collab.orchestrator.Orchestrator`` (which reuses
``engine.plan_scheduler.BoundedDagExecutor`` and ``personal.core`` as the only
task-state truth).

The AgentHub install tree is located from ``N04_AGENTHUB_TREE`` or the
``AGENTHUB_HOME.txt`` pointer next to this package.  Nothing is hard-coded to a
developer machine path.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

N04_ROOT = Path(__file__).resolve().parents[2]
POINTER = N04_ROOT / "AGENTHUB_HOME.txt"

_BOOTSTRAPPED: dict | None = None


class BootstrapError(RuntimeError):
    pass


def install_tree() -> Path:
    env = str(os.environ.get("N04_AGENTHUB_TREE") or "").strip()
    candidates = []
    if env:
        candidates.append(Path(env).expanduser())
    if POINTER.is_file():
        text = POINTER.read_text(encoding="utf-8-sig").splitlines()
        if text and text[0].strip() and not text[0].strip().startswith("#"):
            candidate = Path(text[0].strip()).expanduser()
            if not candidate.is_absolute():
                candidate = (POINTER.parent / candidate)
            candidates.append(candidate)
    candidates.append(N04_ROOT)                 # v0.3.0: package lives in program root
    candidates.append(N04_ROOT.parent)          # historical layout
    candidates.append(N04_ROOT.parent / "v020_integration" / "tree")
    for candidate in candidates:
        root = candidate.resolve()
        for base in (root / "src", root):
            if ((base / "personal" / "core.py").is_file()
                    and (base / "engine" / "plan_scheduler.py").is_file()
                    and (base / "integration" / "l04_collab" / "l04_collab"
                         / "orchestrator.py").is_file()):
                return root
    raise BootstrapError(
        "AgentHub install tree not found; set N04_AGENTHUB_TREE or write the "
        "absolute tree path into %s" % POINTER)


def bootstrap(root: Path | None = None) -> dict:
    """Make the production tree + L04 runtime importable (idempotent)."""
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED is not None:
        return dict(_BOOTSTRAPPED)
    tree = Path(root).resolve() if root else install_tree()
    base = tree / "src" if (tree / "src" / "personal" / "core.py").is_file() else tree
    l04_home = base / "integration" / "l04_collab"
    os.environ["AGENTHUB_HOME"] = str(tree)
    os.environ.setdefault("AGENTHUB_L04_HOME", str(l04_home))
    added = []
    for entry in (base, base / "engine", l04_home, N04_ROOT):
        text = str(entry)
        if text not in sys.path:
            sys.path.insert(0, text)
            added.append(text)
    from l04_collab import paths  # noqa: WPS433
    facts = paths.bootstrap(tree)
    _BOOTSTRAPPED = {
        "tree": str(tree),
        "l04_home": str(l04_home),
        "python": sys.executable,
        "pythonpath_added": added,
        "anchors": facts,
        "state_patch": harden_state_serialization(),
    }
    return dict(_BOOTSTRAPPED)


def harden_state_serialization() -> dict:
    """Report the one shared lock/atomic-state implementation.

    v0.3.0 moved this fix into ``personal.core`` itself (``personal/state_lock.py``).
    The core marker means every entry point already shares it, so the legacy
    ``n041_bridge.runtime_patch`` is only a fallback for an unpatched tree.
    """
    try:
        from personal import core  # noqa: WPS433
        if getattr(core, "STATE_SERIALIZATION", "") == "core/1":
            return {"installed": True, "mode": "core",
                    "patches": ["personal.core(state_lock+atomic_write_json)"],
                    "scope": "all entry points; no runtime monkeypatch"}
    except Exception:  # noqa: BLE001 - tree not bootstrapped yet
        pass
    try:
        from n041_bridge import runtime_patch  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001 - package is always colocated
        return {"installed": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
    return runtime_patch.install()


def facts() -> dict:
    return bootstrap()


def python_executable() -> str:
    return sys.executable
