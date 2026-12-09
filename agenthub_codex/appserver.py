"""Codex app-server client: native threads, turns, interrupt, token usage.

Protocol notes established by the historical probe (r03e / protocol schema):

* frames are JSON-RPC **without** a ``jsonrpc`` field;
* requests carry ``id`` + ``method`` (+ ``params``);
* responses carry ``id`` and either ``result`` or ``error``;
* notifications carry ``method`` + ``params`` and no ``id``;
* server-initiated requests carry ``id`` + ``method`` (approval prompts) and
  **must** be answered.  This client always denies them.

The client never spawns a shell and never reads a credential file.  Its only
process is the configured ``codex app-server`` binary, and it is stopped as a
whole process tree.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from . import recursion, usage as usage_mod
from .errors import ProtocolError

CLIENT_INFO = {"name": "agenthub-codex-deep", "title": "AgentHub K02", "version": "1.0.0"}

_APPROVAL_METHODS = {
    "item/commandExecution/requestApproval": {"decision": "decline"},
    "item/fileChange/requestApproval": {"decision": "decline"},
    "execCommandApproval": {"decision": "abort"},
    "applyPatchApproval": {"decision": "abort"},
}

_ENV_ALLOWLIST = ("SystemRoot", "SystemDrive", "ComSpec", "USERPROFILE", "APPDATA",
                  "LOCALAPPDATA", "TEMP", "TMP", "PATH", "CODEX_HOME")


def stop_process_tree(proc):
    if proc is None or proc.poll() is not None:
        return True
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
    else:  # pragma: no cover - Windows is the target host
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
        return True
    except subprocess.TimeoutExpired:
        return False


class StdioTransport:
    """Line-delimited JSON transport over one child process."""

    def __init__(self, argv, env, cwd, *, start=True):
        self.argv = [str(item) for item in argv]
        self.env = dict(env)
        self.cwd = str(cwd)
        self.proc = None
        self._queue = queue.Queue()
        self._thread = None
        self._stderr_thread = None
        self._stderr_buffer = ""
        self._stderr_lock = threading.Lock()
        if start:
            self.start()

    def start(self):
        self.proc = subprocess.Popen(
            self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=self.cwd, env=self.env, shell=False,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()
        self._stderr_thread = threading.Thread(target=self._stderr_reader, daemon=True)
        self._stderr_thread.start()
        return self

    def _reader(self):
        try:
            for line in self.proc.stdout:
                self._queue.put(("line", line))
        finally:
            self._queue.put(("eof", None))

    def _stderr_reader(self):
        try:
            for chunk in iter(lambda: self.proc.stderr.read(1024), ""):
                with self._stderr_lock:
                    self._stderr_buffer = (self._stderr_buffer + chunk)[-8192:]
        except (OSError, ValueError):
            pass

    def write(self, payload):
        if self.proc is None or self.proc.poll() is not None:
            raise ProtocolError("TRANSPORT_CLOSED", "app-server is not running")
        try:
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False,
                                             separators=(",", ":")) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise ProtocolError("TRANSPORT_WRITE_FAILED", str(exc)) from exc

    def read(self, timeout):
        try:
            kind, value = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise ProtocolError("TIMEOUT", "no frame within %.1fs" % timeout)
        if kind == "eof":
            raise ProtocolError("TRANSPORT_CLOSED", "app-server stdout closed")
        return value

    def stderr_tail(self, limit=400):
        with self._stderr_lock:
            return self._stderr_buffer[-limit:]

    def stop(self):
        if self.proc is None:
            return True
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        stopped = stop_process_tree(self.proc)
        if stopped:
            for thread in (self._thread, self._stderr_thread):
                if thread is not None:
                    thread.join(timeout=1)
            for stream in (self.proc.stdout, self.proc.stderr):
                try:
                    stream.close()
                except (OSError, ValueError, AttributeError):
                    pass
        return stopped


class Session:
    """One JSON-RPC conversation with one app-server process."""

    def __init__(self, transport, *, timeout=30.0, max_events=5000):
        self.transport = transport
        self.timeout = float(timeout)
        self.max_events = int(max_events)
        self._next_id = 1
        self.events = []
        self.pending = []
        self.denied = []
        self._late = []

    # ---------------------------------------------------------------- framing
    def _record(self, message):
        message = dict(message)
        self.events.append(message)
        self.pending.append(message)
        if len(self.events) > self.max_events:
            del self.events[: self.max_events // 2]

    def _dispatch(self, message):
        if not isinstance(message, dict):
            raise ProtocolError("MALFORMED_FRAME", "frame is not an object")
        if "method" in message and "id" in message:
            decision = _APPROVAL_METHODS.get(message.get("method"))
            if decision is None:
                reply = {"id": message["id"],
                         "error": {"code": -32000, "message": "Approval denied by policy"}}
            else:
                reply = {"id": message["id"], "result": decision}
            self.denied.append(message.get("method"))
            self.transport.write(reply)
            return None
        if "method" in message:
            self._record(message)
            return message
        return message

    def request(self, method, params=None, *, timeout=None, expect=True):
        if not expect:
            payload = {"id": self._next_id, "method": method}
            if params is not None:
                payload["params"] = params
            self._next_id += 1
            self.transport.write(payload)
            return None
        request_id = self._next_id
        payload = {"id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._next_id += 1
        self.transport.write(payload)
        buffered = self._take_late_response(request_id)
        if buffered is not None:
            return self._unwrap(buffered, method)
        deadline = time.monotonic() + (self.timeout if timeout is None else float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError("TIMEOUT", "%s timed out" % method)
            message = self._dispatch(json.loads(self.transport.read(remaining)))
            if message is None or "method" in message:
                continue
            if "id" not in message:
                raise ProtocolError("MALFORMED_FRAME", "response without id")
            if message["id"] != request_id:
                # Belongs to an earlier request that already timed out.
                self._late.append(message)
                continue
            return self._unwrap(message, method)

    def _take_late_response(self, request_id):
        for index, message in enumerate(self._late):
            if message.get("id") == request_id:
                return self._late.pop(index)
        return None

    @staticmethod
    def _unwrap(message, method):
        if "error" in message:
            error = message.get("error") or {}
            raise ProtocolError("RPC_ERROR",
                                str(error.get("message", error))[:300],
                                evidence={"method": method, "rpc_code": error.get("code")})
        if "result" not in message:
            raise ProtocolError("MALFORMED_FRAME", "response without result")
        return message["result"]

    def next_event(self, timeout=None):
        """Return the next notification, replaying buffered ones first."""
        if self.pending:
            return self.pending.pop(0)
        deadline = time.monotonic() + (self.timeout if timeout is None else float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError("TIMEOUT", "no notification within timeout")
            message = self._dispatch(json.loads(self.transport.read(remaining)))
            if message is not None and "method" in message:
                # _dispatch already buffered it; return it exactly once.
                return self.pending.pop(0)

    def wait_for(self, method, predicate=None, *, timeout=None):
        """Return params of the first matching notification (buffered first)."""
        for index, event in enumerate(self.pending):
            if event.get("method") == method:
                params = event.get("params") or {}
                if predicate is None or predicate(params):
                    self.pending.pop(index)
                    return params
        deadline = time.monotonic() + (self.timeout if timeout is None else float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError("TIMEOUT", "%s not observed" % method)
            message = self._dispatch(json.loads(self.transport.read(remaining)))
            if message is None or "method" not in message:
                continue
            if message.get("method") == method:
                params = message.get("params") or {}
                if predicate is None or predicate(params):
                    # It was appended to pending by _record; consume it.
                    self.pending.pop()
                    return params

    def close(self):
        return self.transport.stop()


def _extract_text(turn):
    parts = []
    for item in (turn or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") not in ("agentMessage", "agent_message"):
            continue
        for chunk in item.get("content") or []:
            if isinstance(chunk, dict) and chunk.get("type") in ("outputText", "text"):
                if isinstance(chunk.get("text"), str):
                    parts.append(chunk["text"])
        if isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(part for part in parts if part).strip()


class AppServerClient:
    """High-level client: open, initialize, threads, turns, usage, interrupt."""

    def __init__(self, spec, *, env=None, timeout=30.0, turn_timeout=300.0,
                 transport=None):
        self.spec = dict(spec)
        self.timeout = float(timeout)
        self.turn_timeout = float(turn_timeout)
        self.session = Session(transport, timeout=self.timeout) if transport else None
        self.user_agent = None
        self._env = env
        self._own_transport = transport is None
        self._initialized = False

    # ------------------------------------------------------------------- open
    def open(self):
        if self.session is None:
            env = dict(self._env or _minimal_env(self.spec))
            transport = StdioTransport(self.spec["argv"], env, self.spec["cwd"])
            self.session = Session(transport, timeout=self.timeout)
        if self._initialized:
            return self
        result = self.session.request("initialize", {"clientInfo": CLIENT_INFO})
        if not isinstance(result, dict) or not result.get("userAgent"):
            raise ProtocolError("INITIALIZE_INVALID", "initialize returned no userAgent")
        self.user_agent = result["userAgent"]
        self._initialized = True
        return self

    def config_read(self, cwd=None):
        params = {"cwd": str(cwd or self.spec["cwd"]), "includeLayers": True}
        return self.session.request("config/read", params)

    # ---------------------------------------------------------------- threads
    def start_thread(self, *, cwd=None, model=None, effort=None, sandbox=None,
                     output_schema=None):
        params = {
            "cwd": str(cwd or self.spec["cwd"]),
            "model": model or self.spec.get("model"),
            "approvalPolicy": "never",
            "approvalsReviewer": "user",
            "sandbox": sandbox or self.spec.get("sandbox") or "workspace-write",
            "config": {"web_search": "disabled", "mcp_servers": {},
                       "features": {"apps": False, "plugins": False}},
        }
        if effort:
            params["config"]["model_reasoning_effort"] = effort
        if isinstance(output_schema, dict):
            params["config"]["output_schema"] = output_schema
        result = self.session.request("thread/start", params)
        return self._thread_id(result, "thread/start")

    def resume_thread(self, thread_id, *, cwd=None, model=None, sandbox=None):
        params = {
            "threadId": str(thread_id),
            "cwd": str(cwd or self.spec["cwd"]),
            "model": model or self.spec.get("model"),
            "approvalPolicy": "never",
            "approvalsReviewer": "user",
            "sandbox": sandbox or self.spec.get("sandbox") or "workspace-write",
        }
        result = self.session.request("thread/resume", params)
        returned = self._thread_id(result, "thread/resume")
        if returned != str(thread_id):
            raise ProtocolError("THREAD_ID_MISMATCH",
                                "resume returned %s for %s" % (returned, thread_id))
        return returned

    @staticmethod
    def _thread_id(result, method):
        thread = (result or {}).get("thread") if isinstance(result, dict) else None
        identifier = (thread or {}).get("id")
        if not identifier:
            raise ProtocolError("THREAD_ID_MISSING", "%s returned no thread id" % method)
        return str(identifier)

    # ------------------------------------------------------------------ turns
    def start_turn(self, thread_id, prompt, *, model=None, effort=None,
                   output_schema=None):
        """Send ``turn/start`` and return the turn id (no waiting)."""
        params = {
            "threadId": str(thread_id),
            "input": [{"type": "text", "text": prompt}],
            "model": model or self.spec.get("model"),
            "effort": effort or self.spec.get("reasoning_effort"),
            "approvalPolicy": "never",
            "approvalsReviewer": "user",
        }
        if isinstance(output_schema, dict):
            params["outputSchema"] = output_schema
        started = self.session.request("turn/start", params)
        turn = (started or {}).get("turn") if isinstance(started, dict) else {}
        turn_id = (turn or {}).get("id")
        if not turn_id:
            raise ProtocolError("TURN_ID_MISSING", "turn/start returned no turn id")
        return str(turn_id)

    def wait_turn(self, thread_id, turn_id, *, timeout=None):
        """Wait for ``turn/completed`` for one turn, collecting usage/deltas."""
        deadline = time.monotonic() + float(timeout or self.turn_timeout)
        usage = None
        deltas = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError("TURN_TIMEOUT", "turn %s exceeded the deadline"
                                    % turn_id)
            event = self.session.next_event(remaining)
            method = event.get("method")
            payload = event.get("params") or {}
            if method == "thread/tokenUsage/updated":
                if str(payload.get("turnId")) in ("None", str(turn_id)):
                    usage = usage_mod.from_appserver_notification(payload)
            elif method == "item/agentMessage/delta":
                delta = payload.get("delta")
                if isinstance(delta, str):
                    deltas.append(delta)
            elif method == "turn/completed":
                completed = payload.get("turn") or {}
                if str(completed.get("id")) != str(turn_id):
                    continue
                return self._turn_result(completed, turn_id, usage, deltas)

    def run_turn(self, thread_id, prompt, *, model=None, effort=None,
                 output_schema=None, timeout=None):
        turn_id = self.start_turn(thread_id, prompt, model=model, effort=effort,
                                  output_schema=output_schema)
        return self.wait_turn(thread_id, turn_id, timeout=timeout)

    def _turn_result(self, turn, turn_id, usage, deltas):
        status = str(turn.get("status") or "unknown")
        text = _extract_text(turn) or "".join(deltas)
        return {
            "ok": status == "completed" and bool(text),
            "status": status,
            "turn_id": str(turn_id),
            "text": text,
            "usage": usage,
            "error": turn.get("error"),
            "stop_reason": "turn/completed" if status == "completed" else status,
            "duration_ms": turn.get("durationMs"),
        }

    def interrupt(self, thread_id, turn_id):
        return self.session.request("turn/interrupt",
                                    {"threadId": str(thread_id),
                                     "turnId": str(turn_id)})

    # ------------------------------------------------------------------ close
    def close(self):
        if self.session is None:
            return True
        return self.session.close()

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()


def _minimal_env(spec):
    env = {key: os.environ[key] for key in _ENV_ALLOWLIST if os.environ.get(key)}
    env.update(spec.get("env") or {})
    # Isolation markers must survive into the child even when the caller did not
    # pre-populate them.
    child = recursion.child_env(env, "codex")
    return child


def probe(spec, *, timeout=30.0, transport=None):
    """Read-only capability probe: initialize + config/read.  No turn is sent."""
    client = AppServerClient(spec, timeout=timeout, transport=transport)
    try:
        client.open()
        config = client.config_read()
        keys = sorted((config.get("config") or {}).keys()) if isinstance(config, dict) else []
        return {
            "ok": True,
            "user_agent": client.user_agent,
            "config_keys": keys,
            "supports": {
                "native_thread": True,
                "resume": True,
                "interrupt": True,
                "token_usage_stream": True,
                "cached_input_usage": True,
            },
        }
    except ProtocolError as exc:
        return {"ok": False, "reason_code": exc.code, "detail": exc.detail}
    finally:
        client.close()
