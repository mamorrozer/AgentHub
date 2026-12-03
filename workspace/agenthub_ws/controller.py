"""Workspace Manager：K04 第二阶段要求的九个命令统一入口。

所有命令返回同一个 JSON envelope：
    {"schema":"k04.controller/1","ok":bool,"cmd":str,"at":iso,"data":{...}}

九个命令：
    list_workspaces / workspace_status / connection_check / guest_info /
    guest_agent_start / guest_agent_stop / screenshot / file_exchange / emergency_stop
额外的真机电源命令（vm_start/vm_stop/vm_suspend）全部走一次性人工授权。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone

from agenthub_ws import protocol as P
from agenthub_ws.authz import ApprovalRequired, ApprovalStore, MUTATING_ACTIONS
from agenthub_ws.backends.base import Backend, BackendUnsupported
from agenthub_ws.backends.process import ProcessBackend
from agenthub_ws.backends.sim import SimBackend
from agenthub_ws.backends.vmrun import VmrunBackend, parse_vmx, running_vmx_paths

MAX_EXCHANGE_BYTES = 8 * 1024 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(password|passwd|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"sk-[A-Za-z0-9]{24,}"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ControllerError(Exception):
    def __init__(self, code: str, message: str = "", data: dict | None = None):
        super().__init__(message or code)
        self.code = code
        self.data = data or {}


class WorkspaceManager:
    def __init__(self, root: str, registry_path: str | None = None):
        self.root = os.path.abspath(root)
        self.registry_path = registry_path or os.path.join(self.root, "config", "workspaces.json")
        self.runtime = os.path.join(self.root, "runtime")
        os.makedirs(self.runtime, exist_ok=True)
        self.approvals = ApprovalStore(os.path.join(self.runtime, "k04.db"))
        self.log_path = os.path.join(self.runtime, "controller.jsonl")
        self.registry = json.load(open(self.registry_path, "r", encoding="utf-8"))
        self._backends: dict[str, Backend] = {}
        self.session_started = time.time()
        self.active_task = self.registry.get("active_task") or {}

    # ---- infrastructure ----------------------------------------------------
    def _backend(self, name: str) -> Backend:
        if name in self._backends:
            return self._backends[name]
        ws = next((w for w in self.registry["workspaces"] if w["name"] == name), None)
        if ws is None:
            raise ControllerError("E_UNKNOWN_WORKSPACE", f"no workspace named {name}")
        kind = ws.get("kind")
        runtime_dir = os.path.join(self.runtime, "workspaces", name)
        os.makedirs(runtime_dir, exist_ok=True)
        if kind == "sim":
            be: Backend = SimBackend(name, ws, runtime_dir)
        elif kind == "process":
            be = ProcessBackend(name, ws, runtime_dir)
        elif kind == "vmrun":
            be = VmrunBackend(name, ws, runtime_dir)
        else:
            raise ControllerError("E_BAD_REGISTRY", f"unknown kind {kind}")
        # 注入路径：所有相对路径按 root 解析
        self._backends[name] = be
        return be

    def _envelope(self, cmd: str, ok: bool, data: dict, ws: str | None = None) -> dict:
        env = {"schema": "k04.controller/1", "ok": ok, "cmd": cmd, "at": now_iso(), "data": data}
        if ws:
            env["workspace"] = ws
        return env

    def _backend_or_env(self, name: str, cmd: str) -> tuple[Backend | None, dict | None]:
        try:
            return self._backend(name), None
        except ControllerError as exc:
            return None, self._envelope(cmd, False, {"error_code": exc.code, "reason": str(exc)}, ws=name)

    def log(self, event: str, payload: dict) -> None:
        line = json.dumps({"at": now_iso(), "event": event, "payload": payload}, ensure_ascii=False)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def log_tail(self, n: int = 60) -> list[dict]:
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()[-n:]
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def _consume(self, action: str, target: str) -> dict:
        try:
            ap = self.approvals.consume(action, target)
        except ApprovalRequired as exc:
            raise ControllerError("E_APPROVAL_REQUIRED", str(exc), {"pending": exc.pending}) from exc
        return ap.to_dict()

    def _consume_or_error(self, action: str, target: str) -> tuple[dict | None, dict | None]:
        """返回 (approval, error_envelope)。缺授权时不抛异常，交给上层原样回传。"""
        try:
            return self._consume(action, target), None
        except ControllerError as exc:
            return None, {"error_code": exc.code, "reason": str(exc), **exc.data}

    # ---- 1. list_workspaces ------------------------------------------------
    def list_workspaces(self) -> dict:
        running = [os.path.normcase(p) for p in running_vmx_paths()]
        items = []
        for ws in self.registry["workspaces"]:
            item = {
                "name": ws["name"], "kind": ws["kind"],
                "labels": ws.get("labels", []),
                "task": ws.get("task", ""),
                "risk": ws.get("risk", ""),
                "enabled": ws.get("enabled", True),
            }
            if ws["kind"] == "vmrun":
                vmx = os.path.abspath(ws.get("vmx", ""))
                meta = parse_vmx(vmx) if os.path.exists(vmx) else {}
                item["display_name"] = meta.get("displayName", "")
                item["power_state"] = "running" if os.path.normcase(vmx) in running else "stopped"
                item["vmx"] = vmx
                item["vmx_exists"] = os.path.exists(vmx)
            if ws["kind"] == "process":
                item["agent_url"] = f"http://{ws.get('host','127.0.0.1')}:{ws.get('port',8765)}"
            items.append(item)
        return self._envelope("list_workspaces", True, {
            "count": len(items), "workspaces": items,
            "running_vms": running_vmx_paths(),
            "active_task": self.active_task,
        })

    # ---- 2. workspace_status ----------------------------------------------
    def workspace_status(self, name: str | None = None) -> dict:
        names = [name] if name else [w["name"] for w in self.registry["workspaces"]]
        out = []
        for n in names:
            be, err = self._backend_or_env(n, "workspace_status")
            if err:
                out.append({"name": n, "ok": False, **err["data"]})
                continue
            try:
                st = be.status()
                st["ok"] = True
            except BackendUnsupported as exc:
                st = {"ok": False, "unsupported": exc.reason}
            except Exception as exc:
                st = {"ok": False, "error": repr(exc)[:160]}
            st["name"] = n
            st["kind"] = be.kind
            out.append(st)
        pending = [a.to_dict() for a in self.approvals.pending()]
        return self._envelope("workspace_status", True, {
            "workspaces": out, "pending_approvals": pending,
            "session_uptime_s": round(time.time() - self.session_started, 1),
        }, ws=name)

    # ---- 3. connection_check ----------------------------------------------
    def connection_check(self, name: str) -> dict:
        be, err = self._backend_or_env(name, "connection_check")
        if err:
            return err
        t0 = time.perf_counter()
        detail: dict = {"transport": "local-inprocess" if be.kind == "sim" else "http-loopback+hmac"}
        try:
            if be.kind == "sim":
                hello = be.hello()
                detail.update({"authenticated": True, "auth": "in-process (synthetic)",
                               "scopes": list(P.ALL_SCOPES), "guest": hello.get("hostname")})
            elif be.kind == "process":
                client = be.client(3.0)
                hello = client.get_json("/v1/hello")
                cap = be.capability()
                detail.update({"authenticated": True, "auth": "hmac-sha256 + nonce",
                               "capability": cap.cap_id, "scopes": list(cap.scopes),
                               "expires_in_s": round(cap.expires_at - time.time(), 1),
                               "guest": hello.get("data", {}).get("hostname")})
            else:  # vmrun
                st = be.status()
                agent_cfg = (be.spec.get("agent") or {})
                if agent_cfg.get("url") and agent_cfg.get("secret_file") and os.path.exists(agent_cfg.get("capability_file", "")):
                    secret = P.load_secret(agent_cfg["secret_file"])
                    store = P.CapabilityStore()
                    store.load_json(agent_cfg["capability_file"])
                    active = store.active()
                    if active:
                        from agenthub_ws.client import GuestClient
                        cl = GuestClient(agent_cfg["url"], secret, active[0], timeout=3.0)
                        cl.get_json("/v1/hello")
                        detail.update({"authenticated": True, "auth": "hmac-sha256 + nonce",
                                       "capability": active[0].cap_id, "scopes": list(active[0].scopes)})
                    else:
                        detail.update({"authenticated": False, "reason": "capability expired"})
                else:
                    detail.update({"authenticated": False,
                                   "reason": "no guest agent channel (no VMware Tools; VIX disabled by design)",
                                   "vmware_tools": st.get("vmware_tools"),
                                   "power_state": st.get("power_state")})
        except BackendUnsupported as exc:
            detail.update({"authenticated": False, "reason": exc.reason})
        except Exception as exc:
            detail.update({"authenticated": False, "reason": repr(exc)[:140]})
        latency = round((time.perf_counter() - t0) * 1000, 2)
        ok = bool(detail.get("authenticated"))
        self.log("connection_check", {"ws": name, "ok": ok, "latency_ms": latency})
        return self._envelope("connection_check", ok, {
            "workspace": name, "latency_ms": latency, "detail": detail,
            "checked_at": now_iso(),
        }, ws=name)

    # ---- 4. guest_info -----------------------------------------------------
    def guest_info(self, name: str) -> dict:
        be, err = self._backend_or_env(name, "guest_info")
        if err:
            return err
        try:
            data = be.hello()
            return self._envelope("guest_info", True, {"info": data}, ws=name)
        except BackendUnsupported as exc:
            return self._envelope("guest_info", False,
                                  {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)
        except Exception as exc:
            return self._envelope("guest_info", False,
                                  {"error_code": "E_GUEST_UNREACHABLE", "reason": repr(exc)[:160]}, ws=name)

    # ---- 5. guest_agent_start / 6. stop ------------------------------------
    def guest_agent_start(self, name: str, approval_id: str | None = None) -> dict:
        be = self._backend(name)
        if be.kind == "sim":
            data = be.start_agent(None)
            self.log("guest_agent_start", {"ws": name, "kind": "sim"})
            return self._envelope("guest_agent_start", True, data, ws=name)
        approval, err = self._consume_or_error("guest_agent.start", name)
        if err:
            return self._envelope("guest_agent_start", False, err, ws=name)
        try:
            data = be.start_agent(approval)
        except BackendUnsupported as exc:
            return self._envelope("guest_agent_start", False,
                                  {"error_code": "E_UNSUPPORTED", "reason": exc.reason,
                                   "approval_id": approval["approval_id"]}, ws=name)
        self.log("guest_agent_start", {"ws": name, "approval_id": approval["approval_id"]})
        return self._envelope("guest_agent_start", True, data, ws=name)

    def guest_agent_stop(self, name: str) -> dict:
        be = self._backend(name)
        if be.kind == "sim":
            return self._envelope("guest_agent_stop", True, be.stop_agent(None), ws=name)
        approval, err = self._consume_or_error("guest_agent.stop", name)
        if err:
            return self._envelope("guest_agent_stop", False, err, ws=name)
        data = be.stop_agent(approval)
        self.log("guest_agent_stop", {"ws": name, "approval_id": approval["approval_id"]})
        return self._envelope("guest_agent_stop", True, data, ws=name)

    # ---- 7. screenshot -----------------------------------------------------
    def screenshot(self, name: str) -> tuple[dict, bytes, dict]:
        be, err = self._backend_or_env(name, "screenshot")
        if err:
            return err, b"", {}
        try:
            png, meta = be.screenshot()
            meta["sha256"] = hashlib.sha256(png).hexdigest()
            meta["workspace"] = name
            return self._envelope("screenshot", True, meta, ws=name), png, meta
        except BackendUnsupported as exc:
            return self._envelope("screenshot", False,
                                  {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name), b"", {}
        except Exception as exc:
            return self._envelope("screenshot", False,
                                  {"error_code": "E_SCREENSHOT_FAILED", "reason": repr(exc)[:160]},
                                  ws=name), b"", {}

    # ---- 8. file_exchange --------------------------------------------------
    def _scan_local(self, path: str) -> bool:
        try:
            data = open(path, "rb").read(128 * 1024)
        except OSError:
            return False
        text = data.decode("utf-8", "ignore")
        return any(p.search(text) for p in SECRET_PATTERNS)

    def file_exchange(self, name: str, direction: str, local_path: str,
                      remote_name: str | None = None) -> dict:
        be, err = self._backend_or_env(name, "file_exchange")
        if err:
            return err
        if direction == "put":
            if not os.path.isfile(local_path):
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_LOCAL_MISSING", "path": local_path}, ws=name)
            size = os.path.getsize(local_path)
            if size > MAX_EXCHANGE_BYTES:
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_TOO_LARGE", "bytes": size}, ws=name)
            fname = remote_name or os.path.basename(local_path)
            if not SAFE_NAME.match(fname):
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_BAD_NAME", "name": fname}, ws=name)
            if self._scan_local(local_path):
                self.log("file_exchange_denied", {"ws": name, "name": fname, "why": "credentials"})
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_CREDENTIAL_CONTENT"},
                                      ws=name)
            try:
                data = be.file_put(local_path, fname)
            except BackendUnsupported as exc:
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)
            self.log("file_exchange_put", {"ws": name, "name": fname, "bytes": data.get("bytes")})
            return self._envelope("file_exchange", True, {"direction": "put", **data}, ws=name)

        if direction == "get":
            if not SAFE_NAME.match(remote_name or ""):
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_BAD_NAME", "name": remote_name}, ws=name)
            target = local_path or os.path.join(self.runtime, "downloads", remote_name)
            try:
                data = be.file_get(remote_name, target)
            except BackendUnsupported as exc:
                return self._envelope("file_exchange", False,
                                      {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)
            self.log("file_exchange_get", {"ws": name, "name": remote_name, "bytes": data.get("bytes")})
            return self._envelope("file_exchange", True, {"direction": "get", **data}, ws=name)

        return self._envelope("file_exchange", False,
                              {"error_code": "E_BAD_DIRECTION", "direction": direction}, ws=name)

    # ---- 9. emergency_stop -------------------------------------------------
    def emergency_stop(self, name: str, reason: str = "operator request",
                       power_off: bool = False) -> dict:
        be = self._backend(name)
        power_info = None
        if power_off:
            if be.kind != "vmrun":
                power_info = {"power_off": "ignored", "why": "non-vmrun backend"}
            else:
                approval, err = self._consume_or_error("vm.stop", name)
                if err:
                    power_info = {"power_off": "denied", **err}
                else:
                    power_info = be.vm_action("vm.stop", approval)
        try:
            data = be.emergency_stop(reason, power_off=power_off)
        except BackendUnsupported as exc:
            data = {"stopped": True, "level": "freeze", "reason": reason, "note": exc.reason}
        data["power_info"] = power_info
        self.log("emergency_stop", {"ws": name, "reason": reason, "power_off": power_off})
        return self._envelope("emergency_stop", True, data, ws=name)

    # ---- input ops (仅在 guest 内执行) -------------------------------------
    def click(self, name: str, x: int, y: int, button: str = "left") -> dict:
        be, err = self._backend_or_env(name, "click")
        if err:
            return err
        if not hasattr(be, "click"):
            return self._envelope("click", False,
                                  {"error_code": "E_UNSUPPORTED", "reason": "backend has no input channel"},
                                  ws=name)
        try:
            data = be.click(x, y, button)
        except BackendUnsupported as exc:
            return self._envelope("click", False, {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)
        except Exception as exc:
            return self._envelope("click", False, {"error_code": "E_INPUT_FAILED", "reason": repr(exc)[:140]}, ws=name)
        self.log("click", {"ws": name, "x": x, "y": y, "executed_in": "guest"})
        return self._envelope("click", True, data, ws=name)

    def pause(self, name: str, reason: str = "panel pause") -> dict:
        be = self._backend(name)
        try:
            return self._envelope("pause", True, be.pause(reason), ws=name)
        except BackendUnsupported as exc:
            return self._envelope("pause", False, {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)

    def resume(self, name: str) -> dict:
        be = self._backend(name)
        try:
            return self._envelope("resume", True, be.resume(), ws=name)
        except BackendUnsupported as exc:
            return self._envelope("resume", False, {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)

    # ---- 授权入口 -----------------------------------------------------------
    def request_approval(self, action: str, target: str, reason: str = "") -> dict:
        if action not in MUTATING_ACTIONS:
            return self._envelope("approval_request", False, {
                "error_code": "E_NOT_MUTATING", "allowed": list(MUTATING_ACTIONS)})
        info = self.approvals.request(action, target, reason)
        self.log("approval_request", {"action": action, "target": target,
                                      "id": info["approval_id"]})
        return self._envelope("approval_request", True, info)

    def grant_approval(self, approval_id: str, code: str) -> dict:
        try:
            ap = self.approvals.grant(approval_id, code)
        except Exception as exc:
            return self._envelope("approval_grant", False,
                                  {"error_code": "E_APPROVAL_GRANT", "reason": str(exc)[:140]})
        self.log("approval_grant", {"id": approval_id, "action": ap.action, "target": ap.target})
        return self._envelope("approval_grant", True, ap.to_dict())

    # ---- 真实 VM 电源操作 ---------------------------------------------------
    def vm_action(self, name: str, action: str) -> dict:
        be = self._backend(name)
        if action not in ("vm.start", "vm.stop", "vm.suspend", "vm.reset"):
            return self._envelope(action, False, {"error_code": "E_BAD_ACTION"}, ws=name)
        approval, err = self._consume_or_error(action, name)
        if err:
            return self._envelope(action, False, err, ws=name)
        try:
            data = be.vm_action(action, approval)
        except BackendUnsupported as exc:
            return self._envelope(action, False, {"error_code": "E_UNSUPPORTED", "reason": exc.reason}, ws=name)
        self.log(action, {"ws": name, "approval_id": approval["approval_id"],
                          "exit_code": data.get("exit_code")})
        return self._envelope(action, bool(data.get("ok")), data, ws=name)
