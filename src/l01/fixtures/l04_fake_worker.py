# -*- coding: utf-8 -*-
"""L01 fixture worker used by the L04 integration acceptance.

This is not an online model adapter.  It declares ``FIXTURE = True`` so the
L04 transport refuses to treat it as a real worker, writes a deterministic
artifact inside the project, and returns the L01 adapter envelope with a real
SHA-256.  Local checks in L04 re-read and verify that file.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ADAPTER_INTERFACE = "agenthub.adapter/1"
CLIENT = "l01-fake"
FIXTURE = True


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def execute_step(request: dict) -> dict:
    project = Path(request["project"]).resolve()
    step_id = str(request.get("step_id") or "STEP-01")
    rel = "src/value.txt"
    expected = [str(p) for p in (request.get("expected_artifacts") or [])]
    if expected:
        rel = expected[0].lstrip("/").replace("\\", "/")
    target = (project / rel).resolve()
    if project not in target.parents and target != project:
        return {"status": "FAILED", "reason_code": "PATH_ESCAPE",
                "detail": rel, "launch_started": True, "artifacts": []}
    target.parent.mkdir(parents=True, exist_ok=True)
    value = "l01-fixture:%s\n" % step_id
    target.write_text(value, encoding="utf-8")
    artifact = {"path": rel, "sha256": _sha(target), "bytes": target.stat().st_size}
    evidence = project / "results" / ("l04_%s.json" % step_id)
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps({
        "schema": "l01.l04.fixture-result/1",
        "client": CLIENT,
        "fixture": True,
        "step_id": step_id,
        "artifact": artifact,
        "network_calls": 0,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "status": "RESULT_READY",
        "reason_code": "",
        "detail": "L01 fixture worker wrote a deterministic artifact",
        "launch_started": True,
        "launch_evidence": "local fixture process; zero network calls",
        "fixture": True,
        "simulated": True,
        "network_calls": 0,
        "artifacts": [artifact, {"path": str(evidence.relative_to(project)).replace("\\", "/"),
                                 "sha256": _sha(evidence), "bytes": evidence.stat().st_size}],
    }
