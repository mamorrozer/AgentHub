"""Developer probe: one real MCP stdio dispatch against the stub worker."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.audit.r17_d07.harness.env import CaseWorkspace, test_env  # noqa: E402
from tests.audit.r17_d07.harness import fixtures  # noqa: E402
from tests.audit.r17_d07.harness.mcp import MCPProcess  # noqa: E402


def main() -> int:
    ws = CaseWorkspace("probe_mcp")
    fixtures.init_git_project(ws.project)
    prepared = fixtures.prepare_dispatch_case(ws, timeout=20)
    if not prepared.get("ok"):
        print(json.dumps(prepared, indent=2))
        return 1
    env = test_env(ws.data_root, prepared["env"])
    transcript = ws.root / "mcp.log"
    with MCPProcess(env, transcript, name="probe") as mcp:
        info = mcp.initialize()
        print("server", json.dumps(info.get("serverInfo")))
        print("tools", [t["name"] for t in mcp.list_tools()])
        status = mcp.call_tool("ah_status", {"project": str(ws.project)})
        print("status", json.dumps(status, ensure_ascii=False)[:3000])
        result = mcp.call_tool("ah_dispatch_task", {
            "project": str(ws.project),
            "provider": "antigravity-cli",
            "model": "gemini-4-neon-high",
            "prompt": "Write out.txt",
            "expected_artifacts": ["outputs/out.txt"],
            "task_kind": "coding",
            "from_git_diff": False,
            "timeout": 20,
        }, timeout=180)
        print("dispatch", json.dumps(result, ensure_ascii=False, indent=2)[:6000])
        print("stderr tail", mcp.last_stderr(1500))
    print("artifact exists", (ws.project / "outputs" / "out.txt").exists())
    print("counter", (ws.root / "launch_counter.txt").read_text(encoding="utf-8"))
    print("root", ws.root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())