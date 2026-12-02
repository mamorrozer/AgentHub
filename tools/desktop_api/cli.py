# -*- coding: utf-8 -*-
"""D04 command line: run one harmless probe end-to-end, or check a live window."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import probe_runner, target
from .session import DesktopSession


def _print(document):
    print(json.dumps(document, ensure_ascii=False, indent=2))


def run(args):
    token = args.token or ("D04" + secrets.token_hex(3).upper())
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    document = {"schema": "agenthub.desktop-api.run/1", "token": token,
                "out": str(out), "at": datetime.now(timezone.utc).isoformat(),
                "steps": [], "ok": False, "error": None}
    handle = None
    session = DesktopSession(token, out, out / "desktop.lock",
                            owner="d04-cli", audit_file=out / "audit.jsonl")
    try:
        handle = probe_runner.start(token, out, seconds=args.seconds,
                                    executable=args.pwsh)
        document["steps"].append({"step": "start", "pid": handle["identity"]["pid"],
                                  "hwnd": handle["identity"]["hwnd"]})
        session.open()
        document["steps"].append({"step": "open", "identity": session.identity})
        document["steps"].append({"step": "screenshot_before",
                                  "info": session.screenshot("window_before.bmp")})
        document["steps"].append({"step": "type", "result": session.type_text(args.text)})
        result = session.press_confirm()
        document["steps"].append({"step": "confirm", "result": result})
        document["steps"].append({"step": "screenshot_after",
                                  "info": session.screenshot("window_after.bmp")})
        state = session.wait_state()
        document["checks"] = {
            "typed_matches": (state or {}).get("typed") == args.text,
            "confirmed": int((state or {}).get("presses") or 0) >= 1,
            "result_file_present": (out / "result.json").is_file(),
            "button_presses": int(result.get("presses") or 0),
        }
        document["ok"] = all([document["checks"]["typed_matches"],
                              document["checks"]["confirmed"],
                              document["checks"]["result_file_present"]])
    except target.TargetError as exc:
        document["error"] = {"code": exc.code, "detail": exc.detail}
    except Exception as exc:  # noqa: BLE001 - captured as evidence
        document["error"] = {"code": "UNEXPECTED", "detail": repr(exc)}
    finally:
        try:
            session.close()
        finally:
            if handle:
                probe_runner.stop(handle)
    path = out / "run.json"
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    document["written_to"] = str(path)
    _print(document)
    return 0 if document.get("ok") else 1


def check(args):
    try:
        identity = target.identify(args.token)
    except target.TargetError as exc:
        _print({"ok": False, "error": {"code": exc.code, "detail": exc.detail}})
        return 1
    _print({"ok": True, "identity": identity})
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="desktop_api")
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--token", default=None)
    run_parser.add_argument("--text", default="D04")
    run_parser.add_argument("--seconds", type=int, default=45)
    run_parser.add_argument("--pwsh", default="pwsh")
    check_parser = sub.add_parser("check")
    check_parser.add_argument("--token", required=True)
    args = parser.parse_args(argv)
    return run(args) if args.command == "run" else check(args)


if __name__ == "__main__":
    raise SystemExit(main())
