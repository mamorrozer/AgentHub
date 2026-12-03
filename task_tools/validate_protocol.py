#!/usr/bin/env python3
"""Validate the two C-workflow artifacts against the N02 task protocol.

This reuses ``engine/task_protocol.py`` instead of inventing a second schema
system.  Structural validity is not a business pass: it only says the artifact
is well-formed and the objective checks declared by the protocol pass.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path.cwd()
TREE = Path(os.environ.get("AGENTHUB_HOME") or "")


def main() -> int:
    engine = TREE / "engine"
    if not (engine / "task_protocol.py").is_file():
        raise SystemExit("AGENTHUB_HOME does not point at an AgentHub tree")
    sys.path.insert(0, str(engine))
    import task_protocol  # noqa: WPS433

    results = ROOT / "results"
    req = json.loads((results / "requirement_analysis.json").read_text(encoding="utf-8-sig"))
    cases = json.loads((results / "test_cases.json").read_text(encoding="utf-8-sig"))
    errors = []
    checks = []
    try:
        task_protocol.validate_output_schema(
            "requirement_analysis", "requirement_analysis/v1", req)
        checks.append({"task": "requirement_analysis", "schema": "ok"})
    except Exception as exc:  # noqa: BLE001
        errors.append("requirement_analysis: %s" % exc)
    try:
        task_protocol.validate_output_schema(
            "test_case_design", "test_case_design/v1", cases)
        records = task_protocol.run_acceptance_checks(
            "test_case_design", task_protocol.required_checks("test_case_design"),
            cases, {"requirement_ids": ["REQ-01", "REQ-02"],
                    "ambiguity_ids": ["REQ-02"]})
        checks.append({"task": "test_case_design", "schema": "ok",
                       "objective_checks": records})
        for record in records:
            if not record.get("ok"):
                errors.append("check %s: %s" % (record.get("name"), record.get("detail")))
    except Exception as exc:  # noqa: BLE001
        errors.append("test_case_design: %s" % exc)
    doc = {"schema": "n04.protocol-validation/1",
           "protocol": "ah-cli-artifact/1",
           "ok": not errors,
           "errors": errors,
           "checks": checks}
    (results / "protocol_validation.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"ok": doc["ok"], "errors": errors}, ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
