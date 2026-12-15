"""Read-only preflight and independent result checks for the one-shot CLI."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .storage import sha256_file, utc_now

TIER = "LOCAL_TRUSTED_OWNER"
OUTPUT = "outputs/verify_note.txt"
SOURCE = "src/sample_math.py"
SAMPLE = "def add(a: int, b: int) -> int:\n    return a + b\n"
PROMPT = "Read inputs/sample_math.py and write outputs/verify_note.txt containing only OK."
SOURCE_HASH = hashlib.sha256(SAMPLE.encode()).hexdigest()
CLAIM = "verification_attempt.json"
REPORT = "verification_report.json"


def regular(work, rel):
    path = work / rel
    return (path.is_file() and path.resolve() == path
            and path.stat().st_nlink == 1)


def binding_error(work, plan, provider, model):
    key = "antigravity" if provider == "antigravity-cli" else "codex"
    profile = f".agenthub_personal/workers/{key}.json"
    if (plan.get("schema") != "agenthub.provider-verify-plan/1"
            or plan.get("work_dir") != str(work)
            or plan.get("worker_profile_path") != str(work / profile)
            or not regular(work, "verify_plan.json") or not regular(work, profile)
            or plan.get("expected_output") != OUTPUT
            or plan.get("provider") != provider or plan.get("model") != model
            or plan.get("execution_tier") != TIER
            or type(plan.get("max_launches")) is not int or plan["max_launches"] != 1
            or plan.get("retry") != "FORBIDDEN" or plan.get("live_call_made") is not False):
        return "VERIFICATION_PLAN_MISMATCH"
    if (not regular(work, SOURCE) or plan.get("input_sha256") != SOURCE_HASH
            or sha256_file(work / SOURCE).lower() != SOURCE_HASH):
        return "VERIFICATION_INPUT_CHANGED"
    if any(os.path.lexists(work / p) for p in (CLAIM, REPORT)):
        return "VERIFICATION_ATTEMPT_EXISTS"
    if os.path.lexists(work / OUTPUT) or (work / "outputs").resolve() != work / "outputs":
        return "VERIFICATION_OUTPUT_NOT_FRESH"
    return None


def budget(work, client):
    """Never seed a ledger or call the write-capable quota gateway here."""
    from agenthub_cost.buckets import bucket_for
    bucket = bucket_for(client)
    db = work / ".agenthub_personal" / "state" / "quota.sqlite3"
    result = {"bucket": bucket, "role": "execute", "remaining": None}
    if not db.is_file() or db.resolve() != db:
        return dict(result, state="NO_LOCAL_LEDGER")
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            row = conn.execute('SELECT "limit",reserved,spent FROM quota_buckets '
                               'WHERE client=? AND role=?', (bucket, "execute")).fetchone()
        if row is not None:
            limit, reserved, spent = row
            return dict(result, state="OBSERVED", limit=limit, reserved=reserved, spent=spent,
                        remaining=limit - reserved - spent if limit >= 0 else None)
    except sqlite3.Error:
        return dict(result, state="UNREADABLE")
    return dict(result, state="NO_BUCKET")


def inspect(work, provider, model, effort):
    from l01 import bridge, registry
    from personal import authorization
    from .host_trust import verify_host_trust
    key = registry.canonical(provider)
    client = registry.spec(key).client_id
    report = {"schema": "agenthub.provider-check/1", "provider": provider, "model": model,
              "work_dir": str(work), "model_requests": 0, "execution_authorized": False,
              "status": "BLOCKED", "blockers": []}
    errors = report["blockers"]
    try:
        if not regular(work, "verify_plan.json"):
            errors.append("VERIFICATION_PLAN_REQUIRED")
            return report
        plan = json.loads((work / "verify_plan.json").read_text(encoding="utf-8"))
        error = binding_error(work, plan, provider, model)
        if error:
            errors.append(error)
            return report
        cfg = bridge._worker_config(work, key)
        if plan.get("budget_approval") != "OWNER_APPROVED_SEPARATELY":
            errors.append("USER_BUDGET_REQUIRED")
        if (cfg.get("enabled") is not True or cfg.get("test_only") is not False
                or cfg.get("execution_tier") != TIER or cfg.get("real_mode") is not True
                or cfg.get("real_preflight_approved") is not True or cfg.get("model") != model
                or cfg.get("retry_policy") != "FORBIDDEN"):
            errors.append("LOCAL_OWNER_PREFLIGHT_NOT_APPROVED")
        if key == "codex" and cfg.get("auth_mode") not in (
                "chatgpt_oauth", "api_key", "third_party_provider"):
            errors.append("AUTH_MODE_REQUIRED")
        trust = verify_host_trust(provider=provider)
        if not trust.get("ok") or trust.get("trust_profile") != TIER:
            errors.append(trust.get("code") if not trust.get("ok") else "LOCAL_OWNER_TRUST_NOT_READY")
        executable = Path(cfg.get("executable") or "")
        if not (executable.is_absolute() and executable.is_file() and
                sha256_file(executable).lower() == str(cfg.get("executable_sha256")).lower()):
            errors.append("OWNER_PIN_REQUIRED")
        runtime = bridge._runtime(cfg, key, test_only=False)
        if not runtime["verified"]["execute"]:
            errors.append("RUNTIME_UNVERIFIED")
        decision = authorization.evaluate(project=work, client=client, model=model, entrypoint="cli",
                                           origin="cli", role="execute", required_capabilities=("text",),
                                           reasoning_effort=effort, runtime=runtime, discovery={"clients": {}})
        report["policy_code"] = decision["code"]
        if not decision.get("allowed") and decision["code"] not in errors:
            errors.append(decision["code"])
        info = budget(work, client)
        report["budget"] = info
        if info["remaining"] != 1 or info.get("reserved") != 0:
            errors.append("ONE_LAUNCH_BUDGET_REQUIRED")
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        errors.append("VERIFICATION_STATE_INVALID")
    if not errors:
        report["status"] = "PREFLIGHT_ONLY"
    return report


def claim(work, request):
    # Persist before dispatch. An interrupted or uncertain attempt is never replayed.
    receipt = {key: request[key] for key in ("task_id", "attempt_id", "run_id", "model", "client_id")}
    receipt.update(claimed_at=utc_now(), plan_sha256=sha256_file(work / "verify_plan.json"))
    with (work / CLAIM).open("x", encoding="utf8") as stream:
        json.dump(receipt, stream)
        stream.flush()
        os.fsync(stream.fileno())


def verify_result(work, request, result):
    if result.get("status") != "RESULT_READY":
        return result.get("reason_code") or "RESULT_NOT_READY"
    if (result.get("test_only") is not False or result.get("execution_tier") != TIER
            or result.get("attempt_id") != request["attempt_id"]
            or result.get("task_id") != request["task_id"]
            or result.get("run_id") != request["run_id"]
            or result.get("launch_started") is not True
            or (((result.get("launch") or {}).get("data") or {}).get("launch") or {}).get(
                "host_fact_verified") is not True):
        return "LAUNCH_EVIDENCE_UNVERIFIED"
    if result.get("reported_model") != request["model"] or result.get("model_match") is not True:
        return "MODEL_EVIDENCE_UNVERIFIED"
    settlement = result.get("quota_settlement") or {}
    if settlement.get("settled") is not True or settlement.get("action") != "consume":
        return "QUOTA_SETTLEMENT_UNVERIFIED"
    if not regular(work, OUTPUT) or (work / OUTPUT).stat().st_size > 4:
        return "VERIFICATION_ARTIFACT_INVALID"
    raw = (work / OUTPUT).read_bytes()
    if raw not in (b"OK", b"OK\n", b"OK\r\n"):
        return "VERIFICATION_ARTIFACT_INVALID"
    digest = hashlib.sha256(raw).hexdigest()
    for name in ("publish", "verify"):
        block = result.get(name) or {}
        records = [r for r in block.get("artifacts", []) if r.get("path") == OUTPUT]
        if (block.get("ok") is not True or len(records) != 1
                or records[0].get("verified") is not True or records[0].get("sha256") != digest):
            return "VERIFICATION_ARTIFACT_MISMATCH"
    return None


def one_charge(before, after):
    return (before.get("state") == after.get("state") == "OBSERVED"
            and before["bucket"] == after["bucket"]
            and before["limit"] == after["limit"]
            and before["reserved"] == after["reserved"] == 0
            and before["spent"] + 1 == after["spent"]
            and after["remaining"] == 0)
