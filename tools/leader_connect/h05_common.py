# -*- coding: utf-8 -*-
"""H05 shared helpers: real Controller MCP stdio client + contract checks.

This module deliberately has no third-party dependencies.  It speaks
newline-delimited JSON-RPC 2.0 to a *real* child process; nothing here
simulates MCP events.  Every byte read or written is mirrored to a raw
transcript so a reviewer can replay the exchange.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

H05_ROOT = Path(__file__).resolve().parent
FROZEN_ROOT = H05_ROOT / "source_snapshot"
DEFAULT_ROOT = Path(__file__).resolve().parents[2]
CONTRACTS_DIR = H05_ROOT / "contracts"
EVIDENCE_DIR = Path(os.environ.get(
    "AGENTHUB_LEADER_EVIDENCE",
    str(Path(tempfile.gettempdir()) / "agenthub-leader-evidence")))
PROJECTS_DIR = Path(os.environ.get(
    "AGENTHUB_PROJECTS_ROOT", str(DEFAULT_ROOT / "projects")))

# J01 baseline: H09 V1.4.2 PERSONAL_OFFLINE_READY_H09_final distribution copy.
RC11_BASELINE_DIGEST = "f49d93c2e98df4d2c6827716a2fcc2be424591b9bfc3b0c6fc5d9a24a7d7932f"
RC11_BASELINE_COUNT = 498
EXCLUDED_DIRS = {".git", "__pycache__", ".pytest_cache"}

# The 18 tools exposed by the merged Controller MCP server (13 base + 5
# TASK45 extensions).  This list is intentionally explicit: a silent tool
# list change must fail closed, not be papered over.
EXPECTED_TOOL_NAMES = [
    "agenthub_list_projects",
    "agenthub_read_project",
    "agenthub_create_task",
    "agenthub_dispatch_batch",
    "agenthub_get_status",
    "agenthub_get_artifacts",
    "agenthub_cancel",
    "agenthub_resume",
    "agenthub_reconcile",
    "agenthub_summarize",
    "agenthub_sessions",
    "agenthub_memory_handoff",
    "agenthub_client_capabilities",
    "agenthub_project_init",
    "agenthub_project_locate",
    "agenthub_get_status_batch",
    "agenthub_read_memory",
    "agenthub_get_execution_evidence",
]

PROTOCOL_PREFERRED = "2025-06-18"
PROTOCOL_ACCEPTED = {"2024-11-05", "2025-06-18"}
SERVER_NAME = "agenthub-controller-mcp"
SERVER_MIN_VERSION = "1.4.2"
SERVER_MAX_EXCLUSIVE = "2.0.0"


class H05Error(RuntimeError):
    """Base error with a stable machine-readable code."""

    code = "H05_ERROR"

    def __init__(self, message: str, *, code: str | None = None, detail: Any = None):
        super().__init__(message)
        self.code = code or self.code
        self.detail = detail


class LegacyGatewayError(H05Error):
    code = "LEGACY_GATEWAY"


class WrongRootError(H05Error):
    code = "WRONG_ROOT"


class ProtocolIncompatible(H05Error):
    code = "PROTOCOL_INCOMPATIBLE"


class ServerIncompatible(H05Error):
    code = "SERVER_INCOMPATIBLE"


class ToolListDrift(H05Error):
    code = "TOOL_LIST_DRIFT"


class MCPToolError(H05Error):
    code = "MCP_TOOL_ERROR"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def schema_sha256(schema: Any) -> str:
    return hashlib.sha256(canonical_json(schema).encode("utf-8")).hexdigest()


def tree_digest(root: Path) -> dict[str, Any]:
    """RC1.1-compatible tree digest (same algorithm as scripts/tree_tools.py)."""
    root = Path(root).resolve()
    rows: list[list[object]] = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        for name in sorted(files):
            path = Path(base) / name
            if path.is_symlink():
                raise H05Error("symlink unsupported in tree digest: %s" % path,
                               code="SYMLINK_UNSUPPORTED")
            data = path.read_bytes()
            rows.append([path.relative_to(root).as_posix(), len(data),
                         hashlib.sha256(data).hexdigest()])
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"root": str(root), "tree_sha256": hashlib.sha256(payload).hexdigest(),
            "file_count": len(rows)}


def parse_version(value: str) -> tuple[int, int, int]:
    match = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", str(value or ""))
    if not match:
        raise H05Error("unparseable version: %r" % value, code="BAD_VERSION")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def version_lt(a: tuple[int, int, int], b: tuple[int, int, int]) -> bool:
    return a < b


def validate_root(root: str | Path) -> Path:
    """Reject old-gateway paths and incomplete distributions early."""
    path = Path(root).expanduser().resolve()
    lowered = str(path).lower()
    if "ah_mcp_live_poc" in lowered or "agenthub_mcp" in lowered:
        raise LegacyGatewayError("root points at the retired AG-MCP gateway: %s" % path,
                                 detail={"root": str(path)})
    required = [
        path / "personal" / "controller" / "mcp_server.py",
        path / "personal" / "controller" / "task45_tools.py",
        path / "personal" / "core.py",
        path / "agenthub_workers" / "__init__.py",
    ]
    missing = [str(item) for item in required if not item.is_file()]
    if missing:
        # The old gateway has runtime/server.py and no personal package.
        legacy_marker = (path / "runtime" / "server.py").is_file()
        raise WrongRootError(
            "not a Controller distribution root: %s" % path,
            detail={"root": str(path), "missing": missing,
                    "legacy_gateway_marker": legacy_marker})
    return path


def python_candidates(explicit: str | None = None) -> list[Path]:
    values: list[str] = []
    if explicit:
        values.append(explicit)
    for env_name in ("AGENTHUB_PYTHON", "H05_PYTHON"):
        env_value = os.environ.get(env_name)
        if env_value:
            values.append(env_value)
    values.extend([
        str(DEFAULT_ROOT / ".venv" / "Scripts" / "python.exe"),
        shutil.which("python") or "",
        shutil.which("python3") or "",
        sys.executable,
    ])
    result: list[Path] = []
    seen: set[str] = set()
    for value in values:
        if not value:
            continue
        path = Path(value).expanduser()
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            result.append(path.resolve())
    return result


def select_python(explicit: str | None = None, *, min_version: tuple[int, int] = (3, 10),
                  require_version: bool = True) -> Path:
    """Pick a real interpreter; fail with evidence instead of guessing."""
    checked: list[dict[str, Any]] = []
    for path in python_candidates(explicit):
        try:
            out = subprocess.run(
                [str(path), "-c",
                 "import sys,platform;print(sys.version.split()[0]);print(sys.executable);print(platform.platform())"],
                capture_output=True, text=True, timeout=30,
                encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - a broken candidate is evidence
            checked.append({"path": str(path), "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        if out.returncode != 0:
            checked.append({"path": str(path), "error": out.stderr.strip()[:400]})
            continue
        lines = [line.strip() for line in out.stdout.splitlines() if line.strip()]
        version = lines[0] if lines else "0.0.0"
        record = {"path": str(path), "version": version,
                  "executable": lines[1] if len(lines) > 1 else str(path),
                  "platform": lines[2] if len(lines) > 2 else ""}
        checked.append(record)
        if not require_version or parse_version(version) >= (min_version[0], min_version[1], 0):
            return path
    raise H05Error(
        "no suitable Python interpreter (need >= %d.%d)" % min_version,
        code="PYTHON_NOT_FOUND",
        detail={"candidates": checked})


def probe_runtime(root: Path, python_exe: Path, cwd: Path | None = None) -> dict[str, Any]:
    """Import the distribution in a real child process and report its view."""
    root = Path(root).resolve()
    cwd = Path(cwd or root).resolve()
    code = r"""
