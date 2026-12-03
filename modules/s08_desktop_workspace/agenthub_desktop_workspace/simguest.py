"""明确隔离的本地模拟窗体（可选）。

它是 S08 自己的一个普通窗口，标题以 ``S08 SIMULATED_GUEST`` 开头：
- 只画一个假的客体画面，用于验证布局、放置与「不是真实桌面」标注；
- 不读取任何其他窗口内容，不向任何前台窗口发送键鼠；
- 不参与 Guest Agent 协议，不是第二个桌面通道。

默认不启动；只有显式 ``--seconds`` 或 ``--self-test`` 时才出现。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import threading
import time

TITLE = "S08 SIMULATED_GUEST [not a desktop]"


def _foreground() -> int:
    try:
        return int(ctypes.WinDLL("user32").GetForegroundWindow() or 0)
    except Exception:  # noqa: BLE001
        return 0


def run(*, seconds: float = 0.0, display: str = "side", place: bool = True,
        width: int = 1100, height: int = 720) -> dict:
    import tkinter as tk
    from .layout import place_own_window, plan
    from .paths import load_config

    before = _foreground()
    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        return {"schema": "s08.simulated-window/1", "ok": False,
                "reason": "TCL_UNAVAILABLE" if "init.tcl" in text else "TK_ERROR",
                "error": text[:200], "opens_window": False,
                "input_to_other_windows": False,
                "note": "本机 Python 没有可用的 Tcl/Tk；请改用合成客体"}
    root.title(TITLE)
    root.geometry("%dx%d+40+40" % (width, height))
    root.configure(bg="#0a0e13")
    root.resizable(False, False)

    head = tk.Frame(root, bg="#121a23", height=44)
    head.pack(fill="x")
    tk.Label(head, text="S08 SIMULATED_GUEST", fg="#c3d4ff", bg="#121a23",
             font=("Cascadia Mono", 12, "bold")).pack(side="left", padx=12, pady=10)
    tk.Label(head, text="NOT A DESKTOP · NO GUEST AGENT", fg="#7f92a6", bg="#121a23",
             font=("Cascadia Mono", 9)).pack(side="left")

    body = tk.Frame(root, bg="#070b10")
    body.pack(fill="both", expand=True, padx=12, pady=12)
    tk.Label(body, text="模拟客体画面", fg="#dce7f1", bg="#070b10",
             font=("Microsoft YaHei UI", 18, "bold")).place(x=28, y=28)
    tk.Label(body, text="这个窗口只验证布局与预览，不是真实客体桌面。\n"
                        "所有 AI 操作仍然经 L02 Gateway / capability / 授权链。",
             fg="#7f92a6", bg="#070b10", justify="left",
             font=("Microsoft YaHei UI", 10)).place(x=28, y=72)

    state = tk.StringVar(value="state: idle")
    label = tk.Label(body, textvariable=state, fg="#35d39d", bg="#070b10",
                     font=("Cascadia Mono", 11))
    label.place(x=28, y=140)

    presses = {"n": 0}

    def press():
        presses["n"] += 1
        state.set("state: simulated press=%d  (local only)" % presses["n"])

    btn = tk.Button(body, text="SIMULATED OK", command=press, bg="#12352b",
                    fg="#b9f3de", activebackground="#164538", relief="flat",
                    font=("Cascadia Mono", 11), padx=18, pady=8)
    btn.place(x=28, y=180)

    for index, name in enumerate(("Probe App", "Notes", "File Manager", "Settings")):
        tk.Label(body, text="▸ " + name, fg="#93a7bb", bg="#070b10",
                 font=("Cascadia Mono", 10)).place(x=28, y=240 + index * 26)

    placed = None

    def place_now():
        nonlocal placed
        if not place:
            return
        try:
            rect = plan(load_config(), display)["window"]
            placed = place_own_window("S08 SIMULATED_GUEST", rect)
            state.set("state: placed %s" % ("ok" if placed.get("ok") else "failed"))
        except Exception as exc:  # noqa: BLE001
            placed = {"ok": False, "reason": repr(exc)[:120]}

    root.after(600, place_now)
    if seconds and seconds > 0:
        root.after(int(seconds * 1000), root.destroy)
    root.mainloop()

    after = _foreground()
    return {
        "schema": "s08.simulated-window/1",
        "title": TITLE, "seconds": seconds, "display": display,
        "placement": placed,
        "foreground_before": before, "foreground_after": after,
        "focus_stolen": bool(before and after and before != after),
        "input_to_other_windows": False,
        "is_guest_agent": False,
        "note": "自有窗口，仅用于布局演练；不是桌面输入通道",
    }


def _self_test() -> int:
    """无 GUI 的自检：只验证模块能构造矩形与标题前缀，不开窗。"""
    from .layout import plan
    from .paths import load_config
    rect = plan(load_config(), "side")["window"]
    print(json.dumps({"ok": True, "title": TITLE, "prefix_ok": TITLE.startswith("S08"),
                      "rect": rect, "opens_window": False}, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="S08 isolated simulated guest window")
    parser.add_argument("--seconds", type=float, default=0.0)
    parser.add_argument("--display", default="side")
    parser.add_argument("--no-place", action="store_true")
    parser.add_argument("--width", type=int, default=1100)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    doc = run(seconds=args.seconds, display=args.display,
              place=not args.no_place, width=args.width, height=args.height)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0 if doc.get("ok") is not False else 2


if __name__ == "__main__":
    raise SystemExit(main())
