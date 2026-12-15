#!/usr/bin/env python3
"""Read-only preflight for a CLI artifact task (v0.2.3).

Computes the independent oracle answer, runs the CLI_ARTIFACT_WORKER gate and
builds the exact argv — WITHOUT reserving, acquiring a launch right or starting
any process.  Prints a JSON report for the operator to review before the single
permitted launch.

Usage:
    python -B -X utf8 tools/preflight_artifact.py \
        --task state/tasks/T-CLI-DB-01.json \
        --config configs/doubao_cli_artifact_T-CLI-DB-01.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from adapters import DoubaoAdapter
from artifact_tasks import compute_expected
from artifact_worker import ArtifactWorker
from config import load_models, load_routes, get_profile
from policy import normalize_budget
from router import Router


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--models", default=os.path.join(ROOT, "configs", "models.real.json"))
    args = parser.parse_args(argv)

    with open(args.task, "r", encoding="utf-8") as fh:
        task = json.load(fh)
    adapter = DoubaoAdapter(args.config)
    budget = normalize_budget(task.get("budget"))
    limits = adapter.artifact_limits()

    report = {"task_id": task.get("task_id"), "execution_mode": task.get("execution_mode"),
              "launched": False, "pid": None}
    try:
        input_rel, data_text, expected, spec_text = compute_expected(
            task, ROOT, limits.get("allowed_work_roots")
        )
    except Exception as exc:
        report.update({"status": "BLOCKED", "error_code": getattr(exc, "code", type(exc).__name__),
                       "error_summary": str(exc)})
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 4

    worker = ArtifactWorker(adapter)
    prepared = worker.prepare(task, "run-preflight-only", budget, expected,
                              data_text, spec_text, input_rel)
    report.update({
        "status": "PREFLIGHT_OK" if prepared["ok"] else "BLOCKED",
        "error_code": prepared["error_code"],
        "error_summary": prepared["error_summary"],
        "gate": prepared["gate"],
        "input_file": input_rel,
        "expected": prepared["expected"],
        "expected_sha256": prepared["expected_sha256"],
        "prompt_sha256": prepared["prompt_sha256"],
        "prompt_chars": prepared["prompt_chars"],
        "prompt_preview": prepared["prompt"][:400],
    })
    if prepared["ok"]:
        models = load_models(args.models)
        routes = load_routes()
        router = Router(models, routes, {"doubao-cli": adapter})
        decision = router.route(task)
        report["route"] = {k: decision.get(k) for k in
                           ("route_level", "decision", "adapter_id", "profile_name",
                            "model_id", "capability_status", "execution_mode")}
        work_dir = prepared["gate"]["work_dir"]
        report["argv"] = adapter.build_argv(task, work_dir, prompt="<built prompt>",
                                            execution_mode="CLI_ARTIFACT_WORKER")
        report["work_dir"] = work_dir
        report["permission_mode"] = prepared["gate"]["permission_mode"]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if prepared["ok"] else 4


if __name__ == "__main__":
    sys.exit(main())
