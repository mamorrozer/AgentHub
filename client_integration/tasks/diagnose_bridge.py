# -*- coding: utf-8 -*-
"""Minimal reproduction of the bridge poll path with a deterministic client."""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "vendor"))
sys.path.insert(0, str(ROOT / "vendor" / "task27_src"))

from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402

CLIENT = r'''
import json, pathlib, sys
out = pathlib.Path(sys.argv[1]) / "outputs"
out.mkdir(parents=True, exist_ok=True)
(out / "artifact.json").write_text(json.dumps({"schema":"agenthub.client-integration.artifact/1","ok":True}), encoding="utf-8")
print(json.dumps({"type":"result","subtype":"success","is_error":False,"session_id":"diag","result":{"type":"text","content":"done"}}))
'''


def main():
    base = Path(tempfile.mkdtemp(prefix="ah30-diag-"))
    client = base / "client.py"
    client.write_text(CLIENT, encoding="utf-8")
    exe = Path(sys.executable).resolve()
    work = base / "work"
    work.mkdir()
    bridge = Task27HostBrokerBridge(root=base / "bridge", state_root=base / "state")
    request = {
        "schema": "agenthub.launch-request/1",
        "adapter_id": "diagnostic", "client_id": "diagnostic",
        "task_id": "TASK-DIAG", "leader_task_id": "TASK-DIAG",
        "plan_id": "PL-DIAG", "step_id": "ST-1",
        "run_id": "RUN-DIAG", "attempt_id": "TASK-DIAG-a1",
        "argv": [str(exe), str(client), str(work)],
        "executable_path": str(exe), "cwd": str(work),
        "env": {}, "timeout_seconds": 20,
        "prompt_sha256": "0" * 64, "input_manifest_sha256": "0" * 64,
        "budget": {"unit": "launches", "max_launches": 1},
        "test_only": False, "require_host_fact": True, "real_mode": True,
    }
    prepared = bridge.prepare(request)
    print("PREPARE:", json.dumps(prepared, ensure_ascii=False)[:800])
    started = bridge.start(prepared)
    print("START:", json.dumps(started, ensure_ascii=False)[:800])
    for _ in range(20):
        poll = bridge.poll({"launch_id": started.get("launch_id")})
        if poll.get("state") != "RUNNING":
            break
        time.sleep(0.25)
    print("POLL:", json.dumps(poll, ensure_ascii=False, indent=2))
    print("BASE:", base)


if __name__ == "__main__":
    main()
