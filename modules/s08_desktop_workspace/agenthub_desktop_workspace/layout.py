"""双屏 / 多显示器布局：纯函数 + 只移动自有窗口。

坐标一律是物理像素（进程按 PER_MONITOR_AWARE_V2 工作），
150% 缩放下不会出现「读数是 1138×679」的二次缩放问题。

本模块不会移动、枚举或改写用户的任何窗口：
``place_own_window`` 只匹配标题以指定前缀开头的自有窗口，并带
SWP_NOACTIVATE / SWP_NOZORDER，不抢焦点、不改 Z 序。
"""
from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height,
                "right": self.right, "bottom": self.bottom}


def screens_from(config: dict) -> list[dict]:
    table = config.get("screens") or {}
    items = []
    for key in ("main", "side"):
        item = table.get(key)
        if item:
            items.append(dict(item))
    for item in table.get("extra") or []:
        if item.get("id") not in {x.get("id") for x in items}:
            items.append(dict(item))
    return items


def virtual_bounds(screens: list[dict]) -> dict[str, int]:
    if not screens:
        return {"x": 0, "y": 0, "width": 0, "height": 0}
    left = min(int(s["x"]) for s in screens)
    top = min(int(s["y"]) for s in screens)
    right = max(int(s["x"]) + int(s["width"]) for s in screens)
    bottom = max(int(s["y"]) + int(s["height"]) for s in screens)
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}


def resolve(screens: list[dict], target: str) -> dict:
    """``main`` / ``side`` / 显示器 id / ``display:<id>`` / ``span``。"""
    target = str(target or "side").strip()
    if target == "span":
        bounds = virtual_bounds(screens)
        return {"id": "SPAN", "role": "span", **bounds}
    key = target[len("display:"):] if target.startswith("display:") else target
    for screen in screens:
        if str(screen.get("role")) == key or str(screen.get("id")) == key:
            return dict(screen)
    raise KeyError("unknown display target: %r (have %s)"
                   % (target, [s.get("id") for s in screens]))


def compute(screens: list[dict], target: str = "side", *,
            ratio: float = 1.0, margin: int = 0,
            min_width: int = 0, min_height: int = 0) -> Rect:
    """把工作台放进指定显示器：先按比例缩，再居中，最后夹到显示器内。"""
    screen = resolve(screens, target)
    ratio = max(0.05, min(1.0, float(ratio)))
    width = max(int(screen["width"]) - 2 * int(margin), 1) * ratio
    height = max(int(screen["height"]) - 2 * int(margin), 1)
    width = max(int(round(width)), int(min_width))
    height = max(int(round(height)), int(min_height))
    width = min(width, int(screen["width"]))
    height = min(height, int(screen["height"]))
    x = int(screen["x"]) + (int(screen["width"]) - width) // 2
    y = int(screen["y"]) + (int(screen["height"]) - height) // 2
    return Rect(x=x, y=y, width=int(width), height=int(height))


