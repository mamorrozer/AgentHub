"""Bounded candidate checks with durable outcomes and redacted repair hints."""
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

from agenthub_workers.storage import atomic_write_json, read_json
from .lean_check import compact, _size


def preflight(job, files):
    """Check host executables without launching processes or inspecting shell text."""
    local = {os.path.normcase(n) for n in [*files, *job.get("inputs", {}), *job.get("local_files", {})]}
    commands = [("primary", job.get("check")), ("compatibility", job.get("compatibility_check")),
                ("matrix", (job.get("worker_acceptance") or {}).get("check"))]
    commands.extend(("project", gate["argv"]) for gate in job.get("local_checks", []))
    for stage, argv in commands:
        if argv is None:
            continue
        if not isinstance(argv,list) or not argv or not isinstance(argv[0],str) or not argv[0]:
            raise ValueError(f"invalid {stage} check command")
        program = argv[0]
        path = Path(program)
        # Relative tools may be part of the candidate or supplied gate files.
        if path.is_absolute():
            available = path.is_file() or shutil.which(program)
        elif os.path.dirname(program) or os.path.normcase(program) in local:
            continue
        else:
            available = shutil.which(program)
        if not available:
            raise RuntimeError(f"{stage} check command unavailable")


def _stop(proc):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill.exe", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def _run(check, tmp, stream, timeout):
    try:
        proc = subprocess.Popen(check, cwd=tmp, stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT,
                                start_new_session=os.name != "nt")
    except (OSError, ValueError) as exc:
        stream.write(str(exc).encode("utf8", "replace"))
        return 127, "START_FAILED"
    try:
        return proc.wait(timeout=timeout), None
    except subprocess.TimeoutExpired:
        _stop(proc)
        return 124, "TIMEOUT"


def _diagnose(info, text, hidden, files, *, root=None):
    info = dict(info)
    info["targets"] = []
    if info["status"] in ("PASS", "EXIT_ZERO"):
        if hidden:
            info["diagnostics"] = []
        return _size(info)
    kind = info["status"]
    if kind == "FAILED":
        for category, pattern in (
            ("LINK_ERROR", r"undefined reference|unresolved external|multiple definition"),
            ("INTERFACE_MISMATCH", r"conflicting types|too (?:few|many) arguments|incompatible type"),
            ("COMPILE_ERROR", r":\s*(?:fatal )?error\b|SyntaxError"),
            ("ASSERTION_FAILED", r"assert|mismatch|expected"),
            ("RUNTIME_ERROR", r"exception|traceback|segmentation fault|runtime error"),
        ):
            if re.search(pattern, text, re.I):
                kind = category
                break
    locations = []
    # Permit only configured output names and numeric source lines. Never
    # forward arbitrary excerpts, hidden filenames, stack frames or values.
    normalized = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\\", "/")
    lines = normalized.splitlines()
    primary = [line for line in lines if re.search(r":\s*(?:fatal )?error\b", line, re.I)]
    # Only outputs in this check's disposable copy can be repair targets.
    known = {n.replace("\\", "/"): n for n in (*hidden, *files)}
    if root is not None:
        base = str(root).replace("\\", "/").rstrip("/")
        prefixes = [base]
        if re.match(r"^[A-Za-z]:/", base):
            prefixes.append("/mnt/" + base[0].lower() + base[2:])
        known.update({prefix + "/" + n.replace("\\", "/"): n
                      for prefix in prefixes for n in files})
    found = {}
    for line in primary or lines:
        match = re.match(r'^\s*(?:File ")?(.+?)(?::|\(|", line )(\d{1,7})\b', line)
        if not match:
            continue
        path, number = match.groups()
        name = known.get(path.removeprefix("./"))
        # Legacy logs lack a copy root. Match the longest known suffix,
        # including private inputs, rather than every basename sibling.
        if root is None and name is None and re.match(r"^(?:[A-Za-z]:)?/", path):
            suffix = max((n for n in known if path.endswith("/" + n)), key=len, default=None)
            name = known.get(suffix)
        if name is not None and name not in hidden:
            found.setdefault(name, number)
    for name in files:
        if name in found:
            info["targets"].append(name)
            locations.append(f"{name}:{found[name]}")
    if hidden:
        info["diagnostics"] = [kind, *locations[:4]]
    return _size(info)


def verify(folder: Path, work: Path, round_id: int, check: list, timeout: float,
           hidden: set, files: list) -> dict:
    """Run once under the enclosing run lock, or retrieve its terminal result."""
    record = folder / f"verify-{round_id}.json"
    log = folder / f"check-{round_id}.txt"
    if record.exists():
        saved = read_json(record)
        if saved.get("state") != "done":
            raise RuntimeError("uncertain check; inspect work before retry")
        info = saved["info"]
        if "targets" in info and saved.get("redacted") == bool(hidden):
            return info
        text = log.read_text(encoding="utf8", errors="replace") if log.exists() else ""
        return _diagnose(info, text, hidden, files)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("check timeout must be positive and finite")
    start = time.monotonic()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        shutil.copytree(work, tmp, dirs_exist_ok=True)
        with log.open("wb") as stream:
            atomic_write_json(record, {"state":"started"})
            ready = time.monotonic()
            code, status = _run(check, tmp, stream, timeout)
            checked = time.monotonic()
    text = log.read_bytes().decode("utf8", "replace")
    info = compact(text, code)
    if status:
        info["status"] = status
    info = _diagnose(info, text, hidden, files, root=tmp)
    atomic_write_json(record, {"state":"done", "info":info, "redacted":bool(hidden),
                               "copy_seconds":round(ready-start,4), "check_seconds":round(checked-ready,4)})
    return info
