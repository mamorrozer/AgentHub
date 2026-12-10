"""JSON-line Host Broker service (out-of-process operation, TEST_ONLY).

Commands: verify, authorize, launch, monitor, reattach, recover, status,
shutdown.  ``launch`` consumes + spawns but does not wait; ``monitor`` waits for
the recorded process.  No command other than ``launch`` can spawn.
"""
from __future__ import annotations

import argparse
import json
import sys

from .client import LocalHostClient
from .crypto import load_public_key_file, load_signing_key_file
from .host import HostBroker
from .isolation import IsolationPolicy
from .store import BrokerStore


def _mark_stdio_non_inheritable() -> None:
    """Keep the worker from inheriting the Host service's IPC pipe handles."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        import msvcrt
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetHandleInformation.argtypes = [ctypes.c_void_p,
                                                  ctypes.c_uint32,
                                                  ctypes.c_uint32]
        kernel32.SetHandleInformation.restype = ctypes.c_int
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            try:
                fd = stream.fileno()
                handle = msvcrt.get_osfhandle(fd)
                kernel32.SetHandleInformation(ctypes.c_void_p(handle), 0x1, 0)
            except Exception:
                continue
    except Exception:
        return


def _backend(args):
    if args.backend == "windows-job":
        from .backends.windows_job import WindowsJobBackend
        return WindowsJobBackend(job_kill_on_close=args.job_kill_on_close)
    if args.backend == "windows-restricted-token":
        from .backends.windows_restricted import WindowsRestrictedTokenBackend
        return WindowsRestrictedTokenBackend(job_kill_on_close=args.job_kill_on_close)
    if args.backend == "windows-dedicated-account":
        from .backends.windows_account import WindowsDedicatedAccountBackend
        if not args.account:
            raise SystemExit("--account is required for windows-dedicated-account")
        return WindowsDedicatedAccountBackend(account=args.account,
                                              job_kill_on_close=args.job_kill_on_close)
    if args.backend == "posix-process-group":
        from .backends.posix import PosixProcessBackend
        return PosixProcessBackend()
    if args.backend == "linux-uid-cgroup":
        from .backends.posix import LinuxUidCgroupBackend
        if args.uid is None or args.gid is None:
            raise SystemExit("--uid and --gid are required for linux-uid-cgroup")
        return LinuxUidCgroupBackend(uid=args.uid, gid=args.gid)
    if args.backend == "linux-systemd-scope":
        from .backends.posix import LinuxSystemdScopeBackend
        return LinuxSystemdScopeBackend()
    raise SystemExit(f"unknown backend {args.backend!r}")


def main(argv=None) -> int:
    _mark_stdio_non_inheritable()
    parser = argparse.ArgumentParser(description="AH trusted worker Host Broker v1")
    parser.add_argument("--db", required=True)
    parser.add_argument("--host-key")
    parser.add_argument("--authority-key")
    parser.add_argument("--trust-manifest", help="Path to LOCAL_TRUSTED_OWNER host_trust.json")
    parser.add_argument("--host-instance", required=True)
    parser.add_argument("--consumer", required=True)
    parser.add_argument("--backend", required=True, choices=[
        "windows-job", "windows-restricted-token", "windows-dedicated-account",
        "posix-process-group", "linux-uid-cgroup", "linux-systemd-scope"])
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--journal")
    parser.add_argument("--account")
    parser.add_argument("--uid", type=int)
    parser.add_argument("--gid", type=int)
    parser.add_argument("--no-job-kill-on-close", dest="job_kill_on_close",
                        action="store_false", default=True)
    parser.add_argument("--crash-after", choices=["consume", "launch_fact"])
    parser.add_argument("--fail-record-launch-fact", action="store_true")
    parser.add_argument("--fail-record-outcome-fact", action="store_true")
    parser.add_argument("--fail-journal", action="store_true")
    args = parser.parse_args(argv)

    store = BrokerStore(args.db)
    store.initialize()
    if args.trust_manifest:
        from pathlib import Path
        from agenthub_workers.host_trust import load_trust_keys, verify_host_trust
        manifest_path = Path(args.trust_manifest).resolve()
        data_root = manifest_path.parent.parent
        trust = verify_host_trust(data_root)
        if not trust.get("ok"):
            raise SystemExit(f"HOST_TRUST_REFUSED ({trust.get('code')}): {trust.get('detail')}")
        host_key, _auth_key = load_trust_keys(trust)
        authority_public = _auth_key.public_key
    else:
        if not args.host_key or not args.authority_key:
            raise SystemExit("--host-key and --authority-key (or --trust-manifest) are required")
        host_key = load_signing_key_file(args.host_key)
        authority_public = load_public_key_file(args.authority_key)
    backend = _backend(args)
    fault_plan = {}
    if args.crash_after:
        fault_plan["crash_after"] = args.crash_after
    if args.fail_record_launch_fact:
        fault_plan["fail_record_launch_fact"] = True
    if args.fail_record_outcome_fact:
        fault_plan["fail_record_outcome_fact"] = True
    if args.fail_journal:
        fault_plan["fail_journal"] = True
    host = HostBroker(
        store, host_key=host_key, authority_public=authority_public,
        host_instance_id=args.host_instance, consumer_id=args.consumer,
        backend=backend, journal_path=args.journal, work_root=args.work_root,
        account=args.account, job_kill_on_close=args.job_kill_on_close,
        fault_plan=fault_plan, policy=IsolationPolicy())
    client = LocalHostClient(host)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError as exc:
            print(json.dumps({"v": 1, "ok": False, "code": "BAD_JSON",
                              "detail": str(exc)}), flush=True)
            continue
        op = request.get("op")
        params = request.get("params") or {}
        try:
            if op == "verify":
                result = host.verify(params["grant"], params["request"])
                response = {"v": 1, "ok": True, "result": {"grant": result}}
            elif op == "authorize":
                response = {"v": 1, "ok": True,
                            "result": client.authorize(params["grant"], params["request"])}
            elif op == "launch":
                response = {"v": 1, "ok": True,
                            "result": client.launch(params["grant"], params["request"])}
            elif op == "monitor":
                response = {"v": 1, "ok": True,
                            "result": client.monitor(params["launch_id"])}
            elif op == "reattach":
                response = {"v": 1, "ok": True,
                            "result": client.reattach(params["launch_id"])}
            elif op == "recover":
                response = {"v": 1, "ok": True, "result": client.recover()}
            elif op == "status":
                response = {"v": 1, "ok": True,
                            "result": client.status(params["launch_id"])}
            elif op == "cancel":
                launch_id = params.get("launch_id")
                control = host._controls.get(launch_id)
                if control is None:
                    response = {"v": 1, "ok": True, "result": {
                        "status": "UNKNOWN", "state": "UNKNOWN",
                        "launch_id": launch_id,
                        "reason_code": "LAUNCH_CONTROL_UNAVAILABLE",
                    }}
                else:
                    control.terminate_tree("AGENTHUB_CANCELLED")
                    active, empty, source = control.tree_state()
                    host._controls.pop(launch_id, None)
                    response = {"v": 1, "ok": True, "result": {
                        "status": "CANCELLED", "state": "CANCELLED",
                        "launch_id": launch_id, "started": True,
                        "tree_empty": empty,
                        "tree_active_processes": active,
                        "tree_source": source,
                        "detail": "backend process tree terminated on operator request",
                    }}
            elif op == "config":
                response = {"v": 1, "ok": True, "result": {
                    "job_kill_on_close": host.job_kill_on_close,
                    "backend_id": host.backend.backend_id,
                    "work_root": host.work_root}}
            elif op == "shutdown":
                response = {"v": 1, "ok": True, "result": {"stopped": True}}
                print(json.dumps(response, sort_keys=True), flush=True)
                break
            else:
                response = {"v": 1, "ok": False, "code": "UNKNOWN_OP",
                            "detail": op}
        except Exception as exc:
            response = {"v": 1, "ok": False,
                        "code": getattr(exc, "code", type(exc).__name__),
                        "detail": getattr(exc, "detail", str(exc))}
        print(json.dumps(response, sort_keys=True, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
