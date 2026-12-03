# -*- coding: utf-8 -*-
"""Start/stop the single eight-page L05 console without a browser tab helper."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "scripts" / "state"
PIDFILE = STATE / "l05.pid.json"
LOGFILE = STATE / "l05.log"


def _health(port: int) -> dict | None:
    """The root page returns 200 and sets the UI cookie; API needs that cookie."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=1.5) as resp:
            if resp.status == 200 and b"L05" in resp.read():
                return {"ok": True}
    except Exception:  # noqa: BLE001
        return None
    return None


def _pid_alive(pid: int) -> bool:
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid],
                                 capture_output=True, text=True, timeout=8)
            return str(pid) in (out.stdout or "")
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


def _read_pid() -> dict:
    try:
        return json.loads(PIDFILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cmd_start(args) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    current = _read_pid()
    if current.get("pid") and _pid_alive(int(current["pid"])) and _health(args.port):
        print("[OK] L05 already running: http://127.0.0.1:%d" % args.port)
        if not args.no_open:
            os.startfile("http://127.0.0.1:%d" % args.port)
        return 0
    py = ROOT / ".venv" / "Scripts" / "python.exe"
    if not py.is_file():
        print("[ERROR] .venv missing; run install.cmd first.", file=sys.stderr)
        return 2
    entry = ROOT / "app" / "server" / "l05_server.py"
    log = LOGFILE.open("a", encoding="utf-8")
    log.write("\n=== start %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    log.flush()
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    proc = subprocess.Popen(
        [str(py), "-B", "-X", "utf8", str(entry), "--port", str(args.port)],
        cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    deadline = time.time() + 20
    while time.time() < deadline:
        if proc.poll() is not None:
            print("[ERROR] L05 exited during startup. See %s" % LOGFILE, file=sys.stderr)
            return 3
        if _health(args.port):
            PIDFILE.write_text(json.dumps({"pid": proc.pid, "port": args.port,
                                           "started_at": time.time()}, indent=2),
                               encoding="utf-8")
            print("[OK] L05: http://127.0.0.1:%d" % args.port)
            if not args.no_open:
                os.startfile("http://127.0.0.1:%d" % args.port)
            return 0
        time.sleep(0.5)
    print("[ERROR] L05 health check timed out. See %s" % LOGFILE, file=sys.stderr)
    return 4


def cmd_stop(_args) -> int:
    current = _read_pid()
    pid = int(current.get("pid") or 0)
    if not pid:
        print("[OK] no recorded L05 process")
        return 0
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    try:
        PIDFILE.unlink()
    except OSError:
        pass
    print("[OK] L05 stopped (pid %d)" % pid)
    return 0


def cmd_status(args) -> int:
    current = _read_pid()
    health = _health(args.port)
    print(json.dumps({"pid": current.get("pid"), "port": args.port,
                      "health": health, "log": str(LOGFILE)}, ensure_ascii=False,
                     indent=2))
    return 0 if health else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="l05_ctl")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("AGENTHUB_PANEL_PORT", "8765")))
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("start")
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_start)
    sub.add_parser("stop").set_defaults(func=cmd_stop)
    sub.add_parser("status").set_defaults(func=cmd_status)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
