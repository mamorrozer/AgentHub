# -*- coding: utf-8 -*-
"""Reuse N04 instead of re-inventing it.

S09 needs four things the N04 layer already implements:

* the assignment ledger (``n04_workflows.store``) — one task key, one owner,
  ``ALREADY_ASSIGNED`` on a second dispatch;
* ownership validation (``n04_workflows.ownership``) — owned globs, private
  paths, fail-closed baseline checks;
* the template policy table (``n04_workflows.policy``) — capability and
  verification-level contracts;
* deterministic hashing (``n04_workflows.hashing``) — same digest semantics as
  N02/N04 so a baseline digest is comparable across layers.

The import is *optional*: the module must stay usable in a standalone demo
copy.  When N04 is absent, ``status()`` reports ``available: false`` and the
caller falls back to the identical local formula.  No scheduler, no engine and
no L04 runtime is imported here.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_CACHE: dict | None = None


def _candidates(root=None) -> list:
    rows = []
    env = str(os.environ.get("S09_N04_ROOT") or "").strip()
    if env:
        rows.append(Path(env))
    here = Path(__file__).resolve()
    if root:
        rows.append(Path(root) / "n04_workflows")
        rows.append(Path(root) / ".." / "n030_parallel" / "N04_workflows")
    rows.append(here.parents[2])  # colocated inside the AgentHub tree
    if len(here.parents) > 2:
        rows.append(here.parents[2] / "n030_parallel" / "N04_workflows")
    if len(here.parents) > 3:
        rows.append(here.parents[3] / "n030_parallel" / "N04_workflows")
    home = str(os.environ.get("AGENTHUB_HOME") or "").strip()
    if home:
        rows.append(Path(home) / "n04_workflows")
        rows.append(Path(home))
    return [row for row in rows if row is not None]


def _locate(root=None) -> Path | None:
    for candidate in _candidates(root):
        try:
            base = Path(candidate).resolve()
        except OSError:
            continue
        package = base if base.name == "n04_workflows" else (
            base / "src" / "n04_workflows"
            if (base / "src" / "n04_workflows" / "store.py").is_file()
            else base / "n04_workflows"
        )
        if (package / "store.py").is_file() and (package / "hashing.py").is_file():
            return package.parent
    return None


def load(root=None) -> dict:
    """Import the reusable N04 modules once; never raises."""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    base = _locate(root)
    result = {"available": False, "root": str(base) if base else "",
              "hashing": None, "store": None, "ownership": None, "policy": None,
              "reason": ""}
    if base is None:
        result["reason"] = "n04_workflows package not found"
        _CACHE = result
        return result
    text = str(base)
    if text not in sys.path:
        sys.path.insert(0, text)
    try:
        from n04_workflows import hashing, ownership, policy, store, verification  # noqa: WPS433
        result.update({"available": True, "hashing": hashing, "store": store,
                       "ownership": ownership, "policy": policy,
                       "verification": verification})
    except Exception as exc:  # noqa: BLE001 - optional dependency
        result["reason"] = "%s: %s" % (type(exc).__name__, exc)
    _CACHE = result
    return result


def reset() -> None:
    global _CACHE
    _CACHE = None


def hashing(root=None):
    return load(root)["hashing"]


def store(root=None):
    return load(root)["store"]


def ownership(root=None):
    return load(root)["ownership"]


def policy(root=None):
    return load(root)["policy"]


def task_key(source_digest: str, kind: str, goal: str, owned: list,
             root=None, policy_digest: str | None = None) -> str:
    """Same canonical key as N04: source digest + kind + goal + owned files."""
    module = store(root)
    if module is not None:
        return module.task_key(source_digest, kind, goal, owned,
                               policy=policy_digest)
    import hashlib
    payload = {"source": source_digest, "template": kind, "goal": goal,
               "owned": sorted(str(item) for item in owned)}
    if policy_digest:
        payload["policy"] = str(policy_digest)
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "tk-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def claim(root, key: str, *, task_id: str, batch_id: str, workspace: str) -> dict:
    """Claim through the N04 ledger when present; otherwise the same semantics."""
    module = store(root)
    if module is not None:
        return module.claim(root, key, task_id=task_id, batch_id=batch_id,
                            workspace=workspace)
    path = Path(root) / "state" / "assignments.json"
    doc = read_ledger(path)
    tasks = doc.setdefault("tasks", {})
    existing = tasks.get(key)
    if existing and str(existing.get("status") or "") in ("RUNNING", "COMPLETED",
                                                          "REUSED", "CANCELLED"):
        return {"claimed": False, "code": "ALREADY_ASSIGNED",
                "task_id": existing.get("task_id"),
                "workspace": existing.get("workspace"),
                "status": existing.get("status")}
    tasks[key] = {"task_id": task_id, "batch_id": batch_id,
                  "workspace": workspace, "status": "RUNNING",
                  "claimed_at": time_now()}
    write_ledger(path, doc)
    return {"claimed": True, "code": "CLAIMED", "task_id": task_id,
            "workspace": workspace}


def get_entry(root, key: str) -> dict:
    module = store(root)
    if module is not None:
        return module.get(root, key)
    return (read_ledger(Path(root) / "state" / "assignments.json").get("tasks")
            or {}).get(key) or {}


def mark(root, key: str, status: str, **fields) -> dict:
    module = store(root)
    if module is not None:
        return module.update(root, key, status=status, **fields)
    path = Path(root) / "state" / "assignments.json"
    doc = read_ledger(path)
    entry = doc.setdefault("tasks", {}).setdefault(key, {})
    entry.update(fields)
    entry["status"] = status
    entry["updated_at"] = time_now()
    write_ledger(path, doc)
    return entry


def read_ledger(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"schema": "n04.assignments/1", "tasks": {}}


def write_ledger(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def time_now() -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def verification_level(module: dict) -> dict:
    """Level is derived from the requirement, never from a label."""
    module_policy = load()["verification"]
    requirement = {
        "kind": module.get("kind") or "build",
        "file_write": True,
        "risk": module.get("risk") or "low",
        "flags": list(module.get("flags") or []),
        "permissions": bool(module.get("permissions")),
        "budget": bool(module.get("budget")),
        "privacy": bool(module.get("privacy")),
        "release": bool(module.get("release")),
    }
    if module_policy is not None:
        return module_policy.evaluate(requirement)
    level = "L1"
    reasons = ["writes files"]
    if str(requirement["risk"]).lower() in ("high", "critical") or any(
            [requirement["permissions"], requirement["budget"],
             requirement["privacy"], requirement["release"]]):
        level = "L2"
        reasons.append("sensitive scope or high risk")
    return {"schema": "s09.verification-policy/1", "level": level,
            "independent_review_required": level == "L2",
            "local_test_required": True, "reasons": reasons}
