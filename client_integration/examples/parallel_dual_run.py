# -*- coding: utf-8 -*-
"""Two real adapters in parallel, each with an independent TASK27 bridge.

This example extends ``single_realmodel_run.py`` to the parallel case required
by TASK30: two different client_ids are dispatched to a 2-worker
ThreadPoolExecutor at the same time.  Every worker owns a separate bridge and
state_root under ``evidence/parallel-<stamp>/<client_id>/`` so no SQLite DB,
launch grant or worker state is shared.  Wall-clock intervals around each
``run_task`` call are recorded and their overlap is computed as proof that the
two real model requests were in flight concurrently.
"""
from __future__ import annotations

import concurrent.futures
import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402
from client_integration.personal_local import (  # noqa: E402
    PersonalLocalPolicy, load_clients, create_personal_local_adapter,
    unavailable_handoffs,
)
from client_integration.pipeline import (  # noqa: E402
    make_task, run_task, collect_summary,
)

# Doubao is already proven to produce a verified artifact.  opencode-cli-b is
# the unverified second candidate; a quota/login failure is recorded as-is.
DEFAULT_CLIENT_IDS = ("doubao-cli", "opencode-cli-b")


def _bridge_summary(evidence: dict) -> dict:
    """Compact, JSON-safe summary of one bridge's durable evidence."""
    calls = evidence.get("calls") or []
    launches = evidence.get("launch_facts") or []
    ats = [c.get("at") for c in calls if isinstance(c.get("at"), (int, float))]
    return {
        "bridge_id": evidence.get("bridge_id"),
        "is_host_broker": evidence.get("is_host_broker"),
        "test_only": evidence.get("test_only"),
        "backend_id": evidence.get("backend_id"),
        "db_path": evidence.get("db_path"),
        "journal_path": evidence.get("journal_path"),
        "work_root": evidence.get("work_root"),
        "calls_count": len(calls),
        "first_call_epoch": min(ats) if ats else None,
        "last_call_epoch": max(ats) if ats else None,
        "launch_fact_count": len(launches),
        "launch_ids": sorted(
            str(item.get("launch_id")) for item in launches
            if isinstance(item, dict) and item.get("launch_id")
        ),
    }


def _failure_reason(result: dict | None) -> str | None:
    """Locate the first terminal non-OK stage of a run result."""
    if not result:
        return None
    for key in ("doctor", "prepare", "start"):
        op = result.get(key) or {}
        if op.get("status") in {"BLOCKED", "REJECTED", "FAILED", "UNCERTAIN"}:
            return "%s/%s" % (key, op.get("reason_code") or op.get("status"))
    polls = result.get("polls") or []
    if polls and result.get("final_status") != "RESULT_READY":
        last = polls[-1] or {}
        return "poll/%s" % (last.get("reason_code") or last.get("status"))
    collected = result.get("collect_artifacts") or {}
    if collected.get("status") != "RESULT_READY":
        return "collect_artifacts/%s" % (
            collected.get("reason_code") or collected.get("status"))
    if result.get("final_status") != "RESULT_READY":
        return "final/%s" % result.get("final_status")
    return None


def _collect_summary_safe(result: dict) -> tuple[dict | None, str | None]:
    """Call the canonical collector, tolerating the real artifact data shape.

    The real adapters return ``collect_artifacts.data.artifacts`` as a dict
    wrapping an ``artifacts`` list.  If the collector cannot handle that shape,
    normalise a *copy* of the result and retry so the canonical collector can
    be reused without mutating the captured evidence.
    """
    try:
        return collect_summary(result), None
    except (AttributeError, TypeError):
        pass
    normalized = dict(result)
    collected = dict(result.get("collect_artifacts") or {})
    data = dict(collected.get("data") or {})
    artifacts = data.get("artifacts")
    if isinstance(artifacts, dict) and isinstance(artifacts.get("artifacts"), list):
        data["artifacts"] = artifacts["artifacts"]
    collected["data"] = data
    normalized["collect_artifacts"] = collected
    return collect_summary(normalized), "normalized_artifacts_shape"


