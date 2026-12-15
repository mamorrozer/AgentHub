# -*- coding: utf-8 -*-
"""Start/stop the single eight-page L05 console without a browser tab helper.

AD01 (B8/B9) ownership rules, kept intact in C3:

* the port actually used is persisted next to the pid record, so ``stop`` finds
  a console started on a custom port without the caller repeating the variable;
* a listener is only terminated when its *command line* proves it runs
  ``app/server/l05_server.py`` from **this** program root on **this** port;
  a bare PID, a bare port number, or a recorded PID that happens to be alive is
  not ownership;
* a recorded PID must additionally still match its creation time and instance
  token, so a reused PID is refused instead of killed;
* a foreign or unowned listener is reported with a stable code and left alone
  (exit 6), and a kill that does not release the port within the timeout exits 7
  instead of pretending success.

C3 addition: ``stop`` no longer aborts before it can look at anything when
``AGENTHUB_DATA_DIR`` and ``config/data_root.json`` disagree.  It enumerates
every declared data root, reads each instance record, and still kills only
processes whose command line and record prove they belong to this program root.
A conflict makes the *choice* ambiguous, not the *ownership* proof.
"""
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
from agenthub_data_root import (DataRootRefusal, declarations,  # noqa: E402
                                resolve as resolve_data_root)

ENTRY_REL = "src/app/server/l05_server.py"
DEFAULT_PORT = 8765

EXIT_OK = 0
EXIT_UNHEALTHY = 1
EXIT_NO_VENV = 2
EXIT_DIED = 3
EXIT_HEALTH_TIMEOUT = 4
EXIT_PORT_TAKEN = 5
EXIT_FOREIGN_LISTENER = 6
EXIT_STOP_TIMEOUT = 7
EXIT_DATA_ROOT_CONFLICT = 8


def _state(root: Path) -> Path:
    return Path(root) / "l05_ctl"


def _pidfile(root: Path) -> Path:
    return _state(root) / "l05.pid.json"


def _portfile(root: Path) -> Path:
    return _state(root) / "port.txt"


def _logfile(root: Path) -> Path:
    return _state(root) / "l05.log"


try:
    _STATE_ROOT = resolve_data_root("service")
except DataRootRefusal:
    # Import must never abort on a declaration conflict: ``stop`` needs to
    # enumerate the candidates.  The compatibility names below are populated
    # only when a single root is provable (they are what the AD01 contract
    # tests import); the stop path does not depend on them.
    _STATE_ROOT = None
