# -*- coding: utf-8 -*-
"""Project registry projection: S03 (owner) -> S02 view / N02 execution.

There is one project authority (S03 catalog).  S02 and N02 do not keep a
competing registry; this module *projects* S03's active projects into their
read models, and writes the minimal ``project.json`` marker only inside the
S03-managed copy (never into the user's source folder).
"""
from __future__ import annotations

import json
import os
import shutil
import stat as stat_module
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import data_root

MAX_VIEW_FILES = 5000
MAX_VIEW_BYTES = 64 * 1024 * 1024
MAX_SINGLE_FILE_BYTES = 4 * 1024 * 1024
_BRIEF_REL = "docs/agenthub_project_brief.md"


def n02_id(project_id: str) -> str:
    """N02 protocol wants lowercase dash words; S03 ids use underscores."""
    text = str(project_id or "")
    if text == "v030-demo":
        return "v030-demo"
    return "s03-" + text.replace("_", "-").lower()


def from_n02_id(value: str) -> str:
    text = str(value)
    if text.startswith("s03-"):
        return text[4:].replace("-", "_")
    return text


def view_root(project_id: str) -> Path:
    """N02 only accepts content under a fixed ``files/`` directory.

    S03 keeps the real copy in its own layout, so the integration layer
    materialises a bounded, secret-excluded read model under the data root
    instead of rewriting the S03-managed tree.
    """
    if str(project_id) == "v030-demo":
        demo_dir = data_root.root() / "projects" / "v030-demo"
        if (demo_dir / "files").is_dir():
            return demo_dir
    return data_root.root() / "projects" / "_n02_views" / n02_id(project_id)


def _is_reparse_or_link(info) -> bool:
    if stat_module.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & 0x400)


def _collect_safe_files(src: Path) -> tuple[dict[str, tuple[int, int, Path]], dict[str, int]]:
    """Collect bounded, secret-free, symlink-free files from S03 project root."""
    from agenthub_projects import scanner
    desired: dict[str, tuple[int, int, Path]] = {}
    skipped = {"secret": 0, "excluded_dir": 0, "reparse": 0, "large_file": 0, "limit": 0}
    total_bytes = 0
    stack: list[tuple[Path, str]] = [(src, "")]
    while stack:
        current, rel_dir = stack.pop()
        try:
            entries = sorted(os.scandir(str(current)), key=lambda item: item.name.lower())
        except OSError:
            continue
        for entry in entries:
            rel = ("%s/%s" % (rel_dir, entry.name)) if rel_dir else entry.name
            try:
                info = os.lstat(entry.path)
            except OSError:
                continue
            if _is_reparse_or_link(info):
                skipped["reparse"] += 1
                continue
            lower = entry.name.lower()
            if stat_module.S_ISDIR(info.st_mode):
                if lower == ".agenthub" or lower in scanner.EXCLUDED_DIR_CATEGORY:
                    skipped["excluded_dir"] += 1
                    continue
                stack.append((Path(entry.path), rel))
                continue
            if not stat_module.S_ISREG(info.st_mode):
                continue
            if rel == "project.json":
                continue
            if scanner._is_secret(entry.name):
                skipped["secret"] += 1
                continue
            if info.st_size > MAX_SINGLE_FILE_BYTES or scanner._is_large_artifact(entry.name, info.st_size):
                skipped["large_file"] += 1
                continue
            if len(desired) >= MAX_VIEW_FILES or total_bytes + info.st_size > MAX_VIEW_BYTES:
                skipped["limit"] += 1
                continue
            desired[rel] = (int(info.st_size), int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1e9))), Path(entry.path))
            total_bytes += int(info.st_size)
    return desired, skipped


def _check_s03_read_grant(project_id: str) -> dict:
    from agenthub_projects import grants
    return grants.check_access(project_id, need="read")