import json, os, sys
root = sys.argv[1]
sys.path.insert(0, root)
import personal
from personal.controller import mcp_server, task45_tools
print(json.dumps({
    "python": sys.executable,
    "python_version": sys.version.split()[0],
    "cwd": os.getcwd(),
    "root_arg": root,
    "personal_file": personal.__file__,
    "server_file": mcp_server.__file__,
    "server_root": str(mcp_server.ROOT),
    "task45_root": str(getattr(task45_tools, "_ROOT", "")),
    "tool_count": len(mcp_server.TOOL_DEFINITIONS),
    "tool_names": [t["name"] for t in mcp_server.TOOL_DEFINITIONS],
    "task45_loaded": mcp_server.task45_tools is not None,
    "sys_path_head": sys.path[0],
    "root_in_sys_path": root in sys.path,
}, ensure_ascii=False))
"""
    env = build_env(root)
    proc = subprocess.run([str(python_exe), "-B", "-X", "utf8", "-c", code, str(root)],
                          cwd=str(cwd), env=env, capture_output=True, text=True,
                          timeout=60, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise H05Error("runtime probe failed", code="PROBE_FAILED",
                       detail={"stderr": proc.stderr[-1200:], "stdout": proc.stdout[-1200:]})
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:  # noqa: BLE001
        raise H05Error("runtime probe returned invalid JSON", code="PROBE_INVALID",
                       detail={"error": str(exc), "stdout": proc.stdout[-1200:]})
    payload["cwd_matches_root"] = Path(payload["cwd"]).resolve() == root
    payload["server_root_matches"] = Path(payload["server_root"]).resolve() == root
    return payload


def build_env(root: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["AGENTHUB_HOME"] = str(root)
    env["AGENTHUB_PROJECTS_ROOT"] = str(PROJECTS_DIR)
    env.pop("PYTHONHOME", None)
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def load_compat(path: Path | None = None) -> dict[str, Any]:
    path = Path(path or (CONTRACTS_DIR / "compatibility.json"))
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return {
        "server_name": SERVER_NAME,
        "min_version": SERVER_MIN_VERSION,
        "max_version_exclusive": SERVER_MAX_EXCLUSIVE,
        "protocol_versions": sorted(PROTOCOL_ACCEPTED),
        "preferred_protocol": PROTOCOL_PREFERRED,
        "tool_count": len(EXPECTED_TOOL_NAMES),
        "required_tools": list(EXPECTED_TOOL_NAMES),
    }


class MCPClient:
    """Minimal real stdio MCP client with a byte-level transcript."""

    def __init__(self, command: list[str], *, cwd: Path, env: dict[str, str],
                 transcript: Path, stderr_log: Path, timeout: float = 30.0):
        self.command = [str(item) for item in command]
        self.cwd = Path(cwd).resolve()
        self.transcript_path = Path(transcript)
        self.stderr_path = Path(stderr_log)
        self.timeout = float(timeout)
        self._next_id = 0
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._stderr_tail: list[str] = []
        self._closed = False
        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        self.stderr_path.parent.mkdir(parents=True, exist_ok=True)
        self._transcript = self.transcript_path.open("a", encoding="utf-8", newline="\n")
        self._stderr = self.stderr_path.open("a", encoding="utf-8", newline="\n")
        self.proc = subprocess.Popen(
            self.command, cwd=str(self.cwd), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", bufsize=1,
        )
        self._thread_out = threading.Thread(target=self._read_stdout, daemon=True)
        self._thread_out.start()
        self._thread_err = threading.Thread(target=self._read_stderr, daemon=True)
        self._thread_err.start()

    def _record(self, direction: str, raw: str) -> None:
        entry = {"at": now_iso(), "direction": direction, "raw": raw}
        with self._lock:
            self._transcript.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._transcript.flush()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                raw = line.rstrip("\r\n")
                if not raw:
                    continue
                self._record("server->client", raw)
                self._queue.put(raw)
        finally:
            self._queue.put(None)

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            raw = line.rstrip("\r\n")
            with self._lock:
                self._stderr.write(raw + "\n")
                self._stderr.flush()
                self._stderr_tail.append(raw)
                if len(self._stderr_tail) > 60:
                    del self._stderr_tail[:20]

    def _write(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._record("client->server", raw)
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw + "\n")
        self.proc.stdin.flush()
        return raw

    def request(self, method: str, params: dict[str, Any] | None = None,
                timeout: float | None = None) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)
        deadline = time.monotonic() + float(timeout or self.timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise H05Error("MCP request timed out: %s (id=%s)" % (method, request_id),
                               code="MCP_TIMEOUT",
                               detail={"method": method, "stderr_tail": self._stderr_tail[-10:]})
            try:
                raw = self._queue.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if raw is None:
                raise H05Error("MCP server closed stdout during %s" % method,
                               code="MCP_EOF",
                               detail={"returncode": self.proc.poll(),
                                       "stderr_tail": self._stderr_tail[-20:]})
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if message.get("id") == request_id and ("result" in message or "error" in message):
                if "error" in message:
                    error = message.get("error") or {}
                    raise MCPToolError(
                        "JSON-RPC error for %s: %s" % (method, error.get("message")),
                        code="JSONRPC_ERROR",
                        detail={"method": method, "error": error})
                return message.get("result") or {}
            # notifications and unrelated responses are intentionally ignored,
            # but they remain in the raw transcript.

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)

    def initialize(self, *, compat: dict[str, Any] | None = None,
                   enforce: bool = True) -> dict[str, Any]:
        compat = compat or load_compat()
        result = self.request("initialize", {
            "protocolVersion": compat.get("preferred_protocol", PROTOCOL_PREFERRED),
            "capabilities": {"roots": {"listChanged": False}},
            "clientInfo": {"name": "h05-leader-verifier", "version": "1.0.0"},
        }, timeout=max(self.timeout, 30.0))
        if enforce:
            protocol = str(result.get("protocolVersion") or "")
            accepted = set(compat.get("protocol_versions") or [])
            if protocol not in accepted:
                raise ProtocolIncompatible(
                    "server negotiated an unsupported protocol: %s" % protocol,
                    detail={"protocolVersion": protocol, "accepted": sorted(accepted)})
            info = result.get("serverInfo") or {}
            name = str(info.get("name") or "")
            expected_name = str(compat.get("server_name") or SERVER_NAME)
            if name != expected_name:
                raise ServerIncompatible(
                    "connected to the wrong MCP server: %s" % name,
                    detail={"serverInfo": info, "expected": expected_name})
            version = str(info.get("version") or "0.0.0")
            parsed = parse_version(version)
            minimum = parse_version(str(compat.get("min_version") or SERVER_MIN_VERSION))
            maximum = parse_version(str(compat.get("max_version_exclusive") or SERVER_MAX_EXCLUSIVE))
            if parsed < minimum or parsed >= maximum:
                raise ServerIncompatible(
                    "server version %s is outside the supported range [%s, %s)"
                    % (version, compat.get("min_version"), compat.get("max_version_exclusive")),
                    detail={"serverInfo": info})
        self.notify("notifications/initialized", {})
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params = {"cursor": cursor} if cursor else {}
            result = self.request("tools/list", params, timeout=max(self.timeout, 30.0))
            tools.extend(result.get("tools") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None,
                  *, timeout: float | None = None) -> dict[str, Any]:
        result = self.request("tools/call", {"name": name, "arguments": arguments or {}},
                              timeout=timeout or self.timeout)
        if result.get("isError") is True:
            structured = result.get("structuredContent") or {}
            error = structured.get("error") if isinstance(structured, dict) else None
            raise MCPToolError(
                "tool %s failed: %s" % (name, (error or {}).get("message") or "unknown"),
                code=str((error or {}).get("code") or "MCP_TOOL_ERROR"),
                detail={"tool": name, "structured": structured})
        return result

    @staticmethod
    def structured(result: dict[str, Any]) -> dict[str, Any]:
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        for item in result.get("content") or []:
            if item.get("type") == "text":
                try:
                    parsed = json.loads(item.get("text") or "")
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    return parsed
        return {}

    def close(self, *, grace: float = 3.0) -> dict[str, Any]:
        if self._closed:
            return {"returncode": self.proc.returncode}
        self._closed = True
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        for thread in (self._thread_out, self._thread_err):
            thread.join(timeout=2)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass
        self._transcript.close()
        self._stderr.close()
        return {"returncode": self.proc.returncode}


def tool_contract(tools: list[dict[str, Any]]) -> dict[str, Any]:
    entries = []
    for tool in tools:
        entries.append({
            "name": tool.get("name"),
            "description": tool.get("description"),
            "required": sorted((tool.get("inputSchema") or {}).get("required") or []),
            "properties": sorted(((tool.get("inputSchema") or {}).get("properties") or {}).keys()),
            "schema_sha256": schema_sha256(tool.get("inputSchema") or {}),
        })
    return {"count": len(entries), "tools": entries}


def compare_tool_contract(actual: list[dict[str, Any]],
                          expected_doc: dict[str, Any] | None = None) -> dict[str, Any]:
    expected_doc = expected_doc or load_expected_contract()
    expected = {item["name"]: item for item in expected_doc.get("tools") or []}
    actual_map = {item.get("name"): item for item in actual}
    missing = sorted(set(expected) - set(actual_map))
    extra = sorted(set(actual_map) - set(expected))
    changed = []
    for name in sorted(set(expected) & set(actual_map)):
        want = expected[name]
        got = actual_map[name]
        got_schema = schema_sha256(got.get("inputSchema") or {})
        if got_schema != want.get("schema_sha256"):
            changed.append({"name": name, "expected": want.get("schema_sha256"),
                            "actual": got_schema,
                            "expected_required": want.get("required"),
                            "actual_required": sorted((got.get("inputSchema") or {}).get("required") or []),
                            "expected_properties": want.get("properties"),
                            "actual_properties": sorted(((got.get("inputSchema") or {}).get("properties") or {}).keys())})
    status = "TOOL_LIST_OK" if not (missing or extra or changed) else "TOOL_LIST_DRIFT"
    return {"status": status, "count_expected": len(expected), "count_actual": len(actual_map),
            "missing": missing, "extra": extra, "schema_changed": changed,
            "expected_names": list(expected), "actual_names": sorted(actual_map)}


def load_expected_contract(path: Path | None = None) -> dict[str, Any]:
    path = Path(path or (CONTRACTS_DIR / "tool_contract_18.json"))
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return {"count": len(EXPECTED_TOOL_NAMES),
            "tools": [{"name": name, "schema_sha256": ""} for name in EXPECTED_TOOL_NAMES]}


def write_json(path: Path, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def rel(root: Path, path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(Path(path).resolve())


def mcp_config_for(root: Path, python_exe: Path, project: Path | None = None) -> dict[str, Any]:
    """The canonical project-level MCP server entry (absolute, isolated)."""
    env = {
        "PYTHONPATH": str(root),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "AGENTHUB_HOME": str(root),
    }
    if project:
        env["AGENTHUB_PROJECTS_ROOT"] = str(Path(project).resolve())
    return {
        "command": str(python_exe),
        "args": ["-u", str(root / "personal" / "controller" / "mcp_server.py")],
        "env": env,
        "cwd": str(root),
    }


__all__ = [
    "H05_ROOT", "FROZEN_ROOT", "DEFAULT_ROOT", "CONTRACTS_DIR", "EVIDENCE_DIR",
    "PROJECTS_DIR", "EXPECTED_TOOL_NAMES", "H05Error", "LegacyGatewayError",
    "WrongRootError", "ProtocolIncompatible", "ServerIncompatible", "ToolListDrift",
    "MCPToolError", "MCPClient", "validate_root", "select_python", "probe_runtime",
    "build_env", "tree_digest", "tool_contract", "compare_tool_contract",
    "load_compat", "load_expected_contract", "mcp_config_for", "sha256_file",
    "write_json", "read_json", "now_iso", "rel",
]
