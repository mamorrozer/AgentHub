from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_workers.adapters import create_adapter  # noqa: E402
from agenthub_workers.dag import overlap_seconds, run_dag  # noqa: E402
from tests.support.common import (  # noqa: E402
    DOUBAO_FIXTURE, OPEN_CODE_FIXTURE, make_broker, make_config, make_task,
)


def main():
    state_root = ROOT / "logs" / "dag_state"
    if state_root.exists():
        shutil.rmtree(state_root)
    state_root.mkdir(parents=True, exist_ok=True)
    broker = make_broker(state_root)
    adapters = {
        "opencode": create_adapter(
            "opencode-cli", make_config("opencode-cli", "normal", timeout=3),
            broker, state_root,
        ),
        "doubao-invalid": create_adapter(
            "doubao-cli", make_config("doubao-cli", "invalid", timeout=3),
            broker, state_root,
        ),
        "doubao": create_adapter(
            "doubao-cli", make_config("doubao-cli", "normal", timeout=3),
            broker, state_root,
        ),
    }

    def node(node_id, adapter_key, depends_on=None):
        client = "doubao-cli" if adapter_key.startswith("doubao") else "opencode-cli"
        return {
            "node_id": node_id, "adapter": adapter_key,
            "depends_on": depends_on or [],
            "task": make_task(state_root, client_id=client, name=node_id),
        }

    plan = {
        "name": "TASK28-two-adapter-isolation",
        "nodes": [
            node("A-opencode", "opencode"),
            node("B-doubao-invalid", "doubao-invalid"),
            node("C-after-A", "opencode", ["A-opencode"]),
            node("D-after-B", "doubao", ["B-doubao-invalid"]),
        ],
    }
    result = run_dag(plan, adapters, timeout_seconds=10, max_workers=4)
    by_id = {item["node_id"]: item for item in result["nodes"]}
    result["spawn_count"] = broker.spawn_count
    result["overlap_seconds"] = round(
        overlap_seconds(by_id["A-opencode"], by_id["B-doubao-invalid"]), 3)
    result["assertions"] = {
        "A_RESULT_READY": by_id["A-opencode"]["status"] == "RESULT_READY",
        "B_REJECTED": by_id["B-doubao-invalid"]["status"] == "REJECTED",
        "B_INVALID_JSON": by_id["B-doubao-invalid"]["reason_code"] == "INVALID_JSON",
        "C_RESULT_READY": by_id["C-after-A"]["status"] == "RESULT_READY",
        "D_BLOCKED": by_id["D-after-B"]["status"] == "BLOCKED",
        "D_DEPENDENCY_FAILED": by_id["D-after-B"]["reason_code"] == "DEPENDENCY_FAILED",
        "parallel_overlap": result["overlap_seconds"] > 0.1,
        "no_D_launch": broker.spawn_count == 3,
    }
    result["pass"] = all(result["assertions"].values())
    for launch_id in list(broker.records):
        broker.cleanup({"launch_id": launch_id})
    output = ROOT / "logs" / "dag_demo.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print(json.dumps(result["assertions"], ensure_ascii=False, sort_keys=True))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
