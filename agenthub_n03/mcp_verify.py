# -*- coding: utf-8 -*-
"""Independent MCP test host (L2/L3-equivalent, no AI client involved).

It reads the *generated client config*, takes the command/args/env exactly as a
client would, starts the server over stdio and speaks JSON-RPC 2.0.  Nothing
here sends a model request, opens a socket or writes to the data root beyond
what the read-only tools themselves do.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .util import stable_json, utc_now

SCHEMA = "agenthub.n03.mcp-probe/1"
PROTOCOL = "2025-06-18"

# name -> (arguments builder or None, expected kind)
#   kind "ok"       : isError must be false
#   kind "refuse"   : isError must be true (a schema-shaped refusal)
READ_ONLY_CALLS = [
    ("agenthub_list_projects", None, "ok"),
    ("agenthub_project_locate", "locate", "ok"),
    ("agenthub_project_identity", "identity", "ok"),
    ("agenthub_read_project", "project", "ok"),
    ("agenthub_sessions", "project", "ok"),
    ("agenthub_get_artifacts", "project", "ok"),
    ("agenthub_summarize", "project", "ok"),
    ("agenthub_get_status", "status", "ok"),
    ("agenthub_client_capabilities", None, "ok"),
]
NEGATIVE_CALLS = [
    ("agenthub_get_status", {}, "refuse"),
    ("agenthub_project_register", {}, "refuse"),
    ("agenthub_dispatch_batch", {}, "refuse"),
]


class Session:
    def __init__(self, spec: dict, *, cwd: str | None = None, timeout: float = 60.0):
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in (spec.get("env") or {}).items()})
        env.setdefault("PYTHONIOENCODING", "utf-8")
        self.timeout = timeout
        self.proc = subprocess.Popen(
            [spec["command"], *[str(a) for a in spec.get("args") or []]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1, env=env, cwd=cwd,
        )
        self.lines: queue.Queue = queue.Queue()
        self.next_id = 0
        self.stderr_tail = ""
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put("")

    def request(self, method: str, params: dict | None = None) -> tuple[dict, float]:
        self.next_id += 1
        ident = self.next_id
        msg = {"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}
        started = time.perf_counter()
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        while True:
            try:
                line = self.lines.get(timeout=self.timeout)
            except queue.Empty:
                raise TimeoutError("%s timed out after %.1fs" % (method, self.timeout))
            if not line:
                raise RuntimeError("server closed stdout")
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except ValueError:
                continue  # non-JSON banner lines are ignored like a real client would
            if doc.get("id") == ident:
                return doc, (time.perf_counter() - started) * 1000
        # unreachable

    def notify(self, method: str, params: dict | None = None) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method,
                                          "params": params or {}}) + "\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        try:
            self.stderr_tail = (self.proc.stderr.read() or "")[-1200:]
        except Exception:
            self.stderr_tail = ""


def _digest(value: Any, limit: int = 800) -> str:
    text = stable_json(value)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _payload(result: dict) -> Any:
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    try:
        return json.loads(result["content"][0]["text"])
    except Exception:
        return {"text": str(result.get("content"))[:400]}


def _error_code(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or "")
    if isinstance(error, str):
        return str(payload.get("code") or "")
    return str(payload.get("code") or "")


def run(config: dict, *, client: str, project_hint: str = "", timeout: float = 60.0,
        cwd: str | None = None, include_negative: bool = True) -> dict:
    server = config["server"]
    spec = config["spec"]
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "client": client,
        "config_path": config.get("path"),
        "command": spec.get("command"),
        "args": spec.get("args"),
        "env_keys": sorted((spec.get("env") or {}).keys()),
        "tool_profile": (spec.get("env") or {}).get("AGENTHUB_MCP_PROFILE", "all"),
        "started_at": utc_now(),
        "calls": [],
        "model_requests": 0,
    }
    session = None
    try:
        session = Session(spec, cwd=cwd, timeout=timeout)
        init, init_ms = session.request("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}},
            "clientInfo": {"name": "ae05-independent-host", "version": "1.0.0"},
        })
        if "error" in init:
            out.update(status="FAIL", failure="INITIALIZE_ERROR", initialize=init)
            return out
        result = init["result"]
        out["initialize"] = {
            "protocolVersion": result.get("protocolVersion"),
            "serverInfo": result.get("serverInfo"),
            "latency_ms": round(init_ms, 1),
        }
        session.notify("notifications/initialized")
        listed, list_ms = session.request("tools/list")
        tools = (listed.get("result") or {}).get("tools") or []
        out["tools"] = {
            "count": len(tools),
            "names": [t.get("name") for t in tools],
            "latency_ms": round(list_ms, 1),
            "profile": out["tool_profile"],
            "read_only_count": sum(1 for t in tools
                                   if (t.get("annotations") or {}).get("readOnlyHint") is True),
            "fingerprint": _digest([{ "name": t.get("name"),
                                      "required": (t.get("inputSchema") or {}).get("required"),
                                      "anyOf": (t.get("inputSchema") or {}).get("anyOf")}
                                    for t in tools]),
        }
        by_name = {t.get("name"): t for t in tools}
        out["tools"]["write_tools_hidden"] = [name for name in (
            "agenthub_create_task", "agenthub_dispatch_batch", "agenthub_cancel",
            "agenthub_resume", "agenthub_reconcile", "agenthub_project_init",
            "agenthub_project_register", "agenthub_project_migrate") if name not in by_name]
        out["schema_checks"] = {
            "get_status_requires_project":
                (by_name.get("agenthub_get_status", {}).get("inputSchema") or {}).get("required") == ["project"],
            "project_register_anyof":
                bool((by_name.get("agenthub_project_register", {}).get("inputSchema") or {}).get("anyOf")),
            "dispatch_batch_anyof":
                bool((by_name.get("agenthub_dispatch_batch", {}).get("inputSchema") or {}).get("anyOf")),
        }

        ctx: dict[str, str] = {"hint": project_hint}
        # First call establishes the project reference used by the rest.
        first, first_ms = session.request("tools/call", {"name": "agenthub_list_projects", "arguments": {}})
        first_payload = _payload(first.get("result") or {})
        rows = (first_payload or {}).get("projects") or []
        out["calls"].append({
            "name": "agenthub_list_projects", "arguments": {},
            "ok": not (first.get("result") or {}).get("isError"),
            "isError": bool((first.get("result") or {}).get("isError")),
            "latency_ms": round(first_ms, 1),
            "project_count": len(rows),
            "result_digest": _digest(first_payload),
            "sample": json.dumps(first_payload, ensure_ascii=False)[:300],
        })
        chosen = None
        if project_hint:
            for row in rows:
                if str(row.get("display_name") or "") == project_hint:
                    chosen = row
                    break
            if chosen is None:
                for row in rows:
                    if project_hint.lower() in json.dumps(row, ensure_ascii=False).lower():
                        chosen = row
                        break
        if chosen is None and rows:
            chosen = rows[0]
        if chosen:
            ctx["project"] = str(chosen.get("hash") or chosen.get("path") or "")
            ctx["identity"] = str(chosen.get("hash") or chosen.get("path") or "")
            ctx["status"] = ctx["project"]
            ctx["locate"] = str(chosen.get("display_name") or chosen.get("hash") or "")
        out["project_reference"] = ctx.get("project", "")

        for name, kind, expect in READ_ONLY_CALLS:
            if name == "agenthub_list_projects":
                continue
            if ctx.get("project") is None and kind in {"project", "identity", "status", "locate"}:
                continue
            if kind is None:
                args = {}
            elif kind == "locate":
                args = {"query": ctx.get("locate") or ctx.get("project") or ""}
            elif kind == "status":
                args = {"project": ctx.get("status") or ctx.get("project") or "", "brief": True}
            else:
                args = {"project": ctx.get(kind) or ctx.get("project") or ""}
            resp, ms = session.request("tools/call", {"name": name, "arguments": args})
            res = resp.get("result") or {}
            payload = _payload(res)
            code = _error_code(payload)
            out["calls"].append({
                "name": name, "arguments": args,
                "isError": bool(res.get("isError")),
                "ok": (not res.get("isError")) if expect == "ok" else bool(res.get("isError")),
                "error_code": code,
                "latency_ms": round(ms, 1),
                "result_digest": _digest(payload),
                "sample": json.dumps(payload, ensure_ascii=False)[:300],
            })
        if include_negative:
            for name, args, expect in NEGATIVE_CALLS:
                resp, ms = session.request("tools/call", {"name": name, "arguments": args})
                res = resp.get("result") or {}
                payload = _payload(res)
                out["calls"].append({
                    "name": name, "arguments": args, "negative_case": True,
                    "isError": bool(res.get("isError")),
                    "ok": bool(res.get("isError")) if expect == "refuse" else not res.get("isError"),
                    "error_code": _error_code(payload),
                    "latency_ms": round(ms, 1),
                    "sample": json.dumps(payload, ensure_ascii=False)[:200],
                })
        failed = [c for c in out["calls"] if not c.get("ok")]
        out["status"] = "PASS" if not failed else "FAIL"
        out["failed_calls"] = [c["name"] for c in failed]
    except Exception as exc:  # noqa: BLE001 - probe boundary
        out.update(status="ERROR", failure="%s: %s" % (type(exc).__name__, exc))
    finally:
        if session is not None:
            session.close()
            out["server_stderr_tail"] = session.stderr_tail
        out["finished_at"] = utc_now()
    return out
