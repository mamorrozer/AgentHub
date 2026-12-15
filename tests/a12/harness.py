"""Isolation, evidence recording and result aggregation for A12."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import traceback
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_ROOT = ROOT / "runtime" / "a12-runs"
ENV_EVIDENCE = "A12_EVIDENCE_DIR"
ENV_EVIDENCE_ROOT = "A12_EVIDENCE_ROOT"


def evidence_root() -> Path:
    """Root for A12 run directories; override keeps sandboxes outside the app.

    A data root inside the program directory is refused by product policy
    (DATA_ROOT_INSIDE_APP), so a clean checkout/CI must be able to place the
    whole A12 evidence tree elsewhere via ``A12_EVIDENCE_ROOT``.
    """
    override = os.environ.get(ENV_EVIDENCE_ROOT)
    return Path(override).resolve() if override else EVIDENCE_ROOT


def display_path(path) -> str:
    """Report a path relative to the repo when possible, otherwise a stable tail."""
    resolved = Path(path).resolve()
    for base in (ROOT.resolve(), evidence_root()):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    run_dir = os.environ.get(ENV_EVIDENCE)
    if run_dir:
        try:
            return resolved.relative_to(Path(run_dir).resolve()).as_posix()
        except ValueError:
            pass
    return resolved.name

PASS = "PASS"
FAIL = "FAIL"
BLOCKED = "BLOCKED"
NOT_VERIFIED = "NOT_VERIFIED"
PENDING = "PENDING"  # 待接入, never PASS


def evidence_dir() -> Path:
    override = os.environ.get(ENV_EVIDENCE)
    path = Path(override).resolve() if override else evidence_root() / f"adhoc-{int(time.time() * 1000)}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Isolation:
    """Disposable, worktree-local data root; no real user directories are touched."""

    _KEYS = ("AGENTHUB_DATA_DIR", "TEMP", "TMP", "PYTHONUTF8",
             "PYTHONDONTWRITEBYTECODE", "PYTHONHASHSEED")

    def __init__(self, run_dir: Path | None = None):
        self.run_dir = (run_dir or evidence_dir()).resolve()
        self.work = self.run_dir / "sandbox"
        self.data = self.work / "data"
        self.temp = self.work / "temp"
        self._saved: dict[str, str | None] = {}

    def __enter__(self) -> "Isolation":
        for path in (self.run_dir, self.work, self.data, self.temp):
            path.mkdir(parents=True, exist_ok=True)
        for key in self._KEYS:
            self._saved[key] = os.environ.get(key)
        os.environ["AGENTHUB_DATA_DIR"] = str(self.data)
        os.environ["TEMP"] = str(self.temp)
        os.environ["TMP"] = str(self.temp)
        os.environ["PYTHONUTF8"] = "1"
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        os.environ["PYTHONHASHSEED"] = "0"
        return self

    def __exit__(self, exc_type, exc, tb):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False


def isolated_git_repo(root: Path) -> Path:
    """Create a local-only Git repository with deterministic line endings."""
    root.mkdir(parents=True, exist_ok=True)

    def git(*args: str):
        subprocess.run(["git", *args], cwd=root, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    git("init", "-q")
    git("config", "core.autocrlf", "false")
    git("config", "core.eol", "lf")
    git("config", "user.email", "a12-synthetic@example.invalid")
    git("config", "user.name", "A12 Synthetic")
    return root


class A12CaseMixin:
    def a12_detail(self, data: dict[str, Any]) -> None:
        current = getattr(self, "_a12_detail", None)
        if current is None:
            current = {}
            self._a12_detail = current
        current.update(data)


def record_case(case_id: str, outcome: str, *, description: str = "", target: str = "",
                reason: str = "", data: dict[str, Any] | None = None) -> Path:
    document = {
        "schema": "agenthub.a12.case/1",
        "case_id": case_id,
        "description": description,
        "target": target,
        "outcome": outcome,
        "evidence": "SYNTHETIC",
        "real_model_requests": 0,
        "generated_at": _utc_now(),
        "reason": reason,
        "data": data or {},
    }
    path = evidence_dir() / f"case-{case_id}.json"
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


def case(case_id: str, description: str, target: str = ""):
    """Record PASS/FAIL/PENDING for a unittest case while preserving real test semantics."""

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            self._a12_detail = {}
            started = time.monotonic()
            try:
                value = fn(self, *args, **kwargs)
            except unittest.SkipTest as exc:
                record_case(case_id, PENDING, description=description, target=target,
                            reason=str(exc), data=getattr(self, "_a12_detail", {}))
                raise
            except BaseException as exc:  # noqa: BLE001 - acceptance must record every failure
                record_case(case_id, FAIL, description=description, target=target,
                            reason=f"{type(exc).__name__}: {exc}",
                            data={**getattr(self, "_a12_detail", {}), "traceback": traceback.format_exc()})
                raise
            record_case(case_id, PASS, description=description, target=target,
                        reason=f"elapsed={time.monotonic() - started:.3f}s",
                        data=getattr(self, "_a12_detail", {}))
            return value
        return wrapper
    return decorate


def finalize_report(run_dir: Path, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Aggregate case records into RESULTS.json plus a SHA-256 manifest."""
    run_dir = run_dir.resolve()
    cases = []
    for path in sorted(run_dir.glob("case-*.json")):
        try:
            cases.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    counts = {name: sum(1 for item in cases if item.get("outcome") == name)
              for name in (PASS, FAIL, BLOCKED, NOT_VERIFIED, PENDING)}
    report = {
        "schema": "agenthub.a12.acceptance/1",
        "generated_at": _utc_now(),
        "evidence": "SYNTHETIC",
        "real_model_requests": 0,
        "baseline_commit": "6a506de6929b6e6dc0314805dfe4f8bb238e4b4d",
        "branch": "r17/a12-orchestration-acceptance",
        "environment": {
            "python": sys.version,
            "executable": sys.executable,
            "platform": platform.platform(),
        },
        "counts": counts,
        "cases": cases,
    }
    if extra:
        report.update(extra)
    results = run_dir / "RESULTS.json"
    results.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
    lines = []
    for path in sorted(run_dir.rglob("*")):
        if path.is_file() and path.name not in {"SHA256SUMS.txt"}:
            lines.append(f"{sha256_file(path)}  {path.relative_to(run_dir).as_posix()}")
    (run_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report["sha256sums"] = "SHA256SUMS.txt"
    return report
