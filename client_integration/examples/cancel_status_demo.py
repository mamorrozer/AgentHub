# -*- coding: utf-8 -*-
"""Real cancel / status-query demonstration through the TASK27 Host broker.

No model request is made: the launched process is a short local sleep.  That
exercises the real Windows Job Object cancel and reconcile paths without
consuming any client quota or touching credentials.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from client_integration.broker_bridge import (  # noqa: E402
    LAUNCH_REQUEST_SCHEMA, Task27HostBrokerBridge,
)


def main() -> int:
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    out = ROOT / "evidence" / ("cancel-status-" + stamp)
    out.mkdir(parents=True, exist_ok=True)
    bridge = Task27HostBrokerBridge(root=out / "bridge", state_root=out / "state")

    exe = Path(sys.executable).resolve()
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    request = {
        "schema": LAUNCH_REQUEST_SCHEMA,
        "argv": [str(exe), "-c", "import time; time.sleep(20)"],
        "cwd": str(work),
        "env": {},
        "timeout_seconds": 30,
        "task_id": "TASK-CANCEL-DEMO",
        "attempt_id": "TASK-CANCEL-DEMO-a1",
        "plan_id": "PL-LOCAL",
        "step_id": "ST-1",
        "run_id": "RUN-CANCEL-DEMO",
        "client_id": "local-sleep",
        "adapter_id": "bridge-direct",
    }

    prepared = bridge.prepare(request)
    started = bridge.start(prepared)
    launch_id = started.get("launch_id")
    handle = {"launch_id": launch_id} if launch_id else None
    cancelled = bridge.cancel(handle) if handle else {"status": "NOT_STARTED"}
    polled = bridge.poll(handle) if handle else {"state": "UNKNOWN"}
    reconciled = bridge.reconcile(handle) if handle else {"state": "UNKNOWN"}
    cleaned = bridge.cleanup(handle) if handle else {"state": "CLEANED"}

    payload = {
        "schema": "agenthub.client-integration.cancel-status/1",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "launched_process": "local python sleep (no model request, no quota use)",
        "prepare": {k: prepared.get(k) for k in
                    ("state", "prepared_id", "host_authorized", "executable_sha256")},
        "start": {
            "state": started.get("state"),
            "launch_id": launch_id,
            "pid": started.get("pid"),
            "host_fact_verified": started.get("host_fact_verified"),
        },
        "cancel": {
            "status": cancelled.get("status"),
            "state": cancelled.get("state"),
            "reason_code": cancelled.get("reason_code"),
            "detail": cancelled.get("detail"),
        },
        "poll_after_cancel": {
            "state": polled.get("state"),
            "reason_code": polled.get("reason_code"),
            "broker_status": polled.get("broker_status"),
        },
        "reconcile": {
            "state": reconciled.get("state"),
            "reason_code": reconciled.get("reason_code"),
        },
        "cleanup": {"state": cleaned.get("state")},
        "bridge": bridge.evidence(),
    }
    path = out / "cancel_status.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "evidence": str(path),
        "host_fact_verified": started.get("host_fact_verified"),
        "cancel": payload["cancel"],
        "poll_after_cancel": payload["poll_after_cancel"],
        "reconcile": payload["reconcile"],
        "cleanup": payload["cleanup"],
    }, ensure_ascii=False, indent=2))
    ok = (started.get("host_fact_verified") is True and
          cancelled.get("status") == "CANCELLED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
