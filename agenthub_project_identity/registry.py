# -*- coding: utf-8 -*-
"""Adapter over the one existing AgentHub Project Registry.

There is exactly one production registry: the Panel registry file
``<panel_state>/projects.json`` (schema ``agenthub.panel.projects/1``) that
``personal.workbench`` has always used.  This module does not create a second
table; it reads and writes the same file, extends each entry with the identity
fields (project_id / state_root / workspace_root / kind / origin), and keeps
legacy entries readable by assigning a deterministic id on first touch.

Concurrency: every read takes the same cross-process byte lock for the
duration of one snapshot (Windows has no shared byte lock, so a short
exclusive "read lease" is used) and every write takes it for the
read-modify-replace.  A writer also retries ``os.replace`` with bounded
backoff, because a process outside this module (Panel, approval reader, any
older build) may still hold the target open without FILE_SHARE_DELETE.
Each writer uses its own temp name, so two writers can never truncate each
other's staging file.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Iterable

from . import paths
from .errors import (Ambiguous, DuplicateName, IdentityBusy, IdentityConflict,
                     RegistryBusy, RegistryError)

SCHEMA = "agenthub.panel.projects/1"
IDENTITY_SCHEMA = "agenthub.project-identity/1"
MARKER_DIR = ".agenthub_personal"
MARKER_NAME = "project_identity.json"
STATE_NAME = ".agenthub_personal"

LOCK_TIMEOUT = float(os.environ.get("AGENTHUB_REGISTRY_LOCK_TIMEOUT", "30"))
REPLACE_TIMEOUT = float(os.environ.get("AGENTHUB_REGISTRY_REPLACE_TIMEOUT", "20"))
REPLACE_BACKOFF_MIN = 0.005
REPLACE_BACKOFF_MAX = 0.05

# Windows sharing/lock violations, plus POSIX permission-denied on a busy file.
_RETRY_WINERRORS = (5, 32, 33)

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def default_panel_state() -> Path:
    """Resolve the panel state directory exactly like ``personal.runtime``.

    No implicit historical root: an undeclared data root is a refusal.
    """
    if str(os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() == "test":
        from agenthub_data_root import resolve
        return resolve("identity") / "panel" / "state"
    try:
        from personal import runtime as _runtime
        return Path(_runtime.panel_state())
    except Exception:  # pragma: no cover - standalone import (tests/tools)
        root = os.environ.get("AGENTHUB_DATA_DIR")
        if root:
            return Path(root) / "panel" / "state"
        from agenthub_data_root import resolve
        return resolve("identity") / "panel" / "state"


def new_project_id() -> str:
    return "prj_" + secrets.token_hex(6)


def legacy_project_id(path: str) -> str:
    """Deterministic id for a pre-existing entry that never had one."""
    digest = hashlib.sha256(paths.norm_key(path).encode("utf-8")).hexdigest()
    return "prj_" + digest[:12]


def state_key(value: str | Path) -> str:
    """Comparison key for one state root (NFC + normpath + case-folded)."""
    text = unicodedata.normalize("NFC", paths.clean(value))
    return os.path.normcase(os.path.normpath(text))


def canonical_root(value: str | Path) -> str:
    """On-disk spelling of an existing root (Windows preserves real case).

    Only new rows adopt this; an existing marker/row keeps its exact string so
    approval bindings and marker hashes stay byte-identical.
    """
    text = unicodedata.normalize("NFC", paths.clean(value))
    try:
        return os.path.realpath(text)
    except OSError:
        return text


def state_identity(value: str | Path) -> str:
    """Stable audit hash of the canonical state root."""
    text = state_key(value)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _FileLock:
    """Cross-process byte lock with same-thread re-entrance and a deadline.

    Two threads of one process queue on a ``threading.Lock`` first: on Windows
    a byte lock is held by the handle, so a second handle would fail just like
    another process.  The same thread that already owns the key re-enters
    without touching the OS, which keeps ``init -> register -> ensure_record``
    from deadlocking on itself.
    """

    _local = threading.local()
    _mutex_guard = threading.Lock()
    _mutex: dict[str, threading.Lock] = {}

    def __init__(self, path: Path, *, timeout: float | None = None,
                 purpose: str = "", owner_meta: dict | None = None,
                 error_cls: type = RegistryBusy):
        self.path = Path(path)
        self.key = os.path.normcase(os.path.abspath(str(self.path)))
        self.timeout = float(LOCK_TIMEOUT if timeout is None else timeout)
        self.purpose = purpose
        self.owner_meta = owner_meta or {}
        self.owner_path = self.path.with_name(self.path.name + ".owner")
        self.error_cls = error_cls
        self.handle = None
        self.acquired = False

    # ------------------------------------------------------------ thread map
    def _held(self) -> dict:
        held = getattr(_FileLock._local, "held", None)
        if held is None:
            held = _FileLock._local.held = {}
        return held

    @classmethod
    def held_by_current_thread(cls, path: str | Path) -> bool:
        key = os.path.normcase(os.path.abspath(str(path)))
        return key in getattr(cls._local, "held", {})

    @classmethod
    def _mutex_for(cls, key: str) -> threading.Lock:
        with cls._mutex_guard:
            mutex = cls._mutex.get(key)
            if mutex is None:
                mutex = cls._mutex[key] = threading.Lock()
            return mutex

    # --------------------------------------------------------------- owner
    def _write_owner(self, state: str) -> None:
        if not self.purpose:
            return
        payload = {"schema": "agenthub.registry.lock/1", "purpose": self.purpose,
                   "owner_pid": os.getpid(), "owner_thread": threading.get_ident(),
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "state": state}
        payload.update(self.owner_meta)
        temp = self.owner_path.with_name(self.owner_path.name + ".%d.tmp" % os.getpid())
        try:
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
            os.replace(temp, self.owner_path)
        except OSError:
            try:
                temp.unlink()
            except OSError:
                pass

    def _holder(self) -> dict:
        try:
            document = json.loads(self.owner_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return document if isinstance(document, dict) else {}

    def __enter__(self):
        held = self._held()
        entry = held.get(self.key)
        if entry is not None:
            entry["depth"] += 1
            self.acquired = True
            return self

        mutex = self._mutex_for(self.key)
        started = time.monotonic()
        if not mutex.acquire(timeout=self.timeout):
            raise self.error_cls(
                "registry lock busy: %s" % self.path, path=str(self.path),
                retryable=True, waited_ms=int((time.monotonic() - started) * 1000),
                holder=self._holder() or None)

        deadline = started + self.timeout
        handle = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")
            delay = REPLACE_BACKOFF_MIN
            while True:
                try:
                    handle.seek(0)
                    if msvcrt is not None:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:  # noqa: PERF203 - bounded retry
                    if time.monotonic() >= deadline:
                        raise self.error_cls(
                            "registry lock busy: %s" % self.path, path=str(self.path),
                            retryable=True,
                            waited_ms=int((time.monotonic() - started) * 1000),
                            holder=self._holder() or None,
                            last_error="%s: %s" % (type(exc).__name__, exc)) from exc
                    time.sleep(delay)
                    delay = min(delay * 1.6, REPLACE_BACKOFF_MAX)
            self.handle = handle
            self.acquired = True
            held[self.key] = {"depth": 1, "lock": self, "mutex": mutex}
            self._write_owner("held")
            return self
        except BaseException:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            mutex.release()
            raise

    def __exit__(self, exc_type, exc, tb):
        entry = self._held().get(self.key)
        if entry is None:
            return False
        entry["depth"] -= 1
        if entry["depth"] > 0:
            return False
        self._held().pop(self.key, None)
        try:
            self._write_owner("released")
        except Exception:  # noqa: BLE001 - diagnostics only
            pass
        handle = self.handle
        try:
            if handle is not None:
                handle.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            if handle is not None:
                handle.close()
                self.handle = None
            entry["mutex"].release()
            self.acquired = False
        return False


def _is_retryable_replace_error(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    if winerror is not None:
        return winerror in _RETRY_WINERRORS
    return isinstance(exc, PermissionError)


def replace_with_retry(source: str | Path, target: str | Path, *,
                       timeout: float | None = None, label: str = "") -> None:
    """``os.replace`` with bounded backoff for a foreign open handle.

    A reader that opened the target without FILE_SHARE_DELETE makes the
    replace fail with WinError 5.  Cooperative readers take the byte lock and
    hold it only for a snapshot; this retry covers everyone else.  When the
    wait budget is exhausted the failure is reported as ``E_REGISTRY_BUSY``
    (retryable), never hidden as a successful write.
    """
    source = Path(source)
    target = Path(target)
    started = time.monotonic()
    deadline = started + float(REPLACE_TIMEOUT if timeout is None else timeout)
    delay = REPLACE_BACKOFF_MIN
    last: OSError | None = None
    while True:
        try:
            os.replace(str(source), str(target))
            return
        except OSError as exc:
            if not _is_retryable_replace_error(exc):
                raise
            last = exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RegistryBusy(
                    "registry file is held open by another process: %s" % target,
                    path=str(target), retryable=True,
                    waited_ms=int((time.monotonic() - started) * 1000),
                    last_error="%s: %s" % (type(exc).__name__, exc),
                    winerror=getattr(exc, "winerror", None),
                    label=label or None) from exc
            time.sleep(min(delay, remaining))
            delay = min(delay * 1.6, REPLACE_BACKOFF_MAX)


class Registry:
    """Read/modify the shared panel registry document."""

    def __init__(self, path: str | Path | None = None, *, state_dir: str | Path | None = None):
        if path is not None:
            self.path = Path(path)
        else:
            base = Path(state_dir) if state_dir else default_panel_state()
            self.path = base / "projects.json"
        self.lock_path = self.path.with_suffix(".lock")
        self._thread_lock = threading.RLock()
        self.recovered_from: str | None = None

    # ---------------------------------------------------------------- read
    def _read_unlocked(self) -> dict:
        if not self.path.is_file():
            return {"schema": SCHEMA, "projects": [], "current": None}
        try:
            text = self.path.read_text(encoding="utf-8-sig")
            doc = json.loads(text)
        except (OSError, ValueError):
            backup = self.path.with_name(
                "%s.corrupt.%d.%d.json" % (self.path.stem, int(time.time()), os.getpid()))
            try:
                replace_with_retry(self.path, backup, timeout=min(3.0, REPLACE_TIMEOUT),
                                   label="corrupt-quarantine")
                self.recovered_from = str(backup)
            except (OSError, RegistryError):
                # Leave the corrupt file in place instead of pretending it was
                # quarantined; the next successful write replaces it and the
                # caller still sees ``ok`` with no invented rows.
                self.recovered_from = None
            return {"schema": SCHEMA, "projects": [], "current": None}
        if not isinstance(doc, dict):
            return {"schema": SCHEMA, "projects": [], "current": None}
        doc.setdefault("schema", SCHEMA)
        if not isinstance(doc.get("projects"), list):
            doc["projects"] = []
        return doc

    def read(self) -> dict:
        """One coherent snapshot under the registry byte lock.

        The lock is an exclusive read lease only because Windows byte locks
        have no shared mode; it is held for the duration of the read and
        released before the result is returned, so a concurrent
        ``os.replace`` never sees the target open.
        """
        with self._thread_lock:
            if _FileLock.held_by_current_thread(self.lock_path):
                return self._read_unlocked()
            with _FileLock(self.lock_path):
                return self._read_unlocked()

    def _write_unlocked(self, doc: dict) -> None:
        doc["schema"] = SCHEMA
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name("%s.%d.%s.tmp"
                                   % (self.path.name, os.getpid(), secrets.token_hex(4)))
        text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        try:
            with open(temp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            replace_with_retry(temp, self.path, label="registry")
        finally:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------- records
    def entries(self, *, ensure_ids: bool = False) -> list:
        """Normalized entries.  ``ensure_ids`` persists legacy ids once."""
        doc = self.read()
        rows = [self._normalize(e) for e in doc.get("projects", []) if isinstance(e, dict)]
        if ensure_ids and any(r.get("_needs_identity") for r in rows):
            rows = self._assign_legacy_ids()
        return rows

    @staticmethod
    def _normalize(entry: dict) -> dict:
        row = dict(entry)
        state = paths.norm_display(row.get("state_root") or row.get("path") or "")
        workspace = paths.norm_display(row.get("workspace_root") or "")
        row["state_root"] = state
        row["workspace_root"] = workspace or state
        row.setdefault("display_name", Path(state).name if state else "")
        row.setdefault("kind", "managed")
        row.setdefault("origin", "legacy")
        row.setdefault("registered", True)
        if not row.get("project_id"):
            row["project_id"] = legacy_project_id(state or row.get("path") or "")
            row["_needs_identity"] = True
        row.setdefault("aliases", [])
        return row

    def _assign_legacy_ids(self) -> list:
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            changed = False
            for entry in doc.get("projects", []):
                if not isinstance(entry, dict):
                    continue
                if entry.get("project_id"):
                    continue
                state = paths.norm_display(entry.get("state_root") or entry.get("path") or "")
                entry["project_id"] = legacy_project_id(state)
                entry.setdefault("state_root", state)
                entry.setdefault("workspace_root", paths.norm_display(entry.get("workspace_root") or state))
                entry.setdefault("kind", "managed")
                entry.setdefault("origin", "legacy")
                entry.setdefault("registered", True)
                entry["updated_at"] = _now()
                changed = True
            if changed:
                self._write_unlocked(doc)
            return [self._normalize(e) for e in doc.get("projects", []) if isinstance(e, dict)]

    def find_by_id(self, project_id: str) -> dict | None:
        key = (project_id or "").strip().lower()
        if not key:
            return None
        rows = self.entries()
        for row in rows:
            if str(row.get("project_id", "")).lower() == key:
                return row
        # Read-only compatibility lookup: a persisted alias (legacy U07/S03 id)
        # resolves to the canonical row and never mints a second project.
        hits = [row for row in rows
                if key in {str(a).lower() for a in (row.get("aliases") or []) if a}]
        distinct = {str(row.get("project_id")): row for row in hits}
        if len(distinct) > 1:
            raise Ambiguous("旧身份 %s 同时对应多个项目，请改用 project_id 或 state_root"
                            % project_id, query=str(project_id),
                            candidates=[{"project_id": r.get("project_id"),
                                         "state_root": r.get("state_root")} for r in hits],
                            disambiguate=["canonical project_id", "state_root"])
        return next(iter(distinct.values())) if distinct else None

    def find_by_path(self, path: str | Path) -> dict | None:
        key = state_key(path)
        rows = self.entries()
        state_hits = [r for r in rows if key == state_key(r.get("state_root", ""))]
        if len(state_hits) > 1:
            # Two ids on one root is the state this module exists to prevent;
            # never pick the first row and call it resolved.
            raise IdentityConflict(
                "同一 state_root 存在多个项目身份：%s" % path,
                state_root=str(path), identity_key=state_identity(path),
                candidates=[{"project_id": r.get("project_id"),
                             "state_root": r.get("state_root"),
                             "updated_at": r.get("updated_at")} for r in state_hits])
        if state_hits:
            return state_hits[0]
        workspace_hits = [r for r in rows if key == state_key(r.get("workspace_root", ""))]
        distinct = {str(r.get("project_id")): r for r in workspace_hits}
        if len(distinct) > 1:
            raise Ambiguous(
                "workspace_root 对应多个项目，请用 project_id 或 state_root：%s" % path,
                query=str(path), disambiguate=["project_id", "state_root"],
                candidates=[{"project_id": r.get("project_id"),
                             "state_root": r.get("state_root")} for r in workspace_hits])
        return workspace_hits[0] if workspace_hits else None

    def find_by_name(self, name: str) -> list:
        key = (name or "").strip().casefold()
        hits = []
        for row in self.entries():
            names = [row.get("short_name") or "", row.get("display_name") or ""]
            names += list(row.get("aliases") or [])
            if any(str(n).strip().casefold() == key for n in names if n):
                hits.append(row)
        return hits

    # ---------------------------------------------------------------- write
    def _name_conflict(self, rows: list, target: dict | None, name: str) -> None:
        folded = str(name or "").strip().casefold()
        if not folded:
            return
        for entry in rows:
            if entry is target or not isinstance(entry, dict):
                continue
            others = [entry.get("short_name") or ""]
            others += list(entry.get("aliases") or [])
            # display_name is intentionally not reserved: two projects may
            # share a human label while keeping distinct ids; resolution by
            # that label is then E_PROJECT_AMBIGUOUS.
            if any(str(o).strip().casefold() == folded for o in others if o):
                raise DuplicateName(
                    "短名冲突：%s 已被 %s 使用" % (name, entry.get("project_id")),
                    name=name,
                    conflicting_project_id=entry.get("project_id"),
                    conflicting_state_root=entry.get("state_root") or entry.get("path"),
                )

    def upsert(self, record: dict, *, allow_name_conflict: bool = False) -> dict:
        """Insert or update one identity record, atomically.

        A row matched by ``project_id`` may move to a new state_root (migration
        keeps its id).  A row matched only by ``state_root`` keeps its id: an
        incoming different id is refused instead of silently replacing the
        registered identity.
        """
        incoming = dict(record)
        key = state_key(incoming.get("state_root", ""))
        if not key:
            raise RegistryError("record without state_root")
        incoming_id = str(incoming.get("project_id") or "").lower()
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            rows = doc.setdefault("projects", [])
            target = None
            matched_by = None
            for entry in rows:
                if not isinstance(entry, dict):
                    continue
                pid = str(entry.get("project_id") or "").lower()
                if incoming_id and pid and pid == incoming_id:
                    target = entry
                    matched_by = "project_id"
                    break
            if target is None:
                for entry in rows:
                    if not isinstance(entry, dict):
                        continue
                    if state_key(entry.get("state_root") or entry.get("path") or "") == key:
                        target = entry
                        matched_by = "state_root"
                        break
            if target is not None and matched_by == "state_root":
                existing_id = str(target.get("project_id") or "").lower()
                if incoming_id and existing_id and existing_id != incoming_id:
                    raise IdentityConflict(
                        "state_root 已绑定另一个项目身份，拒绝覆盖：%s"
                        % target.get("state_root"),
                        state_root=str(target.get("state_root")),
                        identity_key=state_identity(target.get("state_root") or ""),
                        existing_project_id=target.get("project_id"),
                        incoming_project_id=incoming.get("project_id"),
                        retryable=False)
            if target is None:
                target = {"path": incoming.get("state_rel") or incoming.get("state_root")}
                rows.append(target)
            if not allow_name_conflict:
                self._name_conflict(rows, target, incoming.get("short_name"))
            merged = dict(target)
            merged.update({k: v for k, v in incoming.items() if v not in (None, "", [])})
            merged.setdefault("created_at", incoming.get("created_at") or _now())
            merged["updated_at"] = _now()
            merged["schema"] = IDENTITY_SCHEMA
            merged["identity_key"] = state_identity(merged.get("state_root") or "")
            merged.pop("_needs_identity", None)
            target.clear()
            target.update(merged)
            if target.get("state_root"):
                target["path"] = incoming.get("state_rel") or target.get("state_rel") or target["state_root"]
            doc["schema"] = SCHEMA
            self._write_unlocked(doc)
            return self._normalize(target)

    def ensure_record(self, record: dict, *, allow_name_conflict: bool = False,
                      claim_names: bool = False) -> tuple[dict, bool]:
        """Reserve one identity for one state_root.  Returns ``(row, created)``.

        Unlike :meth:`upsert` this never replaces an existing id: the row for
        the root keeps ``project_id`` and ``created_at``.  A competing caller's
        fresh id becomes an alias, and the caller receives the canonical row.
        Identity minting and the duplicate check happen inside the registry
        lock, so concurrent first registrations converge on one id.
        """
        incoming = dict(record)
        key = state_key(incoming.get("state_root", ""))
        if not key:
            raise RegistryError("record without state_root")
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            rows = doc.setdefault("projects", [])
            matches = [entry for entry in rows if isinstance(entry, dict)
                       and state_key(entry.get("state_root") or entry.get("path") or "") == key]
            if len(matches) > 1:
                raise IdentityConflict(
                    "同一 state_root 已有多个项目身份，需人工消歧：%s"
                    % matches[0].get("state_root"),
                    state_root=str(matches[0].get("state_root")),
                    identity_key=state_identity(matches[0].get("state_root") or ""),
                    candidates=[{"project_id": m.get("project_id"),
                                 "state_root": m.get("state_root")} for m in matches],
                    retryable=False)
            if matches:
                target = matches[0]
                canonical = str(target.get("project_id") or "")
                incoming_id = str(incoming.get("project_id") or "")
                aliases = {str(a) for a in (target.get("aliases") or []) if a}
                aliases.update(str(a) for a in (incoming.get("aliases") or []) if a)
                if incoming_id and incoming_id != canonical:
                    owner = next((entry for entry in rows
                                  if isinstance(entry, dict) and entry is not target
                                  and str(entry.get("project_id") or "") == incoming_id), None)
                    if owner is not None:
                        raise IdentityConflict(
                            "待登记的身份 %s 已属于另一个 state_root：%s"
                            % (incoming_id, owner.get("state_root")),
                            project_id=incoming_id,
                            existing_state_root=owner.get("state_root"),
                            requested_state_root=str(incoming.get("state_root")),
                            retryable=False)
                    aliases.add(incoming_id)
                aliases.discard(canonical)
                if not allow_name_conflict:
                    self._name_conflict(rows, target, incoming.get("short_name"))
                target["aliases"] = sorted(aliases)
                if not target.get("workspace_root") and incoming.get("workspace_root"):
                    target["workspace_root"] = incoming["workspace_root"]
                for field in ("kind", "origin"):
                    if not target.get(field) and incoming.get(field):
                        target[field] = incoming[field]
                if claim_names:
                    for field in ("display_name", "short_name"):
                        if incoming.get(field):
                            target[field] = incoming[field]
                if incoming.get("state_rel"):
                    target["state_rel"] = incoming["state_rel"]
                    target["path"] = incoming["state_rel"]
                elif not target.get("path"):
                    target["path"] = target.get("state_rel") or target.get("state_root")
                target.setdefault("registered", True)
                target["schema"] = IDENTITY_SCHEMA
                target["identity_key"] = state_identity(target.get("state_root") or "")
                target["updated_at"] = _now()
                doc["schema"] = SCHEMA
                self._write_unlocked(doc)
                return self._normalize(target), False

            project_id = str(incoming.get("project_id") or "") or new_project_id()
            taken = {str(entry.get("project_id") or "").lower() for entry in rows
                     if isinstance(entry, dict)}
            while not project_id or project_id.lower() in taken:
                project_id = new_project_id()
            if not allow_name_conflict:
                self._name_conflict(rows, None, incoming.get("short_name"))
            merged = {k: v for k, v in incoming.items() if v not in (None, "", [])}
            merged["project_id"] = project_id
            if merged.get("state_rel") and not merged.get("path"):
                merged["path"] = merged["state_rel"]
            merged["created_at"] = incoming.get("created_at") or _now()
            merged["updated_at"] = _now()
            merged["schema"] = IDENTITY_SCHEMA
            merged["registered"] = True
            merged["identity_key"] = state_identity(merged.get("state_root") or "")
            merged.pop("_needs_identity", None)
            rows.append(merged)
            doc["schema"] = SCHEMA
            self._write_unlocked(doc)
            return self._normalize(merged), True

    def duplicates(self) -> list:
        """Rows that share one canonical state root (empty is the invariant)."""
        buckets: dict[str, list] = {}
        for row in self.entries():
            root = row.get("state_root") or ""
            if root:
                buckets.setdefault(state_key(root), []).append(row)
        return [{"identity_key": bucket_key,
                 "state_root": rows[0].get("state_root"),
                 "project_ids": [r.get("project_id") for r in rows]}
                for bucket_key, rows in buckets.items() if len(rows) > 1]

    def remove(self, project_id: str) -> bool:
        key = (project_id or "").lower()
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            rows = doc.get("projects", [])
            kept = [e for e in rows
                    if not (isinstance(e, dict) and str(e.get("project_id") or "").lower() == key)]
            if len(kept) == len(rows):
                return False
            doc["projects"] = kept
            self._write_unlocked(doc)
            return True

    def all_ids(self) -> Iterable[str]:
        return [str(e.get("project_id")) for e in self.entries() if e.get("project_id")]


def marker_path(state_root: str | Path) -> Path:
    return Path(state_root) / MARKER_DIR / MARKER_NAME


def read_marker(state_root: str | Path) -> dict:
    path = marker_path(state_root)
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _marker_payload(record: dict) -> dict:
    payload = {k: record.get(k) for k in
               ("schema", "project_id", "display_name", "short_name", "aliases",
                "state_root", "workspace_root", "kind", "origin", "created_at")}
    payload["schema"] = IDENTITY_SCHEMA
    return payload


def write_marker(state_root: str | Path, record: dict, *,
                 only_if_changed: bool = False) -> Path:
    """Atomically publish the marker.

    ``only_if_changed`` keeps an idempotent ``init`` from rewriting a marker
    whose identity fields already match, so an existing marker hash (and any
    approval digest bound to it) survives a no-op call.
    """
    path = marker_path(state_root)
    payload = _marker_payload(record)
    if only_if_changed:
        current = read_marker(state_root)
        if current and all(str(current.get(k) or "") == str(payload.get(k) or "")
                           for k in payload if k not in ("aliases",)):
            if sorted(str(a) for a in (current.get("aliases") or []) if a) == \
                    sorted(str(a) for a in (payload.get("aliases") or []) if a):
                return path
    payload["updated_at"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("%s.%d.%s.tmp"
                          % (path.name, os.getpid(), secrets.token_hex(4)))
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        replace_with_retry(temp, path, label="marker")
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
    return path


__all__ = [
    "Registry", "SCHEMA", "IDENTITY_SCHEMA", "MARKER_NAME", "STATE_NAME",
    "new_project_id", "legacy_project_id", "marker_path", "read_marker",
    "write_marker", "default_panel_state",
]
