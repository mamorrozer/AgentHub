"""Minimal Agent Client Protocol (ACP) client used for *real* handshake probes.

The client speaks newline-delimited JSON-RPC 2.0 over the child process's
stdin/stdout, exactly as ACP specifies.  It is deliberately small:

* :meth:`initialize` proves the official ACP endpoint is alive and records the
  advertised capabilities and auth methods.
* :meth:`new_session` creates a session (no model request).
* :meth:`prompt` submits one prompt (this *is* a model request; callers must
  treat it as a controlled real call).
* :meth:`cancel` sends the ACP cancel notification.

No credential is read or forwarded.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from datetime import datetime, timezone

PROTOCOL_VERSION = 1


class AcpError(RuntimeError):
    pass


class AcpClient:
    def __init__(self, command, *, cwd=None, env_extra=None, name="acp"):
        self.name = name
        self.command = [str(part) for part in command]
        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        for key, value in (env_extra or {}).items():
            env[str(key)] = str(value)
        self._stderr_lines = []
        self.proc = subprocess.Popen(
            self.command, cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._queue = queue.Queue()
        self._notifications = []
        self._next_id = 1
        self._closed = False
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._err = threading.Thread(target=self._read_stderr, daemon=True)
        self._err.start()

    # -- transport ---------------------------------------------------------
    def _read_stdout(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self._notifications.append({"malformed": line[:400]})
                continue
            if "id" in message and ("result" in message or "error" in message):
                self._queue.put(message)
            else:
                self._notifications.append(message)

    def _read_stderr(self):
        for line in self.proc.stderr:
            self._stderr_lines.append(line.rstrip())

    def send(self, method, params=None, *, timeout=30):
        request_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method,
                   "params": params or {}}
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise AcpError("ACP_TIMEOUT: %s" % method)
            try:
                message = self._queue.get(timeout=remaining)
            except queue.Empty:
                raise AcpError("ACP_TIMEOUT: %s" % method) from None
            if message.get("id") != request_id:
                self._notifications.append(message)
                continue
            if message.get("error"):
                raise AcpError("ACP_ERROR: %s: %s" % (method, message["error"]))
            return message.get("result") or {}

    def notify(self, method, params=None):
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def initialize(self, *, timeout=30):
        return self.send("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
            "clientInfo": {"name": "AgentHub", "version": "1.3.0"},
        }, timeout=timeout)

    def new_session(self, cwd, *, timeout=30):
        return self.send("session/new", {"cwd": str(cwd), "mcpServers": []},
                         timeout=timeout)

    def prompt(self, session_id, text, *, timeout=240):
        return self.send("session/prompt", {
            "sessionId": session_id,
            "prompt": [{"type": "text", "text": text}],
        }, timeout=timeout)

    def cancel(self, session_id):
        self.notify("session/cancel", {"sessionId": session_id})

    # -- lifecycle ---------------------------------------------------------
    def close(self, *, timeout=5):
        if self._closed:
            return
        self._closed = True
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=timeout)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def transcript(self):
        return {
            "client": self.name,
            "command": self.command,
            "notifications": self._notifications[:200],
            "stderr_tail": self._stderr_lines[-40:],
        }


def _models_from_config(config_options) -> list:
    for option in config_options or []:
        if not isinstance(option, dict) or option.get("id") != "model":
            continue
        values = []
        for item in option.get("options") or []:
            if isinstance(item, dict):
                values.append(item.get("value") or item.get("id") or item.get("label"))
            elif isinstance(item, str):
                values.append(item)
        return [str(value) for value in values if value]
    return []


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verify(command, *, cwd, name, env_extra=None, session=True) -> dict:
    """Run initialize (+ session/new) and return a verifiable record."""
    record = {
        "schema": "agenthub.external-workers.acp-probe/1",
        "client": name,
        "command": [str(part) for part in command],
        "at": _now(),
        "initialize": None, "session": None,
        "ok": False, "blocker": None, "auth_methods": [], "capabilities": {},
        "server": {},
    }
    client = None
    try:
        client = AcpClient(command, cwd=cwd, env_extra=env_extra, name=name)
        result = client.initialize()
        record["initialize"] = result
        record["capabilities"] = result.get("agentCapabilities") or {}
        record["auth_methods"] = [
            {"id": item.get("id"), "name": item.get("name")}
            for item in (result.get("authMethods") or [])
            if isinstance(item, dict)
        ]
        record["server"] = result.get("serverInfo") or {}
        record["protocol_version"] = result.get("protocolVersion")
        if session:
            try:
                created = client.new_session(cwd)
                record["session"] = created
                record["session_id"] = created.get("sessionId")
                record["modes"] = created.get("modes")
                record["config_options"] = created.get("configOptions")
                record["models"] = _models_from_config(created.get("configOptions"))
            except AcpError as exc:
                record["session"] = {"error": str(exc)}
                if not record["blocker"]:
                    record["blocker"] = ("ACP_SESSION_REQUIRES_AUTH"
                                         if "auth" in str(exc).lower()
                                         else "ACP_SESSION_FAILED")
        record["ok"] = bool(record.get("protocol_version")) and bool(
            record.get("server") or record.get("capabilities"))
        if not record["ok"]:
            record["blocker"] = record["blocker"] or "ACP_INITIALIZE_INVALID"
    except (AcpError, OSError) as exc:
        record["blocker"] = str(exc)[:400]
    finally:
        if client is not None:
            record["transcript"] = client.transcript()
            client.close()
    return record
