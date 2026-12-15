"""Start / stop the AgentHub personal panel with a verifiable PID record.

Standard library only. Called by the root-level start.cmd and stop.cmd:

    python scripts/panel_ctl.py start
    python scripts/panel_ctl.py stop

Stop refuses to kill a process unless the recorded PID *and* the process
creation time still match. This prevents an unrelated process that happens
to reuse the PID from being terminated.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE_DIR = os.path.join(HERE, "state")
PID_FILE = os.path.join(STATE_DIR, "panel.pid")
META_FILE = os.path.join(STATE_DIR, "panel.meta.json")
LOG_FILE = os.path.join(STATE_DIR, "panel.log")
CLI_FILE = os.path.join(ROOT, "src", "personal", "cli.py")

HOST = "127.0.0.1"
try:
    PORT = int(os.environ.get("AGENTHUB_PANEL_PORT", "8765"))
except ValueError:
    PORT = 8765
if not 1 <= PORT <= 65535:
    PORT = 8765
CREATE_NEW_PROCESS_GROUP = 0x00000200
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_KERNEL32.OpenProcess.argtypes = (
    wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
)
_KERNEL32.OpenProcess.restype = wintypes.HANDLE
_KERNEL32.GetProcessTimes.argtypes = (
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME),
)
_KERNEL32.GetProcessTimes.restype = wintypes.BOOL
_KERNEL32.CloseHandle.argtypes = (wintypes.HANDLE,)
_KERNEL32.CloseHandle.restype = wintypes.BOOL


def _creation_time(pid: int):
    """Return the Windows FILETIME at which pid was created, or None."""
    handle = _KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        # GetProcessTimes writes to all four output pointers; passing NULL for
        # the unused ones is an access violation on Windows.
        stamps = [wintypes.FILETIME() for _ in range(4)]
        args = [handle] + [ctypes.byref(s) for s in stamps]
        if not _KERNEL32.GetProcessTimes(*args):
            return None
        stamp = stamps[0]
        return (stamp.dwHighDateTime << 32) | stamp.dwLowDateTime
    finally:
        _KERNEL32.CloseHandle(handle)


def _read_pid():
    try:
        with open(PID_FILE, "r", encoding="ascii") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _read_meta():
    try:
        with open(META_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _write_record(pid: int) -> bool:
    """Persist a verified panel PID and its process creation time."""
    stamp = _creation_time(pid)
    if stamp is None:
        return False
    with open(PID_FILE, "w", encoding="ascii") as fh:
        fh.write(str(pid) + "\n")
    with open(META_FILE, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "pid": pid,
                "creation_time": stamp,
                "cli": "src/personal/cli.py",
                "host": HOST,
                "port": PORT,
            },
            fh,
            indent=2,
        )
        fh.write("\n")
    return True


def _port_owner() -> int | None:
    """Return the PID listening on HOST:PORT, using netstat (no extra deps)."""
    try:
        proc = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if not parts[1].endswith(":%d" % PORT):
            continue
        state = parts[3].upper()
        if not (state == "LISTENING" or state.startswith("LISTEN")):
            continue
        try:
            return int(parts[4])
        except ValueError:
            continue
    return None


def _process_command_line(pid: int) -> str:
    """Read a process command line via the built-in PowerShell/CIM provider."""
    command = (
        "(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % pid
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (proc.stdout or "").strip()


def _is_panel_process(pid: int) -> bool:
    """Verify PID is the AgentHub panel, not merely any python.exe on the port."""
    if _creation_time(pid) is None:
        return False
    command = _process_command_line(pid).replace("/", "\\").lower()
    return "personal\\cli.py" in command and " panel" in command


def _is_our_panel(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    stamp = _creation_time(pid)
    if stamp is None:
        return False
    meta = _read_meta()
    return (
        meta.get("pid") == pid
        and meta.get("creation_time") == stamp
        and meta.get("cli") in {"personal/cli.py", "src/personal/cli.py"}
    )


def do_start() -> int:
    os.makedirs(STATE_DIR, exist_ok=True)
    if not os.path.isfile(CLI_FILE):
        print("[ERROR] personal/cli.py not found: %s" % CLI_FILE)
        return 2

    # A stale pid file must never hide an orphan panel that still owns the port.
    owner = _port_owner()
    if owner is not None:
        if _is_panel_process(owner):
            _write_record(owner)
            print("[INFO] Panel already running on port %d, PID=%d" % (PORT, owner))
            print("[INFO] Log: %s" % LOG_FILE)
            return 0
        print(
            "[ERROR] Port %d is already in use by PID=%d, which is not the "
            "AgentHub panel; refusing to start a second instance." % (PORT, owner)
        )
        return 3

    existing = _read_pid()
    if existing is not None and _is_our_panel(existing):
        print("[INFO] Panel already running, PID=%d" % existing)
        print("[INFO] Log: %s" % LOG_FILE)
        return 0

    _remove(PID_FILE)
    _remove(META_FILE)

    command = [
        sys.executable, "-B", "-X", "utf8", CLI_FILE,
        "panel", "--host", HOST, "--port", str(PORT),
    ]
    with open(LOG_FILE, "a", encoding="utf-8") as log:
        log.write("\n===== panel start %s =====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        log.write("cmd: %s\n" % " ".join(command))
        log.flush()
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NEW_PROCESS_GROUP,
        )
        stamp = _creation_time(process.pid)

    _write_record(process.pid)

    for _ in range(20):
        time.sleep(0.1)
        if process.poll() is not None:
            print("[WARN] Panel exited early with code %s." % process.returncode)
            print("[WARN] See log: %s" % LOG_FILE)
            return 1

    print("[OK] Panel started, PID=%d" % process.pid)
    print("[INFO] URL: http://%s:%d" % (HOST, PORT))
    print("[INFO] Log: %s" % LOG_FILE)
    return 0


def do_stop() -> int:
    targets: list[int] = []

    # Prefer the process that actually owns the port, then also clean up a
    # recorded orphan from an earlier failed start.  Both must verify as the
    # AgentHub panel by command line before any taskkill.
    owner = _port_owner()
    if owner is not None and _is_panel_process(owner):
        targets.append(owner)
    recorded = _read_pid()
    if recorded is not None and recorded not in targets and _is_our_panel(recorded):
        targets.append(recorded)

    if not targets:
        print("[WARN] No verified AgentHub panel process found.")
        print("[WARN] No process was terminated.")
        _remove(PID_FILE)
        _remove(META_FILE)
        return 0

    all_stopped = True
    for pid in targets:
        print("[INFO] Stopping panel process tree, PID=%d" % pid)
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode != 0:
            print("[WARN] taskkill returned %d for PID=%d." % (result.returncode, pid))

        still_running = True
        for _ in range(30):
            time.sleep(0.1)
            if _creation_time(pid) is None:
                still_running = False
                break
        if still_running:
            print("[WARN] PID=%d still exists; please inspect manually." % pid)
            all_stopped = False
        else:
            print("[OK] Panel stopped, PID=%d." % pid)

    _remove(PID_FILE)
    _remove(META_FILE)
    return 0 if all_stopped else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentHub personal panel controller")
    parser.add_argument("action", choices=("start", "stop"))
    args = parser.parse_args()
    return do_start() if args.action == "start" else do_stop()


if __name__ == "__main__":
    sys.exit(main())
