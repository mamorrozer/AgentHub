"""D04 live transcript: real local processes through the Host Broker port.

Run from the repository root with CPython 3.12 on Windows:

    python -B audit/r17_d04/repro_live.py

It prints each CLI step and the observed state, then a PASS/FAIL summary.  It
uses only an isolated temporary root, fixed local child programs, and no
provider or service.  Nothing here is model acceptance or OS isolation.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
CLI = [sys._base_executable, "-I", "-B", str(ROOT / "engine" / "execution_supervisor.py")]
CHECKS = []


def check(name, condition, detail=""):
    CHECKS.append((name, bool(condition), detail))
    print(("  PASS " if condition else "  FAIL ") + name + ((" :: " + str(detail)) if detail else ""))


def cli(*args, env=None, timeout=30):
    out = subprocess.run(CLI + list(args), env=env, capture_output=True, text=True,
                         timeout=timeout)
    return out.returncode, out.stdout.strip(), out.stderr.strip()


def until(fn, timeout=25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("observation timed out")


def main():
    root = tempfile.mkdtemp(prefix="d04-live-")
    env = dict(os.environ, AGENTHUB_DATA_ROOT_MODE="test", AGENTHUB_TEST_DATA_ROOT=root)
    env.pop("AGENTHUB_DATA_DIR", None)
    profile = Path(root) / "port.json"
    profile.write_text(json.dumps({"schema": "agenthub.supervisor-port-profile/1",
                                   "mode": "local-test"}))
    print("root:", root)
    print("profile:", profile)
    service = None
    try:
        print("\n[1] submit a tree-mode plan, then start an independent supervisor")
        code, out, err = cli("submit", "live", "--mode", "tree", "--delay-ms", "20000",
                             "--timeout-ms", "25000", env=env)
        print("  submit rc=%d %s%s" % (code, out, err))
        service = subprocess.Popen(CLI + ["serve", "--port", "broker",
                                          "--port-profile", str(profile)],
                                   env=env, stdin=subprocess.DEVNULL)
        status = lambda: json.loads(cli("status", "live", "--port", "broker",
                                        "--port-profile", str(profile), env=env)[1])
        until(lambda: status()["phase"] == "CONFIRMED")
        record = status()
        print("  status:", json.dumps({k: record[k] for k in
              ("status", "phase", "used", "root_process", "launch_id")}))
        print("  gate:", json.dumps(record["gate"]))
        check("signed launch fact verified", record["confirmation"]["verified"] is True)
        check("root process observed alive", record["root_process"] == "ALIVE")

        print("\n[2] cancel through the ledger; the Job must be emptied")
        code, out, err = cli("cancel", "live", env=env)
        until(lambda: status()["status"] == "CANCELLED")
        record = status()
        print("  terminal:", json.dumps(record["terminal"]))
        print("  host:", json.dumps(record["host"]))
        check("cancel proven by an empty tree", record["terminal"]["tree_empty"] is True)
        check("budget charged exactly once", record["used"] == 1)
        check("host journal agrees", record["host"]["state"] == "CANCELLED")
        check("outcome fact recorded", bool(record["outcome_fact_sha256"]))

        print("\n[3] supervisor is killed mid-run; the tree dies with it")
        code, out, err = cli("submit", "restart", "--mode", "tree", "--delay-ms", "20000",
                             "--timeout-ms", "25000", env=env)
        read = lambda: json.loads(cli("status", "restart", env=env)[1])
        until(lambda: read()["phase"] == "CONFIRMED")
        gate = read()["gate"]
        print("  gate:", json.dumps(gate))
        service.kill()
        service.wait(timeout=10)
        service = None
        from _fixture_job import observe
        until(lambda: observe(gate) in ("EXITED", "GONE", "PID_REUSED"))
        check("kill-on-close job emptied the tree",
              observe(gate) in ("EXITED", "GONE", "PID_REUSED"))

        print("\n[4] a restarted supervisor may not adopt the dead launch")
        code, out, err = cli("cancel", "restart", env=env)
        service = subprocess.Popen(CLI + ["serve", "--port", "broker",
                                         "--port-profile", str(profile)],
                                   env=env, stdin=subprocess.DEVNULL)
        read = lambda: json.loads(cli("status", "restart", "--port", "broker",
                                      "--port-profile", str(profile), env=env)[1])
        until(lambda: read()["status"] == "UNCERTAIN")
        record = read()
        print("  status:", json.dumps({k: record[k] for k in
              ("status", "used", "reserved", "epoch", "cancel_requested", "uncertain")}))
        print("  host:", json.dumps(record["host"]))
        code, out, err = cli("evidence", "restart", "--port", "broker",
                             "--port-profile", str(profile), env=env)
        proposal = json.loads(out)
        print("  evidence:", json.dumps({k: proposal[k] for k in
              ("proposed_started", "host_state", "launch_fact_verified")}))
        check("no replay of the dead generation", record["status"] == "UNCERTAIN")
        check("cancel intent survived the crash", record["cancel_requested"] is True)
        check("host fact kept, outcome absent",
              "launch_fact" in record["host"]["facts"]
              and "outcome_fact" not in record["host"]["facts"])
        check("settlement proposal needs a human", proposal["proposed_started"] is True)
    finally:
        if service is not None and service.poll() is None:
            service.kill()
            service.wait(timeout=10)
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print("\n%d/%d checks passed" % (passed, len(CHECKS)))
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "engine"), str(ROOT)]
    sys.exit(main())