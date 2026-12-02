"""Engineering operations toolkit for AgentHub (backlog A01-A05 / B01-B05).

Shared, dependency-free modules produced by the non-UI engineering backlog.
They live in one package on purpose: A01-B05 consume the same records (cost,
capability, routing, scheduling), and duplicating parsers per task would
recreate exactly the waste this backlog removes.

Merge mapping (this distribution's ``tools/engineering_ops/``)::

    tools/engineering_ops/__init__.py        this file
    tools/engineering_ops/cost_ledger.py     A01
    tools/engineering_ops/callgraph.py       A02
    tools/engineering_ops/context_audit.py   A03
    tools/engineering_ops/incremental.py     A04
    tools/engineering_ops/budget_policy.py   A05
    tools/engineering_ops/fastpath.py        B01
    tools/engineering_ops/capability_gate.py B02
    tools/engineering_ops/circuit.py         B03
    tools/engineering_ops/schedule_sim.py    B04
    tools/engineering_ops/dispatch_queue.py  B05
    tools/engineering_ops/quota_state.py     G01 (durable quota state)

Nothing here calls a model.  Every module works from files, fixtures, a fake
clock or a counting fake client.  The package imports only the standard library,
so it can be adopted one module at a time without touching the existing
``engine/`` or ``personal/`` trees.
"""
from __future__ import annotations

__version__ = "0.2.0+g01"
SCHEMA_PREFIX = "agenthub.effops"

__all__ = [
    "cost_ledger",
    "callgraph",
    "context_audit",
    "incremental",
    "budget_policy",
    "fastpath",
    "capability_gate",
    "circuit",
    "schedule_sim",
    "dispatch_queue",
    "quota_state",
]
