"""L02 Guest Agent = K04 真实 Guest Agent 服务 + L02 合成显示/工具扩展。

为什么要扩展：K04 的 `guest_agent/agent.py` 已经有 HMAC + nonce + capability
scope + 文件沙箱 + pause/resume/stop，但只有 6 个端点，且截图是宿主桌面抓屏。
本模块不另起一套 HTTP 协议，而是直接 import K04 的 `Handler`、`AgentHTTPServer`、
`GuestState`、`AuditLog` 与协议模块，在**同一进程、同一认证链**上：

1. 把 `/v1/screenshot` 换成离屏合成画布（绝不调用 `capture_screen_png`）；
2. 补齐 K04 协议里已声明 scope、但没有路由的 6 个工具：
   list_windows / get_window / read_ui_tree / wait_for / double_click / scroll /
   type_text / launch_allowed_app / stop_execution；
3. 给每个请求加 `X-AH-Task == capability.task_id` 校验，统一任务 ID；
4. hard-stop：一旦急停，除 hello/status/resume 外所有端点返回 423；
5. 每个动作写 guest_actions.jsonl（带 perf_counter），供“在途动作边界”判定。

输入侧：进程只允许 `--dry-run-input`。`--allow-host-simulation` 会被直接拒绝，
所以这个 Guest 进程不可能调用 SendInput / xdotool 产生真实输入。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_WORKSPACE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _WORKSPACE)
_K04_OVERRIDE = os.environ.get("L02_K04_ROOT")
if _K04_OVERRIDE:
    sys.path.insert(0, _K04_OVERRIDE)

from agenthub_ws import protocol as P                      # noqa: E402
from agenthub_ws.guest_agent import agent as A            # noqa: E402
from agenthub_ws.guest_agent.canvas import Canvas         # noqa: E402

from l02_bridge.guest_windesk import DeskError, WindowsDesktop, machine_info  # noqa: E402
from l02_bridge.tls_channel import TlsSocketMixin                # noqa: E402

STOP_ALLOWED = ("/v1/hello", "/v1/status", "/v1/resume")
MAX_BODY = 8 * 1024 * 1024
ARG_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

BG = (13, 16, 22)
PANEL = (24, 30, 41)
PANEL2 = (19, 24, 33)
TEXT = (226, 232, 240)
MUTED = (138, 150, 170)
ACCENT = (86, 196, 156)
WARN = (250, 190, 90)
DANGER = (232, 96, 96)
INPUT_BG = (15, 20, 28)


def _fp(value: str, n: int = 10) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:n]


class L02AuditLog(A.AuditLog):
    """K04 审计落盘的脱敏包装：nonce / capability / token 只落哈希前缀。"""

    SENSITIVE = {"nonce", "cap_id", "capability", "secret", "token", "signature"}

    def write(self, event: str, payload: dict) -> None:
        clean = {}
        for key, value in (payload or {}).items():
            if str(key).lower() in self.SENSITIVE and value:
                clean[key] = "sha256:" + _fp(value)
            elif str(key).lower() in ("data_b64", "preview"):
                clean[key] = "<redacted>"
            else:
                clean[key] = value
        super().write(event, clean)


class ActionLog:
    """动作级证据：begin / effect / abort，带 perf_counter 与 wall clock。"""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._seq = 0
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def mark(self, tool: str, phase: str, **extra) -> dict:
        with self._lock:
            self._seq += 1
            record = {"seq": self._seq, "tool": tool, "phase": phase,
                      "t_mono": round(time.perf_counter(), 6),
                      "t_wall": round(time.time(), 6), **extra}
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            return record

    def tail(self, n: int = 20) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                lines = handle.readlines()[-n:]
            return [json.loads(line) for line in lines if line.strip()]
        except (OSError, ValueError):
            return []


class SyntheticDesktop:
    """客体内部的确定性“桌面”：不接触宿主窗口，画面由离屏 Canvas 绘制。"""

    def __init__(self, screen: tuple[int, int], apps: list[dict]):
        self.width, self.height = int(screen[0]), int(screen[1])
        self.apps = {str(a["app_id"]): dict(a) for a in apps}
        self.windows: list[dict] = []
        base = self.apps.get("l02_probe") or {
            "app_id": "l02_probe", "title": "L02 Probe [workspace] - SYNTHETIC",
            "class": "L02ProbeWindow", "exe": "l02_probe.exe"}
        self.windows.append(self._window(base, hwnd=21001,
                                         title=base["title"], klass=base["class"]))
        self.state = {"typed": "", "presses": 0, "checks": 0, "scrolls": 0,
                      "double_clicks": 0, "clicks": 0, "submitted": 0,
                      "keys": [], "last_action": "boot", "focus": "input",
                      "list_index": 0}
        self.cursor: tuple[int, int] | None = None

    # -- window model -----------------------------------------------------
    def _window(self, app: dict, *, hwnd: int, title: str, klass: str) -> dict:
        return {
            "hwnd": int(hwnd), "title": title, "class": klass, "pid": 7301,
            "exe": str(app.get("exe") or "l02_probe.exe"),
            "rect": {"left": 40, "top": 60, "width": 900, "height": 520},
            "client_rect": {"left": 0, "top": 0, "width": 900, "height": 490},
            "client_origin": {"left": 40, "top": 90},
            "visible": True, "is_foreground": hwnd == 21001,
            "app_id": str(app.get("app_id") or "l02_probe"),
            "controls": {
                "input": [24, 96, 540, 34],
                "button": [24, 156, 210, 48],
                "checkbox": [24, 222, 20, 20],
                "list": [24, 258, 840, 196],
            },
        }

    def resolve(self, target) -> dict:
        if isinstance(target, dict):
            hwnd = target.get("hwnd")
            if hwnd:
                for window in self.windows:
                    if int(window["hwnd"]) == int(hwnd):
                        return window
            title = target.get("title")
        else:
            title = target
        if not title:
            if len(self.windows) == 1:
                return self.windows[0]
            raise P.ProtocolError("E_TARGET_REQUIRED", "target required")
        lowered = str(title).lower()
        for window in self.windows:
            if lowered in str(window["title"]).lower():
                return window
        raise P.ProtocolError("E_TARGET_NOT_FOUND", "no window matching %r" % title)

    def public_windows(self, filt: str | None = None) -> list[dict]:
        items = []
        for window in self.windows:
            if filt and str(filt).lower() not in str(window["title"]).lower():
                continue
            items.append({k: v for k, v in window.items() if k != "controls"})
        return items

    # -- effects ----------------------------------------------------------
    def apply_click(self, target: dict, x: int, y: int, button: str) -> dict:
        """客户区坐标命中测试；由 guest 侧“应用”自己处理，不是宿主点击。"""
        controls = target["controls"]
        self.state["clicks"] += 1
        self.cursor = (int(x), int(y))
        hit = "background"
        if _inside(controls["button"], x, y):
            self.state["presses"] += 1
            self.state["focus"] = "button"
            hit = "button"
        elif _inside(controls["input"], x, y):
            self.state["focus"] = "input"
            hit = "input"
        elif _inside(controls["checkbox"], x, y):
            self.state["checks"] = 0 if self.state["checks"] else 1
            hit = "checkbox"
        elif _inside(controls["list"], x, y):
            self.state["focus"] = "list"
            hit = "list"
        self.state["last_action"] = "click"
        return {"hit": hit, "button": button, "presses": self.state["presses"],
                "checks": self.state["checks"]}

    def apply_double_click(self, target: dict, x: int, y: int) -> dict:
        self.apply_click(target, x, y, "left")
        self.apply_click(target, x, y, "left")
        self.state["double_clicks"] += 1
        self.state["last_action"] = "double_click"
        return {"hit": "double", "double_clicks": self.state["double_clicks"]}

    def apply_type(self, text: str, replace: bool = False, submit: bool = False,
                   window: dict | None = None) -> dict:
        if replace:
            self.state["typed"] = ""
        self.state["typed"] = (self.state["typed"] + str(text))[:4000]
        if submit:
            self.state["keys"].append("ENTER")
            self.state["submitted"] += 1
        self.state["last_action"] = "type"
        return {"typed_chars": len(self.state["typed"]), "submitted": self.state["submitted"]}

    def apply_key(self, key: str, times: int = 1, window: dict | None = None) -> dict:
        name = str(key).upper()
        for _ in range(max(1, min(int(times), 50))):
            self.state["keys"].append(name)
            if name == "ENTER":
                self.state["submitted"] += 1
            if name == "TAB":
                self.state["focus"] = {"input": "button", "button": "list",
                                       "list": "input"}.get(self.state["focus"], "input")
        self.state["last_action"] = "key"
        return {"key": name, "times": times, "keys": len(self.state["keys"])}

    def apply_scroll(self, window: dict, x: int, y: int, delta: int,
                     horizontal: bool = False) -> dict:
        self.state["scrolls"] += 1
        step = -1 if int(delta) >= 0 else 1
        self.state["list_index"] = max(0, min(4, self.state["list_index"] + step))
        self.state["last_action"] = "scroll"
        return {"delta": int(delta), "list_index": self.state["list_index"],
                "horizontal": bool(horizontal)}

    def launch(self, app_id: str, arguments: list[str]) -> dict:
        app = self.apps.get(app_id)
        if not app:
            raise P.ProtocolError("E_APP_NOT_ALLOWED", "app_id %r not in guest allowlist" % app_id)
        for value in arguments:
            if not ARG_RE.match(str(value)):
                raise P.ProtocolError("E_BAD_ARGUMENT", "argument rejected: %r" % value)
        if len(arguments) > 4:
            raise P.ProtocolError("E_BAD_ARGUMENT", "too many arguments")
        existing = [w for w in self.windows if w.get("app_id") == app_id and w["hwnd"] != 21001]
        if existing:
            window = existing[0]
            created = False
        else:
            window = self._window(app, hwnd=21000 + len(self.windows) + 1,
                                  title=str(app.get("title") or app_id),
                                  klass=str(app.get("class") or "L02ProbeWindow"))
            window["is_foreground"] = False
            self.windows.append(window)
            created = True
        self.state["last_action"] = "launch"
        return {"app_id": app_id, "hwnd": window["hwnd"], "title": window["title"],
                "created": created, "arguments": arguments,
                "executed_in": "guest", "profile": "synthetic_window"}

    # -- read -------------------------------------------------------------
    def read_tree(self, target: dict, max_depth: int = 4, max_nodes: int = 200) -> dict:
        def node(kind, name, depth, children=None, value=None):
            body = {"control_type": kind, "name": name, "depth": depth,
                    "automation_id": name.replace(" ", "_"), "is_password": False,
                    "children": children or []}
            if value is not None:
                body["value"] = value
            return body

        controls = target["controls"]
        root = node("Window", "L02ProbeRoot", 0, [
            node("Edit", "ProbeInput", 1, value=self.state["typed"]),
            node("Button", "ProbeConfirm", 1),
            node("CheckBox", "ProbeCheck", 1),
            node("List", "ProbeList", 1, [
                node("ListItem", "Row %d" % i, 2) for i in range(5)
            ]),
        ])
        return {"schema": "agenthub.cu.uia-tree/1", "hwnd": target["hwnd"],
                "node_count": 10, "truncated": False, "root": root,
                "focus_stolen": False, "source": "synthetic-guest"}

    def wait_check(self, condition: str, target, value) -> tuple[bool, dict]:
        condition = str(condition)
        if condition == "window_exists":
            try:
                window = self.resolve(target)
                return True, {"hwnd": window["hwnd"]}
            except P.ProtocolError:
                return False, {"reason": "not_found"}
        if condition == "window_gone":
            try:
                self.resolve(target)
                return False, {"reason": "still_present"}
            except P.ProtocolError:
                return True, {"reason": "gone"}
        if condition == "title_contains":
            try:
                window = self.resolve(target)
            except P.ProtocolError:
                return False, {"reason": "not_found"}
            return (str(value or "").lower() in window["title"].lower(),
                    {"title": window["title"]})
        if condition in ("ui_element", "text_visible"):
            tree = self.read_tree(self.resolve(target))
            hits: list[str] = []

            def walk(item):
                if str(value or "").lower() in str(item.get("name") or "").lower():
                    hits.append(item["name"])
                for child in item.get("children") or []:
                    walk(child)
            walk(tree["root"])
            return bool(hits), {"hits": hits}
        if condition == "state_key":
            key = str(value or "")
            return key in self.state, {"value": self.state.get(key)}
        return False, {"reason": "unknown_condition"}

    # -- render -----------------------------------------------------------
    def render(self, max_width: int = 1280) -> tuple[bytes, int, int]:
        mw = max(320, min(1920, int(max_width or 1280)))
        mh = max(180, int(self.height * mw / float(self.width)))
        sx, sy = mw / float(self.width), mh / float(self.height)
        canvas = Canvas(mw, mh)

        def rect(x, y, w, h, color, fill=True):
            canvas.rect(int(x * sx), int(y * sy), int(w * sx), int(h * sy), color, fill)

        def text(x, y, value, color=TEXT, size=14, bold=False):
            canvas.text(int(x * sx), int(y * sy), str(value), color,
                        max(9, int(size * min(sx, sy))), bold)

        canvas.fill(BG)
        rect(0, 0, 1280, 54, PANEL)
        text(20, 16, "L02 SYNTHETIC GUEST / %s" % self.state["last_action"].upper(),
             ACCENT, 18, True)
        text(1000, 20, "FRAME: GUEST CANVAS", MUTED, 11)
        text(20, 66, "HOST DESKTOP IS NEVER CAPTURED - THIS SCENE IS DRAWN IN THE GUEST PROCESS",
             MUTED, 11)

        window = self.windows[0]
        rect(40, 92, 900, 470, PANEL2)
        rect(40, 92, 900, 32, (36, 46, 62))
        text(54, 100, window["title"], TEXT, 13, True)
        text(760, 100, "hwnd=%d" % window["hwnd"], MUTED, 11)

        controls = window["controls"]
        text(56, 136, "INPUT (client %d,%d)" % (controls["input"][0], controls["input"][1]),
             MUTED, 11)
        rect(64, 152, 540, 34, INPUT_BG)
        rect(64, 152, 540, 34, (52, 64, 84), fill=False)
        text(72, 160, (self.state["typed"] or "<empty>")[:74], TEXT, 13)

        pressed = self.state["presses"] > 0
        rect(64, 212, 210, 48, ACCENT if pressed else (52, 64, 84))
        text(88, 226, "PRESS OK" if not pressed else "PRESSED %d" % self.state["presses"],
             BG if pressed else TEXT, 14, True)

        rect(64, 278, 20, 20, PANEL2)
        rect(64, 278, 20, 20, (70, 84, 108), fill=False)
        if self.state["checks"]:
            rect(68, 282, 12, 12, ACCENT)
        text(94, 280, "CHECK", MUTED, 12)

        rect(64, 314, 840, 180, PANEL2)
        text(76, 322, "LIST  index=%d  scrolls=%d" % (self.state["list_index"],
                                                     self.state["scrolls"]), MUTED, 11)
        for i in range(5):
            row_y = 346 + i * 26
            if i == self.state["list_index"]:
                rect(68, row_y - 3, 828, 24, (32, 40, 54))
            text(80, row_y, "Row %d  %s" % (i, "SELECTED" if i == self.state["list_index"] else ""),
                 ACCENT if i == self.state["list_index"] else TEXT, 12)

        if self.cursor:
            cx, cy = self.cursor
            ox, oy = window["client_origin"]["left"], window["client_origin"]["top"]
            px, py = cx + ox, cy + oy
            rect(px - 10, py - 1, 20, 2, WARN)
            rect(px - 1, py - 10, 2, 20, WARN)
            text(px + 12, py + 10, "%d,%d" % (cx, cy), WARN, 10)

        # 右侧状态
        rect(960, 92, 296, 470, PANEL)
        text(976, 108, "AGENT STATE", MUTED, 11)
        lines = [
            ("display", self.state.get("_display", "synthetic")),
            ("input", "dry-run (no SendInput)"),
            ("clicks", self.state["clicks"]),
            ("presses", self.state["presses"]),
            ("typed", len(self.state["typed"])),
            ("keys", ",".join(self.state["keys"][-3:]) or "-"),
            ("scrolls", self.state["scrolls"]),
            ("dbl", self.state["double_clicks"]),
            ("task", self.state.get("_task", "")[:22]),
            ("scopes", self.state.get("_scopes", 0)),
            ("stop", self.state.get("_stop", "running")),
        ]
        for i, (key, value) in enumerate(lines):
            text(976, 134 + i * 22, "%-8s %s" % (key, value), TEXT, 11)
        rect(960, 400, 296, 150, PANEL2)
        text(976, 412, "AUDIT TAIL", MUTED, 11)
        for i, line in enumerate(self.state.get("_log", [])[-5:]):
            text(976, 434 + i * 20, str(line)[:46], MUTED, 10)

        rect(40, 578, 1216, 118, PANEL)
        text(56, 590, "GUEST INPUT LOG", MUTED, 11)
        for i, line in enumerate(self.state.get("_log", [])[-5:]):
            text(56, 612 + i * 16, str(line)[:120], TEXT, 10)
        text(56, 690, "task=%s  cap_scopes=%s" % (self.state.get("_task", "")[:30],
                                                  self.state.get("_scopes", 0)), MUTED, 10)

        if self.state.get("_stopped"):
            rect(0, 0, 1280, 720, (120, 24, 24), fill=False)
            text(500, 340, "STOPPED", DANGER, 40, True)
            text(430, 390, "ALL ACTIONS BLOCKED UNTIL RESUME", DANGER, 14, True)
        elif self.state.get("_paused"):
            rect(0, 0, 1280, 720, (150, 110, 30), fill=False)
            text(520, 340, "PAUSED", WARN, 38, True)

        png = canvas.to_png()
        canvas.close()
        return png, mw, mh


def _inside(box: list[int], x: int, y: int) -> bool:
    bx, by, bw, bh = box
    return bx <= int(x) < bx + bw and by <= int(y) < by + bh


class L02GuestState(A.GuestState):
    def __init__(self, sandbox: str, dry_run: bool, allow_host_sim: bool, audit,
                 *, screen: tuple[int, int], display: str, apps: list[dict],
                 test_hooks: bool, actions_path: str, task_label: str = "",
                 capture: str = "auto", allow_input: bool = True,
                 allow_sendinput: bool = False, uia_dir: str | None = None,
                 test_surface: str | None = None, install_dir: str = ""):
        super().__init__(sandbox, dry_run, allow_host_sim, audit)
        self.display = display
        if display == "vm-desktop":
            self.desktop = WindowsDesktop(
                apps, capture=capture, allow_input=allow_input,
                allow_sendinput=allow_sendinput, uia_dir=uia_dir,
                audit=lambda event, payload: audit.write(event, payload),
                test_surface=test_surface, sandbox=sandbox,
                install_dir=install_dir or os.getcwd())
            self.screen = (self.desktop.width, self.desktop.height)
        else:
            self.desktop = SyntheticDesktop(screen, apps)
            self.screen = (int(screen[0]), int(screen[1]))
        self.test_hooks = bool(test_hooks)
        self.actions = ActionLog(actions_path)
        self.hard_stopped = False
        self.stop_reason = ""
        self.stop_at: float | None = None
        self.last_cap: dict = {}
        self.task_label = task_label
        self._sync_frame()

    @property
    def input_mode(self) -> str:
        if self.display == "vm-desktop":
            return "postmessage+uia" + ("+sendinput" if getattr(
                self.desktop, "allow_sendinput", False) else "")
        return "dry-run"

    def _sync_frame(self) -> None:
        if self.display != "synthetic":
            return
        tail = self.actions.tail(10)
        self.desktop.state.update({
            "_display": self.display, "_stopped": self.hard_stopped,
            "_paused": self.paused, "_stop": "stopped" if self.hard_stopped else
            ("paused" if self.paused else "running"),
            "_task": self.last_cap.get("task_id") or self.task_label,
            "_scopes": len(self.last_cap.get("scopes") or []),
            "_log": ["#%s %s %s" % (r.get("seq"), r.get("tool"), r.get("phase"))
                     for r in tail],
        })

    def note_cap(self, cap: P.Capability) -> None:
        self.last_cap = {"task_id": cap.task_id, "scopes": list(cap.scopes)}
        if hasattr(self.desktop, "set_task_token"):
            self.desktop.set_task_token(cap.task_id)
        self._sync_frame()

    def probe(self) -> dict:
        if hasattr(self.desktop, "probe"):
            return self.desktop.probe()
        return {"display": self.display, "capture": "synthetic",
                "virtual_machine": bool(self.machine.get("virtual")),
                "windows": len(self.desktop.windows)}


class L02Handler(A.Handler):
    server_version = "k04-guest-l02/" + P.AGENT_VERSION

    def _guard(self, scope: str):
        state: L02GuestState = self.server.state
        cap = A.Handler._guard(self, scope)
        if cap is None:
            return None
        path = urlparse(self.path).path
        state.note_cap(cap)
        task = self.headers.get("X-AH-Task")
        if task != cap.task_id:
            state.audit.write("task_mismatch", {"path": path,
                                                "cap_id": cap.cap_id,
                                                "header_task": task})
            self._send_json(403, {"ok": False, "error_code": "E_TASK_MISMATCH",
                                  "schema": "k04.guest/1"})
            return None
        if state.hard_stopped and path not in STOP_ALLOWED:
            state.audit.write("blocked_after_stop", {"path": path})
            self._send_json(423, {"ok": False, "error_code": "E_STOPPED",
                                  "stop_reason": state.stop_reason})
            return None
        state._sync_frame()
        return cap

    def _send_png(self, png: bytes, width: int = 0, height: int = 0,
                  frame_source: str = "synthetic-guest-canvas") -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-L02-Frame", frame_source)
        if width:
            self.send_header("X-L02-Width", str(width))
            self.send_header("X-L02-Height", str(height))
        self.end_headers()
        self.wfile.write(png)


# ---- handlers -----------------------------------------------------------
def _sleep_check(st: L02GuestState, ms: int) -> None:
    if not st.test_hooks or int(ms or 0) <= 0:
        return
    deadline = time.monotonic() + min(int(ms), 5000) / 1000.0
    while time.monotonic() < deadline:
        if st.hard_stopped or st.paused:
            raise P.ProtocolError("E_ABORTED_BY_STOP",
                                  "stop requested while action in flight")
        time.sleep(0.05)


def h_hello(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    probe = st.probe()
    capture_target = probe.get("capture_target")
    if st.display == "vm-desktop":
        guest_captured = bool(capture_target == "desktop" and probe.get("virtual_machine"))
        rehearsal = bool(capture_target == "window")
    else:
        guest_captured = False
        rehearsal = False
    h._send_json(200, {
        "schema": "k04.guest/1", "ok": True, "agent": P.AGENT_VERSION,
        "data": {
            "hostname": A.host_label(), "os": sys.platform, "pid": os.getpid(),
            "machine": st.machine, "screen": list(st.screen), "sandbox": st.sandbox,
            "capabilities": list(cap.scopes), "task_id": cap.task_id,
            "input_policy": st.executor.stats(), "uptime_s": round(time.time() - st.started, 1),
            "l02": {
                "display": st.display, "synthetic_display": st.display == "synthetic",
                "dry_run_input": st.executor.dry_run, "test_hooks": st.test_hooks,
                "stopped": st.hard_stopped, "paused": st.paused,
                "windows": probe.get("windows", len(getattr(st.desktop, "windows", []))),
                "frame_origin": ("guest-gdi-desktop" if guest_captured
                                 else "guest-gdi-window" if rehearsal
                                 else "guest-canvas"),
                "capture_target": capture_target,
                "guest_desktop_captured": guest_captured,
                "host_desktop_captured": False,
                "virtual_machine": bool(probe.get("virtual_machine")),
                "rehearsal": rehearsal,
                "uia": bool(probe.get("uia")),
                "input_mode": st.input_mode,
                "input_enabled": bool(probe.get("input", {}).get("enabled", True)),
                "probe": probe,
            },
        },
    })


def _render_frame(desktop, max_width: int) -> tuple[bytes, int, int, dict]:
    result = desktop.render(max_width)
    if len(result) == 4:
        return result
    png, width, height = result
    return png, width, height, {"source": "guest-canvas",
                                "capture_target": "canvas",
                                "guest_desktop_captured": False,
                                "host_desktop_captured": False,
                                "virtual_machine": False}


def h_screenshot(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    query = parse_qs(urlparse(h.path).query)
    max_width = int((query.get("max_width") or [1280])[0])
    png, width, height, meta = _render_frame(st.desktop, max_width)
    st.bump("screens")
    st.actions.mark("screenshot", "effect", width=width, height=height,
                    source=meta.get("source"))
    h._send_png(png, width, height, str(meta.get("source") or "guest-canvas"))


def _target_from_body(h: L02Handler, st: L02GuestState, body: dict) -> dict:
    target = body.get("target")
    if not target and body.get("hwnd"):
        target = {"hwnd": body.get("hwnd")}
    return st.desktop.resolve(target)


def _client_to_screen(window: dict, x: int, y: int, space: str) -> tuple[int, int]:
    if str(space) == "client":
        origin = window["client_origin"]
        return int(x) + int(origin["left"]), int(y) + int(origin["top"])
    return int(x), int(y)


def _screen_to_client(window: dict, sx: int, sy: int) -> tuple[int, int]:
    origin = window["client_origin"]
    return int(sx) - int(origin["left"]), int(sy) - int(origin["top"])


def h_click(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    raw_x, raw_y = int(body.get("x", 0)), int(body.get("y", 0))
    if not (0 <= raw_x < 20000 and 0 <= raw_y < 20000):
        raise P.ProtocolError("E_BAD_COORD", "coordinate out of range")
    window = _target_from_body(h, st, body)
    sx, sy = _client_to_screen(window, raw_x, raw_y, body.get("space", "screen"))
    cx, cy = _screen_to_client(window, sx, sy)
    st.actions.mark("click", "begin", x=cx, y=cy, space=body.get("space", "screen"))
    try:
        _sleep_check(st, body.get("delay_ms", 0))
    except P.ProtocolError:
        st.actions.mark("click", "abort", x=cx, y=cy)
        raise
    result = st.executor.click(sx, sy, str(body.get("button", "left")))
    effect = st.desktop.apply_click(window, cx, cy, str(body.get("button", "left")))
    st.bump("clicks")
    st.actions.mark("click", "effect", **effect)
    if effect.get("hit") == "button":
        _write_outbox(st, cap, effect)
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {**result, "executed_in": "guest",
                                "delivery": effect.get("delivered", "guest-dry-run"),
                                "hit": effect["hit"],
                                "presses": effect.get("presses", 0),
                                "checks": effect.get("checks", 0),
                                "client": {"x": cx, "y": cy},
                                "screen": {"x": sx, "y": sy},
                                "app_state": effect.get("app_state"),
                                "focus_stolen": effect.get("focus_stolen", False)}})


def _write_outbox(st: L02GuestState, cap: P.Capability, effect: dict) -> None:
    """合成应用在按钮命中时自己产出结果文件（给 file_exchange 取回）。"""
    try:
        outbox = os.path.join(st.sandbox, "outbox")
        os.makedirs(outbox, exist_ok=True)
        path = os.path.join(outbox, "task_result.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("task=%s\npresses=%d\nbutton=PRESS_OK\n"
                         % (cap.task_id, effect["presses"]))
    except OSError:
        pass


def h_double_click(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    window = _target_from_body(h, st, body)
    raw_x, raw_y = int(body.get("x", 0)), int(body.get("y", 0))
    sx, sy = _client_to_screen(window, raw_x, raw_y, body.get("space", "client"))
    cx, cy = _screen_to_client(window, sx, sy)
    st.actions.mark("double_click", "begin", x=cx, y=cy)
    try:
        _sleep_check(st, body.get("delay_ms", 0))
    except P.ProtocolError:
        st.actions.mark("double_click", "abort")
        raise
    st.executor.click(sx, sy, "left")
    st.executor.click(sx, sy, "left")
    effect = st.desktop.apply_double_click(window, cx, cy)
    st.actions.mark("double_click", "effect", **effect)
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"executed_in": "guest",
                                "delivery": effect.get("delivered", "guest-dry-run"),
                                "double_clicks": effect["double_clicks"],
                                "focus_stolen": effect.get("focus_stolen", False)}})


def h_key(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    window = _target_from_body(h, st, body)
    result = st.executor.key(str(body.get("key", "")), int(body.get("times", 1)))
    effect = st.desktop.apply_key(str(body.get("key", "")), int(body.get("times", 1)),
                                  window)
    st.actions.mark("press_key", "effect", key=str(body.get("key", "")),
                    times=int(body.get("times", 1)))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {**result, "executed_in": "guest",
                                "delivery": effect.get("delivery", "guest-dry-run"),
                                "keys": effect["keys"]}})


def h_type_native(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    text = str(body.get("text", ""))
    window = _target_from_body(h, st, body)
    result = st.executor.type_text(text)
    effect = st.desktop.apply_type(text, window=window)
    st.actions.mark("type_text", "effect", chars=len(text))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {**result, "executed_in": "guest",
                                "delivery": effect.get("delivery", "guest-dry-run"),
                                "typed": effect["typed_chars"],
                                "app_state": effect.get("app_state")}})


def h_type_tool(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    text = str(body.get("text", ""))
    if len(text) > 4000:
        raise P.ProtocolError("E_TEXT_TOO_LONG", "max 4000 chars")
    st.actions.mark("type_text", "begin", chars=len(text))
    try:
        _sleep_check(st, body.get("delay_ms", 0))
    except P.ProtocolError:
        st.actions.mark("type_text", "abort")
        raise
    result = st.executor.type_text(text)
    window = _target_from_body(h, st, body)
    effect = st.desktop.apply_type(text, bool(body.get("replace", False)),
                                   bool(body.get("submit", False)), window)
    st.actions.mark("type_text", "effect", chars=len(text))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {**result, "executed_in": "guest", "typed": effect["typed_chars"],
                                "delivery": effect.get("delivery", "guest-dry-run"),
                                "replace": bool(body.get("replace", False)),
                                "submit": bool(body.get("submit", False)),
                                "app_state": effect.get("app_state")}})


def h_scroll(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    window = _target_from_body(h, st, body)
    x, y = int(body.get("x", 0)), int(body.get("y", 0))
    _sleep_check(st, body.get("delay_ms", 0))
    effect = st.desktop.apply_scroll(window, x, y, int(body.get("delta", 0)),
                                     bool(body.get("horizontal", False)))
    st.actions.mark("scroll", "effect", delta=int(body.get("delta", 0)))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {**effect, "executed_in": "guest",
                                "horizontal": bool(body.get("horizontal", False)),
                                "window": window["hwnd"]}})


def h_list_windows(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    windows = st.desktop.public_windows(body.get("filter"))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"windows": windows, "count": len(windows),
                                "source": ("windows-guest" if st.display == "vm-desktop"
                                           else "synthetic-guest")}})


def h_get_window(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    window = st.desktop.resolve(body.get("target") or body.get("hwnd"))
    public = {k: v for k, v in window.items() if k != "controls"}
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": {"window": public}})


def h_read_ui_tree(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    window = st.desktop.resolve(body.get("target") or body.get("hwnd"))
    tree = st.desktop.read_tree(window, int(body.get("max_depth", 4)),
                                int(body.get("max_nodes", 200)))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": tree})


def h_wait_for(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    condition = str(body.get("condition", ""))
    timeout_ms = max(100, min(120000, int(body.get("timeout_ms", 5000))))
    interval_ms = max(50, min(5000, int(body.get("interval_ms", 250))))
    deadline = time.monotonic() + timeout_ms / 1000.0
    started = time.monotonic()
    hits = 0
    observed = {}
    matched = False
    while True:
        if st.hard_stopped:
            raise P.ProtocolError("E_ABORTED_BY_STOP", "stop requested during wait_for")
        matched, observed = st.desktop.wait_check(condition, body.get("target"),
                                                  body.get("value"))
        hits += 1
        if matched or time.monotonic() >= deadline:
            break
        time.sleep(interval_ms / 1000.0)
    st.actions.mark("wait_for", "effect", condition=condition, matched=matched)
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"condition": condition, "matched": matched,
                                "observed": observed,
                                "waited_ms": int((time.monotonic() - started) * 1000),
                                "polls": hits, "timed_out": not matched}})


def h_launch(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    arguments = body.get("arguments") or []
    if not isinstance(arguments, list):
        raise P.ProtocolError("E_BAD_ARGUMENT", "arguments must be list")
    result = st.desktop.launch(str(body.get("app_id", "")), [str(a) for a in arguments])
    st.actions.mark("launch_allowed_app", "effect", app_id=body.get("app_id"))
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": result})


def h_stop_tool(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    st.hard_stopped = True
    st.paused = True
    st.stop_reason = str(body.get("reason", "manual_stop"))[:120]
    st.stop_at = time.perf_counter()
    st._sync_frame()
    st.audit.write("hard_stop", {"reason": st.stop_reason, "by_task": cap.task_id})
    st.actions.mark("stop_execution", "effect", reason=st.stop_reason)
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"stopped": True, "reason": st.stop_reason,
                                "t_mono": round(st.stop_at, 6)}})


def h_pause_l02(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    st.paused = True
    st.pause_reason = str(body.get("reason", "panel pause"))[:120]
    st._sync_frame()
    st.audit.write("pause", {"reason": st.pause_reason})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"paused": True, "hard_stopped": st.hard_stopped}})


def h_resume_l02(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    st.paused = False
    st.pause_reason = ""
    st.hard_stopped = False
    st.stop_reason = ""
    st.stop_at = None
    st._sync_frame()
    st.audit.write("resume", {"by_task": cap.task_id})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"paused": False, "hard_stopped": False}})


def h_stop_process(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    st.hard_stopped = True
    st.paused = True
    st._sync_frame()
    st.audit.write("stop_requested", {"by_task": cap.task_id})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": {"stopping": True}})
    threading.Thread(target=lambda: (time.sleep(0.2), os.kill(os.getpid(), signal.SIGINT)),
                     daemon=True).start()


def h_status_l02(h: L02Handler, st: L02GuestState, cap: P.Capability) -> None:
    probe = st.probe()
    h._send_json(200, {
        "schema": "k04.guest/1", "ok": True,
        "data": {"paused": st.paused, "hard_stopped": st.hard_stopped,
                 "stop_reason": st.stop_reason, "counters": dict(st.counters),
                 "uptime_s": round(time.time() - st.started, 1),
                 "display": st.display, "capture": probe.get("capture"),
                 "capture_target": probe.get("capture_target"),
                 "input_mode": st.input_mode,
                 "virtual_machine": bool(probe.get("virtual_machine")),
                 "windows": probe.get("windows", len(getattr(st.desktop, "windows", []))),
                 "probe": probe,
                 "last_cap": {"task_id": st.last_cap.get("task_id"),
                              "scopes": len(st.last_cap.get("scopes") or [])},
                 "audit_tail": st.audit.tail(12),
                 "action_tail": st.actions.tail(8)},
    })


def build_routes() -> dict:
    routes = dict(A.ROUTES)
    routes.update({
        ("GET", "/v1/hello"): (h_hello, P.SCOPE_PROC_INFO, False),
        ("GET", "/v1/status"): (h_status_l02, P.SCOPE_PROC_INFO, False),
        ("GET", "/v1/screenshot"): (h_screenshot, P.SCOPE_SCREEN_READ, False),
        ("POST", "/v1/input/click"): (h_click, P.SCOPE_INPUT_CLICK, True),
        ("POST", "/v1/input/key"): (h_key, P.SCOPE_INPUT_KEY, True),
        ("POST", "/v1/input/type"): (h_type_native, P.SCOPE_INPUT_TYPE, True),
        ("POST", "/v1/pause"): (h_pause_l02, P.SCOPE_LIFECYCLE, True),
        ("POST", "/v1/resume"): (h_resume_l02, P.SCOPE_LIFECYCLE, True),
        ("POST", "/v1/stop"): (h_stop_process, P.SCOPE_LIFECYCLE, False),
        ("POST", "/v1/tool/list_windows"): (h_list_windows, P.SCOPE_PROC_INFO, False),
        ("POST", "/v1/tool/get_window"): (h_get_window, P.SCOPE_PROC_INFO, False),
        ("POST", "/v1/tool/read_ui_tree"): (h_read_ui_tree, P.SCOPE_PROC_INFO, False),
        ("POST", "/v1/tool/wait_for"): (h_wait_for, P.SCOPE_PROC_INFO, False),
        ("POST", "/v1/tool/double_click"): (h_double_click, P.SCOPE_INPUT_CLICK, True),
        ("POST", "/v1/tool/scroll"): (h_scroll, P.SCOPE_INPUT_CLICK, True),
        ("POST", "/v1/tool/type_text"): (h_type_tool, P.SCOPE_INPUT_TYPE, True),
        ("POST", "/v1/tool/launch_allowed_app"): (h_launch, P.SCOPE_EXEC_APP, True),
        ("POST", "/v1/tool/stop_execution"): (h_stop_tool, P.SCOPE_LIFECYCLE, False),
    })
    return routes


class L02AgentHTTPServer(TlsSocketMixin, A.AgentHTTPServer):
    allow_reuse_address = False
    daemon_threads = True
    ssl_context = None


def parse_screen(value: str) -> tuple[int, int]:
    parts = str(value).lower().replace("x", ",").split(",")
    return int(parts[0]), int(parts[1])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="L02 Guest Agent (K04 core + guest display)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--secret-file", required=True)
    parser.add_argument("--capability-file", required=True)
    parser.add_argument("--sandbox", default=os.path.join(os.getcwd(), "guest_sandbox"))
    parser.add_argument("--audit", default=os.path.join(os.getcwd(), "guest_audit.jsonl"))
    parser.add_argument("--actions", default=os.path.join(os.getcwd(), "guest_actions.jsonl"))
    parser.add_argument("--app-allowlist", required=True)
    parser.add_argument("--display", default="synthetic", choices=["synthetic", "vm-desktop"])
    parser.add_argument("--capture", default="auto", choices=["auto", "desktop", "window"])
    parser.add_argument("--screen", default="1280x720")
    parser.add_argument("--dry-run-input", action="store_true")
    parser.add_argument("--allow-guest-input", action="store_true")
    parser.add_argument("--allow-sendinput", action="store_true")
    parser.add_argument("--uia-dir", default="")
    parser.add_argument("--test-surface", default="")
    parser.add_argument("--install-dir", default="")
    parser.add_argument("--tls-cert", default="")
    parser.add_argument("--tls-key", default="")
    parser.add_argument("--test-hooks", action="store_true")
    parser.add_argument("--allow-private-bind", action="store_true")
    parser.add_argument("--allow-host-simulation", action="store_true")
    args = parser.parse_args(argv)

    if args.allow_host_simulation:
        print("L02 guest refuses --allow-host-simulation: host input synthesis is out of scope",
              file=sys.stderr)
        return 4
    machine_virtual = bool(machine_info().get("virtual"))
    if args.display == "synthetic":
        if not args.dry_run_input:
            print("synthetic display requires --dry-run-input", file=sys.stderr)
            return 4
        if args.allow_guest_input or args.allow_sendinput:
            print("synthetic display cannot enable guest input", file=sys.stderr)
            return 4
    else:
        if args.capture == "desktop" and not machine_virtual:
            print("refuse full desktop capture outside a VM", file=sys.stderr)
            return 6
        if args.allow_sendinput and not args.allow_guest_input:
            print("--allow-sendinput requires --allow-guest-input", file=sys.stderr)
            return 4
        if args.allow_sendinput and not machine_virtual:
            print("refuse SendInput outside a VM", file=sys.stderr)
            return 6
    if bool(args.tls_cert) != bool(args.tls_key):
        print("both --tls-cert and --tls-key are required for TLS", file=sys.stderr)
        return 4
    if not A.bind_allowed(args.host, args.allow_private_bind):
        print("refuse to bind %s: loopback only" % args.host, file=sys.stderr)
        return 2

    secret = P.load_secret(args.secret_file)
    caps = P.CapabilityStore()
    count = caps.load_json(args.capability_file)
    if count == 0:
        print("no capabilities loaded; refusing to start", file=sys.stderr)
        return 3

    with open(args.app_allowlist, "r", encoding="utf-8") as handle:
        apps = json.load(handle).get("apps") or []
    if not apps:
        print("empty guest app allowlist; refusing to start", file=sys.stderr)
        return 3

    audit = L02AuditLog(args.audit)
    state = L02GuestState(args.sandbox, True, False, audit,
                          screen=parse_screen(args.screen), display=args.display,
                          apps=apps, test_hooks=args.test_hooks,
                          actions_path=args.actions,
                          capture=args.capture, allow_input=args.allow_guest_input,
                          allow_sendinput=args.allow_sendinput,
                          uia_dir=args.uia_dir, test_surface=args.test_surface,
                          install_dir=args.install_dir)
    try:
        httpd = L02AgentHTTPServer((args.host, args.port), L02Handler)
    except OSError as exc:
        print(json.dumps({"event": "bind_failed", "port": args.port,
                          "reason": str(exc)[:120]}, ensure_ascii=False), flush=True)
        return 5
    if args.tls_cert and args.tls_key:
        try:
            from l02_bridge.tls_channel import server_context
            httpd.ssl_context = server_context(args.tls_cert, args.tls_key)
        except Exception as exc:
            print(json.dumps({"event": "tls_failed", "reason": str(exc)[:160]},
                             ensure_ascii=False), flush=True)
            return 7
    httpd.state = state
    httpd.secret = secret
    httpd.caps = caps
    httpd.nonces = P.NonceCache()
    httpd.routes = build_routes()

    def _shutdown(signum, frame):
        audit.write("shutdown", {"signal": signum})
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    try:
        signal.signal(signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass

    print(json.dumps({
        "event": "guest_agent_listening", "host": args.host, "port": args.port,
        "agent": P.AGENT_VERSION, "capabilities": count, "display": args.display,
        "capture": getattr(state.desktop, "capture", "synthetic"),
        "screen": list(state.screen), "dry_run_input": True,
        "guest_input": args.allow_guest_input, "sendinput": args.allow_sendinput,
        "virtual_machine": state.machine["virtual"], "test_hooks": args.test_hooks,
        "tls": bool(httpd.ssl_context), "routes": len(httpd.routes),
    }, ensure_ascii=False), flush=True)

    try:
        httpd.serve_forever(poll_interval=0.2)
    finally:
        httpd.server_close()
        audit.write("exit", {"counters": state.counters})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
