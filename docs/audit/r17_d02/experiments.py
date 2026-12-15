"""R17-D02 raw experiments: multi-process races, crash windows, replay.

Run:
    python -B audit/r17_d02/experiments.py --out audit/r17_d02/evidence/experiments.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _child(code: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO)
    return subprocess.run(
        [sys.executable, "-B", "-c", code, *args], cwd=str(REPO), env=env,
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)


def race_release_vs_commit(iterations: int = 8) -> dict:
    from tools.engineering_ops.quota_state import QuotaState

    child = r"""
import json, os, sys
from tools.engineering_ops.quota_state import QuotaState
db, rid, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
q = QuotaState(db)
try:
    if mode == "release":
        out = q.release_not_started(rid, reason="RACE", evidence="race fixture")
    else:
        out = q.commit(rid, usage={"input_tokens": 1})
    print(json.dumps(out))
finally:
    q.close()
"""
    outcomes = []
    winners = []
    for index in range(iterations):
        tmp = tempfile.TemporaryDirectory()
        db = Path(tmp.name) / "quota.db"
        q = QuotaState(db)
        q.seed_budget("fake", "execute", 1)
        rid = q.reserve(client="fake", role="execute", entrypoint="test",
                        project="tmp", operation_kind="model_call",
                        request_key="race-%d" % index)["reservation_id"]
        q.begin_launch(rid)
        q.close()
        procs = []
        for mode in ("release", "commit"):
            for _ in range(4):
                procs.append(subprocess.Popen(
                    [sys.executable, "-B", "-c", child, str(db), str(rid), mode],
                    cwd=str(REPO), env=dict(os.environ, PYTHONPATH=str(REPO)),
                    text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=60)
            if proc.returncode != 0:
                raise RuntimeError("race child failed: %s" % err)
            results.append(json.loads(out.strip().splitlines()[-1]))
        q = QuotaState(db)
        bucket = q.snapshot()["buckets"][0]
        view = q.reservation_state(rid)
        q.close()
        ok = [item for item in results if item.get("ok") and not item.get("already_settled")]
        winners.append(len(ok))
        outcomes.append({
            "iteration": index,
            "winners": len(ok),
            "final_state": view["state"],
            "spent": bucket["spent"],
            "reserved": bucket["reserved"],
            "remaining": bucket["remaining"],
        })
        tmp.cleanup()
    return {
        "experiment": "release_vs_commit_race",
        "iterations": iterations,
        "all_single_winner": all(item["winners"] == 1 for item in outcomes),
        "all_balanced": all(
            item["spent"] + item["reserved"] + item["remaining"] == 1
            for item in outcomes),
        "samples": outcomes,
    }


def daily_last_slot_race(processes: int = 8) -> dict:
    data = Path(tempfile.mkdtemp(prefix="r17-d02-daily-race-"))
    os.environ["AGENTHUB_DATA_DIR"] = str(data)
    import agenthub_data_root
    agenthub_data_root.reset_entries()
    from agenthub_workers import host_trust, trust_policy
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    host_trust.provision_local_owner_trust(
        data, backend=backend, allowed_providers=["fake"],
        acknowledgement=host_trust.expected_acknowledgement(backend))
    root = trust_policy.add_trust_root(
        Path(tempfile.mkdtemp(prefix="r17-d02-daily-root-")), providers=["fake"],
        auto_allow_models=["fake"], daily_auto_limit=1, data_root=data)
    child = r"""
