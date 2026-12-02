"""E01 generic Leader entry: capability probe + real Controller MCP calls (local only).

No recursive Leader, no automatic expensive fallback. Missing interfaces are reported BLOCKED.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

RELEASE = Path(os.environ.get("AGENTHUB_RELEASE", str(Path(__file__).resolve().parents[2])))
PYTHON = RELEASE / ".venv" / "Scripts" / "python.exe"
MCP_SERVER = RELEASE / "personal" / "controller" / "mcp_server.py"


class MCPError(RuntimeError):
    pass


class ControllerClient:
    """Minimal stdio JSON-RPC client for the real agenthub-controller MCP server."""

    def __init__(self, python: Path = PYTHON, server: Path = MCP_SERVER, env: dict | None = None,
                 timeout: float = 30.0):
        self.python, self.server, self.timeout = Path(python), Path(server), timeout
        self.env = dict(os.environ)
        self.env.update({"PYTHONUTF8": "1", "PYTHONPATH": str(RELEASE),
                         "AGENTHUB_PLANNER_AI": "off", "AGENTHUB_PLANNER_BRIDGE": "off"})
        self.env.update(env or {})
        self.proc = None
        self._id = 0
        self.probe = {"server": str(self.server), "python": str(self.python)}

    def start(self):
        if not self.python.is_file():
            raise MCPError("BLOCKED: python missing: %s" % self.python)
        if not self.server.is_file():
            raise MCPError("BLOCKED: controller MCP server missing: %s" % self.server)
        self.proc = subprocess.Popen([str(self.python), "-B", "-u", str(self.server)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     errors="replace", env=self.env)
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "e01-leader-entry", "version": "1"}})
        self.request("tools/list", {})
        return self

    def stop(self):
        if not self.proc:
            return
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.proc = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def request(self, method: str, params: dict) -> dict:
        if not self.proc or self.proc.poll() is not None:
            raise MCPError("BLOCKED: controller process is not running")
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                if self.proc.poll() is not None:
                    stderr = (self.proc.stderr.read() or "")[-1500:]
                    raise MCPError("BLOCKED: controller exited: %s" % stderr)
                continue
            doc = json.loads(line)
            if doc.get("id") == self._id:
                if "error" in doc:
                    raise MCPError("CONTROLLER_ERROR: %s" % doc["error"])
                return doc.get("result")
        raise MCPError("TIMEOUT: no response for %s" % method)

    def call(self, name: str, args: dict | None = None) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": args or {}})
        if result.get("structuredContent") is not None:
            payload = result["structuredContent"]
        else:
            text = ((result.get("content") or [{}])[0] or {}).get("text") or "{}"
            payload = json.loads(text)
        if result.get("isError"):
            raise MCPError("%s -> %s" % (name, payload))
        return payload


SPECS = [
    {"step_id": "STEP-01", "role": "requirements", "agent": "local",
     "expected_artifacts": ["inputs/requirements.json"], "depends_on": [],
     "title": "需求与验收契约"},
    {"step_id": "STEP-02", "role": "analyze", "agent": "local",
     "expected_artifacts": ["results/project_analysis.json"], "depends_on": ["STEP-01"],
     "title": "工程事实清点"},
    {"step_id": "STEP-03", "role": "verify", "agent": "local",
     "expected_artifacts": ["results/test_results.json"], "depends_on": ["STEP-02"],
     "title": "真实测试执行"},
    {"step_id": "STEP-04", "role": "review", "agent": "local",
     "expected_artifacts": ["results/review.json"], "depends_on": ["STEP-03"],
     "title": "确定性复核"},
    {"step_id": "STEP-05", "role": "summarize", "agent": "local",
     "expected_artifacts": ["results/FINAL_DELIVERY.md"], "depends_on": ["STEP-04"],
     "title": "交付汇总"},
]


def bootstrap_project(name: str, goal: str, env: dict) -> Path:
    """Create an AgentHub project through the shipped projects API (not a new scheduler)."""
    code = (
        "import json,sys\n"
        "from personal.v14 import projects\n"
        "info=projects.create(sys.argv[1], sys.argv[2], folder=sys.argv[3])\n"
        "print(json.dumps(info,ensure_ascii=False))\n"
    )
    out = subprocess.run([str(PYTHON), "-B", "-c", code, name, goal, name],
                         cwd=str(RELEASE), capture_output=True, text=True, env=env,
                         encoding="utf-8", errors="replace", timeout=60)
    if out.returncode != 0:
        raise MCPError("BLOCKED: project bootstrap failed: %s" % (out.stderr or out.stdout)[-800:])
    return Path(json.loads(out.stdout.strip().splitlines()[-1])["abs_path"])


def run_leader_offline(project: Path, goal: str, env: dict, timeout: int = 120) -> dict:
    """Real entry: probe -> create_task -> dispatch(wait) -> status -> artifacts -> summarize -> sessions."""
    trace = {"schema": "agenthub.e01.leader-run/1", "project": str(project), "steps": []}

    def rec(step, payload):
        trace["steps"].append({"step": step, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": payload})

    with ControllerClient(env=env, timeout=timeout) as client:
        caps = client.call("agenthub_client_capabilities", {"include_models": False})
        raw_clients = caps.get("clients") or []
        names = []
        if isinstance(raw_clients, dict):
            names = list(raw_clients.keys())
        else:
            for item in raw_clients:
                names.append(item.get("client") or item.get("id") if isinstance(item, dict) else str(item))
        rec("capabilities", {"clients": names})
        created = client.call("agenthub_create_task",
                              {"project": str(project), "goal": goal, "specs": SPECS,
                               "replace": True, "mode": "fast"})
        rec("create_task", created)
        if not (created.get("created") or created.get("steps")):
            raise MCPError("CREATE_TASK_EMPTY")
        dispatched = client.call("agenthub_dispatch_batch",
                                 {"project": str(project), "wait": True, "timeout": timeout})
        rec("dispatch_batch", dispatched)
        wait = (dispatched.get("wait") or {}) if isinstance(dispatched, dict) else {}
        status = client.call("agenthub_get_status", {"project": str(project), "brief": True})
        counts = status.get("counts") or wait.get("counts") or {}
        status_value = status.get("status") or wait.get("status") or (
            "COMPLETED" if counts.get("all_completed") or
            (counts.get("COMPLETED") and counts.get("COMPLETED") == counts.get("total")) else
            ("RUNNING" if wait.get("running") else "UNKNOWN"))
        rec("status", {"status": status_value, "counts": counts})
        artifacts = client.call("agenthub_get_artifacts", {"project": str(project)})
        verified = [a for a in artifacts.get("artifacts", []) if a.get("verified")]
        rec("artifacts", {"ok": artifacts.get("ok"), "count": artifacts.get("count"),
                          "verified": len(verified)})
        summary = client.call("agenthub_summarize", {"project": str(project)})
        rec("summarize", summary)
        sessions = client.call("agenthub_sessions", {"project": str(project)})
        rec("sessions", {"auto_resume": sessions.get("can_auto_resume"),
                         "sessions": len(sessions.get("resumable_sessions") or [])})
        trace["final_status"] = status_value
        trace["counts"] = counts
        trace["verified_artifacts"] = len(verified)
        trace["summary"] = summary
    return trace
