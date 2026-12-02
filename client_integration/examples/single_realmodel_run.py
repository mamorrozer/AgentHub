# -*- coding: utf-8 -*-
"""One real OpenCode CLI model request and artifact generation via TASK27."""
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
from client_integration.pipeline import make_task, run_task  # noqa: E402


def main() -> int:
    client_id = sys.argv[1] if len(sys.argv) > 1 else "opencode-cli"
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    root = ROOT / "evidence" / ("single-" + client_id + "-" + stamp)
    root.mkdir(parents=True, exist_ok=True)
    clients = load_clients()
    policy = PersonalLocalPolicy()
    bridge = Task27HostBrokerBridge(root=root / "bridge", state_root=root / "state")
    adapter = create_personal_local_adapter(
        client_id, clients, policy, bridge, root / "state")
    task = make_task(
        task_id="TASK-REAL-" + client_id.upper() + "-" + stamp,
        run_id="RUN-REAL-" + client_id.upper() + "-" + stamp,
        prompt="Compute 17 + 25. Return only the integer result.",
        answer=42,
        client_id=client_id,
    )
    result = run_task(adapter, task, install_agent=(client_id.startswith("opencode")))
    evidence = {
        "schema": "agenthub.client-integration.single-run/1",
        "policy": policy.describe(),
        "clients": clients,
        "run": result,
        "bridge": bridge.evidence(),
    }
    path = root / "single_run.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "evidence": str(path),
        "final_status": result.get("final_status"),
        "operations": result.get("operations"),
        "polls": result.get("polls"),
        "artifacts": (result.get("collect_artifacts") or {}).get("data", {}).get("artifacts"),
    }, ensure_ascii=False, indent=2))
    return 0 if result.get("final_status") == "RESULT_READY" else 1


if __name__ == "__main__":
    sys.exit(main())
