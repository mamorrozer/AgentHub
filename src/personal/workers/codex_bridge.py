"""Codex execution through the TASK46 worker contract (package-local).

This module is the only Codex-specific bridge.  It replaces the TASK45 overlay's
global ``sys.path`` / ``sys.modules`` switching with direct imports from the
distribution's own packages, keeps local policy and capability state in a
bounded TTL cache without inspecting CLI authentication, commits declared
artifacts atomically as a batch, and leaves a durable active-run index so
``cancel_active`` can reach a Codex process tree from another process or after a
restart.

It never invents a launch fact, never retries a launch, and never reports
``RESULT_READY`` unless a client artifact was verified.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
for _path in (str(_ROOT), str(_ROOT / "src"), str(_ROOT / "adapters" / "client_integration" / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from agenthub_workers.ids import run_dir_name, require_id  # noqa: E402
from agenthub_workers.storage import atomic_write_json, sha256_file  # noqa: E402
from personal import runtime as _runtime  # noqa: E402

_BRIDGE_VERSION = "v1.4.1"
_TTL_SECONDS = float(os.environ.get("AGENTHUB_CODEX_CACHE_TTL", "900"))
_CACHE_LOCK = threading.RLock()
_CACHE: dict[str, dict[str, Any]] = {}

_ACTIVE_LOCK = threading.RLock()
_ACTIVE_BRIDGES: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Bounded state cache: local policy, executable discovery and capability are
# re-probed at most once per TTL (or immediately when policy changes). CLI
# authentication state is deliberately never inspected.
# ---------------------------------------------------------------------------

def _policy_path(project: Path) -> Path:
    local = project / ".agenthub_personal" / "worker_policy.json"
    if local.is_file():
        return local
    return _ROOT / "config" / "worker_policy.json"


def _capability_path() -> Path:
    return _runtime.data_root() / "clients" / "evidence" / "capabilities.json"


def _discovery_path() -> Path:
    return _runtime.data_root() / "clients" / "evidence" / "discovery.json"


def _file_stamp(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _codex_status_is_configured(returncode: int, output: str) -> bool:
    text = (output or "").lower()
    if returncode != 0:
        return False
    return any(token in text for token in (
        "logged in using chatgpt", "logged in with chatgpt", "api key configured",
        "logged in using api key", "chatgpt account", "logged in",
    ))


def _auth_state_unverified(executable: str | None) -> dict[str, Any]:
    if not executable or not Path(executable).is_file():
        return {"configured": False, "reason": "CODEX_EXECUTABLE_UNAVAILABLE"}
    return {
        "configured": None,
        "auth_status": "UNVERIFIED",
        "auth_method": "UNVERIFIED",
        "subscription_status": "UNKNOWN",
        "billing_source": "UNKNOWN",
        "reason": "CLI_AUTH_NOT_INSPECTED",
    }


def _load_discovery(*, refresh: bool) -> dict[str, Any]:
    path = _discovery_path()
    if path.is_file() and not refresh:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    from agenthub_ext import discovery

    document = discovery.discover(with_codex_schema=False)
    try:
        atomic_write_json(path, document)
    except OSError:
        pass
    return document


def _load_capability(refresh: bool, executable: str | None) -> dict[str, Any]:
    """Capability is valid only while fresh; otherwise it is re-derived."""
    path = _capability_path()
    document: dict[str, Any] = {}
    if path.is_file() and not refresh:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            document = {}
    fresh = False
    stamp = _file_stamp(path)
    if document and stamp:
        try:
            generated = datetime.fromisoformat(
                str(document.get("generated_at") or "").replace("Z", "+00:00"))
            fresh = (datetime.now(timezone.utc) - generated).total_seconds() < _TTL_SECONDS * 4
        except (TypeError, ValueError):
            fresh = False
    codex = next((item for item in document.get("capabilities") or []
                  if item.get("id") == "codex"), {})
    if fresh and codex:
        return {"fresh": True, "entry": codex, "source": "snapshot"}
    # No trusted snapshot: derive a runtime entry, but never claim more than the
    # local probe proves. An executable cannot verify model execution.
    return {
        "fresh": False,
        "entry": {
            "id": "codex",
            "availability": "AVAILABLE" if executable else "BLOCKED",
            "verified": {"execute": False},
            "verification_source": "runtime_probe",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "source": "runtime_probe",
    }


def state(project, *, refresh: bool = False) -> dict[str, Any]:
    """Return the effective Codex state with a bounded, per-project TTL."""
    project = Path(project).resolve()
    key = str(project)
    policy_path = _policy_path(project)
    stamp = _file_stamp(policy_path)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if (not refresh and cached and now - cached["at"] < _TTL_SECONDS
                and cached["stamp"] == stamp):
            return cached
    from agenthub_ext import config as policy_config

    document = policy_config.load(str(policy_path))
    worker_project = str(document.get("default_project") or "agenthub")
    gate = policy_config.codex_gate(document, worker_project)
    discovery = _load_discovery(refresh=refresh)
    codex_discovery = (discovery.get("clients") or {}).get("codex") or {}
    executable = codex_discovery.get("executable")
    login = _auth_state_unverified(executable)
    capability = _load_capability(refresh, executable if codex_discovery.get("installed") else None)
    entry = capability["entry"]
    execution_verified = bool((entry.get("verified") or {}).get("execute"))
    from agenthub_workers.host_trust import verify_host_trust
    host_trust = verify_host_trust(provider="codex")
    toolchain_ready = bool(executable and Path(str(executable)).is_file())
    blocker = None
    if not gate["eligible"]:
        blocker = gate["reasons"][0] if gate["reasons"] else "CODEX_NOT_ELIGIBLE"
    elif not executable or not Path(str(executable)).is_file():
        blocker = "CODEX_EXECUTABLE_UNAVAILABLE"
    elif not host_trust.get("ok"):
        blocker = str(host_trust.get("code") or "HOST_TRUST_NOT_PROVISIONED")
    result = {
        "project": str(project),
        "policy_path": str(policy_path),
        "policy": document,
        "worker_project": worker_project,
        "gate": gate,
        "host_trust": host_trust,
        "discovery": discovery,
        "codex_discovery": codex_discovery,
        "executable": executable,
        "login": login,
        "capability": capability,
        "toolchain_ready": toolchain_ready,
        "execution_verified": execution_verified,
        "blocker": blocker,
        "available": blocker is None,
        "at": now,
        "stamp": stamp,
        "ttl_seconds": _TTL_SECONDS,
    }
    with _CACHE_LOCK:
        _CACHE[key] = result
    return result


def invalidate(project=None) -> None:
    """Drop the cache after a wizard/doctor changes policy or capability."""
    with _CACHE_LOCK:
        if project is None:
            _CACHE.clear()
        else:
            _CACHE.pop(str(Path(project).resolve()), None)


# ---------------------------------------------------------------------------
# Paths and input seeding
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(value: Any) -> str:
    text = str(value or "").replace("\\", "/")
    candidate = Path(text)
    if (not text or candidate.is_absolute() or ".." in candidate.parts
            or ":" in text or "\x00" in text):
        raise ValueError("unsafe project input/artifact path")
    return text


def _worker_home(project: Path, step_id: str) -> Path:
    return project / ".agenthub_personal" / "task45_worker_runs" / step_id


def _project_inputs(project: Path, request: dict) -> tuple[list[dict[str, str]], dict[str, str]]:
    candidates: list[str] = list(request.get("inputs") or [])
    for rel in ("inputs/contract.md", "inputs/goal.md"):
        if (project / rel).is_file() and rel not in candidates:
            candidates.append(rel)
    records: list[dict[str, str]] = []
    snapshot: dict[str, str] = {}
    seen: set[str] = set()
    for raw in candidates[:30]:
        rel = _safe_relative(raw)
        if rel in seen:
            continue
        seen.add(rel)
        source = project / rel
        resolved = source.resolve()
        if (not resolved.is_relative_to(project.resolve()) or source.is_symlink()
                or not source.is_file()):
            continue
        digest = _sha256(source)
        records.append({"path": str(source), "sha256": digest, "relative_path": rel})
        snapshot[rel] = digest
    return records, snapshot


def _expected_before(project: Path, artifacts: list[str]) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for item in artifacts:
        rel = _safe_relative(item)
        result[rel] = _safe_current_hash(project / rel)
    return result


def _quarantine_artifact_outputs(run_root: Path, reason: str) -> dict[str, Any]:
    """Move unaccepted attempt outputs out of the ordinary artifact namespace."""
    outputs = Path(run_root) / "outputs"
    quarantine = Path(run_root) / "quarantine"
    quarantine.mkdir(parents=True, exist_ok=True)
    target = quarantine / ("outputs-%d" % time.time_ns())
    moved = False
    if outputs.exists():
        try:
            os.replace(outputs, target)
            moved = True
        except OSError:
            try:
                shutil.move(str(outputs), str(target))
                moved = True
            except OSError:
                target = outputs
    manifest = quarantine / "QUARANTINE.json"
    try:
        manifest.write_text(json.dumps({
            "status": "QUARANTINED", "reason": str(reason),
            "outputs": str(target), "moved": moved,
        }, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    except OSError:
        pass
    return {"status": "QUARANTINED", "reason": str(reason),
            "path": str(target), "moved": moved}


# ---------------------------------------------------------------------------
# Atomic batch artifact commit (review issue A)
# ---------------------------------------------------------------------------

def _check_declared_outputs(declared, *, allow_test_authoring, before, project):
    """Validate output names, allowing only *new* top-level test files for the
    built-in deterministic test-author role.  Existing tests and every other
    protected path remain untouchable."""
    from agenthub_workers import fs_security as fs

    normalized = [fs.check_relative(rel, label="outputs[]") for rel in declared]
    folded: dict[str, str] = {}
    for rel in normalized:
        if fs.is_protected(rel):
            allowed = False
            if allow_test_authoring:
                parts = rel.split("/")
                allowed = (len(parts) == 2 and parts[0] == "tests"
                           and parts[1].startswith("test_")
                           and parts[1].endswith(".py")
                           and before.get(rel) is None
                           and not (project / rel).exists())
            if not allowed:
                raise fs.PathSafetyError("PATH_PROTECTED",
                                         "protected path cannot be an output: %s" % rel)
        key = rel.casefold()
        if key in folded:
            raise fs.PathSafetyError("PATH_CASE_COLLISION",
                                     "%r and %r are the same file on Windows"
                                     % (folded[key], rel))
        folded[key] = rel
    for rel in normalized:
        parts = rel.casefold().split("/")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            if prefix in folded:
                raise fs.PathSafetyError(
                    "PATH_FILE_DIRECTORY_CONFLICT",
                    "%r is declared both as a file and as a directory of %r"
                    % (folded[prefix], rel))
    return normalized


def _sync_artifacts(project: Path, run_root: Path, records: list[dict[str, Any]],
                    before: dict[str, str | None], *,
                    allow_test_authoring: bool = False) -> tuple[list[dict[str, Any]], str | None]:
    """Validate every declared artifact, stage outside the project, commit as one batch.

    W07 C-05: a Windows junction is not caught by ``Path.is_symlink()``, and
    the previous implementation staged the batch inside the project (a
    junction on the target's parent would have received those bytes).  Here:

    * names are validated as names (traversal, UNC/device/ADS, device names,
      trailing dot or space, case collisions, protected prefixes);
    * bytes are staged in a directory outside the project;
    * every target directory chain is pinned with a handle before the
      replace, so the checked path cannot be swapped underneath the write;
    * the final path is re-read from a handle and the bytes re-hashed after
      the replace; any mismatch rolls the whole batch back.
    """
    from agenthub_workers import fs_security as fs  # local: keeps import cost off module load

    plan: list[dict[str, Any]] = []
    outputs_root = (run_root / "outputs").resolve()
    project_root = project.resolve()
    declared: list[str] = []
    for item in records:
        if item.get("required") is False:
            continue
        declared.append(str(item.get("path")))
    try:
        checked = _check_declared_outputs(declared,
                                          allow_test_authoring=allow_test_authoring,
                                          before=before, project=project_root)
    except fs.PathSafetyError as exc:
        _quarantine_artifact_outputs(run_root, exc.code)
        return [], exc.code
    for item, rel in zip([entry for entry in records if entry.get("required") is not False],
                         checked):
        source = run_root / "outputs" / rel
        target = project / rel
        try:
            fs.assert_no_links_in_chain(outputs_root, source, code="ARTIFACT_UNSAFE_PATH")
        except fs.PathSafetyError:
            _quarantine_artifact_outputs(run_root, "ARTIFACT_UNSAFE_PATH")
            return [], "ARTIFACT_UNSAFE_PATH"
        if not source.is_file():
            _quarantine_artifact_outputs(run_root, "ARTIFACT_MISSING")
            return [], "ARTIFACT_MISSING"
        current = _safe_current_hash(target)
        if current != before.get(rel):
            _quarantine_artifact_outputs(run_root, "PROJECT_ARTIFACT_CHANGED_DURING_CODEX_RUN")
            return [], "PROJECT_ARTIFACT_CHANGED_DURING_CODEX_RUN"
        source_hash = _sha256(source)
        if item.get("sha256") and source_hash.lower() != str(item["sha256"]).lower():
            _quarantine_artifact_outputs(run_root, "TASK46_ARTIFACT_HASH_MISMATCH")
            return [], "TASK46_ARTIFACT_HASH_MISMATCH"
        plan.append({"relative": rel, "source": source, "target": target,
                     "sha256": source_hash})

    if not plan:
        return [], None

    identities = {entry["relative"]: fs.directory_identities(project_root, entry["relative"])
                  for entry in plan}

    try:
        staging_pin = fs.prepare_staging(project.parent,
                                        ".agenthub-local-" + uuid.uuid4().hex[:12])
    except fs.PathSafetyError:
        _quarantine_artifact_outputs(run_root, "ARTIFACT_STAGING_UNSAFE")
        return [], "ARTIFACT_STAGING_UNSAFE"
    staging = staging_pin.target
    staged: list[dict[str, Any]] = []
    pins: list[Any] = []
    committed: list[dict[str, Any]] = []
    backups: dict[int, Path] = {}
    try:
        for index, entry in enumerate(plan):
            stage = staging / ("%03d.dat" % index)
            try:
                shutil.copyfile(entry["source"], stage)
                with open(stage, "rb+") as handle:
                    os.fsync(handle.fileno())
            except OSError as exc:
                # C3: a copy that cannot complete is a staging failure, not a
                # generic commit error; the whole batch is still rolled back.
                raise _CommitError("ARTIFACT_COPY_HASH_MISMATCH") from exc
            if _sha256(stage) != entry["sha256"]:
                raise _CommitError("ARTIFACT_COPY_HASH_MISMATCH")
            staged.append(dict(entry, stage=stage))

        for index, entry in enumerate(staged):
            # C3: ``before`` is the project state at run start and was checked
            # once before staging.  An edit that happens *while* the batch is
            # staged must still abort the commit; otherwise a concurrent writer
            # is silently overwritten.  Re-check immediately before pinning.
            if _safe_current_hash(entry["target"]) != before.get(entry["relative"]):
                raise _CommitError("PROJECT_ARTIFACT_CHANGED_DURING_CODEX_RUN")
            pin = fs.pin_target(project_root, entry["relative"])
            pins.append(pin)
            fs.assert_directories_unchanged(project_root, entry["relative"],
                                           identities[entry["relative"]])
            backup = None
            if pin.leaf.get("exists"):
                backup = staging / ("backup-%03d.dat" % index)
                os.replace(str(pin.target), str(backup))
                backups[id(pin)] = backup
            os.replace(str(entry["stage"]), str(pin.target))
            proof = fs.assert_written(pin, entry["sha256"], _sha256)
            committed.append({"path": entry["relative"], "sha256": entry["sha256"],
                              "bytes": proof["bytes"], "verified": True,
                              "final_path": proof["final_path"]})
    except (fs.PathSafetyError, _CommitError, OSError) as exc:
        errors = []
        for entry in reversed(committed):
            try:
                target = project_root / entry["path"]
                if target.exists() or fs.reparse_kind(target):
                    os.unlink(str(target))
            except OSError as error:
                errors.append("%s: %s" % (entry["path"], error))
        for pin in reversed(pins):
            try:
                backup = backups.get(id(pin))
                if backup is not None and backup.is_file():
                    os.replace(str(backup), str(pin.target))
            except OSError as error:
                errors.append("%s: %s" % (pin.target, error))
        _close_pins(pins, staging_pin)
        shutil.rmtree(staging, ignore_errors=True)
        if isinstance(exc, fs.PathSafetyError):
            code = exc.code
        elif isinstance(exc, _CommitError) and str(exc):
            # C3: staging/copy and concurrent-edit failures keep their specific
            # code instead of collapsing into the generic rollback label.
            code = str(exc)
        else:
            # A commit that failed after a partial replace is rolled back here;
            # the caller must see "rolled back", not a generic failure.
            code = "ARTIFACT_COMMIT_FAILED_ROLLED_BACK"
        if errors:
            code = "ARTIFACT_ROLLBACK_FAILED"
        _quarantine_artifact_outputs(run_root, code)
        return [], code

    _close_pins(pins, staging_pin)
    shutil.rmtree(staging, ignore_errors=True)
    return committed, None


def _close_pins(pins, staging_pin) -> None:
    for pin in pins:
        try:
            pin.close()
        except Exception:  # noqa: BLE001
            pass
    try:
        staging_pin.close()
    except Exception:  # noqa: BLE001
        pass


def _safe_current_hash(path: Path):
    """Hash a target only when it is a plain regular file (never via a link)."""
    from agenthub_workers import fs_security as fs
    info = fs._lstat(path)
    if info is None:
        return None
    if fs.reparse_kind(path) is not None:
        return None
    if not path.is_file() or int(getattr(info, "st_nlink", 0) or 0) > 1:
        return None
    return _sha256(path)


class _CommitError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Durable active-run index (review issue B: cancel must reach Codex)
# ---------------------------------------------------------------------------

def _active_root() -> Path:
    override = os.environ.get("AGENTHUB_PERSONAL_WORKERS_STATE")
    if override:
        base = Path(override).resolve()
    else:
        from personal import runtime
        base = runtime.workers_root() / "runs"
    return base / "codex_active"


def _process_creation_filetime(pid: int) -> int | None:
    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            creation, _exit, _kernel, _user = (wintypes.FILETIME() for _ in range(4))
            if not kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(_exit),
                                            ctypes.byref(_kernel), ctypes.byref(_user)):
                return None
            return (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _register_active(*, run_id: str, project: Path, run_root: Path, launch_id: str | None,
                     host_instance_id: str, broker_root: Path, broker_state: Path,
                     step_id: str, attempt: int, pid: int | None = None,
                     creation_filetime: int | None = None) -> Path:
    root = _active_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / ("%s.json" % re_safe(run_id))
    atomic_write_json(path, {
        "schema": "agenthub.codex-active-run/1",
        "run_id": run_id,
        "project": str(project),
        "run_root": str(run_root),
        "launch_id": launch_id,
        "host_instance_id": host_instance_id,
        "broker_root": str(broker_root),
        "broker_state": str(broker_state),
        "step_id": step_id,
        "attempt": attempt,
        "pid": pid,
        "creation_filetime": creation_filetime if creation_filetime is not None else _process_creation_filetime(pid or 0),
        "status": "RUNNING",
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    return path


def _update_active(run_id: str, **fields) -> None:
    path = _active_root() / ("%s.json" % re_safe(run_id))
    if not path.is_file():
        return
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    document.update(fields)
    document["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_write_json(path, document)
    except OSError:
        pass


def _clear_active(run_id: str) -> None:
    path = _active_root() / ("%s.json" % re_safe(run_id))
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def re_safe(value: str) -> str:
    """Filesystem-safe run id (the ids are already restricted, keep a guard)."""
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(value))[:120]


def _kill_tree(pid: int, *, expected_creation_filetime: int | None = None) -> dict[str, Any]:
    """Terminate a process tree at OS level; verifies creation time to avoid PID-reuse kills."""
    if not isinstance(pid, int) or pid <= 0:
        return {"killed": False, "detail": "invalid pid"}
    if expected_creation_filetime is not None and os.name == "nt":
        if not _pid_alive(pid, expected_creation_filetime=expected_creation_filetime):
            return {"killed": True, "exit_code": 0, "detail": "process already exited (creation time check)"}
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=20, creationflags=0x08000000,
            )
            return {"killed": completed.returncode == 0,
                    "exit_code": completed.returncode,
                    "detail": ((completed.stdout or "") + (completed.stderr or "")).strip()[:400]}
        import signal

        os.killpg(os.getpgid(pid), signal.SIGKILL)
        return {"killed": True, "exit_code": 0, "detail": "SIGKILL process group"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"killed": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


def _pid_alive(pid: int, *, expected_creation_filetime: int | None = None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                if code.value != 259:  # STILL_ACTIVE
                    return False
                if expected_creation_filetime is not None:
                    creation, _exit, _kernel, _user = (wintypes.FILETIME() for _ in range(4))
                    if kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(_exit),
                                                ctypes.byref(_kernel), ctypes.byref(_user)):
                        actual = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                        if actual != int(expected_creation_filetime):
                            return False
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _write_cancel_marker(run_root: Path, run_id: str, launch_id: str | None,
                         status: str, detail: str | None) -> None:
    try:
        atomic_write_json(Path(run_root) / "CANCEL_REQUEST.json", {
            "schema": "agenthub.external-cancel-request/1",
            "run_id": run_id,
            "launch_id": launch_id,
            "status": status,
            "reason_detail": detail,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
    except OSError:
        pass


def _cancel_codex(run_id: str) -> dict[str, Any] | None:
    """Cancel a Codex launch, in-process or after a restart.

    In-process the exact TASK27 bridge object is reused because its backend
    control handle is the only thing that can terminate the job tree cleanly.
    After a restart the handle is gone, so the durable pid is used with
    ``taskkill /T /F`` (Windows) or a process-group SIGKILL, and the result is
    reported as CANCELLED only after the tree is observed empty.
    """
    path = _active_root() / ("%s.json" % re_safe(run_id))
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if document.get("status") not in {"RUNNING", "PREPARED"}:
        return None
    launch_id = document.get("launch_id")
    run_root = Path(document.get("run_root") or "")
    pid = document.get("pid")
    expected_ft = document.get("creation_filetime")

    def _confirmed(detail: str | None, tree_empty: bool | None) -> dict[str, Any]:
        _update_active(run_id, status="CANCELLED",
                       cancelled_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        _write_cancel_marker(run_root, run_id, launch_id, "CANCELLED", detail)
        return {"status": "CANCELLED", "reason_code": "CANCELLED", "run_id": run_id,
                "launch_id": launch_id, "pid": pid, "tree_empty": tree_empty,
                "reason_detail": detail}

    # 1) Same process: the registered bridge still owns the backend control.
    bridge = _ACTIVE_BRIDGES.get(run_id)
    if bridge is not None and launch_id:
        try:
            response = bridge.cancel({"launch_id": launch_id})
        except Exception as exc:  # noqa: BLE001 - try the next safe path
            response = {"state": "UNKNOWN", "reason_code": "CANCEL_FAILED",
                        "detail": "%s: %s" % (type(exc).__name__, exc)}
        state = str(response.get("state") or response.get("status") or "").upper()
        if response.get("reason_code") in {"PROCESS_EXIT_UNCONFIRMED", "OUTPUT_DRAIN_TIMEOUT"}:
            # A PID check cannot establish that the broker finished draining.
            return {**response, "run_id": run_id, "pid": pid}
        if state == "CANCELLED":
            tree_empty = not _pid_alive(int(pid), expected_creation_filetime=expected_ft) if pid else True
            return _confirmed(str(response.get("detail") or "bridge cancel"), tree_empty)

    # 2) Reconstructed bridge (same durable store, no live control handle).
    if launch_id:
        try:
            from client_integration.broker_bridge import Task27HostBrokerBridge
            from agenthub_workers.host_trust import verify_host_trust
            rebuilt = Task27HostBrokerBridge(
                root=Path(document["broker_root"]),
                state_root=Path(document["broker_state"]),
                host_instance_id=str(document["host_instance_id"]),
                consumer_id="AH-TASK45-CONTROLLER",
                trust_context=verify_host_trust(provider="codex"),
            )
            response = rebuilt.cancel({"launch_id": launch_id})
            state = str(response.get("state") or response.get("status") or "").upper()
            if state == "CANCELLED":
                tree_empty = not _pid_alive(int(pid), expected_creation_filetime=expected_ft) if pid else True
                return _confirmed(str(response.get("detail") or "bridge cancel"), tree_empty)
        except Exception:  # noqa: BLE001 - fall through to OS-level kill
            pass

    # 3) OS-level fallback with a durable pid; verify the tree is gone.
    if pid:
        killed = _kill_tree(int(pid), expected_creation_filetime=expected_ft)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _pid_alive(int(pid), expected_creation_filetime=expected_ft):
            time.sleep(0.2)
        tree_empty = not _pid_alive(int(pid), expected_creation_filetime=expected_ft)
        if killed.get("killed") or tree_empty:
            detail = "process tree terminated at OS level: %s" % killed.get("detail")
            return _confirmed(detail, tree_empty)
        _write_cancel_marker(run_root, run_id, launch_id, "UNCERTAIN",
                             str(killed.get("detail")))
        return {"status": "UNCERTAIN", "reason_code": "CANCEL_TREE_STILL_ALIVE",
                "run_id": run_id, "launch_id": launch_id, "pid": pid,
                "tree_empty": False, "reason_detail": killed.get("detail")}

    _write_cancel_marker(run_root, run_id, launch_id, "UNCERTAIN", "no pid or launch id")
    return {"status": "UNCERTAIN", "reason_code": "CANCEL_NO_LAUNCH_ID",
            "run_id": run_id, "launch_id": launch_id, "pid": None,
            "tree_empty": None, "reason_detail": "launch not yet observed"}


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _blocked_result(step_id: str, attempt: int, reason: str, detail: str,
                    started: float) -> dict[str, Any]:
    return {
        "status": "BLOCKED", "reason_code": reason, "reason_detail": detail,
        "artifacts": [], "stdout_sha256": None, "stderr_sha256": None,
        "launch_fact": None, "outcome_fact": None, "launch_started": False,
        "step_id": step_id, "attempt": attempt,
        "evidence_ref": "task45://%s/%d" % (step_id, attempt),
        "duration_seconds": round(time.monotonic() - started, 3),
    }


def run(request: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    project = Path(request["project"]).resolve()
    step_id = str(request["step_id"])
    attempt = int(request.get("attempt") or 0)
    run_id = str(request["run_id"])
    worker_home = _worker_home(project, step_id)
    worker_home.mkdir(parents=True, exist_ok=True)
    artifact_paths = [str(item) for item in request.get("expected_artifacts") or []]
    before = _expected_before(project, artifact_paths)

    effective = state(project)
    if not effective["available"]:
        record = _blocked_result(step_id, attempt, str(effective["blocker"]),
                                 "Codex failed a local pre-launch capability/login check",
                                 started)
        record.update(project=str(project), artifacts_before=before,
                      artifacts_after=before, model_id="UNKNOWN", usage="UNKNOWN",
                      task45_bridge_version=_BRIDGE_VERSION)
        _write_attempt(worker_home, attempt, record)
        return record

    from agenthub_ext import config as policy_config

    policy = effective["policy"]
    discovery = effective["discovery"]
    worker_project = effective["worker_project"]
    cfg = policy_config.adapter_config(
        policy, worker_project, "codex", discovery,
        model=request.get("model"),
        timeout_seconds=int(request.get("timeout_seconds") or 300),
    )
    if request.get("reasoning_effort"):
        cfg["reasoning_effort"] = request["reasoning_effort"]
    cfg["project_enabled"] = policy_config.codex_gate(policy, worker_project)["enabled"]
    try:
        from agenthub_workers.provider_config import get_provider_override, is_valid_sha256
        override = get_provider_override("codex")
        if is_valid_sha256(override.get("executable_sha256")):
            cfg["executable_sha256"] = str(override["executable_sha256"]).strip().lower()
        if override.get("auth_mode") and not cfg.get("auth_mode"):
            cfg["auth_mode"] = str(override["auth_mode"])
    except Exception:
        pass
    host_trust = effective.get("host_trust")
    if not isinstance(host_trust, dict) or not host_trust.get("ok"):
        from agenthub_workers.host_trust import verify_host_trust
        host_trust = verify_host_trust(provider="codex")
    if not host_trust.get("ok"):
        record = _blocked_result(step_id, attempt,
                                 str(host_trust.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
                                 str(host_trust.get("detail") or "host trust verification failed"),
                                 started)
        _write_attempt(worker_home, attempt, record)
        return record
    state_root = worker_home / "worker_state"
    task = {
        "task_id": "T45-" + hashlib.sha1(str(request["task_id"]).encode("utf-8")).hexdigest()[:16],
        "leader_task_id": str(request["leader_task_id"]),
        "plan_id": str(request["plan_id"]),
        "step_id": step_id,
        "run_id": run_id,
        "attempt_id": str(request["attempt_id"]),
        "client_id": "codex",
        "prompt": str(request["prompt"]),
        "inputs": [],
        "expected_artifacts": artifact_paths,
        "session_id": request.get("session_id"),
        "budget": {"max_launches": 1},
    }
    run_root = state_root / "runs" / run_dir_name(task)

    input_records, input_snapshot = _project_inputs(project, request)
    work_dir = run_root / "work"
    for item in input_records:
        target = work_dir / item["relative_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(item["path"]), target)
        if _sha256(target) != item["sha256"]:
            raise RuntimeError("TASK41 input copy hash mismatch: %s" % item["relative_path"])
    task["inputs"] = [{"path": item["path"], "sha256": item["sha256"]}
                      for item in input_records]

    from client_integration.broker_bridge import Task27HostBrokerBridge
    from agenthub_workers.adapters import create_adapter

    broker_root = project / ".agenthub_personal" / "state" / "broker" / "local_owner"
    broker_state = project / ".agenthub_personal" / "state" / "workers"
    host_instance_id = str(host_trust.get("host_instance_id") or "")
    if not host_instance_id:
        return _blocked_result(
            step_id, attempt, "HOST_INSTANCE_ID_UNVERIFIED",
            "LOCAL_TRUSTED_OWNER Host Trust omitted its measured host instance id",
            started)
    broker = Task27HostBrokerBridge(
        root=broker_root, state_root=broker_state,
        host_instance_id=host_instance_id, consumer_id="AH-TASK45-CONTROLLER",
        trust_context=host_trust,
    )
    adapter = create_adapter("codex", cfg, broker, state_root)
    record = _drive_adapter(adapter, task, project=project, run_id=run_id,
                            step_id=step_id, attempt=attempt,
                            run_root=run_root, host_instance_id=host_instance_id,
                            broker_root=broker_root, broker_state=broker_state,
                            timeout_seconds=int(request.get("timeout_seconds") or 300),
                            bridge=broker, cfg=cfg)

    raw_artifacts = (record.get("artifacts") or {}).get("artifacts") or []
    if isinstance(raw_artifacts, dict):
        raw_artifacts = raw_artifacts.get("artifacts") or []
    state_doc = _read_json(run_root / "state.json")
    state_launch = state_doc.get("launch") or {}
    copied_artifacts: list[dict[str, Any]] = []
    if record.get("status") == "RESULT_READY":
        copied_artifacts, sync_error = _sync_artifacts(
            project, run_root, raw_artifacts, before)
        if sync_error:
            record["status"] = "REJECTED"
            record["reason_code"] = sync_error
            record["reason_detail"] = ("Codex output could not be committed into "
                                       "the project as one batch")
    record["artifacts"] = copied_artifacts
    record["launch_fact"] = state_launch.get("launch_fact")
    record["outcome_fact"] = state_doc.get("outcome")
    record["launch_id"] = state_launch.get("launch_id")
    record["launch_started"] = bool(record["launch_fact"] and state_launch.get("launch_id"))
    record["artifacts_before"] = before
    record["artifacts_after"] = _expected_before(project, artifact_paths)
    record["input_sha256"] = input_snapshot
    record["project"] = str(project)
    record["task45_handoff"] = request.get("task41_handoff")
    record["task46_run_root"] = str(run_root)
    record["evidence_ref"] = "task45://%s/%d" % (step_id, attempt)
    record["duration_seconds"] = round(time.monotonic() - started, 3)
    record["task45_bridge_version"] = _BRIDGE_VERSION
    record["trust_profile"] = host_trust.get("trust_profile")
    record["isolation_claim"] = host_trust.get("isolation_claim")
    record["host_key_id"] = host_trust.get("host_key_id")
    stdout_file = state_doc.get("stdout_path")
    stderr_file = state_doc.get("stderr_path")
    stdout_sha = sha256_file(stdout_file) if stdout_file and Path(str(stdout_file)).is_file() else None
    stderr_sha = sha256_file(stderr_file) if stderr_file and Path(str(stderr_file)).is_file() else None
    record["stdout_sha256"] = stdout_sha
    record["stderr_sha256"] = stderr_sha
    _write_attempt(worker_home, attempt, record)

    from personal.controller.execution import map_worker_result
    mapped = map_worker_result(record)
    if record.get("status") == "TIMEOUT" and record.get("tree_empty") is True:
        mapped["status"] = "TIMEOUT"
        mapped["reason_code"] = "TIMEOUT"
    mapped["stdout_sha256"] = stdout_sha
    mapped["stderr_sha256"] = stderr_sha
    mapped["trust_profile"] = host_trust.get("trust_profile")
    mapped["isolation_claim"] = host_trust.get("isolation_claim")
    mapped["host_key_id"] = host_trust.get("host_key_id")
    mapped["tree_empty"] = record.get("tree_empty")
    return mapped


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_attempt(worker_home: Path, attempt: int, record: dict[str, Any]) -> None:
    try:
        atomic_write_json(worker_home / ("attempt_%02d.json" % attempt), record)
    except OSError:
        pass


def _drive_adapter(adapter, task, *, project: Path, run_id: str, step_id: str,
                   attempt: int, run_root: Path, host_instance_id: str,
                   broker_root: Path, broker_state: Path,
                   timeout_seconds: int, bridge=None, cfg=None) -> dict[str, Any]:
    """prepare -> start -> poll, with a durable active index at start."""
    record: dict[str, Any] = {
        "schema": "agenthub.external-workers.run-evidence/1",
        "client_id": "codex", "adapter_id": getattr(adapter, "adapter_id", None),
        "project": str(project), "status": None, "reason_code": None,
        "reason_detail": None, "queue_seconds": None, "exec_seconds": None,
        "total_seconds": None, "session_id": None, "model_id": None,
        "usage": None, "artifacts": None, "run_root": str(run_root),
        "operation_status": {},
    }
    cfg = cfg or getattr(adapter, "config", {})
    started = time.monotonic()
    try:
        prepared = adapter.prepare(task)
        record["operation_status"]["prepare"] = prepared.get("status")
        if prepared.get("status") != "PREPARED":
            record.update(status=prepared.get("status"), reason_code=prepared.get("reason_code"),
                          reason_detail=prepared.get("reason_detail"))
            return record
        record["queue_seconds"] = round(time.monotonic() - started, 2)
        exec_started = time.monotonic()
        launched = adapter.start(task)
        record["operation_status"]["start"] = launched.get("status")
        record["session_id"] = launched.get("session_id")
        launch = ((launched.get("data") or {}).get("launch")) or {}
        launch_id = launch.get("launch_id")
        if launch_id:
            pid = launch.get("pid")
            _register_active(run_id=run_id, project=project, run_root=run_root,
                             launch_id=launch_id, host_instance_id=host_instance_id,
                             broker_root=broker_root, broker_state=broker_state,
                             step_id=step_id, attempt=attempt, pid=pid)
            if bridge is not None:
                with _ACTIVE_LOCK:
                    _ACTIVE_BRIDGES[run_id] = bridge
        envelope = launched
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if str(envelope.get("status")) not in {"NEW", "PREPARED", "RUNNING"}:
                break
            time.sleep(0.2)
            envelope = adapter.poll(task)
            record["operation_status"]["poll"] = envelope.get("status")
            record["session_id"] = envelope.get("session_id") or record["session_id"]
        if str(envelope.get("status")) in {"NEW", "PREPARED", "RUNNING"}:
            cancel_env = adapter.cancel(task)
            cancel_st = str((cancel_env or {}).get("status") or "").upper()
            if cancel_st == "CANCELLED":
                envelope = {"status": "TIMEOUT", "reason_code": "TIMEOUT",
                            "tree_empty": True,
                            "reason_detail": "deadline elapsed; process tree terminated"}
            else:
                envelope = {"status": "UNCERTAIN", "reason_code": "TIMEOUT",
                            "tree_empty": False,
                            "reason_detail": "deadline elapsed; cancellation requested, reconcile required"}
        record["exec_seconds"] = round(time.monotonic() - exec_started, 2)
        record["status"] = envelope.get("status")
        record["reason_code"] = envelope.get("reason_code")
        record["reason_detail"] = envelope.get("reason_detail")
        obs = ((envelope.get("data") or {}).get("process_observation") or {})
        broker_exited_timeout = (
            record["status"] == "TIMEOUT"
            and "tree_empty" not in envelope
            and obs.get("exit_code") == 124
            and obs.get("timed_out") is True
        )
        if (
            broker_exited_timeout
            or (record["reason_code"] == "PROCESS_EXITED_NONZERO"
                and "exit code 124" in str(record["reason_detail"] or ""))
        ):
            tree_empty = True
            if bridge is not None:
                try:
                    c_res = bridge.cancel(run_id)
                    if isinstance(c_res, dict) and "tree_empty" in c_res:
                        tree_empty = bool(c_res["tree_empty"])
                except Exception:
                    pass
            record["status"] = "TIMEOUT" if tree_empty else "UNCERTAIN"
            record["reason_code"] = "TIMEOUT"
            record["tree_empty"] = tree_empty
            if not record["reason_detail"]:
                record["reason_detail"] = "broker deadline elapsed (exit code 124)"
        if "tree_empty" in envelope:
            record["tree_empty"] = envelope.get("tree_empty")
        data = envelope.get("data") or {}
        report = data.get("client_report") or {}
        record["requested_model"] = cfg.get("model") or "UNKNOWN"
        record["reasoning_effort"] = cfg.get("reasoning_effort") or "UNKNOWN"
        record["reported_model"] = (report.get("reported_model") if isinstance(report, dict) else None) or "UNKNOWN"
        record["model_id"] = record["reported_model"]
        record["usage"] = report.get("usage") if isinstance(report, dict) else None
        record["launch"] = data.get("launch")
        if record["status"] == "RESULT_READY":
            collected = adapter.collect_artifacts(task)
            record["operation_status"]["collect_artifacts"] = collected.get("status")
            record["artifacts"] = collected.get("data") or {}
        record["evidence"] = envelope.get("evidence")
    except Exception as exc:  # noqa: BLE001 - evidence must capture the failure
        record["status"] = "ERROR"
        record["reason_code"] = type(exc).__name__
        record["reason_detail"] = str(exc)[:400]
    finally:
        # An operator cancel may have been applied from another process; the
        # durable marker is authoritative and turns the observed exit into
        # CANCELLED without inventing a success.
        marker = _read_json(run_root / "CANCEL_REQUEST.json")
        if str(marker.get("status") or "").upper() == "CANCELLED":
            record["status"] = "CANCELLED"
            record["reason_code"] = "CANCELLED"
            record["reason_detail"] = marker.get("reason_detail")
        record["total_seconds"] = round(time.monotonic() - started, 2)
        if record.get("status") in {"RESULT_READY", "FAILED", "REJECTED",
                                   "CANCELLED", "TIMEOUT", "UNCERTAIN", "ERROR", "BLOCKED"}:
            _update_active(run_id, status=str(record.get("status")),
                           finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        with _ACTIVE_LOCK:
            _ACTIVE_BRIDGES.pop(run_id, None)
    return record


def cancel(run_id: str) -> dict[str, Any] | None:
    """Public hook used by ``bridge.cancel_active`` after the local lookup."""
    with _ACTIVE_LOCK:
        return _cancel_codex(run_id)


__all__ = ["run", "cancel", "state", "invalidate", "re_safe"]