def zones(rect: Rect, config: dict) -> dict[str, Rect]:
    """把工作台切成 header / 客体画面 / 右侧控制栏。"""
    layout = config.get("layout") or {}
    header = 72
    rail = int(layout.get("rail_width") or 420)
    gap = 12
    rail = min(rail, max(240, rect.width // 3))
    frame_ratio = min(0.95, max(0.45, float(layout.get("frame_ratio") or 0.72)))
    body_h = rect.height - header
    frame_w = int((rect.width - rail - gap) * frame_ratio)
    frame_w = max(int(rect.width * 0.35), frame_w)
    return {
        "header": Rect(rect.x, rect.y, rect.width, header),
        "frame": Rect(rect.x, rect.y + header, frame_w, body_h),
        "rail": Rect(rect.x + frame_w + gap, rect.y + header,
                     rect.width - frame_w - gap, body_h),
    }


def overlap(a: Rect, b: Rect) -> int:
    dx = max(0, min(a.right, b.right) - max(a.x, b.x))
    dy = max(0, min(a.bottom, b.bottom) - max(a.y, b.y))
    return dx * dy


def validate(rect: Rect, screens: list[dict]) -> dict:
    bounds = Rect(virtual_bounds(screens)["x"], virtual_bounds(screens)["y"],
                  virtual_bounds(screens)["width"], virtual_bounds(screens)["height"])
    inside = (rect.x >= bounds.x and rect.y >= bounds.y
              and rect.right <= bounds.right and rect.bottom <= bounds.bottom)
    hits = [s.get("id") for s in screens
            if overlap(rect, Rect(int(s["x"]), int(s["y"]),
                                  int(s["width"]), int(s["height"]))) > 0]
    return {"ok": inside and rect.width > 0 and rect.height > 0,
            "inside_virtual": inside, "screens": hits,
            "rect": rect.to_dict()}


def plan(config: dict, target: str = "side") -> dict[str, Any]:
    screens = screens_from(config)
    layout = config.get("layout") or {}
    rect = compute(screens, target, ratio=float(layout.get("panel_width_ratio") or 1.0),
                   margin=int(layout.get("panel_margin") or 0),
                   min_width=int(layout.get("min_width") or 1024),
                   min_height=int(layout.get("min_height") or 720))
    z = zones(rect, config)
    screen = resolve(screens, target)
    return {
        "schema": "s08.layout/1",
        "target": target,
        "display": {"id": screen.get("id"), "role": screen.get("role"),
                    "x": screen.get("x"), "y": screen.get("y"),
                    "width": screen.get("width"), "height": screen.get("height")},
        "window": rect.to_dict(),
        "zones": {name: item.to_dict() for name, item in z.items()},
        "validation": validate(rect, screens),
        "dpi_scale": float(layout.get("dpi_scale") or 1.0),
        "virtual": virtual_bounds(screens),
        "targets": [{"id": s.get("id"), "role": s.get("role"),
                     "x": s.get("x"), "y": s.get("y"),
                     "width": s.get("width"), "height": s.get("height"),
                     "size": [s.get("width"), s.get("height")]} for s in screens],
    }


# ---- Win32：只移动自有窗口 ------------------------------------------------
def _dpi_aware() -> None:
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


def place_own_window(title_prefix: str, rect: dict, *, timeout: float = 8.0) -> dict:
    """只按前缀匹配自有窗口；找不到就返回 ok=False，绝不猜用户窗口。"""
    _dpi_aware()
    try:
        from l02_bridge.sysprobe import windows_with_prefix
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "sysprobe unavailable: %s" % repr(exc)[:120]}
    deadline = time.time() + float(timeout)
    window = None
    while time.time() < deadline:
        window = next((w for w in windows_with_prefix(title_prefix)
                       if str(w.get("title", "")).startswith(title_prefix)), None)
        if window:
            break
        time.sleep(0.25)
    if not window:
        return {"ok": False, "reason": "own window not found", "prefix": title_prefix}
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_uint]
    u.SetWindowPos.restype = ctypes.c_bool
    flags = 0x0004 | 0x0010 | 0x0040  # NOZORDER | NOACTIVATE | SHOWWINDOW
    ok = bool(u.SetWindowPos(ctypes.c_void_p(window["hwnd"]), None,
                             int(rect["x"]), int(rect["y"]),
                             int(rect["width"]), int(rect["height"]), flags))
    time.sleep(0.4)
    after = next((w for w in windows_with_prefix(title_prefix)
                  if w.get("hwnd") == window["hwnd"]),
                 {"left": -1, "top": -1, "width": -1, "height": -1})
    placed = (abs(after.get("left", 0) - int(rect["x"])) <= 10
              and abs(after.get("width", 0) - int(rect["width"])) <= 10)
    return {"ok": ok and placed, "hwnd": window["hwnd"], "title": window.get("title"),
            "requested": rect, "actual": after, "no_activate": True, "no_zorder": True}


def monitors_live() -> dict:
    """真实显示器几何（只读 GetSystemMetrics），用于校验配置是否漂移。"""
    try:
        u = ctypes.WinDLL("user32")
        return {"virtual_left": u.GetSystemMetrics(76), "virtual_top": u.GetSystemMetrics(77),
                "virtual_width": u.GetSystemMetrics(78), "virtual_height": u.GetSystemMetrics(79),
                "primary_width": u.GetSystemMetrics(0), "primary_height": u.GetSystemMetrics(1),
                "monitors": u.GetSystemMetrics(80)}
    except Exception as exc:  # noqa: BLE001
        return {"error": repr(exc)[:120]}
