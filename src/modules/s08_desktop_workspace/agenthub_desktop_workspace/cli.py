"""S08 统一入口：detect / serve / demo / acceptance / layout / simguest / doctor。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback

from . import acceptance, capabilities, errors, layout, state
from .controller import WorkbenchController
from .paths import S08_ROOT, load_config, roots
from .server import S08WorkspaceServer


def _dump(doc) -> None:
    print(json.dumps(doc, ensure_ascii=False, indent=2, default=str))


def cmd_detect(args) -> int:
    config = load_config()
    probe = capabilities.detect(config)
    _dump(probe)
    return 0


def cmd_layout(args) -> int:
    config = load_config()
    plan = layout.plan(config, args.target)
    _dump({"target": args.target, "live": layout.monitors_live(),
           "window": plan["window"], "display": plan["display"],
           "zones": plan["zones"], "validation": plan["validation"]})
    return 0


def cmd_demo(args) -> int:
    config = load_config()
    ctl = WorkbenchController(config, allow_simulated_operator=True)
    out: dict = {}
    try:
        out["connect"] = ctl.connect_with_simulated_operator()["connect"]
        out["state"] = {k: ctl.state()[k] for k in ("mode", "label", "simulated",
                                                    "connected", "current_operation")}
        shot = ctl.screenshot(manual=True)
        out["shot"] = {k: shot["meta"][k] for k in
                       ("source", "width", "height", "bytes", "sha256", "seq", "simulated")}
        click = ctl.gateway.cu_call("click", {"target": {"hwnd": 21001},
                                              "x": 120, "y": 180})
        out["click"] = {k: click.get(k) for k in ("hit", "delivery", "focus_stolen")}
        out["apps"] = ctl.apps()
        out["layout"] = {t: layout.plan(config, t)["window"] for t in ("main", "side")}
        ctl.disconnect()
        out["disconnected"] = True
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = errors.classify(exc, source="demo").to_dict()
        out["trace"] = traceback.format_exc(limit=3)[-800:]
    finally:
        ctl.close()
    _dump(out)
    return 0 if out.get("ok") else 1


def cmd_serve(args) -> int:
    config = load_config()
    if args.port:
        config.setdefault("panel", {})["port"] = int(args.port)
    ctl = WorkbenchController(config, allow_simulated_operator=args.connect_simulated)
    server = S08WorkspaceServer(ctl, config, port=args.port or None)
    started = threading.Event()
    threading.Thread(target=lambda: (started.set(), server.serve_forever()),
                     daemon=True).start()
    started.wait(1.0)
    cap = ctl.capability()
    info = {"url": server.url, "browser_entry": server.browser_url,
            "mode": cap.get("mode"), "label": cap.get("label"),
            "connect_simulated": bool(args.connect_simulated)}
    if args.connect_simulated:
        try:
            info["connect"] = ctl.connect_with_simulated_operator()["connect"]
        except Exception as exc:  # noqa: BLE001
            info["connect_error"] = errors.classify(exc, source="serve").to_dict()
    target = server.browser_url if (args.browser_entry or cap.get("mode") == "browser_only") else server.url
    if not args.no_window:
        info["window"] = server.launch_browser_window(target, args.layout_target)
    _dump(info)
    print("S08 workbench running at %s  (Ctrl+C to stop)" % server.url, flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("stopping ...", flush=True)
    finally:
        server.shutdown()
        ctl.close()
    return 0


def cmd_acceptance(args) -> int:
    result = acceptance.run(with_window=not args.no_window, panel_port=args.panel_port)
    paths = acceptance.write_evidence(result)
    sums = acceptance.write_hashes()
    result["evidence"] = paths
    result["sha256sums"] = sums
    result_path = acceptance.write_result(result, paths)
    with open(os.path.join(acceptance.EVIDENCE_DIR, "acceptance.json"), "w",
              encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    _dump({"ok": result.get("ok"), "summary": result.get("summary"),
           "seconds": result.get("seconds"), "evidence": paths,
           "result": result_path, "error": result.get("error")})
    return 0 if result.get("ok") else 1


def cmd_doctor(args) -> int:
    config = load_config()
    checks = {
        "s08_root": os.path.isdir(S08_ROOT),
        "config": os.path.isfile(os.path.join(S08_ROOT, "config", "desktop_workspace.json")),
        "ui_index": os.path.isfile(os.path.join(S08_ROOT, "agenthub_desktop_workspace",
                                                "ui", "index.html")),
        "l02_root": os.path.isdir(roots(config)["l02"]),
        "tkinter": "unknown",
        "python": sys.version.split()[0],
        "capability": capabilities.detect(config).get("label"),
        "required_errors": list(errors.REQUIRED_CODES),
    }
    try:
        import tkinter
        try:
            tkinter.Tcl().eval("info patchlevel")
            checks["tkinter"] = "Tcl available (simguest window enabled)"
        except Exception as exc:  # noqa: BLE001
            checks["tkinter"] = "Tcl unavailable (simguest disabled): %s" % str(exc)[:80]
    except Exception as exc:  # noqa: BLE001
        checks["tkinter"] = "import failed: %s" % repr(exc)[:80]
    _dump(checks)
    return 0


def cmd_simguest(args) -> int:
    from . import simguest
    return simguest.main(args.rest)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agenthub_desktop_workspace",
                                     description="S08 independent desktop workspace")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("detect", help="read-only capability detection").set_defaults(func=cmd_detect)
    sub.add_parser("doctor", help="environment self-check").set_defaults(func=cmd_doctor)

    p_layout = sub.add_parser("layout", help="compute a window layout plan")
    p_layout.add_argument("--target", default="side")
    p_layout.set_defaults(func=cmd_layout)

    sub.add_parser("demo", help="synthetic guest end-to-end demo").set_defaults(func=cmd_demo)

    p_serve = sub.add_parser("serve", help="start the workspace panel")
    p_serve.add_argument("--port", type=int, default=0)
    p_serve.add_argument("--no-window", action="store_true")
    p_serve.add_argument("--browser-entry", action="store_true",
                         help="只打开 BROWSER_ONLY 入口，不尝试桌面")
    p_serve.add_argument("--connect-simulated", action="store_true")
    p_serve.add_argument("--layout-target", default="side")
    p_serve.set_defaults(func=cmd_serve)

    p_acc = sub.add_parser("acceptance", help="run acceptance and write evidence")
    p_acc.add_argument("--no-window", action="store_true")
    p_acc.add_argument("--panel-port", type=int, default=0)
    p_acc.set_defaults(func=cmd_acceptance)

    p_sim = sub.add_parser("simguest", help="open the isolated simulated window")
    p_sim.add_argument("rest", nargs=argparse.REMAINDER)
    p_sim.set_defaults(func=cmd_simguest)

    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
