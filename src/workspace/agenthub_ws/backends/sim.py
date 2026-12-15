"""合成 Guest 后端：完全在内存里模拟一块客体屏幕。

用途：phase 5 的合成应用验收，不触碰真实 VM、不移动真实鼠标。
它和真实 Guest Agent 对外暴露同样的数据形状，Controller 走同一套代码路径。
"""
from __future__ import annotations

import hashlib
import json
import os
import time

from agenthub_ws.backends.base import Backend, BackendUnsupported
from agenthub_ws.guest_agent.canvas import Canvas

W, H = 960, 540
BG = (14, 17, 23)
PANEL = (24, 30, 41)
ACCENT = (86, 196, 156)
MUTED = (140, 152, 172)
TEXT = (226, 232, 240)
WARN = (250, 190, 90)


class SimBackend(Backend):
    kind = "sim"

    def __init__(self, name: str, spec: dict, runtime_dir: str):
        super().__init__(name, spec, runtime_dir)
        self.started = time.time()
        self.paused = False
        self.pause_reason = ""
        self.cursor = [W // 2, H // 2]
        self.clicks: list[dict] = []
        self.log: list[str] = ["boot: synthetic guest ready", "input: isolated (no host synth)"]
        self.cursor_visible = False
        self.files_dir = os.path.join(runtime_dir, "files")
        os.makedirs(os.path.join(self.files_dir, "inbox"), exist_ok=True)
        os.makedirs(os.path.join(self.files_dir, "outbox"), exist_ok=True)
        self.task = spec.get("task", "demo: open the sample app and verify a click")

    # -- info ----------------------------------------------------------------
    def status(self) -> dict:
        return {
            "state": "paused" if self.paused else "running",
            "paused": self.paused, "pause_reason": self.pause_reason,
            "uptime_s": round(time.time() - self.started, 1),
            "clicks": len(self.clicks), "cursor": list(self.cursor),
            "screen": [W, H], "files": {"inbox": self._count("inbox"), "outbox": self._count("outbox")},
            "agent": {"connected": True, "kind": "sim", "input_mode": "in-process (no OS input)"},
        }

    def hello(self) -> dict:
        return {
            "hostname": "sim-guest",
            "os": "synthetic",
            "machine": {"virtual": True, "vendor": "K04 Synthetic", "product": "Virtual Canvas"},
            "screen": [W, H],
            "agent_version": "0.1.0-k04-sim",
            "task_id": self.task,
            "input_policy": {"dry_run": True, "allow_host_simulation": False},
            "uptime_s": round(time.time() - self.started, 1),
        }

    # -- lifecycle ---------------------------------------------------------
    def start_agent(self, approval: dict | None) -> dict:
        self.log.append("agent: start (sim) approval=%s" % (approval or {}).get("approval_id", "none"))
        return {"agent": "running", "approval_id": (approval or {}).get("approval_id")}

    def stop_agent(self, approval: dict | None) -> dict:
        self.log.append("agent: stop (sim)")
        return {"agent": "stopped", "approval_id": (approval or {}).get("approval_id")}

    # -- io -----------------------------------------------------------------
    def screenshot(self) -> tuple[bytes, dict]:
        png = self._render()
        meta = {"width": W, "height": H, "source": "synthetic-guest-framebuffer",
                "bytes": len(png), "at": round(time.time(), 3), "paused": self.paused}
        return png, meta

    def click(self, x: int, y: int, button: str = "left") -> dict:
        if self.paused:
            raise BackendUnsupported("input.click", "guest paused")
        self.cursor = [int(x) % W, int(y) % H]
        self.cursor_visible = True
        rec = {"x": self.cursor[0], "y": self.cursor[1], "button": button, "at": round(time.time(), 3)}
        self.clicks.append(rec)
        self.log.append(f"click #{len(self.clicks)} at {self.cursor[0]},{self.cursor[1]}")
        if rec["x"] < 480 and rec["y"] < 300:
            self.log.append("app: sample button pressed -> state=OK")
        return {"ok": True, "executed_in": "guest", "x": self.cursor[0], "y": self.cursor[1],
                "clicks_total": len(self.clicks)}

    def file_put(self, local_path: str, remote_name: str | None) -> dict:
        name = remote_name or os.path.basename(local_path)
        data = open(local_path, "rb").read()
        dst = os.path.join(self.files_dir, "inbox", name)
        with open(dst, "wb") as fh:
            fh.write(data)
        self.log.append(f"file in: {name} ({len(data)}B)")
        return {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "path": os.path.join("inbox", name)}

    def file_get(self, remote_name: str, local_path: str) -> dict:
        src = os.path.join(self.files_dir, "outbox", remote_name)
        if not os.path.isfile(src):
            raise BackendUnsupported("file_exchange", f"outbox has no {remote_name}")
        data = open(src, "rb").read()
        os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(data)
        self.log.append(f"file out: {remote_name} ({len(data)}B)")
        return {"name": remote_name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "local_path": local_path}

    # -- control ------------------------------------------------------------
    def pause(self, reason: str) -> dict:
        self.paused = True
        self.pause_reason = reason
        self.log.append(f"pause: {reason}")
        return {"paused": True, "reason": reason}

    def resume(self) -> dict:
        self.paused = False
        self.pause_reason = ""
        self.log.append("resume")
        return {"paused": False}

    def emergency_stop(self, reason: str, power_off: bool = False) -> dict:
        self.paused = True
        self.pause_reason = f"EMERGENCY: {reason}"
        self.log.append(f"EMERGENCY STOP: {reason}")
        return {"stopped": True, "level": "freeze", "vm_power_off": False,
                "reason": reason, "note": "只冻结输入通道，未改变虚拟机电源"}

    # -- helpers ------------------------------------------------------------
    def _count(self, sub: str) -> int:
        d = os.path.join(self.files_dir, sub)
        return len([f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))])

    def _wrap(self, s: str, n: int) -> list[str]:
        return [s[i:i + n] for i in range(0, max(1, len(s)), n)][:3]

    def _render(self) -> bytes:
        c = Canvas(W, H)
        c.fill(BG)
        c.rect(0, 0, W, 54, PANEL)
        c.text(24, 18, "SYNTHETIC GUEST / " + self.name.upper(), ACCENT, 20, True)
        c.text(W - 250, 20, "PAUSED" if self.paused else "RUNNING", WARN if self.paused else ACCENT, 16, True)

        c.rect(24, 78, 560, 210, PANEL)
        c.text(40, 96, "CURRENT TASK", MUTED, 13)
        yy = 120
        for line in self._wrap(self.task.upper(), 58):
            c.text(40, yy, line, TEXT, 15)
            yy += 22
        c.text(40, 240, "app window: sample-app (guestside render)", MUTED, 13)

        # 一个可被点击的"应用按钮"，用于验收点击是否真的改变了客体画面
        hot = any(0 <= cl["x"] < 480 and 0 <= cl["y"] < 300 for cl in self.clicks)
        c.rect(360, 190, 190, 56, ACCENT if hot else (52, 64, 84))
        c.text(392, 205, "PRESS OK" if not hot else "PRESSED OK", BG if hot else TEXT, 17, True)

        c.rect(24, 306, 912, 150, PANEL)
        c.text(40, 322, "EXECUTION LOG (guest-side)", MUTED, 13)
        for i, line in enumerate(self.log[-6:]):
            c.text(40, 346 + i * 18, line[:96], TEXT if i < 5 else ACCENT, 12)

        c.rect(24, 472, 912, 46, (20, 25, 34))
        c.text(40, 486, "INPUT ISOLATION: host never calls SendInput; clicks execute inside guest",
               MUTED, 12)
        c.text(W - 210, 486, f"clicks={len(self.clicks)}", MUTED, 12)

        if self.cursor_visible and not self.paused:
            x, y = self.cursor
            c.rect(x - 10, y - 1, 20, 3, WARN)
            c.rect(x - 1, y - 10, 3, 20, WARN)
            c.text(x + 14, y + 12, f"{x},{y}", WARN, 12)
        if self.paused:
            c.rect(0, 0, W, H, (0, 0, 0), fill=False)
            c.text(W // 2 - 90, H // 2 - 10, "FROZEN", WARN, 28, True)
        png = c.to_png()
        c.close()
        return png
