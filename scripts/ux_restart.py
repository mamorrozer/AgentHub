# -*- coding: utf-8 -*-
"""Deferred lifecycle helper.

The Panel cannot restart or stop itself inside the request handler: the
response has to leave first, and the process must survive the ``taskkill`` that
stops the console.  ``agenthub_ux.lifecycle.schedule`` launches this script
through ``cmd /c start /b`` so its parent is the transient cmd, not the server.

Actions: ``restart`` (stop → wait for the port → start → open the start page),
``stop`` (stop only).
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_ux import lifecycle  # noqa: E402


def _log(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


def _kill(pid: int) -> bool:
    """Stop the console by PID only, so this helper stays alive."""
    if not pid:
        return False
    try:
        if os.name == "nt":
            out = subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                 capture_output=True, text=True, timeout=20,
                                 encoding="utf-8", errors="replace")
            return out.returncode == 0
        os.kill(pid, signal.SIGTERM)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub 后台启停助手")
    parser.add_argument("--action", choices=["restart", "stop"], required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--pid", type=int, default=0)
    parser.add_argument("--delay", type=float, default=1.4)
    args = parser.parse_args(argv)
    log = ROOT / "scripts" / "state" / ("ux-%s.log" % args.action)
    _log(log, "helper start action=%s port=%s pid=%s" % (args.action, args.port or "-",
                                                         args.pid or "-"))
    time.sleep(max(0.4, args.delay))
    try:
        pid = args.pid or int(lifecycle.read_pid().get("pid") or 0)
        killed = _kill(pid)
        _log(log, "kill pid=%s ok=%s" % (pid, killed))
        port = args.port or lifecycle.paths.panel_port()
        deadline = time.time() + 20
        while time.time() < deadline and lifecycle._health(port):
            time.sleep(0.4)
        if args.action == "stop":
            _log(log, "stop finished; port healthy=%s" % lifecycle._health(port))
            return 0
        started = lifecycle.start(open_browser=True, port=args.port or None)
        _log(log, "start ok=%s %s" % (started.get("ok"),
                                      started.get("message") or started.get("error")))
        return 0 if started.get("ok") else 1
    except Exception as exc:  # noqa: BLE001 - the log is the only channel left
        _log(log, "failed %s: %s" % (type(exc).__name__, exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
