"""L02 验收编排：把协议、CU 工具、授权、急停、soak、工作台与安全卫生一次跑完。

全部在本机回环完成：Guest 是 K04 真实 agent 进程（L02 合成显示 profile），
输入是 dry-run，截图来自 Guest 离屏 Canvas，不读取宿主桌面、不调用 SendInput。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import threading
import time
import winreg
from datetime import datetime, timezone

from agenthub_cu.errors import CuError, LockContended, Stopped
from agenthub_cu.session import ComputerUseSession

from . import probe
from .gateway import Gateway
from .panel import L02Panel, close_browser, launch_browser
from .paths import EVIDENCE_DIR
from .sysprobe import process_stats, protect_file, virtual_screen, windows_with_prefix


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- host inventory ------------------------------------------------------
class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


def memory() -> dict:
    status = _MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return {"total_gb": round(status.ullTotalPhys / 1073741824, 2),
            "available_gb": round(status.ullAvailPhys / 1073741824, 2),
            "load_pct": int(status.dwMemoryLoad)}


def cpu_name() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except OSError:
        return platform.processor() or "unknown"


def disks() -> list[dict]:
    out = []
    for drive in ("C:\\", "D:\\"):
        try:
            usage = shutil.disk_usage(drive)
            out.append({"drive": drive, "total_gb": round(usage.total / 1073741824, 1),
                        "free_gb": round(usage.free / 1073741824, 1)})
        except OSError:
            continue
    return out


def isos() -> list[dict]:
    out = []
    for folder in (r"D:\\", os.path.expanduser(r"~\Downloads")):
        try:
            for name in os.listdir(folder):
                if name.lower().endswith(".iso"):
                    path = os.path.join(folder, name)
                    out.append({"path": path,
                                "gb": round(os.path.getsize(path) / 1073741824, 2)})
        except OSError:
            continue
    return out


def existing_vms() -> list[dict]:
    """只读：优先复用 K04 已采集的 VM 元数据，不重新遍历大目录、不碰 VM。"""
    k04 = os.environ.get("L02_K04_ROOT",
                         os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(k04, "evidence", "phase1_host_inventory.json")
    if os.path.isfile(path):
        try:
            doc = json.load(open(path, "r", encoding="utf-8"))
            return [{"workspace": v.get("workspace"), "vmx": v.get("vmx"),
                     "display_name": v.get("displayName"),
                     "memsize_mb": v.get("memsize_mb"), "numvcpus": v.get("numvcpus"),
                     "network": v.get("network"), "shared_folders": bool(v.get("shared_folders")),
                     "snapshots": v.get("snapshots"), "footprint_gb": (v.get("footprint") or {}).get("gb"),
                     "source": "k04 phase1 inventory (read-only)"}
                    for v in doc.get("vms") or []]
        except (ValueError, OSError):
            pass
    return []


def vmrun_exe() -> str:
    """Find vmrun without assuming a developer-machine layout."""
    override = os.environ.get("AGENTHUB_VMRUN")
    if override and os.path.exists(override):
        return override
    found = shutil.which("vmrun") or shutil.which("vmrun.exe")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe",
        r"C:\Program Files\VMware\VMware Workstation\vmrun.exe",
    ):
        if os.path.exists(candidate):
            return candidate
    return ""


def vmrun_list() -> list[str]:
    exe = vmrun_exe()
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "-T", "ws", "list"], capture_output=True,
                             text=True, timeout=20).stdout
        return [line.strip() for line in out.splitlines() if line.strip().endswith(".vmx")]
    except Exception:
        return []


def host_inventory() -> dict:
    mem = memory()
    disk = disks()
    d_free = next((d["free_gb"] for d in disk if d["drive"].startswith("D")), 0)
    vms = existing_vms()
    iso_list = isos()
    # VMware Tools 也叫 windows.iso（约 0.15GB），不能当安装盘；安装盘至少 2.5GB
    windows_iso = [i for i in iso_list
                   if "win" in os.path.basename(i["path"]).lower() and i["gb"] >= 2.5]
    if mem["available_gb"] >= 7.0 and d_free >= 70:
        profile = {"name": "A-win11-4g", "guest_os": "Windows 11 Pro 23H2",
                   "memory_gb": 4, "vcpu": 2, "disk_gb": 64, "thin": True,
                   "reason": "满足 Win11 最低要求且宿主仍有余量"}
    elif mem["available_gb"] >= 5.5 and d_free >= 45:
        profile = {"name": "B-win10-3g", "guest_os": "Windows 10 LTSC 2021",
                   "memory_gb": 3, "vcpu": 2, "disk_gb": 40, "thin": True,
                   "reason": "内存不足 7GB，4GB 会挤压宿主；3GB Win10 LTSC 可承载 headless agent"}
    elif mem["available_gb"] >= 3.5 and d_free >= 35:
        profile = {"name": "C-win10-2g", "guest_os": "Windows 10 LTSC 2021",
                   "memory_gb": 2, "vcpu": 2, "disk_gb": 32, "thin": True,
                   "reason": ("当前可用内存仅 %.1fGB：2GB 是能装能跑的底线，"
                              "安装前先关掉宿主后台任务争取升到 B 档" % mem["available_gb"])}
    else:
        profile = {"name": "D-blocked", "guest_os": "none",
                   "memory_gb": 0, "vcpu": 0, "disk_gb": 0, "thin": True,
                   "reason": "宿主余量不足，先释放内存/磁盘再建 VM"}
    dynamic_profile = dict(profile)
    # 部署档位以 deploy/vm_profile.json 的人工审阅结果为准；内存会随宿主负载波动，
    # 不能按某一瞬间的峰值自动放大 memsize。
    selected = None
    plan_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "deploy", "vm_profile.json")
    try:
        plan = json.load(open(plan_path, "r", encoding="utf-8"))
        chosen = next((p for p in plan.get("profiles") or []
                       if p.get("selected_for_current_host")), None)
        if chosen:
            selected = {"name": chosen.get("name"),
                        "guest_os": chosen.get("guest_os"),
                        "memory_gb": round(float(chosen.get("memory_mb", 0)) / 1024, 2),
                        "vcpu": chosen.get("vcpu"),
                        "disk_gb": chosen.get("disk_gb"),
                        "thin": chosen.get("disk_type", "").startswith("thin"),
                        "reason": chosen.get("why")}
    except (OSError, ValueError):
        selected = None
    doc = {
        "schema": "l02.host-inventory/1", "at": _now(),
        "host": {"os": platform.platform(), "python": platform.python_version(),
                 "cpu": cpu_name(), "cpu_threads": os.cpu_count(),
                 "memory": mem, "disks": disk,
                 "screens_metrics": virtual_screen()},
        "vmware": {"vmrun": vmrun_exe(),
                   "vmrun_exists": bool(vmrun_exe()),
                   "running_vms": vmrun_list()},
        "existing_vms_readonly": vms,
        "iso_images": iso_list,
        "windows_iso_present": bool(windows_iso),
        "windows_iso": windows_iso,
        "windows_iso_note": ("只把 >=2.5GB 的 win*.iso 视为安装盘；"
                             "D:\\VMware\\windows.iso 是 0.15GB Tools，不算"),
        "virtual_machines_started": vmrun_list(),
        "deploy_decision": {
            "profile": selected or dynamic_profile,
            "dynamic_profile_by_measure": dynamic_profile,
            "blocked_by_media": not bool(windows_iso),
            "note": ("未发现 Windows ISO：即使批准建 VM 也无法安装；"
                     "先准备官方 Windows 11/10 ISO，再按 profile A/B 创建"),
            "preconditions": {
                "min_free_ram_gb": 7.0 if profile["name"] == "A-win11-4g" else 5.0,
                "min_d_free_gb": 70 if profile["name"] == "A-win11-4g" else 45,
            },
        },
        "constraints": ["不启动/修改/删除任何已有 VM",
                        "不改共享目录与快照",
                        "新 VM 无共享目录、无拖放/复制粘贴、host-only 或无网卡"],
    }
    return doc


# ---- approval helpers ----------------------------------------------------
def operator_grant(gateway: Gateway, action: str, target: str | None = None,
                   reason: str = "acceptance operator simulation") -> dict:
    info = gateway.request_approval(action, target, reason)
    granted = gateway.grant_approval(info["approval_id"], info["confirm_code"])
    return {"approval_id": granted["approval_id"], "action": action,
            "operator": "simulated", "code_printed_to": "operator terminal only"}


def connect_for_test(gateway: Gateway) -> dict:
    task = gateway.new_task()
    operator_grant(gateway, "workspace.session.start", task, "acceptance connect")
    return gateway.connect()


# ---- K04 workspace checks ------------------------------------------------
def run_k04_checks(gateway: Gateway) -> dict:
    manager = gateway.k04_manager()
    out: dict = {"workspace": gateway.workspace}
    try:
        listing = manager.list_workspaces()
        item = next((w for w in listing["data"]["workspaces"]
                     if w["name"] == gateway.workspace), {})
        out["list_workspaces"] = {"ok": listing["ok"], "kind": item.get("kind"),
                                  "agent_url": item.get("agent_url")}
        status = manager.workspace_status(gateway.workspace)
        ws = (status["data"]["workspaces"] or [{}])[0]
        out["workspace_status"] = {"ok": status["ok"], "state": ws.get("state"),
                                   "pid": ws.get("pid")}
        check = manager.connection_check(gateway.workspace)
        detail = check["data"]["detail"]
        out["connection_check"] = {"ok": check["ok"], "auth": detail.get("auth"),
                                   "latency_ms": check["data"]["latency_ms"],
                                   "scopes": detail.get("scopes")}
        info = manager.guest_info(gateway.workspace)
        out["guest_info"] = {"ok": info["ok"], "l02": info["data"]["info"].get("l02"),
                             "task_id": info["data"]["info"].get("task_id")}
        out["task_from_guest_info"] = out["guest_info"].get("task_id")
        env, png, meta = manager.screenshot(gateway.workspace)
        out["screenshot"] = {"ok": env["ok"], "bytes": meta.get("bytes"),
                             "sha256": (meta.get("sha256") or "")[:16],
                             "source": meta.get("source")}
        click = manager.click(gateway.workspace, 120, 260)
        out["click"] = {"ok": click["ok"],
                        "hit": (click.get("data") or {}).get("hit"),
                        "executed_in": (click.get("data") or {}).get("executed_in")}
        pause = manager.pause(gateway.workspace, "k04 check")
        resume = manager.resume(gateway.workspace)
        out["pause_resume"] = {"pause_ok": pause["ok"],
                               "resume_ok": resume["ok"],
                               "paused": (pause.get("data") or {}).get("paused")}
        # file exchange：put 一个探针文件，再从 outbox 取回
        local = os.path.join(EVIDENCE_DIR, "_l02_probe.txt")
        with open(local, "w", encoding="utf-8") as handle:
            handle.write("l02 probe %s\n" % gateway.task_id)
        put = manager.file_exchange(gateway.workspace, "put", local, "l02_probe.txt")
        get = manager.file_exchange(gateway.workspace, "get",
                                    os.path.join(EVIDENCE_DIR, "k04_file_get.txt"),
                                    "task_result.txt")
        out["file_exchange"] = {"put_ok": put["ok"],
                                "put_bytes": (put.get("data") or {}).get("bytes"),
                                "get_ok": get["ok"],
                                "get_sha256": ((get.get("data") or {}).get("sha256") or "")[:16]}
    except Exception as exc:  # noqa: BLE001
        out["error"] = repr(exc)[:200]
    return out


# ---- protocol / auth -----------------------------------------------------
def run_protocol_checks(gateway: Gateway) -> dict:
    secret = gateway._secret()
    cap = gateway.cap
    out = {
        "unauthenticated": probe.unauthenticated(gateway.host, gateway.port),
        "replay": probe.replay(gateway.host, gateway.port, secret, cap),
        "tampered_body": probe.tampered_body(gateway.host, gateway.port, secret, cap),
        "skew": probe.skew(gateway.host, gateway.port, secret, cap),
        "task_mismatch": probe.task_mismatch(gateway.host, gateway.port, secret, cap),
        "unknown_capability": probe.unknown_capability(gateway.host, gateway.port,
                                                      secret, gateway.task_id),
    }
    expiring = gateway.expiring_cap
    if expiring:
        wait = max(0.0, expiring.expires_at - time.time() + 0.3)
        time.sleep(min(wait, 4.0))
        out["expired_capability"] = probe.single(gateway.host, gateway.port, secret, expiring)
    return out


def run_scope_checks(gateway: Gateway) -> dict:
    calls = probe.SCOPE_CALLS
    read_cap = gateway.test_caps.get("read")
    control_cap = gateway.test_caps.get("control")
    if not read_cap or not control_cap:
        return {"error": "test capabilities were not provisioned (config.provision_test_caps)"}
    return {
        "read_cap": {"scopes": list(read_cap.scopes),
                     "calls": probe.scope_probe(gateway, read_cap, calls)},
        "control_cap": {"scopes": list(control_cap.scopes),
                        "calls": probe.scope_probe(gateway, control_cap, calls)},
    }


# ---- CU 12 tools ---------------------------------------------------------
def run_cu_tools(gateway: Gateway) -> dict:
    session = gateway.session
    session.guard.touch()
    target = {"hwnd": 21001}
    out: dict = {}

    def call(name, args):
        started = time.time()
        try:
            result = session.call(name, args)
            out[name] = {"ok": True, "ms": int((time.time() - started) * 1000),
                         "result": result}
            return result
        except CuError as exc:
            out[name] = {"ok": False, "code": exc.code,
                         "detail": exc.detail[:160],
                         "extra": {k: v for k, v in (exc.extra or {}).items()
                                   if k in ("status", "action")}}
            return None

    call("list_windows", {})
    call("get_window", {"target": target})
    shot = call("screenshot", {"target": target})
    if shot:
        out["screenshot"]["bytes"] = shot.get("bytes")
        out["screenshot"]["mode"] = shot.get("mode")
        out["screenshot"]["path"] = shot.get("path")
    call("read_ui_tree", {"target": target})
    click = call("click", {"target": target, "x": 120, "y": 180})
    if click:
        out["click"]["hit"] = click.get("hit")
        out["click"]["presses"] = click.get("presses")
    call("wait_for", {"condition": "state_key", "value": "presses", "target": target,
                      "timeout_ms": 5000})
    call("type_text", {"target": target, "text": "L02-HELLO", "replace": True})
    call("press_key", {"target": target, "key": "TAB"})
    call("scroll", {"target": target, "x": 120, "y": 260, "delta": -120})
    call("double_click", {"target": target, "x": 120, "y": 180})

    # 启动应用：先验证“没有授权就被拒”，再走两步授权
    blocked = None
    try:
        gateway.backend.launch(gateway.policy.app_by_id("l02_probe"), ["demo01"],
                               token="t", evidence_dir=EVIDENCE_DIR)
    except CuError as exc:
        blocked = {"ok": False, "code": exc.code}
    out["launch_without_approval"] = blocked or {"ok": True, "unexpected": True}
    approval = operator_grant(gateway, "guest.app.launch", gateway.task_id,
                              "acceptance launch")
    launched = call("launch_allowed_app", {"app_id": "l02_probe", "arguments": ["demo01"]})
    if launched:
        out["launch_allowed_app"]["approval"] = approval["approval_id"]
        out["launch_allowed_app"]["hwnd"] = launched.get("hwnd")
        out["launch_allowed_app"]["created"] = launched.get("created")
    call("list_windows", {})

    # file exchange（K04 直接通道，同一 capability）
    local = os.path.join(EVIDENCE_DIR, "_l02_probe.txt")
    with open(local, "w", encoding="utf-8") as handle:
        handle.write("l02 probe %s\n" % gateway.task_id)
    out["file_put"] = {"ok": True, "result": gateway.file_put(local, "l02_probe.txt")}
    out["file_get"] = {"ok": True,
                       "result": gateway.file_get("task_result.txt",
                                                  os.path.join(EVIDENCE_DIR,
                                                               "cu_file_get.txt"))}
    return out


# ---- stop boundary -------------------------------------------------------
def _actions(path: str) -> list[dict]:
    out = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def run_stop_boundary(gateway: Gateway) -> dict:
    result: dict = {"task_id": gateway.task_id}
    error_box: list = []
    client = gateway.client(10.0)

    def inflight():
        try:
            client.post_json("/v1/input/click", {
                "target": {"hwnd": 21001}, "x": 120, "y": 180,
                "space": "client", "delay_ms": 3000,
                "reason": "in-flight boundary probe"})
            error_box.append({"ok": True})
        except Exception as exc:  # noqa: BLE001
            payload = getattr(exc, "payload", {}) or {}
            error_box.append({"ok": False, "status": getattr(exc, "status", None),
                              "error_code": payload.get("error_code")})

    before = gateway.screenshot_png(640)
    thread = threading.Thread(target=inflight, daemon=True)
    thread.start()
    time.sleep(0.5)
    stop = gateway.emergency_stop("boundary test", by="acceptance")
    thread.join(timeout=3.0)

    after_error = None
    try:
        gateway.client(3.0).get_png("/v1/screenshot?max_width=480")
        after_error = {"ok": True}
    except Exception as exc:  # noqa: BLE001
        payload = getattr(exc, "payload", {}) or {}
        after_error = {"ok": False, "status": getattr(exc, "status", None),
                       "error_code": payload.get("error_code")}

    session_block = None
    try:
        gateway.cu_call("click", {"target": {"hwnd": 21001}, "x": 120, "y": 180})
        session_block = {"ok": True}
    except CuError as exc:
        session_block = {"ok": False, "code": exc.code}

    status_ok = True
    try:
        gateway.guest_status()
    except Exception:  # noqa: BLE001
        status_ok = False

    resume = gateway.resume()
    resume_done_wall = time.time()
    resumed_click = None
    try:
        resumed_click = gateway.cu_call("click", {"target": {"hwnd": 21001},
                                                  "x": 120, "y": 180})
    except CuError as exc:
        resumed_click = {"ok": False, "code": exc.code}

    actions = _actions(gateway.paths["actions"])
    sent, ack = stop["stop_sent_wall"], stop["stop_ack_wall"]
    click_actions = [a for a in actions if a.get("tool") == "click" and a.get("phase") in
                     ("begin", "effect", "abort")]
    before_stop = [a for a in click_actions
                   if a["phase"] == "begin" and float(a.get("t_wall") or 0) <= sent]
    last_begin = before_stop[-1] if before_stop else None
    abort = next((a for a in click_actions if a["phase"] == "abort"
                  and float(a.get("t_wall") or 0) > sent), None)
    stop_effect = next((a for a in reversed(actions) if a.get("tool") == "stop_execution"
                        and a.get("phase") == "effect"), None)
    effects_after = [a for a in actions if a.get("phase") == "effect"
                     and sent < float(a.get("t_wall") or 0) <= resume_done_wall
                     and a.get("tool") != "stop_execution"]
    result.update({
        "stop_levels": stop["levels"],
        "stop_sent_wall": sent, "stop_ack_wall": ack,
        "guest_ack": stop.get("guest_ack"),
        "in_flight": error_box[0] if error_box else {"ok": None},
        "in_flight_begin_wall": last_begin.get("t_wall") if last_begin else None,
        "in_flight_abort_wall": abort.get("t_wall") if abort else None,
        "abort_latency_ms": round(((abort or {}).get("t_wall", sent) - sent) * 1000, 1),
        "stop_effect_wall": stop_effect.get("t_wall") if stop_effect else None,
        "effects_after_stop": len(effects_after),
        "new_dispatch_after_stop": session_block,
        "raw_screenshot_after_stop": after_error,
        "status_still_readable": status_ok,
        "resume": resume,
        "resumed_click": {"ok": bool(resumed_click and resumed_click.get("ok", True)),
                          "presses": (resumed_click or {}).get("presses")},
        "screen_changed_before_stop": hashlib.sha256(before).hexdigest()[:12],
    })
    return result


# ---- soak ---------------------------------------------------------------
def run_soak(gateway: Gateway, rounds: int = 14) -> dict:
    if gateway.session:
        gateway.session.guard.touch()
    host_pid = os.getpid()
    guest_pid = int(gateway.hello().get("pid") or 0)
    host0 = process_stats(host_pid)
    guest0 = process_stats(guest_pid)
    threads0 = threading.active_count()
    ops = 0
    errors: list[dict] = []
    started = time.time()
    tools = [
        ("screenshot", {"target": {"hwnd": 21001}}),
        ("click", {"target": {"hwnd": 21001}, "x": 120, "y": 180}),
        ("type_text", {"target": {"hwnd": 21001}, "text": "soak", "replace": True}),
        ("press_key", {"target": {"hwnd": 21001}, "key": "TAB"}),
        ("scroll", {"target": {"hwnd": 21001}, "x": 120, "y": 290, "delta": 120}),
        ("read_ui_tree", {"target": {"hwnd": 21001}}),
        ("list_windows", {}),
        ("wait_for", {"condition": "state_key", "value": "presses",
                      "target": {"hwnd": 21001}, "timeout_ms": 8000}),
        ("get_window", {"target": {"hwnd": 21001}}),
    ]
    for index in range(rounds):
        for name, args in tools:
            try:
                gateway.cu_call(name, dict(args))
                ops += 1
            except CuError as exc:
                errors.append({"round": index, "tool": name, "code": exc.code})
        if index % 4 == 0:
            try:
                gateway.file_get("task_result.txt",
                                 os.path.join(EVIDENCE_DIR, "soak_get.txt"))
                ops += 1
            except CuError as exc:
                errors.append({"round": index, "tool": "file_get", "code": exc.code})
    time.sleep(0.5)
    host1 = process_stats(host_pid)
    guest1 = process_stats(guest_pid)
    threads1 = threading.active_count()

    lock_probe = {"second_session_blocked": False, "code": None}
    try:
        second = ComputerUseSession(gateway.policy, backend=gateway.backend,
                                    session_id="soak-second", task_id=gateway.task_id,
                                    workspace_root=os.path.join(gateway.runtime, "sessions"))
        try:
            second.open()
            second.close()
        except LockContended as exc:
            lock_probe = {"second_session_blocked": True, "code": exc.code}
        except Exception as exc:  # noqa: BLE001
            lock_probe = {"second_session_blocked": False, "code": type(exc).__name__}
    except Exception as exc:  # noqa: BLE001
        lock_probe = {"second_session_blocked": False, "code": repr(exc)[:80]}

    holder = gateway.session.lock.holder() if gateway.session else None
    return {
        "rounds": rounds, "ops": ops, "seconds": round(time.time() - started, 1),
        "errors": errors,
        "host": {"before": host0, "after": host1,
                 "handles_delta": (host1.get("handles") or 0) - (host0.get("handles") or 0),
                 "working_set_delta_mb": round((host1.get("working_set_mb") or 0)
                                               - (host0.get("working_set_mb") or 0), 2)},
        "guest": {"before": guest0, "after": guest1,
                  "handles_delta": (guest1.get("handles") or 0) - (guest0.get("handles") or 0),
                  "working_set_delta_mb": round((guest1.get("working_set_mb") or 0)
                                                - (guest0.get("working_set_mb") or 0), 2)},
        "threads": {"before": threads0, "after": threads1},
        "lock": lock_probe, "lock_holder": holder,
    }


# ---- panel --------------------------------------------------------------
def _cookie_from(headers: dict) -> str:
    raw = headers.get("Set-Cookie") or headers.get("set-cookie") or ""
    for part in raw.split(";"):
        part = part.strip()
        if part.startswith("l02sid="):
            return part.split("=", 1)[1]
    return ""


def run_panel_checks(gateway: Gateway, *, launch: bool = True) -> dict:
    panel = L02Panel(gateway, port=8798, display=(gateway.config.get("panel") or {}).get("display"),
                     refresh_ms=(gateway.config.get("panel") or {}).get("refresh_ms", 1200))
    out: dict = {"url": panel.url, "port": panel.port, "display": panel.display}
    threading.Thread(target=panel.serve_forever, daemon=True).start()
    time.sleep(0.3)
    try:
        anonymous = probe.request(panel.host, panel.port, "GET", "/",
                                  {"User-Agent": "l02-probe"})
        out["anonymous_get"] = {"status": anonymous[0]}
        nav = probe.request(panel.host, panel.port, "GET", "/",
                            {"User-Agent": "Mozilla/5.0 L02", "Sec-Fetch-Mode": "navigate"})
        out["pair_navigation"] = {"status": nav[0],
                                  "set_cookie": bool(_cookie_from(nav[1])),
                                  "location": nav[1].get("Location")}
        cookie = _cookie_from(nav[1])
        cookie_header = {"Cookie": "l02sid=" + cookie}
        page = probe.request(panel.host, panel.port, "GET", "/", cookie_header)
        out["paired_page"] = {"status": page[0],
                              "has_title": b"L02 WORKSPACE" in page[2]}
        state_raw = probe.request(panel.host, panel.port, "GET", "/api/state", cookie_header)
        state = json.loads(state_raw[2].decode("utf-8"))
        state_text = state_raw[2].decode("utf-8", "replace")
        actual_cap = gateway.cap.cap_id if gateway.cap else ""
        actual_secret = gateway._secret().decode("ascii", "ignore")
        out["state"] = {"status": state_raw[0], "task_id": state.get("task_id"),
                        "connected": state.get("connected"),
                        "paired": (state.get("panel") or {}).get("paired"),
                        "has_cap_id": bool(actual_cap and actual_cap in state_text),
                        "has_secret": bool(actual_secret and actual_secret in state_text),
                        "has_session_token": panel.session_token in state_text,
                        "has_confirm_code": "confirm_code" in state_text}

        leak = []
        body_text = state_raw[2].decode("utf-8", "replace")
        for label, value in (("session_token", panel.session_token),
                             ("cap_id", actual_cap),
                             ("secret", actual_secret)):
            if value and value in body_text:
                leak.append(label)
        html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                 "panel", "index.html"), "r", encoding="utf-8").read()
        js = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                               "panel", "app.js"), "r", encoding="utf-8").read()
        out["state_leaks"] = leak
        out["static_leaks"] = [name for name, value in
                               (("session_token", panel.session_token),
                                ("cap_id", actual_cap), ("secret", actual_secret))
                               if value and (value in html or value in js)]
        out["url_has_query"] = "?" in panel.url

        shot = probe.request(panel.host, panel.port, "GET", "/api/shot", cookie_header)
        out["shot"] = {"status": shot[0], "png": shot[2][:8] == b"\x89PNG\r\n\x1a\n",
                       "bytes": len(shot[2])}
        no_header = probe.request(panel.host, panel.port, "POST", "/api/action",
                                  {**cookie_header, "Content-Type": "application/json"},
                                  b'{"op":"refresh"}')
        out["post_without_csrf_header"] = {"status": no_header[0],
                                           "error_code": (json.loads(no_header[2] or b"{}")
                                                          .get("error_code"))}
        post = probe.request(panel.host, panel.port, "POST", "/api/action",
                             {**cookie_header, "Content-Type": "application/json",
                              "X-L02-Panel": "1",
                              "Origin": "http://127.0.0.1:%d" % panel.port},
                             b'{"op":"refresh"}')
        out["post_with_csrf_header"] = {"status": post[0],
                                        "ok": json.loads(post[2] or b"{}").get("ok")}
        base_post = {**cookie_header, "Content-Type": "application/json",
                     "X-L02-Panel": "1",
                     "Origin": "http://127.0.0.1:%d" % panel.port}
        pause = probe.request(panel.host, panel.port, "POST", "/api/action", base_post,
                              b'{"op":"pause"}')
        state_paused = json.loads(probe.request(panel.host, panel.port, "GET",
                                                "/api/state", cookie_header)[2])
        resume = probe.request(panel.host, panel.port, "POST", "/api/action", base_post,
                               b'{"op":"resume"}')
        state_resumed = json.loads(probe.request(panel.host, panel.port, "GET",
                                                 "/api/state", cookie_header)[2])
        logs = state_resumed.get("log") or []
        out["panel_pause_resume"] = {
            "pause_status": pause[0], "paused": state_paused.get("paused"),
            "resume_status": resume[0], "resumed_paused": state_resumed.get("paused"),
            "log_lines": len(logs),
        }

        if launch:
            panel.rearm_pairing(25)
            info = launch_browser(panel)
            out["browser"] = info
            deadline = time.time() + 12
            window = None
            while time.time() < deadline:
                windows = windows_with_prefix("L02")
                window = next((w for w in windows if "Workspace" in w["title"]), None)
                if window:
                    break
                time.sleep(0.5)
            out["browser_window"] = window
            if window:
                expected = (panel.display or {}).get("x", -1707)
                out["browser_window"]["matches_side_screen"] = (
                    abs(window["left"] - expected) <= 40)
            out["browser_close"] = close_browser(panel)
    finally:
        try:
            panel.httpd.shutdown()
            panel.httpd.server_close()
        except Exception:
            pass
    return out


# ---- security hygiene ---------------------------------------------------
SENSITIVE_STATIC_PATTERNS = ("SendInput(", "mouse_event(", "keybd_event(", "pyautogui.",
                             "SetForegroundWindow(", "SendKeys(", "capture_screen_png(")
TOKEN_URL_LITERAL = ('"?token=', "'?token=")
SCAN_IMPL_FILES = ("guest_extension.py", "panel.py", "guest_backend.py", "gateway.py")
SCAN_SUFFIXES = (".py", ".json", ".jsonl", ".txt", ".log", ".md", ".js", ".html", ".css")
SCAN_SKIP_DIRS = ("edge-l02-profile", "screenshots", "__pycache__")


def run_security_hygiene(gateway: Gateway) -> dict:
    out: dict = {"static_scan": {}, "log_scan": {}, "acl": {}, "event_count": 0}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hits = []
    for name in SCAN_IMPL_FILES:
        path = os.path.join(root, "l02_bridge", name)
        if not os.path.isfile(path):
            continue
        text = open(path, "r", encoding="utf-8", errors="replace").read()
        for pattern in SENSITIVE_STATIC_PATTERNS:
            if pattern in text:
                hits.append({"file": "l02_bridge/" + name, "pattern": pattern})
    out["static_scan"]["host_input_patterns"] = hits
    out["static_scan"]["guest_calls_host_capture"] = [
        h for h in hits if h["pattern"] == "capture_screen_png("]
    out["static_scan"]["token_in_url_pattern"] = [
        {"file": "l02_bridge/" + name, "pattern": literal}
        for name in SCAN_IMPL_FILES
        for literal in TOKEN_URL_LITERAL
        if os.path.isfile(os.path.join(root, "l02_bridge", name))
        and literal in open(os.path.join(root, "l02_bridge", name), encoding="utf-8").read()]

    secret = gateway._secret().decode("ascii", "ignore")
    cap_id = gateway.cap.cap_id if gateway.cap else ""
    leaks: list[dict] = []
    scanned = 0
    for base in (gateway.runtime, EVIDENCE_DIR):
        for folder, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SCAN_SKIP_DIRS]
            for name in files:
                if not name.endswith(SCAN_SUFFIXES) or name.endswith(".pyc"):
                    continue
                if name in ("capabilities.json",):
                    # 服务端 capability 目录是凭证存储，必须含 cap_id；只校验 ACL
                    continue
                path = os.path.join(folder, name)
                try:
                    if os.path.getsize(path) > 8 * 1024 * 1024:
                        continue
                    text = open(path, "r", encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                scanned += 1
                for label, value in (("secret", secret), ("cap_id", cap_id)):
                    if value and value in text:
                        leaks.append({"file": os.path.relpath(path, root),
                                      "value": label})
    out["log_scan"]["files_scanned"] = scanned
    out["log_scan"]["leaks"] = leaks
    out["acl"] = {"secret": protect_file(gateway.paths["secret"]),
                  "capability": protect_file(gateway.paths["capability"]),
                  "approvals": protect_file(os.path.join(gateway.runtime, "approvals.db"))}
    events = []
    try:
        with open(os.path.join(gateway.runtime, "l02_events.jsonl"), "r",
                  encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle if line.strip()]
    except (OSError, ValueError):
        pass
    out["event_count"] = len(events)
    out["events_with_raw_capability"] = sum(
        1 for e in events if re.search(r"cap_[0-9a-f]{16}", json.dumps(e.get("payload") or {})))
    out["nonce_policy"] = ("guest_audit stores nonce as sha256 prefix; "
                           "l02_events redacts nonce/cap_id and keeps fingerprints only")
    out["panel_token_scan"] = "not applicable: panel token is HttpOnly and never serialized"
    return out


# ---- orchestration ------------------------------------------------------
def run_all(*, rounds: int = 14, panel_launch: bool = True) -> dict:
    started = time.time()
    inventory = host_inventory()
    gateway = Gateway()
    result: dict = {"schema": "l02.acceptance/1", "at": _now(),
                    "inventory": inventory, "operator": "simulated"}
    try:
        result["connect"] = connect_for_test(gateway)
        result["k04"] = run_k04_checks(gateway)
        result["protocol"] = run_protocol_checks(gateway)
        result["scope"] = run_scope_checks(gateway)
        result["cu"] = run_cu_tools(gateway)
        result["stop_boundary"] = run_stop_boundary(gateway)
        result["soak"] = run_soak(gateway, rounds)
        panel_result = run_panel_checks(gateway, launch=panel_launch)
        result["panel"] = panel_result
        result["security"] = run_security_hygiene(gateway)
        result["task"] = {
            "gateway": gateway.task_id,
            "hello": gateway.hello().get("task_id"),
            "session": gateway.session.task_id if gateway.session else None,
            "capability": gateway.cap.task_id if gateway.cap else None,
            "k04_check": result["k04"].get("task_from_guest_info"),
        }
        # 证据截图：直接保存 Guest 合成帧，不截宿主桌面
        frame = gateway.screenshot_png(1280)
        frame_path = os.path.join(EVIDENCE_DIR, "panel_frame.png")
        with open(frame_path, "wb") as handle:
            handle.write(frame)
        result["evidence_frame"] = {"path": frame_path,
                                    "sha256": hashlib.sha256(frame).hexdigest(),
                                    "bytes": len(frame),
                                    "source": "guest-canvas",
                                    "host_desktop_captured": False}
        result["disconnect"] = gateway.disconnect("acceptance final")
        result["port_released"] = gateway._port_free()
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = repr(exc)[:300]
    finally:
        result["seconds"] = round(time.time() - started, 1)
        try:
            gateway.close()
        except Exception:
            pass
    return result


def write_evidence(result: dict) -> dict:
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    paths = {}
    for key, name in (("host", "host_inventory.json"), ("stop", "stop_boundary.json"),
                      ("soak", "soak.json"), ("panel", "panel.json"),
                      ("security", "security_hygiene.json")):
        payload = result.get({"host": "inventory", "stop": "stop_boundary",
                              "soak": "soak", "panel": "panel",
                              "security": "security"}[key]) or {}
        path = os.path.join(EVIDENCE_DIR, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        paths[key] = path
    matrix = {k: v for k, v in result.items()
              if k not in ("inventory", "stop_boundary", "soak", "panel", "security")}
    matrix_path = os.path.join(EVIDENCE_DIR, "l02_matrix.json")
    with open(matrix_path, "w", encoding="utf-8") as handle:
        json.dump(matrix, handle, ensure_ascii=False, indent=2)
    paths["matrix"] = matrix_path
    return paths


def write_hashes() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    lines = []
    for folder, _dirs, files in os.walk(root):
        if os.sep + "runtime" in folder or os.sep + "evidence" in folder:
            continue
        for name in sorted(files):
            if name.endswith((".py", ".json", ".js", ".html", ".css", ".ps1", ".md")):
                path = os.path.join(folder, name)
                digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
                lines.append("%s  %s" % (digest, os.path.relpath(path, root)))
    out = os.path.join(EVIDENCE_DIR, "SHA256SUMS.txt")
    with open(out, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return out
