"""Newline-delimited JSON-RPC 2.0 client for the real AgentHub stdio MCP server.

The child process is a separate CPython 3.12 process launched with
``-m agenthub_workers.agenthub_mcp``; nothing is imported into the test process
on the server side. Every request/response line is written to a transcript so
the evidence is reproducible after the fact.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

from .env import PYTHON, REPO

SERVER_ARGV = [PYTHON, "-B", "-X", "utf8", "-m", "agenthub_workers.agenthub_mcp"]
# The E03 launcher is a separate process boundary. The harness picks it for
# synthetic cases; a request parameter can never do so on the product server.
E03_SERVER_ARGV = [PYTHON, "-B", "-X", "utf8", "-m",
                   "agenthub_workers.agenthub_mcp_test_host"]


def server_argv(env: dict) -> list[str]:
    return E03_SERVER_ARGV if env.get("R17_D07_HOST") == "e03" else SERVER_ARGV


class MCPError(RuntimeError):
    pass


class MCPProcess:
    def __init__(self, env: dict, transcript: Path, *, name: str = "mcp"):
        self.env = env
        self.transcript = Path(transcript)
        self.transcript.parent.mkdir(parents=True, exist_ok=True)
        self.name = name
        self.proc = None
        self._lines: queue.Queue = queue.Queue()
        self._stderr: list[str] = []
        self._next_id = 1
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- lifecycle
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def start(self) -> None:
        import subprocess

        argv = server_argv(self.env)
        self.proc = subprocess.Popen(
            argv,
            cwd=str(REPO),
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        threading.Thread(target=self._pump_stdout, name=f"{self.name}-out", daemon=True).start()
        threading.Thread(target=self._pump_stderr, name=f"{self.name}-err", daemon=True).start()
        self._log("::", {"event": "spawn", "argv": argv,
                         "host_tier": "TEST_ONLY" if self.env.get("R17_D07_HOST") == "e03"
                         else "PRODUCTION"})

    def _pump_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            self._lines.put(line)

    def _pump_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            self._stderr.append(line)

    def close(self, timeout: float = 5.0) -> None:
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                self._send({"jsonrpc": "2.0", "method": "notifications/shutdown"})
            except OSError:
                pass
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=timeout)
            except Exception:
                proc.kill()
                proc.wait(timeout=timeout)
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        self.proc = None

    @property
    def stderr_text(self) -> str:
        return "".join(self._stderr)

    @property
    def returncode(self):
        return None if self.proc is None else self.proc.returncode

    # ------------------------------------------------------------------ protocol
    def _send(self, message: dict) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _log(self, direction: str, payload) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write(f"{direction} {json.dumps(payload, ensure_ascii=False)}\n")

    def raw(self, line: str, timeout: float = 30.0) -> dict:
        """Send a raw protocol line (used for malformed-input cases)."""
        with self._lock:
            assert self.proc and self.proc.stdin
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
            self._log("-->", line)
            response = self._await_response(None, timeout)
            self._log("<--", response)
            return response

    def request(self, method: str, params: dict | None = None, timeout: float = 60.0) -> dict:
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            message = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                message["params"] = params
            self._send(message)
            self._log("-->", message)
            response = self._await_response(req_id, timeout)
            self._log("<--", response)
            return response

    def _await_response(self, req_id, timeout: float) -> dict:
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise MCPError(f"TIMEOUT waiting for response id={req_id}; stderr={self.stderr_text[-800:]!r}")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                continue
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if req_id is None:
                return message
            if message.get("id") == req_id:
                return message

    # -------------------------------------------------------------------- helpers
    def initialize(self, timeout: float = 60.0) -> dict:
        response = self.request("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "r17-d07-acceptance", "version": "1.0"},
        }, timeout=timeout)
        if "error" in response:
            raise MCPError(f"initialize failed: {response['error']}")
        return response["result"]

    def list_tools(self) -> list[dict]:
        response = self.request("tools/list", {})
        return list(response["result"]["tools"])

    def call_tool(self, name: str, arguments: dict, timeout: float = 180.0) -> dict:
        """Return the structuredContent of a tools/call result."""
        response = self.request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        if "error" in response:
            raise MCPError(f"tools/call {name} protocol error: {response['error']}")
        result = response["result"]
        structured = result.get("structuredContent")
        if not isinstance(structured, dict):
            raise MCPError(f"tools/call {name} missing structuredContent: {result!r}")
        return structured

    def last_stderr(self, limit: int = 2000) -> str:
        return self.stderr_text[-limit:]