import json, sys
from agenthub_workers import trust_policy
try:
    snap = trust_policy.consume_daily_budget(
        sys.argv[1], 1, project=sys.argv[2], provider="fake", model="fake",
        tier="TIER_1", operation_kind="coding", debit_id=sys.argv[3], attempt_id=sys.argv[3])
    print(json.dumps({"ok": True, "snapshot": snap}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": type(exc).__name__ + ": " + str(exc)}))
"""
    procs = [subprocess.Popen(
        [sys.executable, "-B", "-c", child, root["root_id"], str(data), "d-%d" % i],
        cwd=str(REPO), env=dict(os.environ, PYTHONPATH=str(REPO), AGENTHUB_DATA_DIR=str(data)),
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for i in range(processes)]
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        if proc.returncode != 0:
            raise RuntimeError("daily child failed: %s" % err)
        results.append(json.loads(out.strip().splitlines()[-1]))
    doc = json.loads(trust_policy.daily_budget_path(data).read_text(encoding="utf-8-sig"))
    entry = next(iter(doc["roots"].values()))
    return {
        "experiment": "daily_last_slot_race",
        "processes": processes,
        "successes": sum(1 for item in results if item["ok"]),
        "failures": sum(1 for item in results if not item["ok"]),
        "ledger_used": entry["used"],
        "debits_recorded": len(entry.get("debits") or {}),
    }


def crash_after_start_before_settle() -> dict:
    from tools.engineering_ops.quota_state import QuotaState

    tmp = tempfile.TemporaryDirectory()
    db = Path(tmp.name) / "quota.db"
    q = QuotaState(db)
    q.seed_budget("fake", "execute", 1)
    rid = q.reserve(client="fake", role="execute", entrypoint="test",
                    project="tmp", operation_kind="model_call",
                    request_key="crash-after-start")["reservation_id"]
    q.begin_launch(rid)
    q.close()
    child = r"""
import os, sys
from tools.engineering_ops.quota_state import QuotaState
q = QuotaState(sys.argv[1])
q.confirm_started(int(sys.argv[2]))
os._exit(73)
"""
    proc = _child(child, str(db), str(rid))
    q = QuotaState(db)
    before = q.reservation_state(rid)
    bucket_before = q.snapshot()["buckets"][0]
    refused = q.reconcile_uncertain_reservations(
        reservation_id=rid, outcome="released", evidence="no receipt",
        allow_launching=True)
    bucket_after_refusal = q.snapshot()["buckets"][0]
    charged = q.resolve(rid, "consumed", evidence="started; charge conservatively")
    final = q.reservation_state(rid)
    bucket_final = q.snapshot()["buckets"][0]
    q.close()
    tmp.cleanup()
    return {
        "experiment": "crash_after_start_before_settle",
        "child_exit": proc.returncode,
        "before": {"state": before["state"], "phase": before["phase"],
                   "started_audit": before["started_audit"],
                   "spent": bucket_before["spent"], "reserved": bucket_before["reserved"]},
        "released_refused": refused["reservation_ids"] == [] and refused["skipped_started"] == [rid],
        "after_refusal_reserved": bucket_after_refusal["reserved"],
        "charged": charged.get("ok") is True,
        "final": {"state": final["state"], "phase": final["phase"],
                  "spent": bucket_final["spent"], "reserved": bucket_final["reserved"]},
    }


def crash_after_send_before_start() -> dict:
    from tools.engineering_ops.quota_state import QuotaState
    from agenthub_workers import host_trust, trust_policy

    tmp = tempfile.TemporaryDirectory()
    db = Path(tmp.name) / "quota.db"
    data = Path(tmp.name) / "data"
    data.mkdir()
    os.environ["AGENTHUB_DATA_DIR"] = str(data)
    import agenthub_data_root
    agenthub_data_root.reset_entries()
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    host_trust.provision_local_owner_trust(
        data, backend=backend, allowed_providers=["fake"],
        acknowledgement=host_trust.expected_acknowledgement(backend))
    trust_root = Path(tmp.name) / "root"
    trust_root.mkdir()
    trust = trust_policy.add_trust_root(
        trust_root, providers=["fake"], auto_allow_models=["fake"],
        daily_auto_limit=2, data_root=data)
    debit = trust_policy.consume_daily_budget(
        trust["root_id"], 2, project=tmp.name, provider="fake", model="fake",
        tier="TIER_1", operation_kind="coding", data_root=data,
        debit_id="crash-debit", attempt_id="att-crash")
    q = QuotaState(db)
    q.seed_budget("fake", "execute", 1)
    rid = q.reserve(client="fake", role="execute", entrypoint="test",
                    project="tmp", operation_kind="model_call",
                    request_key="crash-before-start")["reservation_id"]
    q.begin_launch(rid)
    q.close()
    child = r"""
import os, sys
from tools.engineering_ops.quota_state import QuotaState
q = QuotaState(sys.argv[1])
# simulate a process killed after mark_sent/begin_launch but before adapter.start
os._exit(74)
"""
    proc = _child(child, str(db))
    q = QuotaState(db)
    before = q.reservation_state(rid)
    bucket_before = q.snapshot()["buckets"][0]
    default = q.reconcile_uncertain_reservations(
        reservation_id=rid, outcome="released", evidence="host journal: never started")
    repaired = q.reconcile_uncertain_reservations(
        reservation_id=rid, outcome="released", evidence="host journal: never started",
        allow_launching=True)
    final = q.reservation_state(rid)
    bucket_final = q.snapshot()["buckets"][0]
    q.close()
    daily = trust_policy.refund_daily_debits_for_attempt(
        project=tmp.name, provider="fake", model="fake",
        attempt_id="att-crash", data_root=data)
    used_after = json.loads(
        trust_policy.daily_budget_path(data).read_text(encoding="utf-8-sig"))
    used_after = next(iter(used_after["roots"].values()))["used"]
    tmp.cleanup()
    return {
        "experiment": "crash_after_send_before_start",
        "child_exit": proc.returncode,
        "before": {"state": before["state"], "phase": before["phase"],
                   "spent": bucket_before["spent"], "reserved": bucket_before["reserved"]},
        "default_reconcile_refused": default["settled"] == 0,
        "targeted_reconcile_repaired": repaired["reservation_ids"] == [rid],
        "final": {"state": final["state"], "phase": final["phase"],
                  "spent": bucket_final["spent"], "reserved": bucket_final["reserved"]},
        "daily_refund_reconstructed": daily["count"],
        "daily_used_after": used_after,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()
    report = {
        "python": sys.version.split()[0],
        "release_vs_commit": race_release_vs_commit(),
        "daily_last_slot": daily_last_slot_race(),
        "crash_after_start": crash_after_start_before_settle(),
        "crash_before_start": crash_after_send_before_start(),
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0 if (
        report["release_vs_commit"]["all_single_winner"]
        and report["release_vs_commit"]["all_balanced"]
        and report["daily_last_slot"]["successes"] == 1
        and report["daily_last_slot"]["ledger_used"] == 1
        and report["crash_after_start"]["released_refused"]
        and report["crash_after_start"]["charged"]
        and report["crash_before_start"]["default_reconcile_refused"]
        and report["crash_before_start"]["targeted_reconcile_repaired"]
        and report["crash_before_start"]["daily_refund_reconstructed"] == 1
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())