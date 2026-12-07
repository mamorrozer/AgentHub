"""Harmless synthetic worker used by the offline verification suite.

No model, no network, no MCP, no external command payload.  It either writes a
small JSON artifact, exits non-zero, sleeps past the Host timeout, or spawns one
Python grandchild to exercise Job/cgroup tree cleanup.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

SCHEMA = "ah.synthetic-artifact/1"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_artifact(status: str, answer: int | None) -> None:
    path = os.environ["AH_ARTIFACT_PATH"]
    doc = {
        "schema": SCHEMA,
        "test_only": True,
        "task_id": os.environ["AH_TASK_ID"],
        "run_id": os.environ["AH_RUN_ID"],
        "attempt_id": os.environ["AH_ATTEMPT_ID"],
        "status": status,
        "result": {
            "answer": answer,
            "worker_pid": os.getpid(),
            "mode": os.environ.get("AH_MODE", "normal"),
        },
        "produced_at": _now(),
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, sort_keys=True, separators=(",", ":"))
    os.replace(tmp, path)


def main() -> int:
    mode = os.environ.get("AH_MODE", "normal")
    expected = int(os.environ.get("AH_EXPECTED_ANSWER", "42"))
    # Give the parent a deterministic window to read /proc/<pid> after exec on
    # POSIX before this harmless synthetic worker can exit.
    time.sleep(0.25)
    print(f"AH_WORKER_START pid={os.getpid()} mode={mode} test_only=1", flush=True)

    if mode == "nonzero":
        time.sleep(0.2)
        print("AH_WORKER_EXIT code=3", flush=True)
        return 3
    if mode == "noartifact":
        time.sleep(0.2)
        print("AH_WORKER_EXIT code=0 artifact=missing", flush=True)
        return 0
    if mode == "timeout":
        seconds = float(os.environ.get("AH_SLEEP_SECONDS", "30"))
        print(f"AH_WORKER_SLEEP pid={os.getpid()} seconds={seconds}", flush=True)
        time.sleep(seconds)
        return 0
    if mode == "child":
        child = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(60)"],
                                 stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        with open(os.environ["AH_CHILD_PID_FILE"], "w", encoding="utf-8") as handle:
            handle.write(str(child.pid))
        print(f"AH_WORKER_CHILD pid={child.pid}", flush=True)
        time.sleep(float(os.environ.get("AH_SLEEP_SECONDS", "30")))
        return 0
    if mode == "slow_normal":
        time.sleep(float(os.environ.get("AH_SLEEP_SECONDS", "2")))
        _write_artifact("OK", expected)
        print("AH_WORKER_DONE", flush=True)
        return 0

    _write_artifact("OK", expected)
    print("AH_WORKER_DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
