"""Command line entry points.

    python -m agenthub_browser_workspace start
    python -m agenthub_browser_workspace status
    python -m agenthub_browser_workspace open --project demo --mode headed
    python -m agenthub_browser_workspace pause|cancel|close --ws <id>
    python -m agenthub_browser_workspace demo [--headless]
    python -m agenthub_browser_workspace acceptance
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

from . import monitors as monitors_mod
from .config import load_config
from .errors import WorkspaceError
from .manager import WorkspaceManager
from .service import WorkspaceService
from .site import SiteServer
from .window import UiWindow, launch as launch_window


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)


def cmd_start(args) -> int:
    config = load_config(overrides={"panel_port": args.port} if args.port else None)
    config.ensure()
    manager = WorkspaceManager(config)
    service = WorkspaceService(manager, config.panel_host, config.panel_port,
                              pair_seconds=config.pair_seconds).start_background()
    window: Optional[UiWindow] = None
    display_note = None
    if not args.no_window:
        info = manager.monitors()
        monitor = None
        if args.display is not None:
            monitor = next((m for m in info["monitors"] if str(m["index"]) == str(args.display)), None)
        monitor = monitor or manager.default_monitor()
        if monitor is None:
            display_note = "no monitor detected"
        else:
            try:
                window = launch_window(config, service.url, service.pair_token, monitor)
                display_note = window.placement
            except WorkspaceError as exc:
                display_note = {"error": exc.to_dict()["error"]}
    info = {
        "schema": "s05.workspace.start/1",
        "panel": service.url,
        "pairTokenFile": os.path.join(config.runtime_dir, "pair.token"),
        "k06Root": config.resolve_k06_root(),
        "monitors": manager.monitors()["monitors"],
        "window": window.to_dict() if window else None,
        "display": display_note,
        "exit": "关闭工作空间窗口或 Ctrl+C 结束（结束时释放所有工作空间）",
    }
    _print(info)
    try:
        while True:
            if window is not None and not window.alive():
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown()
        service.close()
        if window is not None:
            window.close()
    return 0


def cmd_status(args) -> int:
    config = load_config()
    manager = WorkspaceManager(config)
    _print(manager.status())
    return 0


def _client(args):
    from .client import PanelClient
    config = load_config(overrides={"panel_port": args.port} if getattr(args, "port", None) else None)
    return PanelClient(config)


def cmd_open(args) -> int:
    client = _client(args)
    result = client.action({
        "op": "open", "project": args.project, "mode": args.mode,
        "url": args.url, "monitorIndex": args.display, "taskId": args.task_id,
    })
    _print(result)
    return 0 if result.get("ok") else 2


def cmd_control(args) -> int:
    client = _client(args)
    payload = {"op": args.command, "wsId": args.ws}
    if args.command == "place":
        payload["monitorIndex"] = args.display
    result = client.action(payload)
    _print(result)
    return 0 if result.get("ok") else 2


def cmd_list(args) -> int:
    client = _client(args)
    state = client.get("/api/state")
    _print({"ok": True, "workspaces": [
        {"wsId": w["wsId"], "project": w["project"], "state": w["state"], "mode": w["mode"],
         "profile": (w.get("profile") or {}).get("name"), "url": w.get("url")}
        for w in state.get("workspaces", [])
    ]})
    return 0


def _process_info(pids) -> Dict[int, Dict[str, Any]]:
    """PID -> {name, startedAt} for a small set, without a WMI scan."""
    if not pids or os.name != "nt":
        return {}
    ids = ",".join(str(int(p)) for p in pids)
    script = ("Get-Process -Id %s -ErrorAction SilentlyContinue | "
              "Select-Object Id,ProcessName,StartTime | ConvertTo-Json -Compress" % ids)
    try:
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8,
                              creationflags=0x08000000)
        parsed = json.loads(done.stdout.decode("utf-8", "replace").strip() or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    rows = parsed if isinstance(parsed, list) else [parsed]
    result = {}
    for row in rows:
        try:
            result[int(row["Id"])] = {"name": str(row.get("ProcessName") or ""),
                                      "started": str(row.get("StartTime") or "")}
        except (KeyError, TypeError, ValueError):
            continue
    return result


def cmd_stop(args) -> int:
    """Stop the panel and every bridge this run started (never other browsers).

    PIDs are re-used by Windows, so a recorded PID is only killed when it is
    still a python/node/chromium process that started with this run.
    """
    config = load_config()
    panel_path = os.path.join(config.runtime_dir, "panel.json")
    pids: List[int] = []
    if os.path.isfile(panel_path):
        try:
            with open(panel_path, "r", encoding="utf-8") as handle:
                pids.append(int(json.load(handle).get("pid") or 0))
        except (ValueError, OSError):
            pass
    state = os.path.join(config.state_dir, "workspaces.json")
    if os.path.isfile(state):
        try:
            with open(state, "r", encoding="utf-8") as handle:
                for record in (json.load(handle).get("workspaces") or {}).values():
                    if record.get("bridgePid"):
                        pids.append(int(record["bridgePid"]))
        except (ValueError, OSError):
            pass
    candidates = [p for p in pids if p > 0]
    info = _process_info(candidates)
    allowed = {"python", "python3", "pythonw", "node", "chrome", "msedge"}
    killed = []
    for pid in candidates:
        entry = info.get(pid)
        if not entry or entry["name"].lower() not in allowed:
            continue
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=8, creationflags=0x08000000)
            killed.append(pid)
        except (subprocess.SubprocessError, OSError):
            continue
    _print({"ok": True, "stopped": killed, "skipped": [p for p in candidates if p not in killed]})
    return 0


def cmd_demo(args) -> int:
    config = load_config()
    config.ensure()
    site = SiteServer(config, args.site_port or None)
    manager = WorkspaceManager(config)
    try:
        base = site.start()
        from . import demo
        shots = os.path.join(config.evidence_dir, "demo-shots")
        result = demo.run(manager, base, headed=not args.headless,
                          display_index=args.display, shots_dir=shots)
        payload = {
            "ok": result["ok"], "wsId": result["wsId"], "failed": result["failed"],
            "steps": [{k: v for k, v in step.items() if k in ("name", "ok")} for step in result["steps"]],
            "shots": [p for p in [os.path.join(shots, "browser-final.jpg")] if os.path.isfile(p)],
            "site": base,
        }
        _print(payload)
        return 0 if result["ok"] else 1
    finally:
        site.stop()
        manager.shutdown()


def cmd_acceptance(args) -> int:
    from .acceptance import run_acceptance
    result = run_acceptance()
    _print({"ok": result["ok"], "failed": result["failed"], "report": result["report"],
            "evidence": result["dir"]})
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub_browser_workspace",
                                     description="AgentHub independent browser workspace (S05)")
    sub = parser.add_subparsers(dest="command")

    start = sub.add_parser("start", help="启动工作空间管理页（默认同时打开副屏窗口）")
    start.add_argument("--port", type=int, default=None)
    start.add_argument("--no-window", action="store_true")
    start.add_argument("--display", type=int, default=None, help="显示器索引，缺省副屏优先")
    start.set_defaults(func=cmd_start)

    status = sub.add_parser("status", help="打印工作空间注册表与显示器")
    status.set_defaults(func=cmd_status)

    listing = sub.add_parser("list", help="通过面板列出工作空间")
    listing.add_argument("--port", type=int, default=None)
    listing.set_defaults(func=cmd_list)

    open_cmd = sub.add_parser("open", help="通过面板打开一个工作空间")
    open_cmd.add_argument("--project", default="manual")
    open_cmd.add_argument("--mode", choices=["headed", "headless"], default="headed")
    open_cmd.add_argument("--url", default=None)
    open_cmd.add_argument("--task-id", dest="task_id", default=None)
    open_cmd.add_argument("--display", type=int, default=None)
    open_cmd.add_argument("--port", type=int, default=None)
    open_cmd.set_defaults(func=cmd_open)

    for name in ("pause", "resume", "cancel", "close", "archive", "place"):
        control = sub.add_parser(name, help="对工作空间执行 %s" % name)
        control.add_argument("--ws", required=True)
        control.add_argument("--display", type=int, default=None)
        control.add_argument("--port", type=int, default=None)
        control.set_defaults(func=cmd_control, command=name)

    stop_cmd = sub.add_parser("stop", help="停止本次启动的面板与所有浏览器桥接")
    stop_cmd.set_defaults(func=cmd_stop)

    demo = sub.add_parser("demo", help="离线演示（合成站点 + 真实浏览器）")
    demo.add_argument("--headless", action="store_true")
    demo.add_argument("--display", type=int, default=None)
    demo.add_argument("--site-port", dest="site_port", type=int, default=None)
    demo.set_defaults(func=cmd_demo)

    acceptance = sub.add_parser("acceptance", help="完整验收（含隔离与双屏检查）")
    acceptance.set_defaults(func=cmd_acceptance)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except WorkspaceError as exc:
        payload = exc.to_dict()
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
