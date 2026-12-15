"""Offline fixture for R17-D02 transaction/quota consistency experiments.

No real provider, no real budget, no network.  Each fixture owns a temporary
project, a temporary AgentHub data root and a fake Host broker that only returns
scripted launch envelopes.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

DEFAULT_PROVIDER = "antigravity-cli"
DEFAULT_MODEL = "claude-sonnet-5-5-medium"


class DummyBroker:
    is_host_broker = True
    supports_real_mode = True
    test_only = False

    def doctor(self):
        return {
            "status": "READY", "reason_code": "OK",
            "trust_profile": "LOCAL_TRUSTED_OWNER",
            "execution_mode": "LOCAL_TRUSTED_OWNER",
            "isolation_claim": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
            "test_only": False, "protocol_test_only": False,
            "host_fact_verification": "VERIFIED",
            "local_owner_ready": True,
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "production_eligible": False,
            "key_provider_kind": "windows_dpapi" if os.name == "nt" else "posix_mode0600_local",
        }


class ScriptedAdapter:
    """Bridge-level fake adapter with a scripted start envelope and poll tail."""

    start_envelope = {"status": "BLOCKED", "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                      "reason_detail": "broker refused before spawning a process"}
    polls = [{"status": "FAILED", "reason_code": "PROVIDER_ERROR"}]
    stdout_lines: list[str] = []
    reconcile_envelope = {"status": "UNCERTAIN", "reason_code": "RECONCILE_UNKNOWN"}

    def __init__(self, cfg, run_root_base):
        self.cfg = cfg
        self.run_root_base = Path(run_root_base)
        self.poll_index = 0

    def _run_root(self, task):
        return self.run_root_base / str(task["run_id"])

    def _state_for(self, task):
        rr = self._run_root(task)
        return SimpleNamespace(get=lambda: {
            "status": "RUNNING", "stdout_path": str(rr / "stdout.log"),
            "stderr_path": str(rr / "stderr.log")})

    def prepare(self, task):
        rr = self._run_root(task)
        rr.mkdir(parents=True, exist_ok=True)
        (rr / "stdout.log").write_text(
            "".join(line.rstrip("\n") + "\n" for line in self.stdout_lines),
            encoding="utf-8")
        (rr / "stderr.log").write_text("", encoding="utf-8")
        return {"status": "PREPARED"}

    def start(self, task):
        return dict(self.start_envelope)

    def poll(self, task):
        index = min(self.poll_index, len(self.polls) - 1)
        self.poll_index += 1
        return dict(self.polls[index])

    def reconcile(self, task):
        return dict(self.reconcile_envelope)

    def cancel(self, task):
        return {"status": "CANCELLED", "reason_code": "TIMEOUT"}

    def collect_artifacts(self, task):
        return {"status": "COLLECTED"}


def _patch_adapter(adapter_cls):
    from contextlib import ExitStack
    from l01 import bridge

    def factory(key, cfg, broker_obj, state_root, gate):
        return adapter_cls(cfg, state_root / "runs")

    stack = ExitStack()
    stack.enter_context(mock.patch.object(bridge, "_adapter", side_effect=factory))
    stack.enter_context(mock.patch("l01.runtime_probe.valid", return_value=True))
    stack.enter_context(mock.patch(
        "agenthub_workers.provider_config.get_provider_override", return_value={}))
    return stack


class Fixture:
    def __init__(self, *, provider=DEFAULT_PROVIDER, model=DEFAULT_MODEL,
                 daily_limit=50, auto_allow=True):
        self.provider = provider
        self.model = model
        self.root = Path(tempfile.mkdtemp(prefix="r17-d02-"))
        self.data = self.root / "data"
        self.data.mkdir()
        self.proj = self.root / "proj"
        (self.proj / "src").mkdir(parents=True)
        (self.proj / "src" / "a.c").write_text("int main(){return 0;}\n", encoding="utf-8")
        import agenthub_data_root
        agenthub_data_root.reset_entries()
        os.environ["AGENTHUB_DATA_DIR"] = str(self.data)
        os.environ.pop("AGENTHUB_DATA_ROOT_MODE", None)
        os.environ.pop("AGENTHUB_TEST_DATA_ROOT", None)

        from agenthub_workers import host_trust, owner_lease, trust_policy
        backend = "windows-job" if os.name == "nt" else "posix-process-group"
        host_trust.provision_local_owner_trust(
            self.data, backend=backend, allowed_providers=[provider],
            acknowledgement=host_trust.expected_acknowledgement(backend))
        if auto_allow:
            trust_policy.add_trust_root(
                self.root, providers=[provider], auto_allow_models=[model],
                daily_auto_limit=daily_limit, data_root=self.data)
        owner_lease.grant_lease(self.proj, providers=[provider], hours=8, data_root=self.data)

        workers = self.proj / ".agenthub_personal" / "workers"
        workers.mkdir(parents=True)
        (self.proj / ".agenthub_personal" / "worker_policy.json").write_text(json.dumps({
            "projects": {self.proj.name: {"enabled": True, "antigravity": {
                "enabled": True, "auth_status": "logged_in",
                "subscription_status": "available", "models": [model]}}},
        }), encoding="utf-8")
        from agenthub_workers.storage import sha256_file
        (workers / "antigravity.json").write_text(json.dumps({
            "enabled": True, "real_mode": True, "real_preflight_approved": True,
            "execution_tier": "LOCAL_TRUSTED_OWNER", "model": model,
            "timeout_seconds": 30, "executable": sys.executable,
            "executable_sha256": sha256_file(sys.executable),
        }), encoding="utf-8")
        from personal import quota
        quota.grant(str(self.proj), provider, "execute", 3)
        self._quota = quota

    def task(self, *, attempt_id="att-1", run_id="r-1", prompt="Review"):
        return {
            "project": str(self.proj), "task_id": "t-" + attempt_id,
            "plan_id": "p-" + attempt_id, "step_id": "s-" + attempt_id,
            "run_id": run_id, "attempt": 1, "attempt_id": attempt_id,
            "agent": "antigravity", "client_id": self.provider,
            "model": self.model, "role": "execute", "origin": "cli",
            "execution_tier": "LOCAL_TRUSTED_OWNER", "operation_kind": "coding",
            "budget": {"unit": "launches", "max_launches": 1},
            "prompt": prompt, "inputs": ["src/a.c"],
            "expected_artifacts": ["outputs/review_report.md"],
            "timeout_seconds": 30,
        }

    def _input_entries(self, task):
        entries = []
        for item in task.get("inputs") or []:
            if isinstance(item, str):
                target = self.proj / item
                import hashlib
                entries.append({
                    "path": item, "source_relpath": item.replace("\\", "/"),
                    "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                })
            else:
                entries.append(dict(item))
        return entries

    def run_bridge(self, adapter_cls, task=None, **kwargs):
        from l01 import bridge
        task = dict(task or self.task(), **kwargs)
        task["inputs"] = self._input_entries(task)
        with _patch_adapter(adapter_cls):
            return bridge.execute_step(task, broker=DummyBroker())

    def run_dispatch(self, adapter_cls, task=None, **kwargs):
        from agenthub_orchestration import dispatch
        task = dict(task or self.task(), **kwargs)
        task["inputs"] = self._input_entries(task)
        with _patch_adapter(adapter_cls):
            return dispatch.execute_owner_step(dict(task))

    def quota_view(self):
        import sqlite3
        db = self.proj / ".agenthub_personal" / "state" / "quota.sqlite3"
        conn = sqlite3.connect(db)
        try:
            bucket = conn.execute(
                "SELECT spent, reserved FROM quota_buckets WHERE client=? AND role='execute'",
                (self.provider,)).fetchone()
            reservations = conn.execute(
                "SELECT reservation_id, state, release_reason FROM reservations ORDER BY reservation_id").fetchall()
            lifecycle = conn.execute(
                "SELECT reservation_id, phase, outcome FROM reservation_lifecycle ORDER BY reservation_id").fetchall()
            audit = conn.execute(
                "SELECT action, reservation_id FROM audit ORDER BY rowid").fetchall()
        finally:
            conn.close()
        return {
            "spent": bucket[0] if bucket else None,
            "reserved": bucket[1] if bucket else None,
            "reservations": reservations,
            "lifecycle": lifecycle,
            "audit": audit,
        }

    def daily_used(self):
        path = self.data / "state" / "daily_auto_budget.json"
        if not path.is_file():
            return None
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        return {root_id: entry.get("used") for root_id, entry in (doc.get("roots") or {}).items()}

    def daily_entry(self):
        path = self.data / "state" / "daily_auto_budget.json"
        if not path.is_file():
            return None
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        roots = doc.get("roots") or {}
        return next(iter(roots.values()), None)

    def close(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)


def wait_for(predicate, *, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None