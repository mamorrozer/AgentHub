"""Workers used by the adaptive loop.

Three executors, one interface:

* ``LocalRunner``   deterministic local commands (compile, unit tests) - the
  existing L0 worker contract;
* ``AgyRepair``     a real model turn through the frozen ``agy.exe`` argv
  builder (the same builder the release uses), so a real model can participate;
* ``ScriptedRepair`` a fixture executor for acceptance scenarios - it applies a
  declared patch so the orchestration can be tested without spending launches.
  It is always labelled ``SCRIPTED`` in evidence and is never presented as a
  model.

No executor writes plan state.  Claim, budget and status remain in the
orchestrator.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from . import paths


@dataclass
class CommandResult:
    argv: list
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    timed_out: bool = False
    killed: bool = False
    pid: int | None = None

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["argv"] = list(self.argv)
        return payload


class LocalRunner:
    """Deterministic local execution (compile + unittest)."""

    def __init__(self, project: Path, *, python_exe: str | None = None,
                 timeout_seconds: int = 180):
        self.project = Path(project).resolve()
        self.python = python_exe or paths.python_executable()
        self.timeout = int(timeout_seconds)

    def run(self, args: list, *, timeout: int | None = None) -> CommandResult:
        argv = [self.python] + list(args)
        started = time.time()
        try:
            proc = subprocess.run(argv, cwd=str(self.project), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout or self.timeout)
        except subprocess.TimeoutExpired as exc:
            return CommandResult(argv=argv, returncode=None,
                                 stdout=(exc.stdout or ""), stderr=(exc.stderr or ""),
                                 duration_seconds=round(time.time() - started, 3),
                                 timed_out=True)
        except OSError as exc:
            return CommandResult(argv=argv, returncode=None, stderr=str(exc),
                                 duration_seconds=round(time.time() - started, 3))
        return CommandResult(argv=argv, returncode=proc.returncode,
                             stdout=proc.stdout or "", stderr=proc.stderr or "",
                             duration_seconds=round(time.time() - started, 3))

    def compile_all(self, *, src: str = "src", tests: str = "tests") -> CommandResult:
        targets = [p for p in (src, tests) if (self.project / p).is_dir()]
        return self.run(["-m", "compileall", "-q"] + targets)

    def run_tests(self) -> CommandResult:
        return self.run(["-m", "unittest", "discover", "-s", "tests", "-t", "."])

    def run_test_ids(self, test_ids: list) -> CommandResult:
        ids = [t for t in test_ids if "::" not in t]
        if not ids:
            return self.run_tests()
        return self.run(["-m", "unittest"] + ids)

    def run_test_files(self, files: list) -> CommandResult:
        """pytest-style ids or explicit files: fall back to a full run."""
        return self.run_tests()


# --------------------------------------------------------------------- model
def spawn_agy(prompt: str, *, project: Path, model: str, timeout_seconds: int,
              executable: str | None = None, log_path: Path | None = None) -> tuple:
    """Spawn one real model turn; returns (Popen, argv)."""
    from antigravity_worker.commands import build_agy_cli_argv

    exe = executable or str(paths.agy_executable())
    argv = build_agy_cli_argv(
        {"executable": exe, "output_format": "json"},
        cwd=str(project), prompt=prompt, model=model,
        mode="accept-edits", print_timeout="%ds" % int(timeout_seconds),
    )
    env = dict(os.environ)
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    handle = subprocess.Popen(
        argv, cwd=str(project), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    return handle, argv


def finish_agy(handle, argv: list, *, timeout_seconds: int,
               poll_seconds: float = 0.5) -> CommandResult:
    started = time.time()
    stdout = stderr = ""
    timed_out = killed = False
    try:
        stdout, stderr = handle.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        handle.kill()
        stdout, stderr = handle.communicate()
    if handle.returncode is not None and handle.returncode != 0 and timed_out:
        killed = True
    return CommandResult(argv=argv, returncode=handle.returncode,
                         stdout=stdout or "", stderr=stderr or "",
                         duration_seconds=round(time.time() - started, 3),
                         timed_out=timed_out, killed=killed, pid=handle.pid)


def parse_agy_stdout(stdout: str) -> dict:
    """Read the final JSON record printed by ``--output-format json``."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if "status" in payload or "conversation_id" in payload:
                return payload
    return {}


def spawn_sleeper(*, project: Path, seconds: int = 30,
                  python_exe: str | None = None) -> tuple:
    """A real child process used to exercise the UNCERTAIN/kill path."""
    argv = [python_exe or paths.python_executable(), "-c",
            "import time; time.sleep(%d)" % int(seconds)]
    handle = subprocess.Popen(argv, cwd=str(project),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return handle, argv


# ------------------------------------------------------------------ scripted
class ScriptedError(RuntimeError):
    pass


def apply_scripted_operations(project: Path, operations: list) -> list:
    """Apply a declared fixture patch (write/replace/delete) and report it."""
    project = Path(project).resolve()
    applied = []
    for index, op in enumerate(operations or []):
        kind = str(op.get("op") or "").lower()
        rel = str(op.get("path") or "")
        target = (project / rel).resolve()
        if not str(target).startswith(str(project)):
            raise ScriptedError("scripted op %d escapes the project: %r" % (index, rel))
        if kind == "create":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(op.get("content") or ""), encoding="utf-8")
            applied.append({"op": "create", "path": rel})
        elif kind == "replace":
            if not target.is_file():
                raise ScriptedError("scripted replace target missing: %r" % rel)
            text = target.read_text(encoding="utf-8")
            old = str(op.get("old") or "")
            if old not in text:
                raise ScriptedError("scripted replace did not match in %r" % rel)
            target.write_text(text.replace(old, str(op.get("new") or ""), 1), encoding="utf-8")
            applied.append({"op": "replace", "path": rel})
        elif kind == "write":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(op.get("content") or ""), encoding="utf-8")
            applied.append({"op": "write", "path": rel})
        elif kind == "delete":
            if target.is_file():
                target.unlink()
            applied.append({"op": "delete", "path": rel})
        else:
            raise ScriptedError("unknown scripted op %r" % kind)
    return applied
