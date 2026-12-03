# -*- coding: utf-8 -*-
"""Optional bridge from the production Controller to the L04 collaboration layer.

Design rules (hard):

* **Fail closed.**  If the L04 layer is not installed, every command raises
  :class:`CollaborationUnavailable`; nothing silently falls back to a second scheduler.
* **No new scheduler, no new budget.**  The bridge only forwards to
  ``l04_collab.orchestrator``, which reuses ``personal.core`` (state truth) and
  ``engine.plan_scheduler.BoundedDagExecutor`` (DAG execution).
* **No repository-relative magic.**  The L04 home is resolved from
  ``AGENTHUB_L04_HOME`` or ``<root>/integration/l04_collab`` where ``<root>``
  is this file's install tree (``personal/controller`` -> two parents up).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


class CollaborationUnavailable(RuntimeError):
    """The optional L04 layer is not installed (or is incomplete)."""

    code = "L04_NOT_INSTALLED"


def install_root() -> Path:
    return Path(__file__).resolve().parents[2]


def locate() -> Path:
    """Return the directory that contains the ``l04_collab`` package."""
    candidates = []
    env = str(os.environ.get("AGENTHUB_L04_HOME") or "").strip()
    if env:
        candidates.append(Path(env))
    candidates.append(install_root() / "integration" / "l04_collab")
    for candidate in candidates:
        root = candidate.resolve()
        if (root / "l04_collab" / "orchestrator.py").is_file():
            return root
    raise CollaborationUnavailable(
        "L04 collaboration layer not installed; expected %s or AGENTHUB_L04_HOME"
        % (install_root() / "integration" / "l04_collab"))


def _load():
    root = locate()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    os.environ.setdefault("AGENTHUB_HOME", str(install_root()))
    from l04_collab import paths, orchestrator  # noqa: WPS433
    paths.bootstrap()
    return orchestrator


def available() -> dict:
    try:
        root = locate()
    except CollaborationUnavailable as exc:
        return {"ok": False, "code": exc.code, "detail": str(exc), "available": False}
    return {"ok": True, "available": True, "home": str(root),
            "install_root": str(install_root())}


def prepare(project, workflow, *, replace=False, reuse=True) -> dict:
    orchestrator = _load()
    return orchestrator.Orchestrator(project, workflow).prepare(
        replace=replace, reuse=reuse)


def run(project, workflow=None, *, max_concurrency=None, resume=True) -> dict:
    orchestrator = _load()
    engine = orchestrator.Orchestrator(project, workflow,
                                       max_concurrency=max_concurrency)
    if workflow:
        engine.prepare(replace=False, reuse=True)
    return engine.run(resume=resume)


def report(project) -> dict:
    orchestrator = _load()
    return orchestrator.Orchestrator(project).report()


def reconcile(project, step_id, *, by, reason, launch_evidence=False) -> dict:
    orchestrator = _load()
    return orchestrator.Orchestrator(project).reconcile(
        step_id, by=by, reason=reason, launch_evidence=launch_evidence)


def repair(project, step_id, *, reason, agent=None) -> dict:
    orchestrator = _load()
    return orchestrator.Orchestrator(project).repair(step_id, reason=reason, agent=agent)


def load_workflow(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))
