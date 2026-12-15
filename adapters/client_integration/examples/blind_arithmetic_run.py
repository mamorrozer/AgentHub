# -*- coding: utf-8 -*-
"""Blind real-model task: the answer is NOT pre-filled in the prompt.

FINAL-INTEGRATION requirement: use a real logged-in client (doubao-cli) on a
task with actual work, without pre-filling the final answer in the prompt, and
let an EXTERNAL computation judge the result (not the model's own claim).

Design:
  - The prompt asks the model to compute a generated arithmetic expression and
    write only the integer result to outputs/artifact.json.  No expected value
    is embedded in the prompt or in the artifact template.
  - The expected value is computed here by Python after the run, from the same
    operands, and compared with the artifact contents.  The model cannot see it.
  - Everything else (real process, Host launch fact verification, single-use
    grant, artifact hash/schema check) is reused from TASK27/TASK28 unchanged.

Usage:
  python examples/blind_arithmetic_run.py doubao-cli [left right]
  left/right default to 17 and 25.  Only already-authorized clients work;
  opencode-cli currently has exhausted free quota and is expected to fail.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402
from client_integration.personal_local import (  # noqa: E402
    PersonalLocalPolicy, load_clients, create_personal_local_adapter,
)
from client_integration.pipeline import run_task  # noqa: E402

# Reuse the TASK28 parser to read the model's final text without executing it.
sys.path.insert(0, str(ROOT / "vendor"))
from agenthub_workers.parsers import parse_doubao_stdout  # noqa: E402

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"


def make_blind_task(task_id, run_id, left, right, client_id):
    """Build a task whose prompt carries the expression but not the answer."""
    expression = "%d + %d" % (left, right)
    # Single line: the TASK27 argv validator rejects newline characters.
    prompt = (
        "Task %s. Compute %s by hand. "
        "Write exactly one file outputs/artifact.json containing only this JSON object "
        "(no markdown fence): "
        '{"schema":"%s","task_id":"%s","run_id":"%s","attempt_id":"%s",'
        '"status":"OK","result":{"answer":<the integer you computed>,'
        '"expression":"%s"}}. '
        "Do not guess; compute it. Then reply with the same JSON object as plain text."
    ) % (task_id, expression, ARTIFACT_SCHEMA, task_id, run_id,
         task_id + "-a1", expression)
    return {
        "task_id": task_id,
        "leader_task_id": task_id,
        "plan_id": "PL-BLIND",
        "step_id": "ST-BLIND-1",
        "run_id": run_id,
        "attempt_id": task_id + "-a1",
        "client_id": client_id,
        "prompt": prompt,
        "inputs": [],
        "expected_artifacts": [{
            "path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True}],
        "real_mode": True,
        "budget": {"unit": "launches", "max_launches": 1},
        "expression": expression,
        "external_judgement": True,  # keep custom prompt; do not pre-fill answer
        # No "answer" field: the expected value is computed externally below.
    }


def read_artifact(run_dir):
    """Read outputs/artifact.json from the adapter run directory, if present."""
    for path in sorted(run_dir.rglob("artifact.json")):
        try:
            return path, json.loads(path.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            continue
    return None, None


def read_model_text_answer(root, expected_task_id):
    """Read the model's final text via the TASK28 parser; no code execution.

    The artifact file may be missing (client sandbox failure) while the final
    text still states the computed answer.  This is recorded as a SEPARATE
    fact; it never changes the run-level result or the artifact verification.
    """
    for path in sorted(root.rglob("stdout.log")):
        text = path.read_text(encoding="utf-8", errors="replace")
        # allow_file_tools=True only for post-hoc text reading here; the parser
        # still validates every tool path against the run work directory.  The
        # run-level adapter used the strict profile and stayed REJECTED.
        parsed = parse_doubao_stdout(
            text, expected_task_id=expected_task_id,
            allow_file_tools=True, expected_cwd=str(path.parent / "work"))
        if not parsed.get("ok"):
            continue
        content = parsed.get("text") or ""
        # The model may return a JSON object or plain text "= 42".
        for obj in _extract_json_objects(content):
            if isinstance(obj, dict) and "result" in obj:
                answer = (obj.get("result") or {}).get("answer")
                if answer is not None:
                    return answer, str(path), "parsed_result_json"
        if "client-integration.blind" in content:
            return None, str(path), "text_without_parsable_answer"
    return None, None, "no_stdout"


def _extract_json_objects(text):
    """Small stdlib JSON-object scanner used only on untrusted model text."""
    import json as _json
    out, decoder = [], _json.JSONDecoder()
    index = 0
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text[start:])
        except ValueError:
            index = start + 1
            continue
        out.append(obj)
        index = start + end
    return out


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    client_id = argv[0] if argv else "doubao-cli"
    left = int(argv[1]) if len(argv) > 1 else 17
    right = int(argv[2]) if len(argv) > 2 else 25

    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    root = ROOT / "evidence" / ("blind-" + client_id + "-" + stamp)
    root.mkdir(parents=True, exist_ok=True)
    clients = load_clients()
    policy = PersonalLocalPolicy()
    bridge = Task27HostBrokerBridge(root=root / "bridge", state_root=root / "state")
    adapter = create_personal_local_adapter(
        client_id, clients, policy, bridge, root / "state")

    task_id = "TASK-BLIND-" + client_id.upper() + "-" + stamp
    run_id = "RUN-BLIND-" + client_id.upper() + "-" + stamp
    task = make_blind_task(task_id, run_id, left, right, client_id)
    result = run_task(adapter, task, install_agent=(client_id.startswith("opencode")))

    # External judgement: compute the answer here, never shown to the model.
    expected = left + right
    artifact_path, artifact = read_artifact(root / "state")
    artifact_answer = None
    if isinstance(artifact, dict):
        artifact_answer = (artifact.get("result") or {}).get("answer")
    text_answer, text_path, text_source = read_model_text_answer(root / "state", task_id)
    judgement = {
        "schema": "agenthub.client-integration.blind-judgement/1",
        "expression": task["expression"],
        "expected_answer_computed_externally": expected,
        "model_answer_from_artifact": artifact_answer,
        "model_answer_from_final_text": text_answer,
        "answer_correct_in_final_text": text_answer == expected,
        "judgement_source": "external Python computation (left + right), not model self-report",
        "final_text_source": text_path,
        "final_text_parse": text_source,
        "prompt_contains_answer": str(expected) in task["prompt"],
        "final_status": result.get("final_status"),
        "artifact_written": artifact_path is not None,
        "note": ("Model computation may be correct in final text while the run stays "
                 "REJECTED/ARTIFACT_MISSING because the client sandbox could not write "
                 "the artifact. These are separate facts; neither is fabricated."),
    }
    evidence = {
        "schema": "agenthub.client-integration.blind-run/1",
        "task": task,
        "policy": policy.describe(),
        "run": result,
        "bridge": bridge.evidence(),
        "artifact_path": str(artifact_path) if artifact_path else None,
        "judgement": judgement,
        "limitations": [
            "Only already-authorized clients; no Codex, no credentials, no permission changes.",
            "opencode-cli free quota exhausted; failure is expected, not retried.",
            "Cancellation leaves TASK27-frozen incomplete status (poll=UNKNOWN/reconcile=NOT_STARTED).",
        ],
    }
    path = root / "blind_run.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"evidence": str(path), "judgement": judgement,
                      "collect_artifacts": (result.get("collect_artifacts") or {}).get("status")},
                     ensure_ascii=False, indent=2))
    # Full success requires a RESULT_READY run WITH a verified artifact and a
    # correct answer.  A correct final text alone is recorded but not promoted.
    ok = (result.get("final_status") == "RESULT_READY"
          and text_answer == expected and not judgement["prompt_contains_answer"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
