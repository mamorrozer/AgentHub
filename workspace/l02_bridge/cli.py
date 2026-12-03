"""L02 操作台 CLI（全部本机回环，无在线模型调用）。

用法（在 L02 根目录执行）：
  python -m l02_bridge.cli inventory
  python -m l02_bridge.cli demo
  python -m l02_bridge.cli panel
  python -m l02_bridge.cli approve workspace.session.start --target l02-...
  python -m l02_bridge.cli verify
  python -m l02_bridge.cli soak --rounds 14
  python -m l02_bridge.cli acceptance --no-browser
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from . import acceptance
from .gateway import Gateway
from .panel import L02Panel, close_browser, launch_browser


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_inventory(args) -> int:
    _print(acceptance.host_inventory())
    return 0


def cmd_demo(args) -> int:
    gateway = Gateway()
    try:
        _print(acceptance.connect_for_test(gateway))
        png = gateway.screenshot_png(1280)
        path = os.path.join(acceptance.EVIDENCE_DIR, "demo_frame.png")
        os.makedirs(acceptance.EVIDENCE_DIR, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(png)
        print("screenshot -> %s (%d bytes)" % (path, len(png)))
        print("windows  ->", gateway.cu_call("list_windows", {}).get("summary"))
        click = gateway.cu_call("click", {"target": {"hwnd": 21001}, "x": 120, "y": 180})
        print("click    ->", {"delivery": click.get("delivery"), "hit": click.get("hit"),
                              "presses": click.get("presses")})
        print("guest    ->", {k: v for k, v in gateway.guest_status().items()
                              if k in ("paused", "stopped", "task_id", "l02_task_id")})
    finally:
        gateway.close()
    return 0


def _operator_connect(gateway: Gateway, *, auto: bool = False) -> dict:
    """真实操作员连接：终端显示 6 位码，人工输入后才 grant。"""
    task = gateway.new_task()
    info = gateway.request_approval("workspace.session.start", task,
                                    "cli operator connect")
    print("approval_id :", info["approval_id"])
    print("confirm_code:", info["confirm_code"], "(只显示在本终端)")
    code = info["confirm_code"] if auto else input("输入 6 位码后回车: ").strip()
    if code != info["confirm_code"]:
        raise SystemExit("确认码不匹配，连接取消")
    gateway.grant_approval(info["approval_id"], code)
    return gateway.connect()


def cmd_panel(args) -> int:
    gateway = Gateway()
    panel = L02Panel(gateway, port=args.port,
                     display=(gateway.config.get("panel") or {}).get("display"))
    import threading
    threading.Thread(target=panel.serve_forever, daemon=True).start()
    try:
        _print(_operator_connect(gateway, auto=args.auto_approve))
        print("panel:", panel.url)
        info = launch_browser(panel)
        print("browser:", json.dumps(info, ensure_ascii=False))
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("closing...")
    finally:
        close_browser(panel)
        try:
            panel.httpd.shutdown()
        except Exception:
            pass
        gateway.close()
    return 0


def cmd_approve(args) -> int:
    gateway = Gateway()
    task = args.task or gateway.new_task()
    info = gateway.request_approval(args.action, task, args.reason)
    print("approval_id :", info["approval_id"])
    print("confirm_code:", info["confirm_code"], "(只显示在操作员终端)")
    if args.grant:
        granted = gateway.grant_approval(info["approval_id"], info["confirm_code"])
        print("granted     :", granted["approval_id"])
    return 0


def cmd_verify(args) -> int:
    gateway = Gateway()
    result: dict = {}
    try:
        result["connect"] = acceptance.connect_for_test(gateway)
        result["k04"] = acceptance.run_k04_checks(gateway)
        result["protocol"] = acceptance.run_protocol_checks(gateway)
        result["scope"] = acceptance.run_scope_checks(gateway)
        result["task"] = {"gateway": gateway.task_id,
                          "hello": gateway.hello().get("task_id")}
    finally:
        gateway.close()
    _print(result)
    return 0


def cmd_soak(args) -> int:
    gateway = Gateway()
    try:
        acceptance.connect_for_test(gateway)
        _print(acceptance.run_soak(gateway, args.rounds))
    finally:
        gateway.close()
    return 0


def cmd_acceptance(args) -> int:
    result = acceptance.run_all(rounds=args.rounds, panel_launch=not args.no_browser)
    paths = acceptance.write_evidence(result)
    hashes = acceptance.write_hashes()
    summary = {
        "ok": result.get("ok"), "seconds": result.get("seconds"),
        "task": result.get("task"),
        "connect": result.get("connect"),
        "stop_levels": (result.get("stop_boundary") or {}).get("stop_levels"),
        "soak": {k: (result.get("soak") or {}).get(k)
                 for k in ("rounds", "ops", "errors", "host", "guest")},
        "panel_window": (result.get("panel") or {}).get("browser_window"),
        "security_leaks": (result.get("security") or {}).get("log_scan", {}).get("leaks"),
        "evidence": paths, "hashes": hashes,
    }
    _print(summary)
    return 0 if result.get("ok") else 1


def _default_s08_root() -> str:
    """Integrated layout: <program root>/modules/s08_desktop_workspace."""
    here = os.path.dirname(os.path.abspath(__file__))
    program_root = os.path.dirname(os.path.dirname(here))
    return os.path.join(program_root, "modules", "s08_desktop_workspace")


def cmd_s08(args) -> int:
    """S08 独立桌面工作台：委托给独立模块，不复制 Gateway / 面板 / 输入通道。"""
    s08_root = (args.s08_root or os.environ.get("S08_ROOT")
                or _default_s08_root())
    if not os.path.isdir(s08_root):
        _print({"ok": False, "error": "S08_NOT_DEPLOYED", "s08_root": s08_root,
                "hint": "先部署 modules/s08_desktop_workspace，或设置 S08_ROOT"})
        return 2
    if s08_root not in sys.path:
        sys.path.insert(0, s08_root)
    from agenthub_desktop_workspace.cli import main as s08_main
    argv = ["serve"]
    if getattr(args, "no_window", False):
        argv.append("--no-window")
    if getattr(args, "connect_simulated", False):
        argv.append("--connect-simulated")
    if getattr(args, "port", 0):
        argv.extend(["--port", str(args.port)])
    if getattr(args, "layout_target", ""):
        argv.extend(["--layout-target", args.layout_target])
    return int(s08_main(argv) or 0)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="l02")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("inventory", help="只读主机资源清单").set_defaults(func=cmd_inventory)

    demo = sub.add_parser("demo", help="连接 -> 截图 -> list_windows -> 点击 -> 断开")
    demo.set_defaults(func=cmd_demo)

    panel = sub.add_parser("panel", help="副屏工作台（-1707,0）")
    panel.add_argument("--port", type=int, default=8799)
    panel.add_argument("--auto-approve", action="store_true",
                       help="仅自动化演示：自动填入确认码，跳过人工输入")
    panel.set_defaults(func=cmd_panel)

    approve = sub.add_parser("approve", help="申请/模拟批准一次性授权")
    approve.add_argument("action")
    approve.add_argument("--task", default=None)
    approve.add_argument("--target", default=None)
    approve.add_argument("--reason", default="operator requested")
    approve.add_argument("--grant", action="store_true")
    approve.set_defaults(func=cmd_approve)

    sub.add_parser("verify", help="协议负例 + capability scope 矩阵").set_defaults(
        func=cmd_verify)

    soak = sub.add_parser("soak", help="连续多轮 CU 操作稳定性")
    soak.add_argument("--rounds", type=int, default=14)
    soak.set_defaults(func=cmd_soak)

    acc = sub.add_parser("acceptance", help="完整验收并写 evidence/")
    acc.add_argument("--rounds", type=int, default=14)
    acc.add_argument("--no-browser", action="store_true")
    acc.set_defaults(func=cmd_acceptance)

    s08 = sub.add_parser("s08", help="S08 独立桌面工作台（委托；不另建 Gateway）")
    s08.add_argument("--port", type=int, default=0)
    s08.add_argument("--no-window", action="store_true")
    s08.add_argument("--connect-simulated", action="store_true",
                     help="仅演示/验收：自动批准合成客体会话")
    s08.add_argument("--layout-target", default="side")
    s08.add_argument("--s08-root", default="")
    s08.set_defaults(func=cmd_s08)

    ns = parser.parse_args(argv)
    return ns.func(ns)


if __name__ == "__main__":
    raise SystemExit(main())
