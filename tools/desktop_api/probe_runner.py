# -*- coding: utf-8 -*-
"""Start/stop the harmless WinForms probe window (D04 integration)."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from . import target

PROBE_SCRIPT = Path(__file__).with_name("probe_window.ps1")


def start(token, out_dir, *, seconds=60, executable="pwsh", ready_timeout=5.0):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ready = out / "ready.json"
    if ready.exists():
        ready.unlink()
    command = [executable, "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(PROBE_SCRIPT), "-Out", str(out), "-Token", token,
               "-Seconds", str(int(seconds)), "-ReadyFile", str(ready)]
    creationflags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, creationflags=creationflags)
    deadline = time.time() + ready_timeout
    while time.time() < deadline:
        if ready.is_file():
            try:
                payload = json.loads(ready.read_text(encoding="utf-8-sig"))
            except ValueError:
                payload = None
            if payload and payload.get("pid"):
                break
        if process.poll() is not None:
            stderr = (process.stderr.read() if process.stderr else "")[:400]
            raise target.TargetError("PROBE_START_FAILED",
                                     "probe window exited early: %s" % stderr)
        time.sleep(0.1)
    else:
        raise target.TargetError("PROBE_START_FAILED", "probe ready file was not written")

    identify_deadline = time.time() + 4.0
    while time.time() < identify_deadline:
        try:
            identity = target.identify(token)
        except target.TargetError as exc:
            if exc.code != "TARGET_NOT_FOUND":
                raise
            time.sleep(0.15)
        else:
            return {"process": process, "identity": identity, "ready": ready}
    raise target.TargetError("TARGET_NOT_FOUND", "probe window did not appear")


def stop(handle):
    process = handle.get("process")
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
