"""Pin Python checks to the submitting host, never launch a manifest-supplied path."""
import json
from pathlib import Path
import re
import subprocess
import sys


def _identity(job, *, probe_disk=False):
    # Resolving symlinks here would conflate distinct virtual environments.
    if not Path(sys.executable).is_absolute() or job["check"][0] != sys.executable:
        raise ValueError("Python interpreter differs from submission")
    fields = ("executable", "version", "prefix", "base_prefix")
    expected = {key: getattr(sys, key) for key in fields}
    if not probe_disk:
        return expected  # Preview never launches a child. Probe immediately before use.
    probe = f"import json,sys; print(json.dumps({{k:getattr(sys,k) for k in {fields!r}}}))"
    try:
        raw = subprocess.check_output([sys.executable, "-I", "-B", "-c", probe],
                                      stderr=subprocess.PIPE, timeout=10)
        observed = json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("Python interpreter probe failed") from exc
    if observed != expected:
        raise ValueError("Python interpreter changed on disk")
    return expected


def bind(job):
    job["python_runtime"] = _identity(job)


def validate(job):
    if "python_runtime" in job and job["python_runtime"] != _identity(job, probe_disk=True):
        raise ValueError("Python interpreter identity changed since submission")


def retest(job, command):
    if "python_runtime" not in job or not command:
        return command
    validate(job)
    program = command[0]
    if program.casefold() in ("python", "python.exe") or Path(program) == Path(sys.executable):
        return [sys.executable, *command[1:]]
    if re.fullmatch(r"(?:py|pythonw?|pypy)(?:[0-9.]+)?(?:\.exe)?", Path(program).name, re.I):
        raise ValueError("different Python interpreter for project check")
    return command