STATE = _state(_STATE_ROOT) if _STATE_ROOT else None
PIDFILE = _pidfile(_STATE_ROOT) if _STATE_ROOT else None
PORTFILE = _portfile(_STATE_ROOT) if _STATE_ROOT else None
LOGFILE = _logfile(_STATE_ROOT) if _STATE_ROOT else None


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
    raw = "%s|%s|%s|%s" % (record.get("pid"), record.get("port"),
                           record.get("process_created_filetime"),
                           record.get("data_root"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _norm(text: str) -> str:
    return str(text or "").replace("/", "\\").lower()


def cmdline_is_ours(command: str, port: int, root: "Path | str" = ROOT) -> bool:
    """Pure ownership predicate on a command line.

    Both facts must be present: this program root's ``l05_server.py`` and the
    requested port.  Anything else is another process, however convenient its
    PID or port would be to reuse.
    """
    line = _norm(command)
    if not line:
        return False
    if _norm(str(root).rstrip("\\")) not in line:
        return False
    if _norm(ENTRY_REL) not in line and "l05_server.py" not in line:
        return False
    return ("--port %d" % port) in line or ("--port=%d" % port) in line


def _record_matches_process(record: dict, port: int, root: Path) -> tuple[bool, str]:
    """Prove that the recorded PID is the exact console instance we started."""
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
        if os.path.normcase(str(Path(root).resolve())) != os.path.normcase(str(Path(data_root).resolve())):
            return False, "DATA_ROOT_MISMATCH"
    actual = _creation_filetime(pid)
    if not actual:
        return False, "CREATION_TIME_UNAVAILABLE"
    if abs(int(actual) - int(record["process_created_filetime"])) > 20000000:
        return False, "CREATION_TIME_MISMATCH"
    if not cmdline_is_ours(_cmdline(pid), port):
        return False, "NOT_OUR_CMDLINE"
    if _owner_token(record) != record.get("instance_id"):
        return False, "INSTANCE_TOKEN_MISMATCH"
    return True, "VERIFIED"


def _read_pid(root: Path) -> dict:
    try:
        return json.loads(_pidfile(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _read_port_file(root: Path) -> int:
    try:
        return int(_portfile(root).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def _write_port_file(root: Path, port: int) -> None:
    try:
        _state(root).mkdir(parents=True, exist_ok=True)
        _portfile(root).write_text("%d\n" % int(port), encoding="utf-8")
    except OSError:
        pass


def resolve_port(explicit: "int | None", record: dict,
                 root: "Path | None" = None) -> tuple[int, str]:
    """Precedence: explicit/env -> persisted port file -> recorded port -> default."""
    root = Path(root) if root else (_STATE_ROOT if _STATE_ROOT else ROOT)
    if explicit:
        return int(explicit), "argument"
    port = _read_port_file(root)
    if port:
        return port, "port.txt"
    port = int(record.get("port") or 0)
    if port:
        return port, "pid-record"
    return DEFAULT_PORT, "default"


def _listening_pids(port: int) -> set[int]:
    if os.name != "nt":
        return set()
    try:
        # netstat uses the Windows console code page. Parse its ASCII protocol
        # fields as bytes so Python UTF-8 mode cannot turn a decode error into
        # an empty listener set (and an unsafe "port is free" result).
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             timeout=8).stdout or b""
    except Exception:  # noqa: BLE001
        return set()
    if isinstance(out, str):
        out = out.encode("ascii", errors="replace")
    found = set()
    port_bytes = str(port).encode("ascii")
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or b"LISTENING" not in parts:
            continue
        if parts[1].rsplit(b":", 1)[-1] == port_bytes:
            try:
                found.add(int(parts[-1]))
            except ValueError:
                pass
    return found


def _wait_port_free(port: int, timeout: float) -> bool:
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        if not _listening_pids(port):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def _record_for(pid: int, port: int, listeners: "list[int]", root: Path) -> dict:
    record = {"pid": pid, "port": port, "started_at": time.time(),
              "process_created_filetime": _creation_filetime(pid),
              "listener_pids": list(listeners),
              "data_root": str(root),
              "owner": "l05-console", "owner_task_id": "l05-console",
              "instance_id": ""}
    record["instance_id"] = _owner_token(record)
    return record


def cmd_start(args) -> int:
    root = resolve_data_root("service")
    state = _state(root)
    state.mkdir(parents=True, exist_ok=True)
    current = _read_pid(root)
    listeners = sorted(_listening_pids(args.port))
    owned = [pid for pid in listeners if cmdline_is_ours(_cmdline(pid), args.port)]

    if listeners and not owned:
        print("[ERROR] 端口 %d 已被其它进程监听（%s）；不会终止非本实例的进程。"
              % (args.port, ",".join(str(p) for p in listeners)), file=sys.stderr)
        print("[HINT] 换端口：set AGENTHUB_PANEL_PORT=8781 ^& start.cmd", file=sys.stderr)
        return EXIT_PORT_TAKEN

    if owned:
        if not _health(args.port):
            print("[ERROR] 端口 %d 的监听属于本程序根但不健康；先 stop.cmd 再启动。"
                  % args.port, file=sys.stderr)
            return EXIT_PORT_TAKEN
        record = _record_for(owned[0], args.port, owned, root)
        _pidfile(root).write_text(json.dumps(record, indent=2), encoding="utf-8")
        _write_port_file(root, args.port)
        print("[OK] L05 already running: http://127.0.0.1:%d (instance %s, listeners %s)"
              % (args.port, record["instance_id"], ",".join(str(p) for p in owned)))
        if not args.no_open:
            os.startfile("http://127.0.0.1:%d" % args.port)
        return EXIT_OK

    if current.get("pid") and _pid_alive(int(current["pid"])):
        rec_port = int(current.get("port") or 0)
        ok, reason = _record_matches_process(current, rec_port, root)
        if not ok:
            print("[ERROR] 本树登记了一个无法证实的实例（%s）；不覆盖、不终止。"
                  "先运行 stop.cmd 或换端口。" % reason, file=sys.stderr)
        else:
            print("[ERROR] 本树已有实例在端口 %d 运行；同一棵树不允许两个数据根实例。"
                  % rec_port, file=sys.stderr)
        return EXIT_PORT_TAKEN

    py = ROOT / ".venv" / "Scripts" / "python.exe"
    if not py.is_file():
        print("[ERROR] .venv missing; run install.cmd first.", file=sys.stderr)
        return EXIT_NO_VENV
    entry = ROOT / "src" / "app" / "server" / "l05_server.py"
    log = _logfile(root).open("a", encoding="utf-8")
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
            print("[ERROR] L05 exited during startup. See %s" % _logfile(root), file=sys.stderr)
            return EXIT_DIED
        if _health(args.port):
            listeners = sorted(_listening_pids(args.port))
            owned = [p for p in listeners if cmdline_is_ours(_cmdline(p), args.port)]
            if not owned:
                print("[ERROR] 端口 %d 已响应但监听 PID 无法证实属于本程序根：%s"
                      % (args.port, listeners), file=sys.stderr)
                return EXIT_PORT_TAKEN
            record = _record_for(proc.pid, args.port, owned, root)
            _pidfile(root).write_text(json.dumps(record, indent=2), encoding="utf-8")
            _write_port_file(root, args.port)
            print("[OK] L05: http://127.0.0.1:%d (instance %s, listeners %s)"
                  % (args.port, record["instance_id"],
                     ",".join(str(p) for p in owned)))
            if not args.no_open:
                os.startfile("http://127.0.0.1:%d" % args.port)
            return EXIT_OK
        time.sleep(0.5)
    print("[ERROR] L05 health check timed out. See %s" % _logfile(root), file=sys.stderr)
    return EXIT_HEALTH_TIMEOUT


def _candidate_roots() -> tuple[list[Path], str]:
    """Every data root the machine declares, without letting a conflict abort stop."""
    try:
        return [resolve_data_root("service")], ""
    except DataRootRefusal as exc:
        if exc.code not in ("DATA_ROOT_PATH_CONFLICT", "DATA_ROOT_CONFIG_RELATIVE",
                            "DATA_ROOT_ALIAS_RELATIVE", "DATA_ROOT_ENTRY_CONFLICT"):
            raise
        decl = declarations()
        values = [decl.get("env_root"), decl.get("config_root")]
        values.extend((decl.get("aliases") or {}).values())
        roots: list[Path] = []
        seen = set()
        for value in values:
            if not str(value or "").strip():
                continue
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                continue
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            roots.append(Path(os.path.normpath(str(path))))
        return roots, exc.code


def cmd_stop(args) -> int:
    roots, conflict = _candidate_roots()
    skipped: dict[int, str] = {}
    verified: dict[int, tuple[Path, int]] = {}
    inspected: dict[Path, list[int]] = {}
    ports_seen: set[int] = set()

    for root in roots:
        record = _read_pid(root)
        port, port_source = resolve_port(args.port, record, root)
        inspected[root] = [port]
        ports_seen.add(port)
        listening = set(_listening_pids(port))
        for pid in sorted(listening):
            if cmdline_is_ours(_cmdline(pid), port):
                verified[pid] = (root, port)
            else:
                skipped[pid] = "FOREIGN_OR_UNOWNED_LISTENER"
        recorded = int(record.get("pid") or 0)
        if recorded and _pid_alive(recorded) and recorded not in verified:
            ok, reason = _record_matches_process(record, port, root)
            if ok:
                verified[recorded] = (root, port)
            else:
                skipped[recorded] = reason

    # An explicit --port can still be proven by command line even when no
    # record was readable (e.g. both declarations point at unreadable roots).
    if args.port and not roots:
        ports_seen.add(int(args.port))
        for pid in sorted(_listening_pids(int(args.port))):
            if cmdline_is_ours(_cmdline(pid), int(args.port)):
                verified[pid] = (ROOT, int(args.port))
            else:
                skipped[pid] = "FOREIGN_OR_UNOWNED_LISTENER"

    skipped_text = ("; skipped %s" % json.dumps(skipped, sort_keys=True)) if skipped else ""
    if not verified:
        if not ports_seen:
            print("[ERROR] 未找到可归属本程序根的实例记录；不终止任何进程。", file=sys.stderr)
            return EXIT_FOREIGN_LISTENER
        for root in roots:
            port = inspected.get(root, [0])[0]
            record = _read_pid(root)
            recorded = int(record.get("pid") or 0)
            recorded_port = int(record.get("port") or 0)
            if recorded and _pid_alive(recorded):
                print("[OK] no L05 instance listening on port %d; recorded instance %s "
                      "is alive on port %s, record kept" % (port, recorded, recorded_port))
                continue
            if recorded_port == port:
                for path in (_pidfile(root), _portfile(root)):
                    try:
                        path.unlink()
                    except OSError:
                        pass
                print("[OK] no L05 instance listening on port %d; nothing killed" % port)
        if any(_listening_pids(p) for p in ports_seen):
            print("[ERROR] 端口被非本实例监听，未终止任何进程%s" % skipped_text, file=sys.stderr)
            print("[HINT] 该端口的进程命令行不属于本程序根；请自行确认其归属后再处理。",
                  file=sys.stderr)
            return EXIT_FOREIGN_LISTENER
        return EXIT_OK

    killed = []
    for target in sorted(verified):
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(target), "/T", "/F"],
                           capture_output=True, text=True)
        else:
            try:
                os.kill(target, 15)
            except OSError:
                pass
        killed.append(target)

    verified_ports = sorted({port for _pid, (_root, port) in verified.items()})
    failed_ports = [port for port in verified_ports
                    if not _wait_port_free(port, args.timeout)]
    if failed_ports:
        print("[ERROR] 已发送终止但端口 %s 在 %ss 内仍未释放%s"
              % (",".join(str(p) for p in failed_ports), args.timeout, skipped_text),
              file=sys.stderr)
        return EXIT_STOP_TIMEOUT

    # Only the records whose instance was proven and stopped are cleared.
    for root in {root for _pid, (root, _port) in verified.items()}:
        if int(_read_pid(root).get("pid") or 0) in verified:
            for path in (_pidfile(root), _portfile(root)):
                try:
                    path.unlink()
                except OSError:
                    pass
    note = ""
    if conflict:
        note = "（数据根声明冲突 %s；仅按命令行+记录证明停止本程序根实例）" % conflict
    print("[OK] L05 stopped on port %s (pids %s)%s%s"
          % (",".join(str(p) for p in verified_ports), ",".join(str(p) for p in killed),
             note, skipped_text))
    return EXIT_OK


def cmd_status(args) -> int:
    roots, conflict = _candidate_roots()
    rows = []
    for root in roots:
        record = _read_pid(root)
        port, port_source = resolve_port(args.port, record, root)
        listeners = sorted(_listening_pids(port))
        owned = [p for p in listeners if cmdline_is_ours(_cmdline(p), port)]
        rows.append({"data_root": str(root), "pid": record.get("pid"), "port": port,
                     "port_source": port_source, "listener_pids": listeners,
                     "owned_listener_pids": owned, "health": _health(port),
                     "log": str(_logfile(root))})
    print(json.dumps({"schema": "agenthub.l05.status/1", "conflict": conflict,
                      "instances": rows}, ensure_ascii=False, indent=2))
    return EXIT_OK if any(row["health"] for row in rows) else EXIT_UNHEALTHY


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="l05_ctl")
    parser.add_argument("--port", type=int, default=None,
                        help="explicit port; otherwise env -> port.txt -> record -> 8765")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("start")
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_start)
    s = sub.add_parser("stop")
    s.add_argument("--timeout", type=float, default=15.0,
                   help="seconds to wait for the port to be released")
    s.set_defaults(func=cmd_stop)
    sub.add_parser("status").set_defaults(func=cmd_status)
    args = parser.parse_args(argv)
    if args.port is None:
        args.port = int(os.environ.get("AGENTHUB_PANEL_PORT", "") or 0) or None
    if getattr(args, "command", "") == "start" and not args.port:
        args.port = DEFAULT_PORT
    try:
        return args.func(args)
    except DataRootRefusal as exc:
        print("[REFUSED] %s: %s" % (exc.code, exc.message), file=sys.stderr)
        return EXIT_DATA_ROOT_CONFLICT


if __name__ == "__main__":
    raise SystemExit(main())
