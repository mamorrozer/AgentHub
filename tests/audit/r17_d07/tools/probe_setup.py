"""Developer probe: verify the synthetic owner setup reaches 'authorized'.

Not part of the acceptance matrix; used while building the harness.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.audit.r17_d07.harness.env import CaseWorkspace, test_env  # noqa: E402
from tests.audit.r17_d07.harness import fixtures  # noqa: E402


def main() -> int:
    ws = CaseWorkspace("probe_setup")
    fixtures.init_git_project(ws.project)
    prepared = fixtures.prepare_dispatch_case(ws)
    print(json.dumps(prepared, ensure_ascii=False, indent=2)[:4000])
    if not prepared.get("ok"):
        return 1
    from agenthub_workers import provider_cli
    import os
    os.environ.update(prepared["env"])
    os.environ.update(test_env(ws.data_root, prepared["env"]))
    status = provider_cli.inspect_project_authorization(
        ws.project, "antigravity-cli", "antigravity", "gemini-4-neon-high",
        operation_kind="coding", expected_artifacts=["outputs/out.txt"])
    summary = {k: status[k] for k in ("authorized", "reason_code", "blockers", "auth_tier",
                                      "auth_source", "prerequisites_ok", "policy_ok",
                                      "worker_ok", "lease_ok", "budget_ok")}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("root", ws.root)
    return 0 if status["authorized"] else 2


if __name__ == "__main__":
    raise SystemExit(main())