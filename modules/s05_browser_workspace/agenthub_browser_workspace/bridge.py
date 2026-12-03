"""Node sidecar client.

One bridge process per workspace. That is deliberate: it gives each workspace
its own K06 ``BrowserWorkspace`` (own home, own profile root, own proxy, own
evidence) and makes "close the workspace" a real resource release - the
process exits, its Chromium and proxy die with it, and the user's own browser
is never touched.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional

from .errors import ErrorCode, WorkspaceError, coerce_error

BRIDGE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "node", "browser_bridge.mjs")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class Bridge(object):
    def __init__(self, config, ws_id: str, project: str, profile_name: str, profile_scope: str,
                 headless: bool, log_path: str, extra_env: Optional[Dict[str, str]] = None):
        self.config = config
        self.ws_id = ws_id
        self.project = project
        self.profile_name = profile_name
        self.profile_scope = profile_scope
        self.headless = bool(headless)
        self.log_path = log_path
        self.extra_env = extra_env or {}
        self.proc: Optional[subprocess.Popen] = None
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._seq = 0
        self._alive = False
        self._ready: Optional[Dict[str, Any]] = None
        self._reader: Optional[threading.Thread] = None
        self.stderr_tail: list = []

    # -- lifecycle ----------------------------------------------------------
    def env(self) -> Dict[str, str]:
        cfg = self.config
        loopback = ";".join(str(p) for p in cfg.loopback_ports)
        env = dict(os.environ)
        env.update({
            "AGENTHUB_BROWSER_WS_K06_ROOT": cfg.resolve_k06_root(),
            "AGENTHUB_BROWSER_HOME": cfg.browser_home(self.ws_id),
            "AGENTHUB_BROWSER_HEADLESS": "1" if self.headless else "0",
            "AGENTHUB_BROWSER_NETWORK_POLICY": cfg.network_policy,
            "AGENTHUB_BROWSER_ALLOW_LOOPBACK": "1" if cfg.allow_loopback else "0",
            "AGENTHUB_BROWSER_LOOPBACK_PORTS": loopback,
            "AGENTHUB_BROWSER_ALLOW_PRIVATE_NETWORK": "1" if cfg.allow_private_network else "0",
            "AGENTHUB_BROWSER_RESOLVE_GUARD": "1" if cfg.resolve_guard else "0",
            "AGENTHUB_BROWSER_ALLOWED_HOSTS": ";".join(cfg.allowed_hosts),
            "AGENTHUB_BROWSER_MAX_TASKS": "2",
            "AGENTHUB_BROWSER_OP_TIMEOUT_MS": str(cfg.op_timeout_ms),
            "AGENTHUB_BROWSER_NAVIGATION_TIMEOUT_MS": str(cfg.nav_timeout_ms),
            "AGENTHUB_BROWSER_VIEWPORT_WIDTH": str(cfg.viewport_width),
            "AGENTHUB_BROWSER_VIEWPORT_HEIGHT": str(cfg.viewport_height),
            "S05_WS_ID": self.ws_id,
            "S05_PROJECT": self.project,
            "S05_LIVE_DIR": os.path.join(cfg.live_dir, self.ws_id),
            "S05_PAYLOAD_DIR": cfg.payload_dir(self.ws_id),
            "S05_PROFILE_NAME": self.profile_name,
            "S05_PROFILE_SCOPE": self.profile_scope,
            "S05_TASK_WINDOW_WIDTH": str(cfg.task_window_width),
            "S05_TASK_WINDOW_HEIGHT": str(cfg.task_window_height),
            "PYTHONUTF8": "1",
        })
        override = os.environ.get("AGENTHUB_BROWSER_MONITORS_OVERRIDE")
        if override:
            env["AGENTHUB_BROWSER_MONITORS_OVERRIDE"] = override
        env.update(self.extra_env)
        return env

    def start(self, timeout: float = 30.0) -> Dict[str, Any]:
        if not os.path.isfile(BRIDGE_SCRIPT):
            raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "桥接脚本缺失: %s" % BRIDGE_SCRIPT)
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        self._stderr_file = open(self.log_path, "a", encoding="utf-8", errors="replace")
        node = self.config.node_exe
        try:
            self.proc = subprocess.Popen(
                [node, BRIDGE_SCRIPT],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr_file,
                env=self.env(), cwd=os.path.dirname(BRIDGE_SCRIPT),
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "无法启动 node 桥接: %s" % exc)
        self._alive = True
        self._reader = threading.Thread(target=self._read_loop, name="s05-bridge-%s" % self.ws_id)
        self._reader.daemon = True
        self._reader.start()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._ready is not None:
                return self._ready
            if not self._alive:
                break
            time.sleep(0.05)
        raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "桥接启动超时",
                             details={"log": self.log_path, "pid": self.pid})

    @property
    def pid(self) -> Optional[int]:
        return self.proc.pid if self.proc else None

    def alive(self) -> bool:
        return bool(self._alive and self.proc and self.proc.poll() is None)

    def _read_loop(self) -> None:
        stream = self.proc.stdout if self.proc else None
        if stream is None:
            return
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self.stderr_tail.append("non-json: %s" % line[:200])
                continue
            message_id = message.get("id")
            if message_id == 0:
                if message.get("ok"):
                    self._ready = message.get("result") or {}
                else:
                    self.stderr_tail.append(str(message.get("error")))
                    with self._condition:
                        self._alive = False
                        self._condition.notify_all()
                continue
            with self._condition:
                slot = self._pending.get(message_id)
                if slot is not None:
                    slot["response"] = message
                    slot["done"] = True
                    self._condition.notify_all()
        with self._condition:
            self._alive = False
            for slot in self._pending.values():
                slot["done"] = True
                slot["response"] = None
            self._condition.notify_all()

    def request(self, op: str, args: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Dict[str, Any]:
        if not self.alive():
            raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "桥接进程已退出",
                                 details={"pid": self.pid, "log": self.log_path})
        with self._condition:
            self._seq += 1
            request_id = self._seq
            self._pending[request_id] = {"done": False, "response": None}
        payload = {"id": request_id, "op": op, "args": args or {}}
        try:
            assert self.proc and self.proc.stdin
            self.proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError as exc:
            raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "写入桥接失败: %s" % exc)
        deadline = time.time() + timeout
        with self._condition:
            while not self._pending[request_id]["done"]:
                remaining = deadline - time.time()
                if remaining <= 0:
                    self._pending.pop(request_id, None)
                    raise WorkspaceError(ErrorCode.BRIDGE_TIMEOUT, "桥接调用超时: %s" % op,
                                         details={"op": op, "timeoutSec": timeout}, retriable=True)
                self._condition.wait(remaining)
            response = self._pending.pop(request_id)["response"]
        if response is None:
            raise WorkspaceError(ErrorCode.BRIDGE_DOWN, "桥接在调用中断开: %s" % op,
                                 details={"pid": self.pid, "log": self.log_path})
        if not response.get("ok"):
            raise coerce_error(response)
        return response.get("result") or {}

    # -- shutdown -----------------------------------------------------------
    def close(self, graceful: bool = True, timeout: float = 12.0) -> Dict[str, Any]:
        result = {"graceful": False, "pid": self.pid}
        if self.proc is None:
            return result
        if graceful and self.alive():
            try:
                self.request("shutdown", {}, timeout=timeout)
                result["graceful"] = True
            except WorkspaceError:
                result["graceful"] = False
        try:
            self.proc.wait(timeout=6)
            result["exited"] = True
        except subprocess.TimeoutExpired:
            result["exited"] = False
            self._kill_tree()
        self._alive = False
        try:
            self._stderr_file.close()
        except Exception:  # noqa: BLE001
            pass
        result["aliveAfter"] = bool(self.proc.poll() is None)
        return result

    def _kill_tree(self) -> None:
        if not self.proc:
            return
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                               creationflags=CREATE_NO_WINDOW)
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            try:
                self.proc.kill()
            except OSError:
                pass

    def tail_stderr(self, lines: int = 20) -> list:
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as handle:
                return [line.rstrip() for line in handle.readlines()[-lines:]]
        except OSError:
            return list(self.stderr_tail[-lines:])
