"""本地/回环 Guest Agent 后端：主机与真实 guest 进程走同一套签名协议。

在合成测试里，agent 进程跑在 127.0.0.1 上充当"客体"；未来真实 VM 里跑的是同一份
agent.py，只是换成客体的回环地址。主机侧代码路径完全一致。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from agenthub_ws import protocol as P
from agenthub_ws.backends.base import Backend, BackendUnsupported
from agenthub_ws.client import GuestClient, GuestHttpError, GuestUnavailable

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class ProcessBackend(Backend):
    kind = "process"

    def __init__(self, name: str, spec: dict, runtime_dir: str):
        super().__init__(name, spec, runtime_dir)
        self.port = int(spec.get("port", 8765))
        self.host = spec.get("host", "127.0.0.1")
        self.secret_file = spec.get("secret_file") or os.path.join(runtime_dir, "guest.secret")
        self.caps_file = spec.get("capability_file") or os.path.join(runtime_dir, "capabilities.json")
        self.sandbox = spec.get("sandbox") or os.path.join(runtime_dir, "guest_sandbox")
        self.audit_file = os.path.join(runtime_dir, "guest_audit.jsonl")
        self.proc: subprocess.Popen | None = None
        self._cap: P.Capability | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    # -- capability plumbing ------------------------------------------------
    def ensure_secret(self) -> bytes:
        if not os.path.exists(self.secret_file):
            P.generate_secret(self.secret_file)
        return P.load_secret(self.secret_file)

    def issue_capability(self, scopes=None, ttl: float = 3600.0) -> P.Capability:
        self.ensure_secret()
        cap = P.Capability.issue(f"ws:{self.name}", scopes or P.ALL_SCOPES, ttl)
        store = P.CapabilityStore()
        store.add(cap)
        store.dump_json(self.caps_file)
        self._cap = cap
        return cap

    def capability(self) -> P.Capability:
        if self._cap and not self._cap.expired():
            return self._cap
        if not os.path.exists(self.caps_file):
            raise BackendUnsupported("connection_check", "no capability file; run guest_agent_start first")
        store = P.CapabilityStore()
        store.load_json(self.caps_file)
        active = store.active()
        if not active:
            raise BackendUnsupported("connection_check", "capability expired; rotate via guest_agent_start")
        self._cap = active[0]
        return self._cap

    def client(self, timeout: float = 6.0) -> GuestClient:
        return GuestClient(self.base_url, self.ensure_secret(), self.capability(), timeout)

    # -- info ---------------------------------------------------------------
    def status(self) -> dict:
        alive = self.proc.poll() is None if self.proc else None
        data = {
            "state": "unknown", "agent_url": self.base_url, "pid": self.proc.pid if self.proc else None,
            "local_process_alive": alive,
            "secret_file": os.path.relpath(self.secret_file, self.runtime_dir),
            "audit_file": os.path.basename(self.audit_file),
        }
        try:
            body = self.client(3.0).get_json("/v1/hello")
            data.update({"state": "running", "agent": body.get("data", {})})
        except (GuestUnavailable, GuestHttpError, BackendUnsupported) as exc:
            data.update({"state": "agent_unreachable", "error": str(exc)[:120]})
        return data

    def hello(self) -> dict:
        return self.client().get_json("/v1/hello").get("data", {})

    # -- lifecycle ----------------------------------------------------------
    def start_agent(self, approval: dict | None) -> dict:
        if self.proc and self.proc.poll() is None:
            return {"agent": "already_running", "pid": self.proc.pid}
        # 端口上已有可用的同协议 agent（例如上一轮遗留），直接复用而不重复绑定
        try:
            self.client(2.0).get_json("/v1/hello")
            return {"agent": "already_running", "detached": True,
                    "capability": self.capability().cap_id,
                    "note": "existing agent answered with a valid signed handshake"}
        except Exception:
            pass
        self.issue_capability()
        os.makedirs(self.sandbox, exist_ok=True)
        cmd = [
            sys.executable, "-m", "agenthub_ws.guest_agent.agent",
            "--host", self.host, "--port", str(self.port),
            "--secret-file", self.secret_file,
            "--capability-file", self.caps_file,
            "--sandbox", self.sandbox,
            "--audit", self.audit_file,
        ]
        if self.spec.get("allow_host_simulation"):
            cmd.append("--allow-host-simulation")
        else:
            cmd.append("--dry-run-input")
        env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
        self.proc = subprocess.Popen(cmd, cwd=ROOT, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 8.0
        last = ""
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out, err = self.proc.communicate(timeout=2)
                raise BackendUnsupported("guest_agent.start", f"agent exited: {(err or out).strip()[:200]}")
            try:
                self.client(2.0).get_json("/v1/hello")
                return {"agent": "running", "pid": self.proc.pid,
                        "capability": self.capability().cap_id,
                        "approval_id": (approval or {}).get("approval_id")}
            except Exception as exc:
                last = str(exc)[:120]
                time.sleep(0.25)
        raise BackendUnsupported("guest_agent.start", f"agent did not become ready: {last}")

    def stop_agent(self, approval: dict | None) -> dict:
        signalled = False
        try:
            self.client(3.0).post_json("/v1/stop", {})
            signalled = True
        except Exception:
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            code = self.proc.poll()
            self.proc = None
            return {"agent": "stopped", "exit_code": code, "signed_stop": signalled,
                    "approval_id": (approval or {}).get("approval_id")}
        return {"agent": "not_started_by_controller", "signed_stop": signalled,
                "approval_id": (approval or {}).get("approval_id")}

    # -- io ------------------------------------------------------------------
    def screenshot(self) -> tuple[bytes, dict]:
        png = self.client().get_png()
        return png, {"source": "guest-agent", "bytes": len(png), "at": round(time.time(), 3),
                     "url": self.base_url}

    def click(self, x: int, y: int, button: str = "left") -> dict:
        return self.client().post_json("/v1/input/click", {"x": x, "y": y, "button": button}).get("data", {})

    def key(self, name: str, times: int = 1) -> dict:
        return self.client().post_json("/v1/input/key", {"key": name, "times": times}).get("data", {})

    def type_text(self, text: str) -> dict:
        return self.client().post_json("/v1/input/type", {"text": text}).get("data", {})

    def file_put(self, local_path: str, remote_name: str | None) -> dict:
        import base64
        import hashlib
        data = open(local_path, "rb").read()
        payload = {"name": remote_name or os.path.basename(local_path),
                   "sha256": hashlib.sha256(data).hexdigest(),
                   "data_b64": base64.b64encode(data).decode("ascii")}
        return self.client(8.0).post_json("/v1/file/put", payload).get("data", {})

    def file_get(self, remote_name: str, local_path: str) -> dict:
        import base64
        import hashlib
        body = self.client(8.0).post_json("/v1/file/get", {"name": remote_name}).get("data", {})
        data = base64.b64decode(body.get("data_b64", ""))
        if hashlib.sha256(data).hexdigest() != body.get("sha256"):
            raise BackendUnsupported("file_exchange", "sha256 mismatch on download")
        os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(data)
        return {"name": remote_name, "bytes": len(data), "sha256": body.get("sha256"),
                "local_path": local_path}

    # -- control -------------------------------------------------------------
    def pause(self, reason: str) -> dict:
        return self.client().post_json("/v1/pause", {"reason": reason}).get("data", {})

    def resume(self) -> dict:
        return self.client().post_json("/v1/resume", {}).get("data", {})

    def emergency_stop(self, reason: str, power_off: bool = False) -> dict:
        out = {"stopped": True, "level": "freeze", "vm_power_off": False, "reason": reason}
        try:
            out["pause"] = self.client(3.0).post_json("/v1/pause", {"reason": f"EMERGENCY: {reason}"}).get("data", {})
        except Exception as exc:
            out["pause_error"] = str(exc)[:120]
        out["agent_stopped"] = self.stop_agent(None)
        return out
