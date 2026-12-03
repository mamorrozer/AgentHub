# -*- coding: utf-8 -*-
"""Start/stop the single eight-page L05 console without a browser tab helper."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from agenthub_data_root import resolve as resolve_data_root  # noqa: E402
# v0.4.0: console pid/log are runtime data, never part of the program tree.
STATE = resolve_data_root("service") / "l05_ctl"
DATA_ROOT = STATE.parent
PIDFILE = STATE / "l05.pid.json"
LOGFILE = STATE / "l05.log"


def _health(port: int) -> dict | None:
    """The root page returns 200 and sets the UI cookie; API needs that cookie."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=1.5) as resp:
            if resp.status == 200 and b"AgentHub" in resp.read():
                return {"ok": True}
    except Exception:  # noqa: BLE001
        return None
    return None


def _pid_alive(pid: int) -> bool:
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid,
                                  "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=8)
            return ('"%d"' % pid) in (out.stdout or "")
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


def _cmdline(pid: int) -> str:
    """Exact command line, used only to prove a PID is really our console."""
    if os.name != "nt":
        return ""
    try:
        query = '(Get-CimInstance Win32_Process -Filter "ProcessId=%d").CommandLine' % pid
        out = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                             capture_output=True, text=True, timeout=15)
        return (out.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _creation_filetime(pid: int) -> int:
    """Windows process creation time (FILETIME), the PID-reuse discriminator."""
    if os.name != "nt":
        return 0
    try:
        query = ('$p=Get-CimInstance Win32_Process -Filter "ProcessId=%d"; '
                 'if($p){$p.CreationDate.ToFileTimeUtc()}') % pid
        out = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                             capture_output=True, text=True, timeout=15)
        return int((out.stdout or "").strip() or 0)
    except Exception:  # noqa: BLE001
        return 0


def _owner_token(record: dict) -> str:
    """Instance identity: pid + creation time + port + data root, never a bare PID."""
    raw = "%s|%s|%s|%s" % (record.get("pid"), record.get("port"),
                           record.get("process_created_filetime"),
                           record.get("data_root"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _record_matches_process(record: dict, port: int) -> tuple[bool, str]:
    """Prove that the recorded PID is the exact console instance we started.

    A PID alone is not ownership: the same number can be reused, and a
    different l05_server on the same port is a different instance.  The record
    must carry owner task, creation time and an instance token, and all of them
    must still match the live process.
    """
    pid = int(record.get("pid") or 0)
    if not pid:
        return False, "NO_RECORDED_PID"
    if int(record.get("port") or 0) != port:
        return False, "PORT_MISMATCH"
    if record.get("owner") != "l05-console" or not record.get("owner_task_id"):
        return False, "NO_TASK_OWNERSHIP"
    if not record.get("instance_id") or not record.get("process_created_filetime"):
        return False, "LEGACY_RECORD_UNVERIFIABLE"
    data_root = str(record.get("data_root") or "")
    if data_root:
        if os.path.normcase(str(DATA_ROOT.resolve())) != os.path.normcase(str(Path(data_root).resolve())):
            return False, "DATA_ROOT_MISMATCH"
    actual = _creation_filetime(pid)
    if not actual:
        return False, "CREATION_TIME_UNAVAILABLE"
    # 20,000,000 FILETIME ticks = 2 s; CIM rounds to the second on some hosts.
    if abs(int(actual) - int(record["process_created_filetime"])) > 20000000:
        return False, "CREATION_TIME_MISMATCH"
    command = _cmdline(pid)
    if "l05_server.py" not in command:
        return False, "NOT_L05_CMDLINE"
    if not (("--port %d" % port in command) or ("--port=%d" % port in command)):
        return False, "PORT_CMDLINE_MISMATCH"
    if _owner_token(record) != record.get("instance_id"):
        return False, "INSTANCE_TOKEN_MISMATCH"
    return True, "VERIFIED"


def _read_pid() -> dict:
    try:
        return json.loads(PIDFILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _listening_pids(port: int) -> set[int]:
    """PIDs actually bound to the console port (venv shims can orphan a child)."""
    if os.name != "nt":
        return set()
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, timeout=8).stdout or ""
    except Exception:  # noqa: BLE001
        return set()
    found = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or "LISTENING" not in parts:
            continue
        if parts[1].rsplit(":", 1)[-1] == str(port):
            try:
                found.add(int(parts[-1]))
            except ValueError:
                pass
    return found


def cmd_start(args) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    current = _read_pid()
    if current.get("pid") and _pid_alive(int(current["pid"])) and _health(args.port):
        print("[OK] L05 already running: http://127.0.0.1:%d" % args.port)
        if not args.no_open:
            os.startfile("http://127.0.0.1:%d" % args.port)
        return 0
    if _health(args.port) and not current.get("pid"):
        print("[ERROR] 端口 %d 被未登记的进程占用；先运行 stop 或换端口。" % args.port,
              file=sys.stderr)
        return 5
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
            created = _creation_filetime(proc.pid)
            record = {"pid": proc.pid, "port": args.port, "started_at": time.time(),
                      "process_created_filetime": created,
                      "data_root": str(DATA_ROOT),
                      "owner": "l05-console", "owner_task_id": "l05-console",
                      "instance_id": ""}
            record["instance_id"] = _owner_token(record)
            PIDFILE.write_text(json.dumps(record, indent=2), encoding="utf-8")
            print("[OK] L05: http://127.0.0.1:%d (instance %s)"
                  % (args.port, record["instance_id"]))
            if not args.no_open:
                os.startfile("http://127.0.0.1:%d" % args.port)
            return 0
        time.sleep(0.5)
    print("[ERROR] L05 health check timed out. See %s" % LOGFILE, file=sys.stderr)
    return 4


def cmd_stop(args) -> int:
    current = _read_pid()
    recorded = int(current.get("pid") or 0)
    listening = set(_listening_pids(args.port))
    verified = []
    skipped = {}

    # Only the recorded instance may be stopped, and only after creation time,
    # command line, data root and ownership token all agree.  A listener that
    # is not the recorded instance is reported, never killed: the port belongs
    # to whoever owns it, not to this command.
    if recorded:
        if _pid_alive(recorded):
            ok, reason = _record_matches_process(current, args.port)
            if ok:
                verified.append(recorded)
            else:
                skipped[recorded] = reason
        else:
            skipped[recorded] = "PROCESS_NOT_ALIVE"
    for pid in sorted(listening):
        if pid not in verified:
            skipped.setdefault(pid, "UNOWNED_LISTENER")

    skipped_text = ("; skipped %s" % json.dumps(skipped, sort_keys=True)) if skipped else ""
    if not verified:
        try:
            PIDFILE.unlink()
        except OSError:
            pass
        print("[OK] no verified L05 instance on port %d; nothing killed%s"
              % (args.port, skipped_text))
        return 0
    for target in verified:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(target), "/T", "/F"],
                           capture_output=True, text=True)
        else:
            try:
                os.kill(target, 15)
            except OSError:
                pass
    try:
        PIDFILE.unlink()
    except OSError:
        pass
    print("[OK] L05 stopped (pids %s)%s"
          % (",".join(str(p) for p in verified), skipped_text))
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
