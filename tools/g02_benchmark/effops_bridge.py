"""Bridge importing A01, A03, A04, B01, B04, B05 (and B02/B03/A05) from engineering_ops.

Never duplicates cost_ledger, context_audit, incremental, fastpath, schedule_sim,
or dispatch_queue logic.  The default root is this distribution's own ``tools``
directory, so a benchmark always measures the integrated version rather than an
older lab checkout; ``AGENTHUB_EFFOPS_ROOT`` remains an explicit override.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# <dist>/tools/g02_benchmark/effops_bridge.py -> <dist>/tools
DEFAULT_EFFOPS_ROOT = Path(__file__).resolve().parents[1]
FALLBACK_EFFOPS_ROOT = DEFAULT_EFFOPS_ROOT


def resolve_effops_root(explicit_root: str | Path | None = None) -> Path:
    candidates = []
    if explicit_root is not None:
        candidates.append(Path(explicit_root))
    env_root = os.environ.get("AGENTHUB_EFFOPS_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root))
    candidates.extend([DEFAULT_EFFOPS_ROOT, FALLBACK_EFFOPS_ROOT])
    for candidate in candidates:
        if (candidate / "engineering_ops" / "__init__.py").is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "Cannot locate engineering_ops package; checked: "
        + ", ".join(str(c) for c in candidates)
    )


def load_effops(explicit_root: str | Path | None = None):
    root = resolve_effops_root(explicit_root)
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    from engineering_ops import (  # type: ignore
        budget_policy,
        capability_gate,
        circuit,
        context_audit,
        cost_ledger,
        dispatch_queue,
        fastpath,
        incremental,
        schedule_sim,
    )
    return {
        "root": root,
        "cost_ledger": cost_ledger,       # A01
        "context_audit": context_audit,   # A03
        "incremental": incremental,       # A04
        "budget_policy": budget_policy,   # A05
        "fastpath": fastpath,             # B01
        "capability_gate": capability_gate,  # B02
        "circuit": circuit,               # B03
        "schedule_sim": schedule_sim,     # B04
        "dispatch_queue": dispatch_queue,  # B05
    }