def _run_one(client_id: str, stamp: str, base: Path, clients: dict,
             policy: PersonalLocalPolicy) -> dict:
    """Run exactly one client once, with its own bridge and state root."""
    client_dir = base / client_id
    client_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "client_id": client_id,
        "evidence_dir": str(client_dir),
        "bridge_id": None,
        "task_id": None,
        "run_id": None,
        "started_epoch": None,
        "finished_epoch": None,
        "pipeline_started_epoch": None,
        "pipeline_finished_epoch": None,
        "summary": None,
        "failure_reason": None,
        "final_status": None,
        "error": None,
        "bridge": None,
    }
    bridge = None
    try:
        bridge = Task27HostBrokerBridge(
            root=client_dir / "bridge",
            state_root=client_dir / "state",
            bridge_id="BR-PAR-%s-%s" % (client_id.upper().replace("-", ""), stamp),
        )
        record["bridge_id"] = bridge.bridge_id
        adapter = create_personal_local_adapter(
            client_id, clients, policy, bridge, client_dir / "state")
        task = make_task(
            task_id="TASK-PAR-%s-%s" % (client_id.upper().replace("-", ""), stamp),
            run_id="RUN-PAR-%s-%s" % (client_id.upper().replace("-", ""), stamp),
            prompt="Compute 17 + 25. Return only the integer result.",
            answer=42,
            client_id=client_id,
        )
        record["task_id"] = task["task_id"]
        record["run_id"] = task["run_id"]

        # Wall-clock interval around the whole adapter lifecycle.  Both workers
        # execute this block inside one 2-worker ThreadPoolExecutor.
        started = time.time()
        record["started_epoch"] = started
        try:
            result = run_task(
                adapter, task,
                install_agent=client_id.startswith("opencode"),
            )
        finally:
            record["finished_epoch"] = time.time()

        record["result"] = result
        # final_status must come from the real pipeline result even when the
        # reporting helper hits a shape mismatch.
        record["final_status"] = result.get("final_status")
        record["failure_reason"] = _failure_reason(result)
        record["pipeline_started_epoch"] = result.get("started_epoch")
        record["pipeline_finished_epoch"] = result.get("finished_epoch")
        summary, note = _collect_summary_safe(result)
        record["summary"] = summary
        if note:
            record["summary_note"] = note
        (client_dir / "run_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # keep evidence even when dispatch itself breaks
        if record["finished_epoch"] is None:
            record["finished_epoch"] = time.time()
        record["error"] = "%s: %s" % (type(exc).__name__, exc)
        record["failure_reason"] = "dispatch_error/%s" % type(exc).__name__
        record["final_status"] = "DISPATCH_ERROR"
        record["traceback"] = traceback.format_exc()
    finally:
        if bridge is not None:
            try:
                full = bridge.evidence()
                record["bridge"] = _bridge_summary(full)
                (client_dir / "bridge_evidence.json").write_text(
                    json.dumps(full, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
    return record


def _overlap(a: dict, b: dict) -> dict:
    """Compute interval overlap from two worker wall-clock intervals."""
    a0, a1 = a.get("started_epoch"), a.get("finished_epoch")
    b0, b1 = b.get("started_epoch"), b.get("finished_epoch")
    if None in (a0, a1, b0, b1):
        return {"is_overlapping": False, "overlap_seconds": 0.0,
                "reason": "missing interval bounds"}
    seconds = max(0.0, min(a1, b1) - max(a0, b0))
    return {
        "is_overlapping": seconds > 0,
        "overlap_seconds": round(seconds, 3),
        "overlap_interval": [max(a0, b0), min(a1, b1)] if seconds > 0 else None,
        "measurement": "wall-clock around run_task() inside each worker thread",
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    client_ids = tuple(args) if len(args) == 2 else DEFAULT_CLIENT_IDS
    if len(client_ids) != 2 or client_ids[0] == client_ids[1]:
        raise SystemExit("usage: parallel_dual_run.py [CLIENT_A CLIENT_B] (distinct)")

    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    base = ROOT / "evidence" / ("parallel-" + stamp)
    base.mkdir(parents=True, exist_ok=True)

    def _fallback(cid: str, reason: str) -> dict:
        return {
            "client_id": cid,
            "started_epoch": None,
            "finished_epoch": None,
            "final_status": "DISPATCH_ERROR",
            "failure_reason": reason,
            "error": None,
        }

    clients: dict = {}
    policy = None
    records = {cid: _fallback(cid, "no_result_captured") for cid in client_ids}
    fatal = None
    try:
        clients = load_clients()
        policy = PersonalLocalPolicy()
        # Both futures are submitted before either is awaited: real concurrency.
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="ah-parallel") as pool:
            futures = {
                pool.submit(_run_one, cid, stamp, base, clients, policy): cid
                for cid in client_ids
            }
            for future in concurrent.futures.as_completed(futures):
                cid = futures[future]
                try:
                    records[cid] = future.result()
                except Exception as exc:  # defensive: _run_one already catches
                    records[cid] = _fallback(
                        cid, "future_error/%s" % type(exc).__name__)
                    records[cid]["error"] = str(exc)
                    records[cid]["traceback"] = traceback.format_exc()
    except Exception as exc:
        fatal = "%s: %s" % (type(exc).__name__, exc)
        for cid in client_ids:
            records[cid] = _fallback(cid, "fatal_error/%s" % type(exc).__name__)
    finally:
        # Write evidence unconditionally: success, client failure, quota
        # exhaustion or a dispatch exception still leaves a full record.
        runs = [records[cid] for cid in client_ids]
        a, b = runs[0], runs[1]
        overlap = _overlap(a, b)
        all_ready = all(r.get("final_status") == "RESULT_READY" for r in runs)
        exit_code = 0 if all_ready else 1

        evidence = {
            "schema": "agenthub.client-integration.parallel-run/1",
            "stamp": stamp,
            "client_ids": list(client_ids),
            "policy": policy.describe() if policy is not None else None,
            "clients": clients,
            "runs": runs,
            "parallelism": {
                "executor": "concurrent.futures.ThreadPoolExecutor",
                "max_workers": 2,
                "both_submitted_before_await": True,
                "client_ids": list(client_ids),
                "started_epoch": {r["client_id"]: r.get("started_epoch") for r in runs},
                "finished_epoch": {r["client_id"]: r.get("finished_epoch") for r in runs},
                **overlap,
            },
            "bridge_evidence": {
                r["client_id"]: r.get("bridge") for r in runs
            },
            "unavailable_handoffs": (
                unavailable_handoffs(clients) if clients.get("clients") else {}),
            "all_result_ready": all_ready,
            "exit_code": exit_code,
        }
        if fatal:
            evidence["fatal_error"] = fatal
        path = base / "parallel_run.json"
        path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

        print(json.dumps({
            "evidence": str(path),
            "client_ids": list(client_ids),
            "final_status": {r["client_id"]: r.get("final_status") for r in runs},
            "failure_reason": {r["client_id"]: r.get("failure_reason") for r in runs},
            "is_overlapping": overlap["is_overlapping"],
            "overlap_seconds": overlap["overlap_seconds"],
            "all_result_ready": all_ready,
            "exit_code": exit_code,
        }, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
