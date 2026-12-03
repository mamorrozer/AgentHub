"""L02 编排网关：同一个任务 ID / capability / nonce / 授权 / 停止闸门。

它把三件事绑在一起：
1. K04 Workspace Manager 的九条命令（同一 agent、同一 secret/capability 目录）；
2. K05 ComputerUseSession 的 12 个 CU 工具（同一 task_id、同一后端）；
3. 副屏工作台（连接/断开/暂停/恢复/急停/日志/状态）。

不启动、不修改、不删除任何已有 VMware 虚拟机；本网关只跑回环 Guest 进程。
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from agenthub_ws import protocol as P
from agenthub_ws.authz import ApprovalRequired
from agenthub_ws.client import GuestClient, GuestHttpError, GuestUnavailable
from agenthub_cu.errors import CuError, Stopped
from agenthub_cu.policy import Policy
from agenthub_cu.session import ComputerUseSession

from .authz import L02ApprovalStore
from .guest_backend import K04GuestBackend
from .paths import (DEFAULT_CONFIG, DEFAULT_CU_POLICY, DEFAULT_REGISTRY, EVIDENCE_DIR,
                    K04_ROOT, K05_ROOT, L02_ROOT, RUNTIME_DIR, ensure_paths)
from .profiles import guest_paths, load_config, load_cu_policy, load_m02, scopes_for
from .sysprobe import protect_file
from .tls_channel import PinnedHttpsClient, TlsError, load_pin

SENSITIVE_KEYS = {"secret", "token", "cookie", "nonce", "cap_id", "capability",
                  "confirm_code", "signature", "authorization", "data_b64"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fp(value: str, n: int = 10) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:n]


def _redact(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if str(key).lower() in SENSITIVE_KEYS and item:
                out[key] = "sha256:" + _fp(str(item))
            else:
                out[key] = _redact(item)
        return out
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class Gateway:
    def __init__(self, config_path: str = DEFAULT_CONFIG,
                 cu_policy_path: str = DEFAULT_CU_POLICY,
                 registry_path: str = DEFAULT_REGISTRY,
                 runtime_dir: str | None = None,
                 port: int | None = None,
                 mode: str = "synthetic"):
        ensure_paths()
        self.config = load_config(config_path)
        self.m02 = load_m02()
        self.mode = mode
        self.profile = dict((self.m02.get("modes") or {}).get(mode) or {})
        self.cu_policy_path = cu_policy_path
        self.registry_path = registry_path
        self.runtime = os.path.abspath(runtime_dir or RUNTIME_DIR)
        self.evidence = EVIDENCE_DIR
        os.makedirs(self.runtime, exist_ok=True)
        os.makedirs(self.evidence, exist_ok=True)
        self.workspace = str(self.profile.get("workspace")
                             or self.config.get("workspace") or "l02-guest-01")
        self.port = int(port if port is not None else
                        (self.profile.get("port")
                         or (self.config.get("agent") or {}).get("port", 8770)))
        self.host = str(self.profile.get("host")
                        or (self.config.get("agent") or {}).get("host", "127.0.0.1"))
        self.transport = str(self.profile.get("transport") or "http")
        scheme = "https" if self.transport == "https" else "http"
        self.base_url = "%s://%s:%d" % (scheme, self.host, self.port)
        self.tls_pin = ""
        pin_file = self.profile.get("pin_file")
        if pin_file:
            path = pin_file if os.path.isabs(pin_file) else os.path.join(L02_ROOT, pin_file)
            try:
                self.tls_pin = load_pin(path)
            except (OSError, ValueError):
                self.tls_pin = ""
        self.bundle_dir = str(self.profile.get("bundle_dir") or "")
        if self.bundle_dir and not os.path.isabs(self.bundle_dir):
            self.bundle_dir = os.path.join(L02_ROOT, self.bundle_dir)
        self.paths = guest_paths(self.runtime, self.workspace)
        for key in ("base", "sandbox"):
            os.makedirs(self.paths[key], exist_ok=True)
        for sub in ("inbox", "outbox"):
            os.makedirs(os.path.join(self.paths["sandbox"], sub), exist_ok=True)
        self.approvals = L02ApprovalStore(os.path.join(self.runtime, "approvals.db"))
        try:
            protect_file(os.path.join(self.runtime, "approvals.db"))
        except Exception:
            pass

        self.task_id: str | None = None
        self.scopes: tuple[str, ...] = ()
        self.cap: P.Capability | None = None
        self.test_caps: dict[str, P.Capability] = {}
        self.expiring_cap: P.Capability | None = None
        self.policy: Policy | None = None
        self.backend: K04GuestBackend | None = None
        self.session: ComputerUseSession | None = None
        self.agent_proc: subprocess.Popen | None = None
        self.connected = False
        self.paused = False
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self._seq = 0
        self._ring: deque = deque(maxlen=250)
        self.log_path = os.path.join(self.runtime, "l02_events.jsonl")
        self._log("gateway_init", {"workspace": self.workspace, "port": self.port,
                                   "mode": self.mode, "transport": self.transport})

    @property
    def remote(self) -> bool:
        return self.mode == "vm-desktop"

    @property
    def rehearsal(self) -> bool:
        return self.mode == "vm-desktop-rehearsal"

    def _bundle_task(self) -> dict:
        path = os.path.join(self.bundle_dir, "task.json") if self.bundle_dir else ""
        if path and os.path.isfile(path):
            try:
                return json.load(open(path, "r", encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return {}

    def _import_bundle(self) -> dict:
        """把 Prepare 阶段生成的 secret / capability / apps 搬进本任务目录。

        跨 VM 模式不能现场生成 secret，否则客体与宿主各拿一把钥匙。
        """
        if not self.bundle_dir or not os.path.isdir(self.bundle_dir):
            raise CuError("BUNDLE_MISSING",
                          "缺少 Guest 部署包：%s（先运行 m02 prepare）" % self.bundle_dir)
        mapping = {"secret": "guest.secret", "capability": "capabilities.json",
                   "apps": "guest_apps.json"}
        copied = []
        for key, name in mapping.items():
            source = os.path.join(self.bundle_dir, name)
            if not os.path.isfile(source):
                raise CuError("BUNDLE_INCOMPLETE", "部署包缺少 %s" % name)
            target = self.paths[key]
            os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
            with open(source, "rb") as src, open(target, "wb") as dst:
                dst.write(src.read())
            if key in ("secret", "capability"):
                protect_file(target)
            copied.append(name)
        return {"bundle": self.bundle_dir, "copied": copied}

    def _load_bundle_cap(self) -> P.Capability:
        store = P.CapabilityStore()
        store.load_json(self.paths["capability"])
        active = [c for c in store.active()
                  if str(c.task_id) == str(self.task_id) and not c.expired()]
        if not active:
            raise CuError("BUNDLE_CAP_MISSING",
                          "部署包里没有当前 task 的有效 capability：%s" % self.task_id)
        self.cap = active[0]
        return self.cap

    # -- logging ----------------------------------------------------------
    def _log(self, event: str, payload: dict | None = None) -> dict:
        with self.lock:
            self._seq += 1
            record = {"schema": "l02.event/1", "seq": self._seq, "at": _now(),
                      "event": event, "payload": _redact(payload or {}),
                      "pid": os.getpid()}
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._ring.append(record)
            return record

    def log_tail(self, n: int = 50) -> list[dict]:
        with self.lock:
            return list(self._ring)[-n:]

    # -- task / capability ------------------------------------------------
    def new_task(self, profile: str | None = None) -> str:
        profile = profile or self.config.get("task_profile") or "interactive"
        self.scopes = scopes_for(profile, self.config)
        if self.remote:
            self._import_bundle()
            bundle = self._bundle_task()
            if bundle.get("task_id"):
                self.task_id = str(bundle["task_id"])
                self.scopes = tuple(bundle.get("scopes") or self.scopes)
                self._write_meta(profile)
                self._log("task_from_bundle", {"task_id": self.task_id,
                                               "scopes": list(self.scopes)})
                return self.task_id
        stamp = datetime.now().strftime("%Y%m%d")
        self.task_id = "l02-%s-%s" % (stamp, secrets.token_hex(3))
        if not self.connected:
            try:
                P.CapabilityStore().dump_json(self.paths["capability"])
            except OSError:
                pass
        self._write_meta(profile)
        self._log("task_new", {"task_id": self.task_id, "profile": profile,
                               "scopes": list(self.scopes)})
        return self.task_id

    def _write_meta(self, profile: str) -> None:
        meta = {"schema": "l02.task/1", "task_id": self.task_id, "profile": profile,
                "scopes": list(self.scopes), "workspace": self.workspace,
                "agent_url": self.base_url, "created_at": _now(),
                "mode": self.mode, "transport": self.transport,
                "display": self.profile.get("display") or
                (self.config.get("agent") or {}).get("display", "synthetic"),
                "screens": self.config.get("screens")}
        with open(self.paths["meta"], "w", encoding="utf-8") as handle:
            json.dump(meta, handle, ensure_ascii=False, indent=2)

    def issue_capability(self, task_id: str | None = None,
                         scopes: tuple[str, ...] | None = None,
                         ttl: float = 3600.0) -> P.Capability:
        task_id = task_id or self.task_id
        scopes = scopes or self.scopes or scopes_for("interactive", self.config)
        if not task_id:
            raise CuError("NO_TASK", "先 new_task()")
        cap = self._issue(task_id, scopes, ttl)
        self.cap = cap
        return cap

    def _issue(self, task_id: str, scopes: tuple[str, ...], ttl: float = 3600.0) -> P.Capability:
        cap = P.Capability.issue(task_id, scopes, ttl_seconds=ttl)
        store = P.CapabilityStore()
        if os.path.exists(self.paths["capability"]):
            try:
                store.load_json(self.paths["capability"])
            except (ValueError, OSError, KeyError):
                pass
        store.add(cap)
        store.dump_json(self.paths["capability"])
        protect_file(self.paths["capability"])
        self._log("capability_issued", {"task_id": task_id, "scope_count": len(scopes),
                                        "expires_at": cap.expires_at,
                                        "cap_fp": _fp(cap.cap_id)})
        return cap

    def request_approval(self, action: str, target: str | None = None,
                         reason: str = "") -> dict:
        info = self.approvals.request(action, target or self.task_id or "",
                                      reason)
        self._log("approval_request", {"action": action, "target": target or self.task_id,
                                       "approval_id": info["approval_id"]})
        return info

    def grant_approval(self, approval_id: str, code: str) -> dict:
        approval = self.approvals.grant(approval_id, code)
        self._log("approval_grant", {"action": approval.action,
                                     "approval_id": approval.approval_id})
        return approval.to_dict()

    def _consume(self, action: str) -> dict:
        try:
            approval = self.approvals.consume(action, self.task_id or "")
        except ApprovalRequired as exc:
            raise CuError("APPROVAL_REQUIRED",
                          "%s 需要人工授权（request → 终端看码 → grant）" % action,
                          action=action) from exc
        self._log("approval_used", {"action": action,
                                    "approval_id": approval.approval_id})
        return approval.to_dict()

    def authorize_launch(self, app_id: str) -> None:
        if (self.config.get("approvals") or {}).get("require_app_launch", True):
            approval = self._consume("guest.app.launch")
            self._log("launch_authorized", {"app_id": app_id,
                                            "approval_id": approval["approval_id"]})

    # -- agent lifecycle ---------------------------------------------------
    def _secret(self) -> bytes:
        path = self.paths["secret"]
        if not os.path.exists(path):
            if self.remote:
                self._import_bundle()
            else:
                P.generate_secret(path)
        protect_file(path)
        return P.load_secret(path)

    def _write_apps(self) -> None:
        if self.remote:
            return
        apps = self.config.get("guest_apps") or []
        with open(self.paths["apps"], "w", encoding="utf-8") as handle:
            json.dump({"schema": "l02.guest-apps/1", "apps": apps}, handle,
                      ensure_ascii=False, indent=2)

    def _port_free(self) -> bool:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((self.host, self.port))
            return True
        except OSError:
            return False
        finally:
            sock.close()

    def client(self, timeout: float = 6.0):
        if self.cap is None:
            if not os.path.exists(self.paths["capability"]):
                raise CuError("NO_CAPABILITY", "没有 capability；先 connect()")
            store = P.CapabilityStore()
            store.load_json(self.paths["capability"])
            active = [c for c in store.active()
                      if str(c.task_id) == str(self.task_id) and not c.expired()]
            if not active:
                raise CuError("CAPABILITY_EXPIRED", "capability 已过期或已撤销")
            self.cap = active[0]
        if self.transport == "https":
            if not self.tls_pin:
                raise CuError("TLS_PIN_MISSING", "跨 VM 通道缺少 SPKI pin")
            return PinnedHttpsClient(self.base_url, self._secret(), self.cap, timeout,
                                     pin=self.tls_pin)
        return GuestClient(self.base_url, self._secret(), self.cap, timeout)

    def has_channel(self) -> bool:
        return (os.path.exists(self.paths["secret"])
                and os.path.exists(self.paths["capability"]))

    def hello(self) -> dict:
        try:
            return self.client(3.0).get_json("/v1/hello").get("data", {})
        except (GuestHttpError, GuestUnavailable) as exc:
            raise CuError("GUEST_UNAVAILABLE", str(exc)[:160]) from exc

    def guest_status(self) -> dict:
        try:
            return self.client(3.0).get_json("/v1/status").get("data", {})
        except (GuestHttpError, GuestUnavailable) as exc:
            raise CuError("GUEST_UNAVAILABLE", str(exc)[:160]) from exc

    def _port_owner_pid(self) -> int | None:
        if os.name != "nt":
            return None
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "(Get-NetTCPConnection -LocalPort %d -State Listen -ErrorAction "
                 "SilentlyContinue | Select-Object -First 1).OwningProcess" % self.port],
                capture_output=True, text=True, timeout=15, creationflags=0x08000000)
            text = (out.stdout or "").strip()
            return int(text) if text.isdigit() else None
        except Exception:
            return None

    def _reap_stale_guest(self) -> bool:
        """只在命令行确认是本 L02 Guest 时清理残留进程，绝不碰其他服务。"""
        pid = self._port_owner_pid()
        if not pid:
            return False
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % pid],
                capture_output=True, text=True, timeout=15, creationflags=0x08000000)
            cmdline = (out.stdout or "").strip()
        except Exception:
            return False
        if "l02_bridge.guest_extension" not in cmdline or ("--port %d" % self.port) not in cmdline:
            return False
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, text=True, timeout=15)
            self._log("stale_guest_reaped", {"pid": pid, "port": self.port})
        except Exception:
            return False
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if self._port_free():
                return True
            time.sleep(0.2)
        return self._port_free()

    def _start_agent(self) -> dict:
        if self.mode == "vm-desktop":
            try:
                hello = self.client(2.5).get_json("/v1/hello").get("data", {})
            except (GuestHttpError, GuestUnavailable, TlsError, CuError) as exc:
                raise CuError("VM_NOT_RUNNING",
                              "无法连接客体 %s：%s（先批准并启动 VM / 安装 Guest Agent）"
                              % (self.base_url, str(exc)[:120])) from exc
            if hello.get("task_id") != self.task_id:
                raise CuError("TASK_ID_MISMATCH",
                              "远端 agent task=%r != bundle task=%r"
                              % (hello.get("task_id"), self.task_id))
            self._log("remote_attach", {"url": self.base_url, "pid": hello.get("pid"),
                                        "transport": self.transport})
            return {"agent": "attached", "pid": hello.get("pid"), "external": True,
                    "remote": True, "transport": self.transport}
        if self._port_free():
            pass
        else:
            try:
                hello = self.client(2.0).get_json("/v1/hello").get("data", {})
                if hello.get("task_id") == self.task_id:
                    self._log("agent_attach", {"port": self.port, "pid": hello.get("pid")})
                    return {"agent": "attached", "pid": hello.get("pid"), "external": True}
                if not self._reap_stale_guest():
                    raise CuError("PORT_IN_USE",
                                  "端口 %d 被其他任务占用：%s"
                                  % (self.port, hello.get("task_id")))
            except Exception as exc:  # noqa: BLE001
                if self._reap_stale_guest():
                    pass
                else:
                    raise CuError("PORT_IN_USE", "端口 %d 被占用：%s" % (self.port, exc))
        cmd = [sys.executable, "-m", "l02_bridge.guest_extension",
               "--host", self.host, "--port", str(self.port),
               "--secret-file", self.paths["secret"],
               "--capability-file", self.paths["capability"],
               "--sandbox", self.paths["sandbox"],
               "--audit", self.paths["audit"],
               "--actions", self.paths["actions"],
               "--app-allowlist", self.paths["apps"],
               "--screen", "%dx%d" % tuple((self.config.get("agent") or {})
                                           .get("screen", [1280, 720]))]
        if self.rehearsal:
            cmd += ["--display", "vm-desktop", "--capture", "window",
                    "--allow-guest-input",
                    "--install-dir", L02_ROOT,
                    "--uia-dir", os.path.join(L02_ROOT, "deploy", "fixtures"),
                    "--test-surface", str(self.profile.get("test_surface")
                                          or "AgentHub L02 Probe")]
        else:
            cmd += ["--display", "synthetic", "--dry-run-input"]
        if (self.config.get("agent") or {}).get("test_hooks"):
            cmd.append("--test-hooks")
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [L02_ROOT, K04_ROOT, K05_ROOT,
             os.environ.get("PYTHONPATH", "")]).strip(os.pathsep)
        creationflags = 0x08000000 if os.name == "nt" else 0
        self.agent_proc = subprocess.Popen(cmd, cwd=L02_ROOT, env=env,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True, creationflags=creationflags)
        deadline = time.time() + 10.0
        last = ""
        while time.time() < deadline:
            if self.agent_proc.poll() is not None:
                err = (self.agent_proc.stderr.read() or "")[-400:]
                raise CuError("AGENT_EXITED", err or "agent exited early")
            try:
                hello = self.client(2.0).get_json("/v1/hello").get("data", {})
                self._log("agent_start", {"pid": self.agent_proc.pid,
                                          "task_id": hello.get("task_id")})
                return {"agent": "running", "pid": self.agent_proc.pid,
                        "external": False, "hello": hello.get("l02")}
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[:120]
                time.sleep(0.2)
        raise CuError("AGENT_NOT_READY", last or "agent did not answer signed hello")

    def _validate_display(self, l02: dict) -> None:
        if l02.get("host_desktop_captured"):
            raise CuError("HOST_DESKTOP_FORBIDDEN", "Guest 报告抓取了宿主桌面")
        if self.mode == "synthetic":
            if not l02.get("synthetic_display"):
                raise CuError("DISPLAY_NOT_SYNTHETIC",
                              "synthetic 模式只允许离屏画布")
            if not l02.get("dry_run_input"):
                raise CuError("INPUT_NOT_DRY_RUN", "Guest 未处于 dry-run")
            return
        if self.mode == "vm-desktop-rehearsal":
            if l02.get("display") != "vm-desktop":
                raise CuError("NOT_VM_DESKTOP", "profile 不是 vm-desktop")
            if l02.get("capture_target") != "window" or not l02.get("rehearsal"):
                raise CuError("REHEARSAL_CAPTURE_INVALID",
                              "宿主彩排只允许 PrintWindow 指定测试窗")
            if l02.get("guest_desktop_captured"):
                raise CuError("REHEARSAL_DESKTOP_CAPTURE", "宿主彩排不得抓桌面")
            return
        if self.mode == "vm-desktop":
            if l02.get("display") != "vm-desktop":
                raise CuError("NOT_VM_DESKTOP", "客体未运行 vm-desktop profile")
            if not l02.get("guest_desktop_captured"):
                raise CuError("GUEST_DESKTOP_NOT_CAPTURED",
                              "客体没有报告真实 GDI 桌面截图")
            if l02.get("capture_target") != "desktop":
                raise CuError("CAPTURE_TARGET_INVALID", "跨 VM 必须是客体桌面截图")
            if not l02.get("virtual_machine"):
                raise CuError("NOT_A_VM", "vm-desktop 只在虚拟机上启用")
            if str(l02.get("input_mode") or "").startswith("dry-run"):
                raise CuError("INPUT_MODE_INVALID", "vm-desktop 输入仍是 dry-run")
            return
        raise CuError("MODE_INVALID", "未知模式：%s" % self.mode)

    def connect(self, profile: str | None = None) -> dict:
        with self.lock:
            if self.connected:
                return {"connected": True, "task_id": self.task_id,
                        "note": "already connected"}
            if self.remote:
                self._import_bundle()
            if not self.task_id:
                self.new_task(profile)
            if (self.config.get("approvals") or {}).get("require_session_start", True):
                self._consume("workspace.session.start")
            self._secret()
            self._write_apps()
            if self.remote:
                self._load_bundle_cap()
            else:
                self.issue_capability()
            if (self.config.get("agent") or {}).get("provision_test_caps"):
                self.test_caps = {}
                for name in ("read", "control"):
                    try:
                        self.test_caps[name] = self._issue(self.task_id,
                                                           scopes_for(name, self.config))
                    except KeyError:
                        pass
                self.expiring_cap = self._issue(self.task_id, ("screen.read",), ttl=2.0)
            started = self._start_agent()
            hello = self.hello()
            if hello.get("task_id") != self.task_id:
                raise CuError("TASK_ID_MISMATCH",
                              "agent task=%r != gateway task=%r"
                              % (hello.get("task_id"), self.task_id))
            l02 = hello.get("l02") or {}
            self._validate_display(l02)
            self.policy = Policy.load(self.cu_policy_path)
            self.backend = K04GuestBackend(self.policy, self)
            self.session = ComputerUseSession(
                self.policy, backend=self.backend, session_id="main",
                task_id=self.task_id, workspace_root=os.path.join(self.runtime, "sessions"))
            self._clear_stale_lock()
            self._clear_stale_stop()
            self.session.open()
            self.connected = True
            self.stop_event.clear()
            self.paused = False
            self._log("connect", {"task_id": self.task_id, "agent": started,
                                  "mode": self.mode, "scopes": list(self.scopes),
                                  "hello_l02": l02})
            return {"connected": True, "task_id": self.task_id, "agent": started,
                    "scopes": list(self.scopes), "mode": self.mode,
                    "display": l02.get("display"), "capture_target": l02.get("capture_target"),
                    "virtual_machine": l02.get("virtual_machine"),
                    "tls": self.transport == "https",
                    "synthetic": self.mode == "synthetic"}

    def _clear_stale_stop(self) -> None:
        """新任务连接时清掉上一任务遗留的 STOP；同一任务的 STOP 必须显式 resume。"""
        path = Path(self.runtime) / "sessions" / "main" / "STOP"
        if not path.is_file():
            return
        try:
            holder = json.loads(path.read_text(encoding="utf-8"))
            if str(holder.get("task_id") or "") == str(self.task_id or ""):
                return
            path.unlink()
            self._log("stale_stop_removed", {"stop": str(path),
                                             "old_task": holder.get("task_id")})
        except (OSError, ValueError):
            pass

    def _clear_stale_lock(self) -> None:
        path = Path(self.runtime) / "sessions" / "locks" / ("%s.lock" % (self.task_id or ""))
        if not path.is_file():
            return
        try:
            holder = json.loads(path.read_text(encoding="utf-8"))
            pid = int(holder.get("pid") or 0)
            alive = False
            if pid:
                try:
                    os.kill(pid, 0)
                    alive = True
                except OSError:
                    alive = False
            if not alive:
                path.unlink()
                self._log("stale_lock_removed", {"lock": str(path), "dead_pid": pid})
        except (OSError, ValueError):
            pass

    def pause(self, reason: str = "panel pause") -> dict:
        with self.lock:
            if not self.connected:
                raise CuError("NOT_CONNECTED", "尚未连接 Guest")
            data = self.client(3.0).post_json("/v1/pause", {"reason": reason}).get("data", {})
            self.paused = True
            self._log("pause", {"reason": reason, "guest": data})
            return {"paused": True, "reason": reason, **data}

    def resume(self) -> dict:
        with self.lock:
            if not self.connected:
                raise CuError("NOT_CONNECTED", "尚未连接 Guest")
            data = self.client(3.0).post_json("/v1/resume", {}).get("data", {})
            if self.session:
                self.session.stop_flag.clear(scope="session")
                self.session.stop_flag.clear(scope="task")
                self.session.guard.touch()
            self.stop_event.clear()
            self.paused = False
            self._log("resume", {"guest": data})
            return {"paused": False, **data}

    def disconnect(self, reason: str = "operator disconnect") -> dict:
        with self.lock:
            if not self.connected and self.agent_proc is None:
                return {"connected": False, "note": "already disconnected"}
            self.stop_event.set()
            self._log("disconnect", {"reason": reason})
            ack = None
            if self.remote:
                ack = {"detached": True, "agent_stopped": False}
            else:
                try:
                    ack = self.client(3.0).post_json("/v1/stop", {}).get("data", {})
                except Exception as exc:  # noqa: BLE001
                    ack = {"error": str(exc)[:120]}
            proc = self.agent_proc
            if proc:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                self.agent_proc = None
            if self.session:
                try:
                    self.session.close()
                except Exception:
                    pass
                self.session = None
            self.backend = None
            self.connected = False
            self.paused = False
            self.cap = None
            try:
                P.CapabilityStore().dump_json(self.paths["capability"])
            except OSError:
                pass
            self._log("disconnected", {"ack": ack, "exit": proc.poll() if proc else None})
            return {"connected": False, "guest_ack": ack}

    # -- dispatch gate ----------------------------------------------------
    READ_ONLY = {"screenshot", "list_windows", "get_window", "read_ui_tree", "wait_for"}

    def assert_dispatch_allowed(self, tool: str) -> None:
        if self.stop_event.is_set():
            raise Stopped("STOPPED", "紧急停止已置位，拒绝 %s" % tool)
        if self.paused and tool not in self.READ_ONLY:
            raise Stopped("PAUSED", "Guest 已暂停，拒绝 %s" % tool)
        if not self.connected:
            raise CuError("NOT_CONNECTED", "Guest 未连接")

    # -- CU facade --------------------------------------------------------
    def cu_call(self, tool: str, arguments: dict | None = None) -> dict:
        if not self.session:
            raise CuError("NOT_CONNECTED", "会话未建立")
        self.assert_dispatch_allowed(tool)
        return self.session.call(tool, arguments or {})

    def screenshot_png(self, max_width: int = 1280) -> bytes:
        self.assert_dispatch_allowed("screenshot")
        return self.client(8.0).get_png("/v1/screenshot?max_width=%d" % int(max_width))

    def click_screen(self, x: int, y: int, button: str = "left") -> dict:
        self.assert_dispatch_allowed("click")
        return self.client(5.0).post_json("/v1/input/click",
                                          {"x": int(x), "y": int(y), "button": button}).get("data", {})

    # -- file exchange ----------------------------------------------------
    def file_put(self, local_path: str, remote_name: str | None = None) -> dict:
        self.assert_dispatch_allowed("file.put")
        import base64
        data = open(local_path, "rb").read()
        if len(data) > 8 * 1024 * 1024:
            raise CuError("FILE_TOO_LARGE", "max 8 MB")
        name = remote_name or os.path.basename(local_path)
        payload = {"name": name, "sha256": hashlib.sha256(data).hexdigest(),
                   "data_b64": base64.b64encode(data).decode("ascii")}
        result = self.client(8.0).post_json("/v1/file/put", payload).get("data", {})
        self._log("file_put", {"name": name, "bytes": result.get("bytes"),
                               "sha256": result.get("sha256")})
        return result

    def file_get(self, remote_name: str, local_path: str | None = None) -> dict:
        self.assert_dispatch_allowed("file.get")
        import base64
        body = self.client(8.0).post_json("/v1/file/get", {"name": remote_name}).get("data", {})
        data = base64.b64decode(body.get("data_b64") or "")
        if hashlib.sha256(data).hexdigest() != body.get("sha256"):
            raise CuError("FILE_HASH_MISMATCH", "下载内容 sha256 不符")
        target = local_path or os.path.join(self.runtime, "downloads", remote_name)
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(data)
        self._log("file_get", {"name": remote_name, "bytes": len(data),
                               "sha256": body.get("sha256")})
        return {"name": remote_name, "bytes": len(data), "sha256": body.get("sha256"),
                "local_path": target}

    # -- emergency stop ---------------------------------------------------
    def emergency_stop(self, reason: str = "operator emergency stop",
                       by: str = "panel") -> dict:
        """三层同时关闭：host gate → K05 stop flag → guest hard-stop。

        返回精确时间戳，供测试判定“在途动作边界”。
        """
        with self.lock:
            self.stop_event.set()          # 第 1 层：本进程后续分发立即拒绝
            flag = None
            if self.session:
                try:
                    self.session.stop_flag.set(scope="session", reason=reason)
                    self.session.stop_flag.set(scope="task", reason=reason)
                    flag = self.session.stop_flag.check()
                except Exception:
                    flag = None
            sent = time.time()
            ack: dict = {}
            error = None
            try:
                ack = self.client(3.0).post_json(
                    "/v1/tool/stop_execution", {"reason": reason}).get("data", {})
            except Exception as exc:  # noqa: BLE001
                error = str(exc)[:160]
            ack_at = time.time()
            self.paused = False
            self._log("emergency_stop", {"reason": reason, "by": by,
                                         "stop_sent_wall": sent, "stop_ack_wall": ack_at,
                                         "guest": ack, "error": error})
            return {"stopped": True, "reason": reason, "levels": 3,
                    "host_gate": True, "stop_flag": flag,
                    "guest_ack": ack, "error": error,
                    "stop_sent_wall": sent, "stop_ack_wall": ack_at}

    # -- K04 workspace facade ---------------------------------------------
    def k04_manager(self):
        from agenthub_ws.controller import WorkspaceManager
        return WorkspaceManager(L02_ROOT, self.registry_path)

    def k04_check(self) -> dict:
        manager = self.k04_manager()
        return {
            "list": manager.list_workspaces(),
            "status": manager.workspace_status(self.workspace),
            "connection_check": manager.connection_check(self.workspace),
            "guest_info": manager.guest_info(self.workspace),
        }

    # -- status -----------------------------------------------------------
    def status(self) -> dict:
        vm = {}
        state_file = os.path.join(L02_ROOT, "deploy", "state", "vm.json")
        if os.path.isfile(state_file):
            try:
                vm = json.load(open(state_file, "r", encoding="utf-8"))
            except (OSError, ValueError):
                vm = {"error": "unreadable"}
        out = {
            "schema": "l02.status/1", "at": _now(), "task_id": self.task_id,
            "workspace": self.workspace, "connected": self.connected,
            "paused": self.paused, "hard_stopped": self.stop_event.is_set(),
            "agent_url": self.base_url, "scopes": list(self.scopes),
            "mode": self.mode, "transport": self.transport,
            "tls_pin_fp": (hashlib.sha256(self.tls_pin.encode()).hexdigest()[:16]
                           if self.tls_pin else None),
            "vm": vm, "cap": None, "agent": None, "guest": None, "session": None,
            "lock": None, "pending_approvals": [], "screens": self.config.get("screens"),
            "panel": self.config.get("panel"), "log": self.log_tail(30),
        }
        if self.cap:
            out["cap"] = {"fp": _fp(self.cap.cap_id), "task_id": self.cap.task_id,
                          "scopes": list(self.cap.scopes),
                          "expires_in_s": round(self.cap.expires_at - time.time(), 1)}
        if self.agent_proc:
            out["agent"] = {"pid": self.agent_proc.pid,
                            "alive": self.agent_proc.poll() is None,
                            "managed": True}
        try:
            hello = self.hello()
            out["agent"] = {**(out["agent"] or {}), "pid": hello.get("pid"),
                            "alive": True, "uptime_s": hello.get("uptime_s"),
                            "l02": hello.get("l02")}
        except Exception as exc:  # noqa: BLE001
            out["agent"] = {**(out["agent"] or {}), "reachable": False,
                            "error": str(exc)[:120]}
        if self.connected:
            try:
                out["guest"] = self.guest_status()
            except Exception as exc:  # noqa: BLE001
                out["guest"] = {"error": str(exc)[:120]}
        if self.session:
            out["session"] = self.session.status()
            out["lock"] = self.session.lock.holder()
        out["pending_approvals"] = [
            {k: v for k, v in a.to_dict().items() if k != "confirm_code"}
            for a in self.approvals.pending()
        ]
        return out

    def close(self) -> None:
        try:
            if self.connected:
                self.disconnect("gateway close")
        finally:
            if self.session:
                try:
                    self.session.close()
                except Exception:
                    pass
                self.session = None
