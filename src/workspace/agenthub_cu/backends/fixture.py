"""本地合成 Fixture 后端 + 真实 WinForms fixture 启动器。

两个角色：
1. ``SyntheticBackend`` —— 纯内存确定性"桌面"，用于离线测试全部 12 个工具，
   不依赖 GUI、不依赖网络、不接触真实桌面；
2. ``FixtureBackend`` —— 启动 ``fixtures/fixture_app.ps1`` 真实 WinForms 应用，
   并用应用自己写的 state.json / actions.jsonl 验证动作效果（live 验收用）。
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from ..errors import CuError, PolicyDenied, TargetError
from .base import STATUS_NATIVE, STATUS_UNSUPPORTED, Backend, tool_capability


class SyntheticBackend(Backend):
    """确定性内存桌面。

    状态包括：窗口列表、焦点控件、文本缓冲、点击/双击/滚动计数、按键序列、
    虚拟 UI 树。所有动作都是同步的，便于断言"调用 -> 状态变化"。
    """

    name = "synthetic"
    environment = "synthetic"
    focus_policy = "no_steal"

    def __init__(self, policy):
        self.policy = policy
        self.screens = 0
        self.windows = [{
            "hwnd": 1001, "title": "Synthetic Desktop [probe]", "class": "SyntheticWindow",
            "pid": 4242, "exe": "synthetic.exe",
            "rect": {"left": 0, "top": 0, "width": 520, "height": 380},
            "visible": True, "is_foreground": False,
        }]
        self.state = {"typed": "", "presses": 0, "checks": 0, "double_clicks": 0,
                      "scrolls": 0, "keys": [], "last_action": "init", "list_index": 0}
        self.stopped = False

    def available(self) -> bool:
        return True

    def capabilities(self) -> dict:
        cap = lambda mode: tool_capability(status=STATUS_NATIVE, mode=mode,
                                           evidence="tests/run_offline.py 全量覆盖")
        return {"backend": self.name, "environment": self.environment,
                "focus_policy": self.focus_policy,
                "tools": {tool: cap("memory") for tool in (
                    "screenshot", "list_windows", "get_window", "launch_allowed_app",
                    "click", "double_click", "type_text", "press_key", "scroll",
                    "wait_for", "read_ui_tree", "stop_execution")}}

    def resolve(self, target=None) -> dict:
        if isinstance(target, dict) and target.get("hwnd"):
            for window in self.windows:
                if window["hwnd"] == int(target["hwnd"]):
                    return window
            raise TargetError("TARGET_NOT_FOUND", "hwnd 不存在")
        title = target if isinstance(target, str) else (target or {}).get("title")
        if not title:
            if len(self.windows) == 1:
                return self.windows[0]
            raise TargetError("TARGET_REQUIRED", "必须提供 target")
        matches = [w for w in self.windows if str(title).lower() in w["title"].lower()]
        if not matches:
            raise TargetError("TARGET_NOT_FOUND", "找不到窗口 %r" % title)
        return matches[0]

    def mark(self, action: str, **extra):
        self.state["last_action"] = action
        self.state.update({k: v for k, v in extra.items() if k in self.state})

    def list_windows(self, filter=None, only_allowed=False, **kwargs) -> list[dict]:
        items = [dict(w) for w in self.windows]
        if filter:
            items = [w for w in items if str(filter).lower() in w["title"].lower()]
        if only_allowed:
            items = [w for w in items if self.policy.match_app(w)
                     and not self.policy.forbidden_reason(w["title"])]
        return items

    def get_window(self, target, **kwargs) -> dict:
        info = dict(self.resolve(target))
        rule = self.policy.match_app(info)
        info["allowlisted"] = rule is not None
        info["app_id"] = rule.app_id if rule else None
        info["workspace"] = rule.workspace if rule else None
        return info

    def screenshot(self, target, *, save_path=None, max_width=1600, fmt="png",
                   screenshot_id=None, **kwargs) -> dict:
        info = self.resolve(target)
        self.screens += 1
        path = Path(save_path) if save_path else Path(str(screenshot_id or "shot") + ".png")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x89PNG\r\n\x1a\nSYNTHETIC")
        return {"screenshot_id": screenshot_id, "path": str(path),
                "width": 52, "height": 38, "bytes": 21,
                "sha256": "synthetic", "format": fmt, "method": "synthetic",
                "focus_stolen": False, "window": info["hwnd"]}

    def click(self, target, x, y, *, button="left", **kwargs) -> dict:
        info = self.resolve(target)
        self.mark("click", presses=self.state["presses"] + (1 if x > 0 and y > 0 else 0))
        return {"x": int(x), "y": int(y), "button": button, "hwnd": info["hwnd"],
                "delivered": "synthetic", "focus_stolen": False}

    def double_click(self, target, x, y, **kwargs) -> dict:
        info = self.resolve(target)
        self.mark("double_click", double_clicks=self.state["double_clicks"] + 1)
        return {"x": int(x), "y": int(y), "hwnd": info["hwnd"],
                "delivered": "synthetic", "focus_stolen": False}

    def type_text(self, target, text, *, replace=False, submit=False, **kwargs) -> dict:
        info = self.resolve(target)
        if replace:
            self.state["typed"] = ""
        self.state["typed"] = (self.state["typed"] if not replace else "") + str(text)
        if submit:
            self.state["keys"].append("ENTER")
        self.mark("type_text")
        return {"typed": len(str(text)), "target_hwnd": info["hwnd"],
                "method": "synthetic", "focus_stolen": False}

    def press_key(self, target, key, *, times=1, **kwargs) -> dict:
        for _ in range(max(1, int(times))):
            self.state["keys"].append(str(key).upper())
        self.mark("press_key")
        return {"key": str(key).upper(), "times": int(times), "focus_stolen": False}

    def scroll(self, target, x, y, delta, *, horizontal=False, **kwargs) -> dict:
        self.state["scrolls"] += 1
        self.state["list_index"] = max(0, self.state["list_index"] - int(delta) // 120)
        self.mark("scroll")
        return {"delta": int(delta), "horizontal": bool(horizontal),
                "focus_stolen": False}

    def read_ui_tree(self, target, *, max_depth=4, max_nodes=200, **kwargs) -> dict:
        info = self.resolve(target)
        root = {
            "control_type": "Window", "name": info["title"], "depth": 0,
            "automation_id": "SyntheticRoot", "is_password": False,
            "children": [
                {"control_type": "Edit", "name": "ProbeInput", "depth": 1,
                 "automation_id": "ProbeInput", "is_password": False, "value": self.state["typed"],
                 "children": []},
                {"control_type": "Button", "name": "ProbeConfirm", "depth": 1,
                 "automation_id": "ProbeConfirm", "is_password": False, "children": []},
                {"control_type": "CheckBox", "name": "ProbeCheck", "depth": 1,
                 "automation_id": "ProbeCheck", "is_password": False, "children": []},
                {"control_type": "List", "name": "ProbeList", "depth": 1,
                 "automation_id": "ProbeList", "is_password": False, "children": []},
            ],
        }
        return {"schema": "agenthub.cu.uia-tree/1", "hwnd": info["hwnd"],
                "node_count": 5, "truncated": False, "root": root, "focus_stolen": False}

    def launch(self, app_rule, arguments, *, token, evidence_dir, **kwargs) -> dict:
        if "synthetic" not in app_rule.app_id:
            raise CuError("APP_NOT_SYNTHETIC", "合成后端只能启动合成应用")
        return {"app_id": app_rule.app_id, "pid": 4242, "hwnd": 1001,
                "title": self.windows[0]["title"], "started": True,
                "workspace": app_rule.workspace}

    def wait_for(self, condition, *, target=None, value=None, timeout_ms=5000,
                 interval_ms=250, state_path=None, **kwargs) -> dict:
        started = time.monotonic()
        if condition == "window_exists":
            info = self.resolve(target)
            return {"condition": condition, "matched": True, "waited_ms": 0,
                    "observed": {"hwnd": info["hwnd"]}}
        if condition == "window_gone":
            return {"condition": condition, "matched": False, "timed_out": True,
                    "timeout_ms": timeout_ms, "observed": {"reason": "synthetic_window_static"}}
        if condition == "title_contains":
            info = self.resolve(target)
            return {"condition": condition, "matched": str(value or "").lower() in info["title"].lower(),
                    "observed": {"title": info["title"]}}
        if condition in ("ui_element", "text_visible"):
            tree = self.read_ui_tree(target)
            found = []

            def walk(node):
                if str(value or "").lower() in str(node.get("name") or "").lower():
                    found.append(node.get("name"))
                for child in node.get("children") or []:
                    walk(child)
            walk(tree["root"])
            return {"condition": condition, "matched": bool(found), "hits": found}
        if condition == "state_key":
            return {"condition": condition, "matched": str(value) in self.state,
                    "observed": {"value": self.state.get(str(value))},
                    "waited_ms": int((time.monotonic() - started) * 1000)}
        return {"condition": condition, "matched": False, "timed_out": True,
                "observed": {"reason": "unknown_condition"}}

    def stop(self, **kwargs) -> dict:
        self.stopped = True
        return {"backend_ack": True, "stopped": True}


class FixtureBackend(Backend):
    """真实 WinForms fixture 的启动与状态验证（实际输入交给 Win32Backend）。"""

    name = "fixture"
    environment = "host"
    focus_policy = "no_steal"

    def __init__(self, policy, context: dict | None = None):
        self.policy = policy
        self.context = context or {}
        self.processes: dict[str, subprocess.Popen] = {}

    def available(self) -> bool:
        return True

    def capabilities(self) -> dict:
        launching = tool_capability(
            status=STATUS_NATIVE, mode="powershell_fixture",
            evidence="tests/test_live_fixture.py", note="仅允许启动 fixtures/fixture_app.ps1")
        return {"backend": self.name, "environment": self.environment,
                "focus_policy": self.focus_policy,
                "tools": {"launch_allowed_app": launching,
                          "wait_for": tool_capability(status=STATUS_NATIVE, mode="state_file")}}

    def launch(self, app_rule, arguments, *, token, evidence_dir, timeout_ms=8000,
               **kwargs) -> dict:
        if app_rule.app_id != "fixture_probe":
            raise PolicyDenied("APP_NOT_FIXTURE", "fixture 后端只启动 fixture_probe")
        base = Path(__file__).resolve().parents[2]
        script = base / "fixtures" / "fixture_app.ps1"
        if not script.is_file():
            raise CuError("FIXTURE_MISSING", "缺少 %s" % script)
        out = Path(evidence_dir)
        out.mkdir(parents=True, exist_ok=True)
        from .win32 import _powershell_exe
        command = [_powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-File", str(script), "-Out", str(out), "-Token", str(token),
                   "-Seconds", str(int(kwargs.get("seconds") or 300))]
        creationflags = 0x08000000
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, creationflags=creationflags)
        self.processes[token] = process
        deadline = time.monotonic() + max(1.0, timeout_ms / 1000.0)
        ready = out / "ready.json"
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise CuError("FIXTURE_EXITED", (process.stderr.read() or "")[-300:])
            if ready.is_file():
                break
            time.sleep(0.1)
        state = {}
        if (out / "state.json").is_file():
            state = json.loads((out / "state.json").read_text(encoding="utf-8-sig"))
        return {"app_id": app_rule.app_id, "pid": process.pid,
                "title": state.get("title"), "token": token, "started": True,
                "evidence_dir": str(out), "workspace": app_rule.workspace}

    def wait_for(self, condition, *, target=None, value=None, timeout_ms=5000,
                 interval_ms=250, state_path=None, **kwargs) -> dict:
        started = time.monotonic()
        deadline = started + max(0.1, timeout_ms / 1000.0)
        path = Path(state_path) if state_path else Path(
            self.context.get("evidence_dir", ".")) / "state.json"
        while time.monotonic() <= deadline:
            if condition == "state_key" and path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8-sig"))
                except ValueError:
                    data = {}
                if str(value) in data:
                    return {"condition": condition, "matched": True,
                            "observed": {"value": data.get(str(value))},
                            "waited_ms": int((time.monotonic() - started) * 1000)}
            time.sleep(max(0.05, interval_ms / 1000.0))
        return {"condition": condition, "matched": False, "timed_out": True,
                "timeout_ms": int(timeout_ms),
                "observed": {"reason": "state_file_not_matched"}}

    def stop(self, **kwargs) -> dict:
        for process in list(self.processes.values()):
            if process.poll() is None:
                process.terminate()
        self.processes.clear()
        return {"backend_ack": True, "stopped": True}
