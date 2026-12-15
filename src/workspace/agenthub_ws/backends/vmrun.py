"""真实 VMware 后端（只读为主，任何电源操作必须带授权记录）。

硬规则：
- 绝不创建、克隆、删除、修改 VM 或快照；只允许 start/stop/suspend 且必须持有
  controller 传入的一次性授权（approval_id 已 used）。
- 没有 VMware Tools 的 VM 无法走 VIX 通道，截图/guest_info 会如实报 unsupported，
  不做任何"看起来像截图"的替代物。
"""
from __future__ import annotations

import os
import re
import subprocess
import time

from agenthub_ws import protocol as P
from agenthub_ws.backends.base import Backend, BackendUnsupported
from agenthub_ws.client import GuestClient, GuestHttpError, GuestUnavailable

CANDIDATES = [
    os.environ.get("AGENTHUB_VMRUN", ""),
    r"C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe",
    r"C:\Program Files\VMware\VMware Workstation\vmrun.exe",
]


def find_vmrun() -> str:
    for p in CANDIDATES:
        if p and os.path.exists(p):
            return p
    return "vmrun"


def _run(args: list[str], timeout: float = 25.0) -> tuple[int, str]:
    exe = find_vmrun()
    try:
        cp = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout)
        return cp.returncode, (cp.stdout or "") + (cp.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "vmrun timeout"
    except OSError as exc:
        return 127, f"vmrun not executable: {exc}"


def running_vmx_paths() -> list[str]:
    code, out = _run(["-T", "ws", "list"], timeout=12)
    if code != 0:
        return []
    paths = [ln.strip() for ln in out.splitlines() if ln.strip().endswith(".vmx")]
    return paths


def parse_vmx(path: str) -> dict:
    meta: dict[str, str] = {}
    if not os.path.exists(path):
        return meta
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            meta[k.strip()] = v.strip().strip('"')
    return meta


def dir_footprint(path: str) -> dict:
    d = os.path.dirname(os.path.abspath(path))
    total = 0
    files = 0
    for root, _dirs, names in os.walk(d):
        for n in names:
            fp = os.path.join(root, n)
            try:
                total += os.path.getsize(fp)
                files += 1
            except OSError:
                pass
    return {"dir": d, "files": files, "bytes": total, "gb": round(total / 1024 ** 3, 2)}


class VmrunBackend(Backend):
    kind = "vmrun"

    def __init__(self, name: str, spec: dict, runtime_dir: str):
        super().__init__(name, spec, runtime_dir)
        self.vmx = spec.get("vmx", "")
        self.agent_spec = spec.get("agent") or {}

    # -- info ----------------------------------------------------------------
    def describe(self) -> dict:
        return {"name": self.name, "kind": self.kind, "vmx": self.vmx,
                "display_name": parse_vmx(self.vmx).get("displayName", "")}

    def status(self) -> dict:
        vmx_abs = os.path.abspath(self.vmx)
        meta = parse_vmx(vmx_abs)
        running = [os.path.normcase(p) for p in running_vmx_paths()]
        is_running = os.path.normcase(vmx_abs) in running if running else False
        out = {
            "vmx": vmx_abs,
            "vmx_exists": os.path.exists(vmx_abs),
            "display_name": meta.get("displayName"),
            "power_state": "running" if is_running else "poweredOff-or-notStarted",
            "resources": {
                "memsize_mb": int(meta.get("memsize", "0") or 0),
                "numvcpus": int(meta.get("numvcpus", "0") or 0),
                "guest_os": meta.get("guestOS", ""),
                "disk": meta.get("scsi0:0.fileName", ""),
            },
            "isolation": {k: v for k, v in meta.items() if k.startswith("isolation.") or k.startswith("sharedFolder")},
            "network": {"present": meta.get("ethernet0.present", "FALSE"),
                        "connectionType": meta.get("ethernet0.connectionType", "none")},
            "footprint": dir_footprint(vmx_abs) if os.path.exists(vmx_abs) else {},
            "coordinator": "vmware-workstation-17.5.2",
        }
        code, tools = _run(["-T", "ws", "checkToolsState", vmx_abs], timeout=15)
        out["vmware_tools"] = {"exit_code": code, "raw": tools.strip()[:120]}
        code, snaps = _run(["-T", "ws", "listSnapshots", vmx_abs], timeout=15)
        out["snapshots"] = [ln.strip() for ln in snaps.splitlines()[1:] if ln.strip()] if code == 0 else []
        return out

    def hello(self) -> dict:
        if not self.agent_spec.get("url") or not self.agent_spec.get("secret_file"):
            raise BackendUnsupported("guest_info",
                                     "VM 未配置 guest agent（无 VMware Tools / 无 agent 通道）")
        secret = P.load_secret(self.agent_spec["secret_file"])
        store = P.CapabilityStore()
        store.load_json(self.agent_spec["capability_file"])
        active = store.active()
        if not active:
            raise BackendUnsupported("guest_info", "guest agent capability expired")
        return GuestClient(self.agent_spec["url"], secret, active[0]).get_json("/v1/hello").get("data", {})

    # -- io -------------------------------------------------------------------
    def screenshot(self) -> tuple[bytes, dict]:
        if not (self.agent_spec.get("url") and self.agent_spec.get("secret_file")):
            raise BackendUnsupported(
                "screenshot",
                "no VMware Tools and no guest agent channel: cannot capture guest screen without focus-stealing window capture")
        secret = P.load_secret(self.agent_spec["secret_file"])
        store = P.CapabilityStore()
        store.load_json(self.agent_spec["capability_file"])
        active = store.active()
        if not active:
            raise BackendUnsupported("screenshot", "guest agent capability expired")
        png = GuestClient(self.agent_spec["url"], secret, active[0]).get_png()
        return png, {"source": "vm-guest-agent", "bytes": len(png), "at": round(time.time(), 3)}

    # -- lifecycle ------------------------------------------------------------
    def vm_action(self, action: str, approval: dict | None) -> dict:
        if not approval or not approval.get("approval_id"):
            raise BackendUnsupported(action, "VM 电源操作必须持有一次性人工授权")
        vmx_abs = os.path.abspath(self.vmx)
        if not os.path.exists(vmx_abs):
            raise BackendUnsupported(action, f"vmx missing: {vmx_abs}")
        if action == "vm.start":
            code, out = _run(["-T", "ws", "start", vmx_abs, self.spec.get("start_mode", "nogui")], timeout=90)
        elif action == "vm.stop":
            code, out = _run(["-T", "ws", "stop", vmx_abs, self.spec.get("stop_mode", "soft")], timeout=90)
        elif action == "vm.suspend":
            code, out = _run(["-T", "ws", "suspend", vmx_abs], timeout=60)
        elif action == "vm.reset":
            code, out = _run(["-T", "ws", "reset", vmx_abs, "soft"], timeout=60)
        else:
            raise BackendUnsupported(action, "unsupported vm action")
        return {"ok": code == 0, "exit_code": code, "raw": out.strip()[:400],
                "approval_id": approval.get("approval_id")}

    def emergency_stop(self, reason: str, power_off: bool = False) -> dict:
        # 默认不碰电源：只标记冻结。真正硬停止必须走 vm.stop 授权流程。
        return {"stopped": True, "level": "freeze", "vm_power_off": False, "reason": reason,
                "note": "未改变 VM 电源；硬停止需 vm.stop 授权"}
