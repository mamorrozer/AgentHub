"""Deterministic worker environment and argv used by both Authority and Host."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .binding import env_pairs, sha256_file, validate_cwd

WORKER_PATH = Path(__file__).resolve().parents[1] / "worker" / "synthetic_worker.py"


def worker_argv() -> list[str]:
    return [sys.executable, "-B", "-X", "utf8", str(WORKER_PATH), "--test-only"]


def work_paths(work_root: str | os.PathLike[str], attempt_id: str) -> dict:
    work_dir = os.path.normpath(os.path.join(os.fspath(work_root), attempt_id))
    return {
        "work_dir": work_dir,
        "artifact_path": os.path.join(work_dir, "artifact.json"),
        "stdout_path": os.path.join(work_dir, "stdout.txt"),
        "stderr_path": os.path.join(work_dir, "stderr.txt"),
        "child_pid_path": os.path.join(work_dir, "child.pid"),
    }


def ensure_work_dir(work_root: str | os.PathLike[str], attempt_id: str,
                    *, world_writable: bool = False) -> dict:
    paths = work_paths(work_root, attempt_id)
    os.makedirs(paths["work_dir"], exist_ok=True)
    if world_writable:
        try:
            os.chmod(paths["work_dir"], 0o777)
        except OSError:
            pass
    return paths


def worker_env(*, work_root: str, attempt_id: str, task_id: str, run_id: str,
               mode: str = "normal", expected_answer: int = 42,
               sleep_seconds: int = 30, world_writable: bool = False) -> list[str]:
    paths = ensure_work_dir(work_root, attempt_id, world_writable=world_writable)
    if os.name == "nt":
        base = {
            "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
            "windir": os.environ.get("SystemRoot", r"C:\Windows"),
            "PATH": r"C:\Windows\System32;C:\Windows",
            "TEMP": paths["work_dir"],
            "TMP": paths["work_dir"],
            "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        }
    else:
        base = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": paths["work_dir"],
            "TMPDIR": paths["work_dir"],
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
    base.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONUTF8": "1",
        "AH_TEST_ONLY": "1",
        "AH_TASK_ID": task_id,
        "AH_RUN_ID": run_id,
        "AH_ATTEMPT_ID": attempt_id,
        "AH_ARTIFACT_PATH": paths["artifact_path"],
        "AH_STDOUT_PATH": paths["stdout_path"],
        "AH_STDERR_PATH": paths["stderr_path"],
        "AH_CHILD_PID_FILE": paths["child_pid_path"],
        "AH_MODE": mode,
        "AH_EXPECTED_ANSWER": str(expected_answer),
        "AH_SLEEP_SECONDS": str(sleep_seconds),
    })
    return env_pairs(base)


def executable_binding():
    exe = os.path.normpath(os.path.abspath(sys.executable))
    digest, size = sha256_file(exe)
    return exe, digest, size


def cwd_binding(work_root: str, attempt_id: str) -> str:
    return validate_cwd(work_paths(work_root, attempt_id)["work_dir"], must_exist=True)
