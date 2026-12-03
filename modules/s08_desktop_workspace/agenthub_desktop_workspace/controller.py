"""工作台控制器：唯一的编排入口。

所有桌面能力都经 L02 ``Gateway``：
- 任务 / capability / nonce / HMAC / 授权 / 任务锁 / 三层急停 全部复用；
- 本控制器只做状态聚合、限流、布局、文件进度、能力检测；
- 不新增 Guest 端点，不新增输入通道，不缓存或展示任何凭证。
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

from . import capabilities, errors, files, layout, state, whitelist
from .paths import enable_child_shim, load_config, roots, runtime_path
from .throttle import LowResourceGuard

DEFAULT_LAYOUT_TARGET = "side"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return 0, 0


class WorkbenchController:
    def __init__(self, config: dict | None = None, *, capability_ttl: float = 60.0,
                 allow_simulated_operator: bool = False):
        self.config = config or load_config()
        self.capability_ttl = float(capability_ttl)
        self.allow_simulated_operator = bool(allow_simulated_operator)
        self._capability = capabilities.detect(self.config)
        self._capability_at = time.monotonic()
        self.guard = LowResourceGuard(self.config)
        files_cfg = self.config.get("files") or {}
        self.book = files.TransferBook(max_records=int(files_cfg.get("max_records") or 30),
                                       max_bytes=int(files_cfg.get("max_bytes") or 8 * 1024 * 1024),
                                       chunk=int(files_cfg.get("chunk_bytes") or 65536))
        self.link = state.LinkMeter()
        self.gateway = None
        self.mode: str | None = None
        self.layout_target = DEFAULT_LAYOUT_TARGET
        self.last_issue: dict | None = None
        self.last_shot: dict | None = None
        self._hello_l02: dict = {}
        self._windows: list[dict] = []
        self._vmware: dict | None = None
        self._vmware_at = 0.0
        self._approvals: dict[str, dict] = {}
        self._pending_codes: dict[str, str] = {}
        self._lock = threading.RLock()
        self._t0 = time.monotonic()
        self._started_at = _now()
        self._shot_counter = 0

    # -- capability --------------------------------------------------------
    def capability(self, *, force: bool = False) -> dict:
        with self._lock:
            if force or time.monotonic() - self._capability_at > self.capability_ttl:
                self._capability = capabilities.detect(self.config)
                self._capability_at = time.monotonic()
            return self._capability

    def product_mode(self) -> str:
        if self.gateway is not None:
            if self.gateway.mode == "vm-desktop":
                return "real_guest"
            if self.gateway.mode == "synthetic":
                return "simulated_guest"
        return self.capability().get("mode") or "browser_only"

    def _set_issue(self, issue: dict | None, source: str = "") -> None:
        if issue and source:
            issue = dict(issue)
            issue["source"] = source
        self.last_issue = issue

    def _issue_from(self, exc: Exception, source: str) -> dict:
        issue = errors.classify(exc, source=source).to_dict()
        self._set_issue(issue)
        return issue

    # -- gateway lifecycle -------------------------------------------------
    def _gateway_mode(self) -> str:
        cap = self.capability()
        if cap.get("gateway_mode"):
            return str(cap["gateway_mode"])
        if cap.get("mode") == "browser_only":
            raise errors.IssueError("MODE_NO_AGENT", "VM 不存在，浏览器入口没有 Guest Agent")
        raise errors.IssueError("GUEST_UNAVAILABLE", "没有可用的客体模式")

    def _ensure_gateway(self, mode: str | None = None) -> Any:
        if self.gateway is not None:
            return self.gateway
        from l02_bridge.gateway import Gateway
        chosen = mode or self._gateway_mode()
        runtime = runtime_path(self.config)
        if chosen == "synthetic":
            enable_child_shim()
            port = int((self.config.get("gateway") or {}).get("synthetic_port") or 8776)
            self.gateway = Gateway(runtime_dir=runtime, port=port, mode="synthetic")
        elif chosen == "vm-desktop":
            real_cfg = self.config.get("gateway") or {}
            if not real_cfg.get("real_connect_enabled", False):
                raise errors.IssueError(
                    "MODE_NO_AGENT",
                    "S08 本轮不读取真实客体密钥；真实连接由 L02 既有 Gateway 在 M02 授权后启用")
            self.gateway = Gateway(runtime_dir=runtime, mode="vm-desktop")
        else:
            raise errors.IssueError("MODE_NO_AGENT", "未知 Gateway 模式：%s" % chosen)
        self.mode = chosen
        return self.gateway

    def request_session(self) -> dict:
        """申请会话启动授权。确认码只打印到启动工作台的终端。"""
        with self._lock:
            gw = self._ensure_gateway()
            task = gw.task_id or gw.new_task()
            info = gw.request_approval("workspace.session.start", task,
                                       "S08 desktop workspace connect")
            self._approvals[info["approval_id"]] = {
                "action": info.get("action"), "at": _now(), "task_id": task}
            self._pending_codes = {info["approval_id"]: info["confirm_code"]}
            print("S08 approval %s action=workspace.session.start confirm_code=%s "
                  "(operator terminal only)" % (info.get("approval_id"),
                                                info.get("confirm_code")), flush=True)
            public = {k: v for k, v in info.items() if k != "confirm_code"}
            public.update({"needs_human_grant": True, "task_id": task,
                           "code_printed_to": "operator terminal only"})
            return public

    def grant_and_connect(self, approval_id: str, code: str) -> dict:
        with self._lock:
            gw = self._ensure_gateway()
            approved = gw.grant_approval(str(approval_id), str(code))
            result = gw.connect()
            self._after_connect()
            self._pending_codes.pop(str(approval_id), None)
            return {"approval": approved, "connect": result,
                    "state": self.state()}

    def connect_with_simulated_operator(self) -> dict:
        """仅验收 / demo：确认码不离开本进程。默认 UI 不提供这个入口。"""
        if not self.allow_simulated_operator:
            raise errors.IssueError("APPROVAL_REQUIRED",
                                    "控制器未启用模拟操作员；必须人工输入确认码")
        with self._lock:
            info = self.request_session()
            code = self._pending_codes.get(info["approval_id"], "")
            return self.grant_and_connect(info["approval_id"], code)

    def _after_connect(self) -> None:
        self.link.reset()
        self.last_issue = None
        self.guard.invalidate()
        try:
            self._hello_l02 = (self.gateway.hello() or {}).get("l02") or {}
        except Exception:  # noqa: BLE001
            self._hello_l02 = {}
        self._refresh_windows()

    def _refresh_windows(self) -> list[dict]:
        if not self.gateway or not self.gateway.connected:
            self._windows = []
            return []
        try:
            data = self.gateway.cu_call("list_windows", {})
            self._windows = list(data.get("windows") or [])
        except Exception as exc:  # noqa: BLE001
            self._windows = []
        return self._windows

    def disconnect(self) -> dict:
        with self.lock_action("disconnect"):
            if not self.gateway:
                return {"connected": False, "note": "no gateway"}
            result = self.gateway.disconnect("S08 operator disconnect")
            self._windows = []
            self.link.reset()
            self._end_of_session()
            return result

    def _end_of_session(self) -> None:
        self.last_shot = None

    def pause(self) -> dict:
        with self.lock_action("pause"):
            result = self._gateway_or_fail().pause("S08 panel pause")
            return result

    def resume(self) -> dict:
        with self.lock_action("resume"):
            result = self._gateway_or_fail().resume()
            self.last_issue = None
            return result

    def emergency_stop(self, reason: str = "S08 emergency stop") -> dict:
        # 急停不占用任务槽：宁可越过并发限制，也要立刻置位
        gw = self.gateway
        if gw is None or not gw.connected:
            self.last_issue = errors.issue("NOT_CONNECTED",
                                           detail="未连接会话，仅宿主侧无动作可停").to_dict()
            return {"stopped": True, "levels": 0, "reason": reason,
                    "note": "未连接客体；没有可停的会话"}
        try:
            result = gw.emergency_stop(reason, by="s08-workbench")
        except Exception as exc:  # noqa: BLE001
            self._issue_from(exc, "emergency_stop")
            raise
        self.guard.invalidate()
        return result

    def _gateway_or_fail(self) -> Any:
        if not self.gateway or not self.gateway.connected:
            raise errors.IssueError("NOT_CONNECTED", "尚未连接客体")
        return self.gateway

    def lock_action(self, label: str):
        @contextlib.contextmanager
        def _cm():
            try:
                with self.guard.task_slot(label):
                    yield
            except errors.IssueError:
                raise
            except Exception as exc:  # noqa: BLE001
                code = errors.normalize(getattr(exc, "code", "") or "UNKNOWN")
                raise errors.IssueError(code,
                                        getattr(exc, "detail", str(exc))) from exc
        return _cm()

    # -- screenshot --------------------------------------------------------
    def screenshot(self, *, max_width: int | None = None, manual: bool = False) -> dict:
        gw = self._gateway_or_fail()
        width = int(max_width or self.guard.screenshot_max_width)
        width = max(320, min(2048, width))
        key = "w%d" % width
        if not manual:
            cached = self.guard.cached(key)
            if cached:
                data, meta = cached
                meta["cache"] = "hit"
                self.last_shot = meta
                return {"data": data, "meta": meta}
        if manual:
            ok, wait = self.guard.allow_manual()
            if not ok:
                raise errors.IssueError("RESOURCE_LIMIT",
                                        "手动刷新冷却中，%d ms 后再试" % wait)
        allowed, wait = self.guard.allow_frame()
        if not allowed:
            cached = self.guard.cached(key)
            if cached:
                data, meta = cached
                meta.update({"cache": "stale", "throttled": True, "retry_after_ms": wait})
                self.last_shot = meta
                return {"data": data, "meta": meta}
            raise errors.IssueError("RESOURCE_LIMIT",
                                    "截图频率受限（%d ms 后可用）" % wait)
        started = time.perf_counter()
        try:
            data = gw.screenshot_png(width)
        except Exception as exc:  # noqa: BLE001
            self.link.record(None, False, str(exc))
            issue = self._issue_from(exc, "screenshot")
            raise errors.IssueError(issue["code"], issue["detail"]) from exc
        latency = (time.perf_counter() - started) * 1000
        self.link.record(latency, True)
        wpx, hpx = _png_size(data)
        self._shot_counter += 1
        source = str((self._hello_l02 or {}).get("frame_origin") or "guest-canvas")
        mode = self.product_mode()
        meta = {
            "at": _now(), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()[:16],
            "width": wpx, "height": hpx, "requested_width": width,
            "source": source, "simulated": mode == "simulated_guest",
            "mode": mode, "cache": "miss", "seq": self._shot_counter,
            "host_desktop_captured": False,
            "latency_ms": round(latency, 1),
        }
        self.guard.store(key, data, meta)
        self.last_shot = meta
        return {"data": data, "meta": dict(meta)}

    def refresh_now(self) -> dict:
        self.guard.invalidate()
        shot = self.screenshot(manual=True)
        return shot["meta"]

    # -- files -------------------------------------------------------------
    def put_file(self, local_path: str, remote_name: str | None = None) -> dict:
        gw = self._gateway_or_fail()
        name = files.safe_remote_name(remote_name or os.path.basename(local_path))
        size_hint = os.path.getsize(local_path) if os.path.isfile(local_path) else 0
        record = self.book.create("put", name, size_hint, local_path=local_path)
        tid = record["id"]
        try:
            with self.guard.task_slot("file_put"):
                total = files.check_size(local_path, self.book.max_bytes)
                self.book.update(tid, phase="hashing", bytes_total=total)
                last = [0]

                def _progress(done: int, size: int):
                    if done - last[0] >= max(self.book.chunk, size // 20 or 1):
                        last[0] = done
                        self.book.update(tid, bytes_done=done)

                digest, size = files.sha256_file(local_path, chunk=self.book.chunk,
                                                 progress=_progress)
                self.book.update(tid, sha256=digest, bytes_done=size, phase="sending")
                result = gw.file_put(local_path, name)
                self.book.update(tid, phase="verifying", bytes_done=size)
                remote = str(result.get("sha256") or "")
                verified = bool(remote) and remote == digest
                if remote and not verified:
                    raise errors.IssueError("FILE_HASH_MISMATCH",
                                            "客体声明 sha256 与本地不一致")
                self.book.update(tid, phase="done", ratio=1.0, remote_sha256=remote,
                                 verified=verified if remote else None,
                                 bytes_done=int(result.get("bytes") or size))
                self.last_issue = None
                return next(item for item in self.book.snapshot(limit=self.book.max_records)
                            if item["id"] == tid)
        except Exception as exc:  # noqa: BLE001
            self.book.update(tid, phase="failed", error=str(exc)[:160])
            issue = self._issue_from(exc, "file_put")
            raise errors.IssueError(issue["code"], issue["detail"]) from exc

    def get_file(self, remote_name: str) -> dict:
        gw = self._gateway_or_fail()
        name = files.safe_remote_name(remote_name)
        record = self.book.create("get", name, 0)
        tid = record["id"]
        try:
            with self.guard.task_slot("file_get"):
                self.book.update(tid, phase="receiving")
                result = gw.file_get(name)
                size = int(result.get("bytes") or 0)
                digest = str(result.get("sha256") or "")
                self.book.update(tid, bytes_total=size, bytes_done=size, phase="verifying")
                self.book.update(tid, phase="done", ratio=1.0, sha256=digest,
                                 verified=True, local_path=result.get("local_path"))
                self.last_issue = None
                return self.book.snapshot(limit=self.book.max_records)[0]
        except Exception as exc:  # noqa: BLE001
            self.book.update(tid, phase="failed", error=str(exc)[:160])
            issue = self._issue_from(exc, "file_get")
            raise errors.IssueError(issue["code"], issue["detail"]) from exc

    # -- apps --------------------------------------------------------------
    def apps(self) -> list[dict]:
        gw = self.gateway
        apps_path = ""
        if gw is not None:
            try:
                apps_path = gw.paths.get("apps") or ""
            except Exception:  # noqa: BLE001
                apps_path = ""
        apps = whitelist.load_apps(apps_path, self.config)
        cfg = self.config.get("whitelist") or {}
        require = bool(cfg.get("require_approval_on_launch", True))
        return whitelist.decorate(apps, self._windows, require_approval=require)

    def launch_app(self, app_id: str) -> dict:
        gw = self._gateway_or_fail()
        apps = whitelist.load_apps(gw.paths.get("apps") or "", self.config)
        plan = whitelist.launch_plan(app_id, apps,
                                     require_approval=bool((self.config.get("whitelist") or {})
                                                           .get("require_approval_on_launch", True)))
        if not plan.get("ok"):
            raise errors.IssueError(plan.get("code", "UNKNOWN"), plan.get("detail", ""))
        try:
            with self.guard.task_slot("launch_app"):
                result = gw.cu_call("launch_allowed_app",
                                    {"app_id": app_id, "arguments": []})
            self._refresh_windows()
            return {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "code", "") == "APPROVAL_REQUIRED":
                info = gw.request_approval("guest.app.launch", app_id,
                                           "S08 launch allowlisted app")
                self._pending_codes = {info["approval_id"]: info["confirm_code"]}
                print("S08 approval %s action=guest.app.launch confirm_code=%s "
                      "(operator terminal only)" % (info["approval_id"],
                                                    info["confirm_code"]), flush=True)
                public = {k: v for k, v in info.items() if k != "confirm_code"}
                return {"ok": False, "needs_human_grant": True, "approval": public,
                        "app_id": app_id}
            issue = self._issue_from(exc, "launch_app")
            raise errors.IssueError(issue["code"], issue["detail"]) from exc

    def grant_and_launch(self, approval_id: str, code: str, app_id: str) -> dict:
        gw = self._gateway_or_fail()
        gw.grant_approval(str(approval_id), str(code))
        self._pending_codes.pop(str(approval_id), None)
        return self.launch_app(app_id)

    # -- controls ----------------------------------------------------------
    def set_low_resource(self, enabled: bool, preset: dict | None = None) -> dict:
        snap = self.guard.set_enabled(bool(enabled), preset)
        if not enabled:
            snap = self.guard.snapshot()
        return snap

    def set_layout_target(self, target: str) -> dict:
        screens = layout.screens_from(self.config)
        layout.resolve(screens, target)
        self.layout_target = str(target)
        return layout.plan(self.config, self.layout_target)

    def set_screenshot_width(self, width: int) -> dict:
        self.guard.apply_preset({"screenshot_max_width": int(width)})
        self.guard.invalidate()
        return self.guard.snapshot()

    # -- vmware preview ----------------------------------------------------
    def vmware_preview(self, *, force: bool = False) -> dict:
        with self._lock:
            if self._vmware and not force and time.monotonic() - self._vmware_at < 30:
                return self._vmware
            preview_cfg = self.config.get("vmware_preview") or {}
            out: dict[str, Any] = {"schema": "s08.vmware-preview/1", "at": _now(),
                                   "execute": False,
                                   "read_only": True,
                                   "would_run": []}
            try:
                from l02_bridge import vmctl
                status = vmctl.status()
                estimate = vmctl.estimate()
                profile = vmctl.load_vm_profile()
                host = status.get("host") or {}
                mem = float(host.get("available_memory_gb") or 0)
                disk = float(host.get("d_free_gb") or 0)
                mem_gate = float(preview_cfg.get("memory_gate_gb") or 5.5)
                disk_gate = float(preview_cfg.get("disk_gate_gb") or 57.35)
                blocked = []
                if mem < mem_gate:
                    blocked.append({"code": "MEMORY_LOW",
                                    "detail": "可用内存 %.2f GB < 门槛 %.2f GB" % (mem, mem_gate)})
                if disk < disk_gate:
                    blocked.append({"code": "DISK_LOW",
                                    "detail": "D 盘可用 %.2f GB < 门槛 %.2f GB" % (disk, disk_gate)})
                out.update({
                    "status": {k: status.get(k) for k in
                               ("name", "vmx", "vmx_exists", "vmdk_exists", "running",
                                "agent_installed", "guest_ip", "agent_url")},
                    "host": {"available_memory_gb": mem, "d_free_gb": disk},
                    "estimate": estimate, "profile": profile.get("profiles"),
                    "gates": {"memory_gate_gb": mem_gate, "disk_gate_gb": disk_gate,
                              "passed": not blocked},
                    "blocked": blocked,
                    "steps": [
                        "校验并放置 Windows 10 LTSC 2021 x64 ISO",
                        "Invoke-L02VmDeploy.ps1 -Plan",
                        "-Create -Approve CREATE-VM（只建 vmdk/vmx）",
                        "-Start -Approve START-VM（无人值守安装）",
                        "-InstallGuest -Approve INSTALL-GUEST",
                        "-Workspace -Approve WORKSPACE",
                    ],
                    "media": capabilities.probe_image_iso(roots(self.config).get("l02") or ""),
                })
                out["ready"] = bool(out["status"].get("vmx_exists")
                                    and not blocked and out["media"].get("ready"))
            except Exception as exc:  # noqa: BLE001
                out["error"] = errors.classify(exc, source="vmware_preview").to_dict()
                out["ready"] = False
            self._vmware = out
            self._vmware_at = time.monotonic()
            return out

    # -- state -------------------------------------------------------------
    def _probe_link(self) -> None:
        gw = self.gateway
        if not gw or not gw.connected:
            return
        started = time.perf_counter()
        try:
            gw.hello()
            self.link.record((time.perf_counter() - started) * 1000, True)
        except Exception as exc:  # noqa: BLE001
            self.link.record(None, False, str(exc))

    def state(self, *, refresh_link: bool = True) -> dict:
        cap = self.capability()
        gw = self.gateway
        if refresh_link:
            self._probe_link()
        status: dict = {}
        if gw is not None:
            try:
                status = gw.status()
            except Exception as exc:  # noqa: BLE001
                status = {"error": str(exc)[:120]}
        guest = status.get("guest") or {}
        session = status.get("session") or {}
        identity = state.task_identity(gw)
        cap_state = state.capability_state(gw)
        mode = self.product_mode()
        badge = state.badge(mode, cap.get("simulated", False) or mode == "simulated_guest")
        connected = bool(status.get("connected"))
        paused = bool(status.get("paused"))
        stopped = bool(status.get("hard_stopped"))
        permission = state.input_permission(cap_state.get("scopes") or identity.get("scopes"),
                                            connected=connected, paused=paused,
                                            hard_stopped=stopped)
        if cap_state.get("present") and cap_state.get("expired"):
            permission["state"] = "blocked"
            permission["reason"] = "授权已过期，输入通道关闭"
            permission["enabled"] = False

        issues: list[dict] = list(cap.get("errors") or [])
        if cap_state.get("present") and cap_state.get("expired"):
            issues.append(errors.issue("CAPABILITY_EXPIRED",
                                       detail="剩余 %.0f s" % (cap_state.get("expires_in_s") or 0)).to_dict())
        if paused and connected:
            issues.append(errors.issue("PAUSED").to_dict())
        if stopped:
            issues.append(errors.issue("STOPPED").to_dict())
        if self.last_issue and self.last_issue.get("code") not in {i.get("code") for i in issues}:
            issues.append(self.last_issue)
        if isinstance(guest, dict) and guest.get("error"):
            issues.append(errors.classify(Exception(guest["error"]),
                                          source="guest_status").to_dict())
        dedup: list[dict] = []
        seen = set()
        for item in issues:
            key = (item.get("code"), item.get("detail"))
            if key in seen:
                continue
            seen.add(key)
            dedup.append(item)

        last_action = {}
        if isinstance(guest.get("action_tail"), list) and guest["action_tail"]:
            last_action = dict(guest["action_tail"][-1])
        current = session.get("current_target") or last_action.get("target")
        layout_plan = layout.plan(self.config, self.layout_target)
        transfers = [files.public_transfer(item) for item in self.book.snapshot(limit=10)]
        vmware = self.vmware_preview()

        return {
            "schema": "s08.workspace-state/1",
            "at": _now(),
            "uptime_s": round(time.monotonic() - self._t0, 1),
            "mode": mode,
            "label": badge["text"],
            "badge": badge,
            "simulated": mode == "simulated_guest",
            "connected": connected,
            "paused": paused,
            "hard_stopped": stopped,
            "capability": {k: cap.get(k) for k in
                           ("mode", "label", "simulated", "can_connect", "checks",
                            "browser_entry", "at")},
            "capability_errors": cap.get("errors") or [],
            "issues": dedup,
            "identity": identity,
            "authorization": {
                "capability": cap_state,
                "input": permission,
                "session_start_required": bool((self.config.get("security") or {})
                                               .get("require_session_start", True)),
                "pending": (status.get("pending_approvals") or []),
                "last_request": next(iter(self._approvals.values()), None),
                "code_channel": "operator terminal only",
            },
            "guest": {
                "connected": connected, "paused": paused, "hard_stopped": stopped,
                "display": (guest.get("display") if isinstance(guest, dict) else None),
                "capture_target": (guest.get("capture_target") if isinstance(guest, dict) else None),
                "input_mode": (guest.get("input_mode") if isinstance(guest, dict) else None),
                "virtual_machine": (guest.get("virtual_machine") if isinstance(guest, dict) else None),
                "frame_origin": ((status.get("agent") or {}).get("l02") or {}).get("frame_origin"),
                "windows": (guest.get("windows") if isinstance(guest, dict) else None),
                "counters": (guest.get("counters") if isinstance(guest, dict) else None),
                "uptime_s": (guest.get("uptime_s") if isinstance(guest, dict) else None),
                "stop_reason": (guest.get("stop_reason") if isinstance(guest, dict) else None),
                "agent": status.get("agent"),
                "error": (guest.get("error") if isinstance(guest, dict) else None),
            },
            "session": {
                "id": session.get("session_id"),
                "task_id": session.get("task_id"),
                "backend": session.get("backend"),
                "environment": session.get("environment"),
                "ops": session.get("ops"),
                "stop": session.get("stop"),
                "current_target": session.get("current_target"),
                "lock": status.get("lock"),
            },
            "current_operation": {
                "target": current,
                "last_action": last_action or None,
                "source": "guest.action_tail" if last_action else None,
            },
            "link": {
                **self.link.snapshot(),
                "transport": identity.get("transport"),
                "tls": identity.get("transport") == "https",
                "agent_url": identity.get("agent_url"),
                "capability_at": cap.get("at"),
            },
            "whitelist": {
                "apps": self.apps(),
                "digest": whitelist.allowlist_digest(
                    whitelist.load_apps((gw.paths.get("apps") if gw else "") or "", self.config)),
                "require_approval": bool((self.config.get("whitelist") or {})
                                         .get("require_approval_on_launch", True)),
            },
            "transfers": transfers,
            "limits": {**self.guard.snapshot(), "preset": self.guard.preset},
            "layout": layout_plan,
            "vmware": vmware,
            "shot": self.last_shot,
            "events": (status.get("log") or [])[-30:],
            "started_at": self._started_at,
            "server": {"cookie": "HttpOnly", "csrf_header": "X-S08-Workspace",
                       "token_in_url": False},
        }

    # -- shutdown ----------------------------------------------------------
    def close(self) -> None:
        gw = self.gateway
        if gw is None:
            return
        try:
            gw.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.gateway = None