def _sync_view(row: dict) -> str:
    pid = str(row["project_id"])
    access = _check_s03_read_grant(pid)
    if not access.get("allowed"):
        dst = view_root(pid)
        if "_n02_views" in dst.parts and (dst / "files").exists():
            shutil.rmtree(dst / "files", ignore_errors=True)
        raise PermissionError("%s: %s" % (access.get("code", "S03_GRANT_REQUIRED"),
                                          access.get("reason", "S03 授权无效")))

    src = Path(row["path"])
    dst = view_root(pid)
    if pid == "v030-demo" and dst.resolve() == src.resolve() and (dst / "files").is_dir():
        return (Path("projects") / "v030-demo").as_posix()

    files = dst / "files"
    desired, skipped = _collect_safe_files(src)
    goal_text = str(row.get("goal") or row.get("display_name") or pid).strip()
    is_synthetic = bool(row.get("synthetic"))
    grant_id = str(access.get("grant_id") or "")

    manifest_path = dst / ".view_manifest.json"
    sig_files = {rel: [meta[0], meta[1]] for rel, meta in sorted(desired.items())}
    signature = {
        "files": sig_files,
        "goal": goal_text,
        "display_name": row.get("display_name") or pid,
        "synthetic": is_synthetic,
        "grant_id": grant_id,
    }
    try:
        prev = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = None
    if prev == signature and (dst / "project.json").is_file() and files.is_dir():
        return (Path("projects") / "_n02_views" / n02_id(pid)).as_posix()

    files.mkdir(parents=True, exist_ok=True)
    # Remove stale files not in desired
    has_text_input = any(rel.lower().endswith((".md", ".txt")) for rel in desired)
    keep_set = set(desired.keys())
    if not has_text_input:
        keep_set.add(_BRIEF_REL)
    for existing in sorted(files.rglob("*"), reverse=True):
        rel = existing.relative_to(files).as_posix()
        if existing.is_file() and rel not in keep_set:
            try:
                existing.unlink()
            except OSError:
                pass
        elif existing.is_dir() and not any(existing.iterdir()):
            try:
                existing.rmdir()
            except OSError:
                pass

    # Incremental copy for added/changed files
    prev_files = (prev or {}).get("files") or {}
    for rel, (size, mtime_ns, src_file) in desired.items():
        target = files / rel
        if target.is_file() and prev_files.get(rel) == [size, mtime_ns]:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, target)

    if not has_text_input:
        brief = files / _BRIEF_REL
        brief.parent.mkdir(parents=True, exist_ok=True)
        brief.write_text(
            "# %s\n\n"
            "Project ID: %s\n"
            "Stack: %s\n"
            "Goal: %s\n\n"
            "Generated by AgentHub projection view for L0 intake.\n"
            % (row.get("display_name") or pid, pid,
               row.get("stack") or "unknown", goal_text),
            encoding="utf-8", newline="\n")

    marker = {
        "schema": "agenthub.n02.project/1",
        "project_id": n02_id(pid),
        "name": row["display_name"],
        "content_root": "files",
        "goal": goal_text,
        "note": "bounded secret-excluded projection from S03 catalog",
        "s03_project_id": pid,
        "grant_id": grant_id,
        "excluded": skipped,
        "workflow": {
            "enabled": True,
            "synthetic": is_synthetic,
            "s03_authorized": True,
            "fake_workers_only": False,
            "allow_local_execution": True,
            "templates": ["A_quick_fix", "B_parallel_dev",
                          "C_software_testing", "D_release"],
        },
    }
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "project.json").write_text(
        json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_path.write_text(
        json.dumps(signature, ensure_ascii=False, indent=2), encoding="utf-8")
    return (Path("projects") / "_n02_views" / n02_id(pid)).as_posix()


def catalog_path() -> Path:
    return data_root.root() / "s03" / "catalog.json"


def load_catalog() -> list:
    try:
        doc = json.loads(catalog_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    rows = []
    raw = doc.get("projects") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    for item in raw:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "active").lower() not in ("active", "registered"):
            continue
        target = ((item.get("target") or {}).get("path") or "").strip()
        if not target:
            continue
        rows.append({
            "project_id": item.get("project_id"),
            "n02_id": n02_id(item.get("project_id") or ""),
            "display_name": item.get("display_name") or item.get("project_id"),
            "path": str(Path(target)),
            "goal": item.get("goal") or "",
            "synthetic": bool(item.get("synthetic")),
            "origin": item.get("origin") or "s03_import",
            "stack": (item.get("stack") or {}).get("primary") or "",
            "source": "s03-catalog",
        })
    return rows


def augment_configured(projects_map: dict) -> list:
    """Read-only: map S03 projects into the read-model map without writing disk."""
    added = []
    for row in load_catalog():
        pid = row["n02_id"]
        if not pid:
            continue
        if pid not in projects_map:
            added.append(pid)
        projects_map[pid] = view_root(row["project_id"])
    return added


def ensure_view_fresh(project_id: str) -> dict:
    """Explicit write-side sync for a single S03 project before draft/task work."""
    return sync_n02(project_id)


def marker_for(project_id: str) -> dict:
    wanted = from_n02_id(project_id)
    for row in load_catalog():
        if row["project_id"] in (project_id, wanted):
            return {
                "schema": "agenthub.n02.project/1",
                "project_id": n02_id(row["project_id"]),
                "s03_project_id": row["project_id"],
                "name": row["display_name"],
                "content_root": "files",
                "goal": row["goal"],
                "created_at": "",
                "note": "projected from S03 catalog (read-only view)",
            }
    return {}


def find_project(project_id: str) -> dict:
    wanted = from_n02_id(project_id)
    for row in load_catalog():
        if row["project_id"] in (project_id, wanted):
            return row
    return {}


def ensure_marker(project_id: str) -> dict:
    """Create ``project.json`` in the S03-managed copy if it is missing."""
    row = find_project(project_id)
    if not row:
        return {"ok": False, "code": "S03_PROJECT_UNKNOWN"}
    root = Path(row["path"])
    if not data_root.is_inside(data_root.root(), root):
        return {"ok": False, "code": "S03_TARGET_OUTSIDE_DATA_ROOT"}
    marker = root / "project.json"
    if marker.is_file():
        return {"ok": True, "state": "kept", "path": str(marker)}
    doc = marker_for(project_id)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return {"ok": True, "state": "created", "path": str(marker)}


# ---------------------------------------------------------------------------
# N02 allowlist projection (AD06 / AA01 B3)
#
# N02 keeps one allowlist, ``config/n02.json``.  It is not a second registry:
# it is the file ``src/n02/config.py::project_root`` already reads, and S03
# remains the only project authority.  ``sync_n02`` writes that file; nothing
# here mints an id (``n02_id`` / ``from_n02_id`` already map one id space to the
# other).
# ---------------------------------------------------------------------------

SYNC_SCHEMA = "agenthub.s03.n02-sync/1"
_LOCK_NAME = ".n02-sync.lock"
_LOCK_TIMEOUT = 30.0
_STALE_LOCK_SECONDS = 120.0
_LOCK_DEAD_GRACE = 2.0
_LOCK_HARD_STALE_SECONDS = 6 * 3600.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def n02_config_path() -> Path:
    """The exact file N02 reads: ``AGENTHUB_N02_CONFIG``, else the data root."""
    value = str(os.environ.get("AGENTHUB_N02_CONFIG") or "").strip().strip('"')
    if value:
        return Path(value).expanduser().resolve()
    return data_root.root() / "config" / "n02.json"


def to_n02_id(value: str) -> str:
    """Accept either id space (``prj_x`` or ``s03-prj-x``) and return N02's."""
    text = str(value or "")
    return text if text.startswith("s03-") else n02_id(text)


def _write_json_atomic(path: Path, payload: dict) -> None:
    tmp = path.with_name("%s.tmp.%d.%s" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(str(tmp), str(path))


def _lock_token() -> str:
    return "%d %.6f" % (os.getpid(), time.time())


def _read_lock(lock: Path) -> tuple[str, int]:
    try:
        text = lock.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return "", 0
    parts = text.split()
    pid = int(parts[0]) if parts and parts[0].isdigit() else 0
    return text, pid


def _pid_alive(pid: int) -> bool:
    """Is that pid a live process?  Never signals it.

    ``os.kill(pid, 0)`` is not a probe on Windows: any signal other than
    CTRL_C/CTRL_BREAK terminates the target, so liveness is read with
    OpenProcess/GetExitCodeProcess instead.  Unknown answers count as alive so a
    lock is held to timeout rather than reclaimed by mistake.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: it exists
            try:
                code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - probe failure must not free a live lock
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _reclaimable(lock: Path) -> tuple[bool, str]:
    """Return ``(may_reclaim, observed_text)`` for a lock this writer did not create.

    Reclaim only when the owner process is gone (crash recovery) or when the
    file is so old that the pid check cannot be trusted (pid reuse).  A live
    owner is never reclaimed: a projection that legitimately holds the lock
    longer than the old 120s window must make the waiter time out, not admit a
    second writer into the read-modify-write.
    """
    text, pid = _read_lock(lock)
    try:
        age = time.time() - lock.stat().st_mtime
    except OSError:
        return False, text
    if age > _LOCK_HARD_STALE_SECONDS:
        return True, text
    if pid and not _pid_alive(pid) and age > _LOCK_DEAD_GRACE:
        return True, text
    return False, text


def _release_own_lock(lock: Path, token: str) -> None:
    """Unlink the lock only when it still carries this writer's token."""
    try:
        current = lock.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return
    if current != token:
        return
    try:
        lock.unlink()
    except OSError:
        pass


@contextmanager
def _sync_lock(timeout: float = _LOCK_TIMEOUT):
    """Cross-process lock around the n02.json read-modify-write.

    Without it two imports both read the file, both write it, and one entry
    silently disappears; and one projection would ``rmtree`` a view the other is
    still copying into.  The lock covers the view copy as well, deliberately:
    the cheap case (one small catalog row) does not need to be parallel.

    C2 (AD05): the previous reclaim rule was purely mtime based, so a live
    projection holding the lock for more than ``_STALE_LOCK_SECONDS`` could have
    its lock unlinked by a waiter and two writers could enter at once.  Reclaim
    now requires a dead owner (or an implausibly old file), and release only
    removes a lock that still holds this writer's token.
    """
    config = n02_config_path()
    lock = config.with_name(_LOCK_NAME)
    lock.parent.mkdir(parents=True, exist_ok=True)
    token = _lock_token()
    deadline = time.time() + timeout
    handle = None
    while True:
        try:
            handle = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(handle, token.encode("utf-8"))
            except OSError:
                pass
            break
        except FileExistsError:
            may_reclaim, observed = _reclaimable(lock)
            if may_reclaim:
                now_text, _pid = _read_lock(lock)
                if now_text == observed:
                    try:
                        lock.unlink()
                    except OSError:
                        pass
                time.sleep(0.01)
                continue
            if time.time() >= deadline:
                raise TimeoutError("N02_SYNC_LOCK_TIMEOUT: %s" % lock)
            time.sleep(0.05)
    try:
        yield config
    finally:
        if handle is not None:
            try:
                os.close(handle)
            except OSError:
                pass
        _release_own_lock(lock, token)


def _failure(row: dict, code: str, error: str) -> dict:
    return {"project_id": row.get("n02_id"), "s03_project_id": row.get("project_id"),
            "ok": False, "code": code, "error": error}


def sync_n02(project_id: str | None = None) -> dict:
    """Project active S03 projects into the single N02 allowlist.

    ``project_id`` (either id space) limits the work to that one project - which
    is what an import needs.  Omitting it re-projects the whole catalog and is
    the reconcile/retry path.

    Contract:
      * never raises for an expected failure; the caller gets a dict with
        ``ok``, a ``code`` and per-project ``failed[]``;
      * one bad project never aborts the others (partial success is reported);
      * nothing is written when nothing could be projected, so a failure cannot
        leave a half-registered project that later looks runnable;
      * ``project_count`` reflects the file that was actually persisted.
    """
    selected = str(project_id or "").strip()
    wanted_n02 = to_n02_id(selected) if selected else ""
    rows = load_catalog()
    if selected:
        wanted_s03 = from_n02_id(wanted_n02)
        rows = [row for row in rows if row.get("project_id") in
                (selected, wanted_s03, wanted_n02)]
        if not rows:
            return {"schema": SYNC_SCHEMA, "ok": False, "code": "S03_PROJECT_UNKNOWN",
                    "project_id": wanted_n02, "failed": [], "added": [], "kept": [],
                    "synced": [], "config": str(n02_config_path()),
                    "error": "S03 catalog has no active project %r" % selected,
                    "at": _now()}
    config = n02_config_path()
    try:
        with _sync_lock() as config:
            if not config.is_file():
                return {"schema": SYNC_SCHEMA, "ok": False, "code": "N02_CONFIG_MISSING",
                        "project_id": wanted_n02 or None, "failed": [], "added": [],
                        "kept": [], "synced": [], "config": str(config),
                        "error": "N02 allowlist not found: %s" % config,
                        "retry": "python -m agenthub_projects refresh", "at": _now()}
            try:
                doc = json.loads(config.read_text(encoding="utf-8-sig"))
            except ValueError as exc:
                return {"schema": SYNC_SCHEMA, "ok": False, "code": "N02_CONFIG_JSON",
                        "project_id": wanted_n02 or None, "failed": [], "added": [],
                        "kept": [], "synced": [], "config": str(config),
                        "error": "N02 allowlist is not valid JSON: %s" % exc,
                        "retry": "python -m agenthub_projects refresh", "at": _now()}
            if not isinstance(doc, dict):
                return {"schema": SYNC_SCHEMA, "ok": False, "code": "N02_CONFIG_JSON",
                        "project_id": wanted_n02 or None, "failed": [], "added": [],
                        "kept": [], "synced": [], "config": str(config),
                        "error": "N02 allowlist must be one JSON object",
                        "retry": "python -m agenthub_projects refresh", "at": _now()}
            root = data_root.root()
            projects = doc.setdefault("projects", {})
            added, kept, synced, failed = [], [], [], []
            for row in rows:
                pid = row["n02_id"]
                try:
                    rel_view = _sync_view(row)
                except PermissionError as exc:
                    failed.append(_failure(row, "S03_GRANT_REVOKED", str(exc)))
                    continue
                except Exception as exc:  # noqa: BLE001 - one row must not kill the batch
                    failed.append(_failure(row, "N02_VIEW_SYNC_FAILED",
                                           "%s: %s" % (type(exc).__name__, exc)))
                    continue
                rel = os.path.relpath(view_root(row["project_id"]), str(root)).replace("\\", "/")
                if rel.startswith(".."):
                    failed.append(_failure(row, "S03_TARGET_OUTSIDE_DATA_ROOT",
                                           "projected view escapes the data root: %s" % rel))
                    continue
                (kept if pid in projects else added).append(pid)
                projects[pid] = {"root": rel_view or rel}
                synced.append(pid)
            write_error = ""
            if synced:
                try:
                    _write_json_atomic(config, doc)
                except OSError as exc:
                    write_error = "%s: %s" % (type(exc).__name__, exc)
                    for row in rows:
                        if row["n02_id"] in synced:
                            failed.append(_failure(row, "N02_CONFIG_WRITE_FAILED", write_error))
                    synced, added, kept = [], [], []
            result = {"schema": SYNC_SCHEMA, "ok": not failed,
                      "project_id": wanted_n02 or None, "added": added, "kept": kept,
                      "synced": synced, "failed": failed,
                      "config": str(config),
                      "project_count": _disk_project_count(config),
                      "at": _now()}
            if failed:
                result["code"] = failed[0]["code"]
                result["retry"] = "fix the reported cause, then run: python -m agenthub_projects refresh"
                result["error"] = "; ".join(item["error"] for item in failed[:3])
            return result
    except TimeoutError as exc:
        return {"schema": SYNC_SCHEMA, "ok": False, "code": "N02_SYNC_LOCK_TIMEOUT",
                "project_id": wanted_n02 or None, "failed": [], "added": [], "kept": [],
                "synced": [], "config": str(config), "error": str(exc),
                "retry": "python -m agenthub_projects refresh", "at": _now()}


def _disk_project_count(config: Path) -> int:
    """Count the allow-list entries that are actually on disk.

    A failed write must not be reported as a bigger list than the file holds -
    that would be the same "looks ready but is not" failure this fix removes.
    """
    try:
        doc = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    projects = doc.get("projects") if isinstance(doc, dict) else None
    return len(projects) if isinstance(projects, dict) else 0


def is_registered(project_id: str) -> dict:
    """Read-only: is this project in the allowlist N02 will actually enforce?"""
    pid = to_n02_id(project_id)
    config = n02_config_path()
    if not config.is_file():
        return {"registered": False, "project_id": pid, "config": str(config),
                "code": "N02_CONFIG_MISSING"}
    try:
        doc = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"registered": False, "project_id": pid, "config": str(config),
                "code": "N02_CONFIG_JSON", "error": "%s: %s" % (type(exc).__name__, exc)}
    entries = doc.get("projects") if isinstance(doc, dict) else None
    entries = entries or {}
    # A project that is not an S03 import (e.g. the seeded ``v030-demo``) is
    # registered under its own literal name, so try the raw value before the
    # derived alias - otherwise the guard would flag a healthy project.
    for candidate in (str(project_id), pid):
        entry = entries.get(candidate)
        if entry is not None:
            return {"registered": True, "project_id": candidate,
                    "root": (entry or {}).get("root"), "config": str(config)}
    return {"registered": False, "project_id": pid, "root": None,
            "config": str(config)}
