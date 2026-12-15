# -*- coding: utf-8 -*-
"""Panel HTTP API module for AgentHub Planner (mountable into personal/panel/server.py)."""
from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

try:
    from http.server import ThreadingHTTPServer
except ImportError:
    from socketserver import ThreadingMixIn

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

from .ai_planner import generate_plan
from .baseline import import_core
from .dag_bridge import apply_plan_to_project, approve_plan, execute_plan, save_plan_artifact
from .incremental import replan_incremental
from .scanner import scan_project
from .validator import repair_plan, validate_plan

HOST = "127.0.0.1"


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "error": None, "data": data}


def _err(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message, "data": {}}


def handle_get(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
    project = (qs.get("project", [""])[0] or "").strip()
    if path == "/api/planner/index":
        if not project:
            return 400, _err("missing query parameter: project")
        return 200, _ok(scan_project(project))
    if path == "/api/planner/status":
        if not project:
            return 400, _err("missing query parameter: project")
        root = Path(project).resolve()
        plan_file = root / ".agenthub_personal" / "planner_plan.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8-sig")) if plan_file.is_file() else None
        core = import_core()
        state = core.status(root) if core.state_path(root).is_file() else {"initialized": False}
        return 200, _ok({"project": str(root), "has_plan": plan is not None, "plan": plan, "state": state})
    return 404, _err(f"unknown planner GET endpoint: {path}")


def handle_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    project = str(payload.get("project") or "").strip()
    try:
        if path == "/api/planner/plan":
            goal = str(payload.get("goal") or "").strip()
            if not project or not goal:
                return 400, _err("project and goal are required")
            mode = str(payload.get("mode") or "review_first").strip()
            planner_mode = str(payload.get("planner_mode") or "auto").strip()
            budget_cap = payload.get("budget_cap")
            max_parallel = payload.get("max_parallel")
            prefer_exec = bool(payload.get("prefer_executable_agents", False))
            plan = generate_plan(
                project,
                goal,
                mode=mode,
                planner_mode=planner_mode,
                budget_cap=int(budget_cap) if budget_cap is not None else None,
                max_parallel=int(max_parallel) if max_parallel is not None else None,
                prefer_executable_agents=prefer_exec,
            )
            save_plan_artifact(project, plan)
            execution = None
            if mode == "auto_execute":
                apply_plan_to_project(project, plan, incremental=False)
                execution = execute_plan(project, plan)
            return 200, _ok({"plan": plan, "execution": execution})

        if path == "/api/planner/replan":
            change_desc = str(payload.get("change_description") or payload.get("goal") or "").strip()
            if not project or not change_desc:
                return 400, _err("project and change_description are required")
            mode = str(payload.get("mode") or "review_first").strip()
            plan = replan_incremental(
                project,
                change_type=str(payload.get("change_type") or "goal_change"),
                change_description=change_desc,
                failed_step_id=payload.get("failed_step_id") or None,
                affected_files=payload.get("affected_files") or None,
                mode=mode,
                planner_mode=str(payload.get("planner_mode") or "auto"),
                budget_cap=int(payload["budget_cap"]) if payload.get("budget_cap") is not None else None,
                prefer_executable_agents=bool(payload.get("prefer_executable_agents", False)),
            )
            save_plan_artifact(project, plan)
            execution = None
            if mode == "auto_execute":
                apply_plan_to_project(project, plan, incremental=True)
                execution = execute_plan(project, plan, incremental=True)
            return 200, _ok({"plan": plan, "execution": execution})

        if path == "/api/planner/validate":
            plan = payload.get("plan")
            if not isinstance(plan, dict):
                return 400, _err("plan object is required")
            auto_repair = bool(payload.get("repair", False))
            if auto_repair:
                fixed, val = repair_plan(
                    plan,
                    project_dir=project or plan.get("project_dir"),
                    budget_cap=payload.get("budget_cap"),
                )
                return 200, _ok({"plan": fixed, "validation": val})
            val = validate_plan(
                plan,
                project_dir=project or plan.get("project_dir"),
                budget_cap=payload.get("budget_cap"),
            )
            return 200, _ok({"validation": val})

        if path == "/api/planner/approve":
            if not project:
                return 400, _err("project is required")
            res = approve_plan(
                project,
                updated_plan=payload.get("plan"),
                execute=bool(payload.get("execute", False)),
                incremental=bool(payload.get("incremental", False)),
            )
            return 200, _ok(res)

        if path == "/api/planner/execute":
            if not project:
                return 400, _err("project is required")
            res = execute_plan(
                project,
                plan=payload.get("plan"),
                incremental=bool(payload.get("incremental", False)),
            )
            return 200, _ok(res)

        return 404, _err(f"unknown planner POST endpoint: {path}")
    except Exception as exc:
        return 400, _err(f"{type(exc).__name__}: {exc}")


class PlannerApiHandler(BaseHTTPRequestHandler):
    server_version = "AgentHubPlannerAPI/1.0"

    def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query, keep_blank_values=True)
        status, body = handle_get(parsed.path, qs)
        self._send_json(body, status)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(_err("invalid Content-Length"), 400)
            return
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(_err("request body is not valid JSON"), 400)
            return
        if not isinstance(payload, dict):
            self._send_json(_err("request body must be a JSON object"), 400)
            return
        status, body = handle_post(parsed.path, payload)
        self._send_json(body, status)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[planner-api] {self.address_string()} - {fmt % args}\n")


def create_server(port: int = 8775) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((HOST, int(port)), PlannerApiHandler)
