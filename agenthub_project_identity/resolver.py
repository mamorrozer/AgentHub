# -*- coding: utf-8 -*-
"""The single Project Resolver used by MCP, Controller, Panel and CLI.

One query string can arrive in three mutually exclusive shapes:

* ``prj_...``      - a persisted project id (the only *stable* identity);
* an absolute path - the state root or the code workspace that was registered;
* a bare name      - the short name, one of the aliases, or the display name.

A relative path with separators is only accepted when the caller supplies an
explicit base directory; the resolver never reads the process cwd on its own.
Ambiguity is always reported, never resolved by picking the first row.

Nothing here scans a disk: discovery is limited to the registry document and
the single ``<data>/projects`` level that AgentHub itself owns.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from . import paths
from . import registry as registry_mod
from .errors import (Ambiguous, AuthorizationRequired, BadQuery, DuplicateName,
                     IdentityBusy, IdentityConflict, InitFailed, NotFound,
                     NotRegistered, PathInvalid, RegistryBusy, ReparseRejected,
                     RegistryError)

STATE_FILE = "state.json"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def default_data_root() -> Path:
    """One authority for the data root; refusal instead of a historical default.

    v0.4.0 is fail-closed: when nothing is declared this raises
    ``agenthub_data_root.DataRootRefusal`` rather than inventing a path.
    """
    from agenthub_data_root import resolve
    return resolve("identity")


class Resolver:
    def __init__(self, data_root: str | Path | None = None, *,
                 registry: registry_mod.Registry | None = None):
        self.data_root = Path(data_root) if data_root else default_data_root()
        self.projects_root = self.data_root / "projects"
        self.registry = registry or registry_mod.Registry(state_dir=self.data_root / "panel" / "state")

    # ------------------------------------------------------------ helpers
    def state_file(self, state_root: str | Path) -> Path:
        return Path(state_root) / registry_mod.STATE_NAME / STATE_FILE

    def is_initialized(self, state_root: str | Path) -> bool:
        return self.state_file(state_root).is_file() or \
            registry_mod.marker_path(state_root).is_file()

    def is_default_root_path(self, path: str | Path) -> bool:
        return paths.is_under(path, self.projects_root)

    def record(self, row: dict, *, resolved_by: str, query: str) -> dict:
        out = {k: row.get(k) for k in (
            "schema", "project_id", "display_name", "short_name", "aliases",
            "state_root", "workspace_root", "state_rel", "kind", "origin",
            "registered", "authorization", "created_at", "updated_at",
            "migrated_from", "migrated_at")}
        out["schema"] = registry_mod.IDENTITY_SCHEMA
        out["resolution"] = {"query": query, "resolved_by": resolved_by,
                             "registry": str(self.registry.path)}
        return out

    def _adopt(self, state_root: Path, *, workspace_root: Path | None = None,
               origin: str = "default_root_scan") -> dict:
        """Register a project that lives inside AgentHub's own projects root."""
        try:
            return self.register(state_root=state_root, workspace_root=workspace_root,
                                 authorize=False, origin=origin, kind="managed")
        except DuplicateName:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            raise RegistryError("自动登记失败：%s" % exc, state_root=str(state_root))

    # ------------------------------------------------------------- resolve
    def resolve(self, query: str | Path, *, cwd: str | Path | None = None,
                allow_unregistered_path: bool = False,
                allow_default_root: bool = True) -> dict:
        raw = paths.clean(query)
        if not raw:
            raise BadQuery("项目参数为空")
        paths.reject_unsafe_text(raw)
        if paths.is_drive_relative(raw):
            raise PathInvalid("拒绝盘符相对路径（D:foo 依赖盘符 cwd）：%s" % raw, query=raw)

        # 1) persisted id ------------------------------------------------
        if raw.lower().startswith("prj"):
            row = self.registry.find_by_id(raw)
            if row is not None:
                return self.record(row, resolved_by="project_id", query=raw)
            # X03: an old N02 ledger key (``prj-xxxx``) is a compatibility alias
            # of the canonical project, never a second project.  It resolves to
            # the same record; nothing new is registered.
            row = self._find_by_n02_alias(raw)
            if row is not None:
                return self.record(row, resolved_by="n02_alias", query=raw)
            raise NotFound("项目 ID 未登记：%s" % raw, project_id=raw,
                           suggestions=self._suggest(raw))

        # 2) path shaped --------------------------------------------------
        if paths.is_absolute(raw) or paths.has_separator(raw):
            return self._resolve_path(raw, cwd=cwd,
                                      allow_unregistered_path=allow_unregistered_path,
                                      allow_default_root=allow_default_root)

        # 3) bare name -----------------------------------------------------
        hits = self.registry.find_by_name(raw)
        distinct = {str(h.get("project_id")): h for h in hits}
        if len(distinct) > 1:
            raise Ambiguous(
                "短名/别名 %s 对应多个项目，请改用 project_id 或绝对路径" % raw,
                query=raw,
                candidates=[{"project_id": h.get("project_id"),
                             "display_name": h.get("display_name"),
                             "state_root": h.get("state_root"),
                             "workspace_root": h.get("workspace_root")} for h in hits],
                disambiguate=["使用 project_id", "使用 state_root 绝对路径"],
            )
        if len(distinct) == 1:
            row = next(iter(distinct.values()))
            resolved_by = "short_name" if str(row.get("short_name") or "").casefold() == raw.casefold() \
                else "alias"
            return self.record(row, resolved_by=resolved_by, query=raw)

        candidate = self.projects_root / raw
        if candidate.is_dir() and self.is_initialized(candidate):
            if not allow_default_root:
                raise NotRegistered("项目未登记：%s" % raw, query=raw,
                                    state_root=str(candidate))
            row = self._adopt(candidate)
            return self.record(row, resolved_by="default_root", query=raw)
        raise NotFound("找不到项目：%s" % raw, query=raw, searched=[str(candidate)],
                       suggestions=self._suggest(raw))

    def _find_by_n02_alias(self, raw: str) -> dict | None:
        """Resolve an old N02 ledger key against the registered state roots."""
        for row in self.registry.entries():
            root = row.get("state_root")
            if not root:
                continue
            path = Path(str(root)) / "project.json"
            if not path.is_file():
                continue
            try:
                document = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(document, dict) and \
                    str(document.get("project_id") or "") == str(raw):
                return row
        return None

    def _resolve_path(self, raw: str, *, cwd: str | Path | None,
                      allow_unregistered_path: bool,
                      allow_default_root: bool) -> dict:
        if paths.is_device_path(raw):
            raise PathInvalid("拒绝设备路径：%s" % raw, query=raw)
        if paths.is_unc(raw):
            raise PathInvalid("拒绝 UNC/网络路径（不在项目根策略内）：%s" % raw, query=raw)
        if paths.is_drive_relative(raw):
            raise PathInvalid("拒绝盘符相对路径（D:foo 依赖盘符 cwd）：%s" % raw, query=raw)
        if not paths.is_absolute(raw):
            if cwd is None:
                raise BadQuery("相对路径必须由调用方提供显式基准目录，解析器不读取进程 cwd",
                               code="E_RELATIVE_REQUIRES_BASE", query=raw)
            base = paths.clean(cwd)
            if not paths.is_absolute(base):
                raise BadQuery("基准目录必须是绝对路径：%s" % cwd,
                               code="E_RELATIVE_REQUIRES_BASE", query=raw)
            raw = os.path.normpath(os.path.join(base, raw))

        target = Path(os.path.normpath(raw))
        row = self.registry.find_by_path(target)
        if row is not None:
            return self.record(row, resolved_by="registered_path", query=str(query_of(raw)))

        if paths.is_reparse(target):
            raise ReparseRejected("路径是 reparse point（junction/symlink），"
                                  "不会自动登记：%s" % target, query=raw)

        if not target.exists():
            raise NotFound("路径不存在或不是项目目录：%s" % target, query=raw,
                           suggestions=self._suggest(Path(raw).name))

        if self.is_default_root_path(target) and allow_default_root and self.is_initialized(target):
            row = self._adopt(target)
            return self.record(row, resolved_by="default_root", query=raw)

        if self.is_initialized(target):
            if not allow_unregistered_path:
                raise NotRegistered(
                    "项目未登记：%s。外部项目需要显式登记（agenthub_project_register / "
                    "`agenthub-projects register --authorize`）。" % target,
                    query=raw, state_root=str(target),
                    hint="register with authorize=true",
                )
            marker = registry_mod.read_marker(target)
            workspace = marker.get("workspace_root") or str(target)
            pseudo = {
                "project_id": marker.get("project_id") or registry_mod.legacy_project_id(str(target)),
                "display_name": marker.get("display_name") or target.name,
                "short_name": marker.get("short_name") or target.name,
                "aliases": marker.get("aliases") or [],
                "state_root": str(target),
                "workspace_root": workspace,
                "kind": "external",
                "origin": marker.get("origin") or "explicit_path",
                "registered": False,
                "authorization": {"kind": "explicit_path", "at": _now()},
                "created_at": marker.get("created_at"),
                "updated_at": marker.get("updated_at"),
            }
            record = self.record(pseudo, resolved_by="unregistered_path", query=raw)
            record["warning"] = "项目尚未登记：不出现在列表/发现结果中"
            return record

        raise NotFound("路径下没有 AgentHub 项目状态：%s" % target, query=raw,
                       hint="先初始化或登记")

    # -------------------------------------------------------------- locate
    def locate(self, query: str, *, limit: int = 8) -> dict:
        raw = paths.clean(query)
        if not raw:
            raise BadQuery("locate 需要项目名/id/路径")
        exact: dict | None = None
        try:
            exact = self.resolve(raw, allow_unregistered_path=False)
        except Exception:
            exact = None
        rows = self.list_projects()
        needle = raw.casefold()
        matches = []
        for row in rows:
            fields = [row.get("project_id") or "", row.get("short_name") or "",
                      row.get("display_name") or ""] + list(row.get("aliases") or []) \
                + [row.get("state_root") or "", row.get("workspace_root") or ""]
            if any(needle in str(f).casefold() for f in fields if f):
                matches.append({"project_id": row.get("project_id"),
                                "display_name": row.get("display_name"),
                                "short_name": row.get("short_name"),
                                "state_root": row.get("state_root"),
                                "workspace_root": row.get("workspace_root"),
                                "kind": row.get("kind"),
                                "match_field": next(f for f in fields if f and needle in str(f).casefold())})
        return {"ok": True, "query": raw, "exact": exact,
                "count": len(matches), "matches": matches[:limit]}

    # ---------------------------------------------------------------- list
    def list_projects(self, *, include_unregistered: bool = False,
                      register_discovered: bool = False) -> list:
        rows = {str(r.get("project_id")): r for r in self.registry.entries(ensure_ids=True)
                if r.get("registered", True) or include_unregistered}
        discovered = self._discover_default_root()
        for path, marker in discovered.items():
            pid = marker.get("project_id") or registry_mod.legacy_project_id(path)
            if pid in rows:
                rows[pid].setdefault("state_root", path)
                continue
            pseudo = {
                "project_id": pid,
                "display_name": marker.get("display_name") or Path(path).name,
                "short_name": marker.get("short_name") or Path(path).name,
                "aliases": marker.get("aliases") or [],
                "state_root": path,
                "workspace_root": marker.get("workspace_root") or path,
                "kind": "managed",
                "origin": "default_root_scan",
                "registered": False,
                "authorization": {"kind": "default_root", "at": _now()},
                "created_at": marker.get("created_at"),
                "updated_at": marker.get("updated_at"),
            }
            if register_discovered:
                try:
                    record = self.register(state_root=path, origin="default_root_scan")
                    rows[str(record["project_id"])] = record
                    continue
                except DuplicateName:
                    pass
            rows[pid] = pseudo
        out = []
        for row in rows.values():
            out.append({
                "project_id": row.get("project_id"),
                "display_name": row.get("display_name"),
                "short_name": row.get("short_name"),
                "aliases": row.get("aliases") or [],
                "state_root": row.get("state_root"),
                "workspace_root": row.get("workspace_root"),
                "kind": row.get("kind"),
                "origin": row.get("origin"),
                "registered": bool(row.get("registered", True)),
                "updated_at": row.get("updated_at"),
            })
        out.sort(key=lambda r: (str(r.get("display_name") or "").casefold(),
                                str(r.get("project_id") or "")))
        return out

    def _discover_default_root(self) -> dict:
        """One level under ``<data>/projects`` only - never a disk scan."""
        found: dict[str, dict] = {}
        root = self.projects_root
        if not root.is_dir():
            return found
        try:
            children = [p for p in root.iterdir() if p.is_dir()]
        except OSError:
            return found
        for child in children:
            if paths.is_reparse(child):
                continue
            marker = registry_mod.read_marker(child)
            if marker.get("project_id") or self.state_file(child).is_file():
                found[str(child)] = marker
        return found

    # ------------------------------------------------------------ register
    def register(self, *, state_root: str | Path, workspace_root: str | Path | None = None,
                 display_name: str | None = None, short_name: str | None = None,
                 aliases: list | None = None, authorize: bool = False,
                 origin: str = "manual_register", kind: str | None = None,
                 note: str | None = None, allow_name_conflict: bool = False,
                 project_id: str | None = None) -> dict:
        root = Path(paths.norm_display(paths.clean(state_root)))
        if not paths.is_absolute(str(root)):
            raise PathInvalid("state_root 必须是绝对路径：%s" % state_root)
        if not root.is_dir():
            raise NotFound("state_root 不存在：%s" % root, state_root=str(root))
        if not self.is_initialized(root):
            raise NotFound("目录中没有 AgentHub 项目状态（先初始化）：%s" % root,
                           state_root=str(root), hint="run agenthub_project_init first")
        if paths.is_reparse(root):
            raise ReparseRejected("state_root 是 reparse point：%s" % root, state_root=str(root))

        workspace = Path(paths.norm_display(paths.clean(workspace_root))) \
            if workspace_root else Path(registry_mod.read_marker(root).get("workspace_root") or root)
        if not paths.is_absolute(str(workspace)):
            raise PathInvalid("workspace_root 必须是绝对路径：%s" % workspace_root)
        if paths.is_reparse(workspace):
            raise ReparseRejected("workspace_root 是 reparse point：%s" % workspace,
                                  workspace_root=str(workspace))
        if not workspace.exists():
            raise PathInvalid("workspace_root 不存在：%s" % workspace, workspace_root=str(workspace))

        external = not self.is_default_root_path(root)
        if external and not authorize and origin not in ("project_init", "s03_import", "legacy_in_place"):
            raise AuthorizationRequired(
                "登记外部项目需要明确授权（authorize=true）：%s" % root,
                state_root=str(root), hint="pass authorize=true with an explicit display_name")

        with registry_mod._FileLock(self._init_lock_path(root), purpose="register",
                                    owner_meta={"state_root": str(root)},
                                    error_cls=IdentityBusy):
            if not self.is_initialized(root):
                raise NotFound("目录中没有 AgentHub 项目状态（先初始化）：%s" % root,
                               state_root=str(root),
                               hint="run agenthub_project_init first")
            marker = registry_mod.read_marker(root)
            existing = self.registry.find_by_path(root)
            # An upstream authority (S03 import) may own the id for this state
            # root.  When it does, the registry must adopt that exact id instead
            # of minting a second one; "one project, two ids" is the Issue #1
            # defect.
            requested = str(project_id or "").strip()
            if requested and not requested.lower().startswith("prj_"):
                raise RegistryError("project_id 必须形如 prj_…：%s" % requested,
                                    state_root=str(root))
            owner = self.registry.find_by_id(requested) if requested else None
            if owner is not None and registry_mod.state_key(owner.get("state_root")) != \
                    registry_mod.state_key(root):
                raise RegistryError(
                    "project_id %s 已属于另一状态目录 %s" % (requested, owner.get("state_root")),
                    state_root=str(root), conflicting_project_id=requested)
            current = marker.get("project_id") or (existing or {}).get("project_id")
            if requested and current and str(current) != requested:
                if existing is None and origin in ("s03_import", "panel_register",
                                                  "project_init", "legacy_in_place"):
                    # First registration of this state root: a trusted upstream
                    # may own the canonical id, so adopt it.
                    current = requested
                elif existing is not None and origin in ("s03_import", "panel_register"):
                    # X03: the state root already owns a canonical id; the
                    # upstream id is a compatibility alias, never a re-point.
                    requested = str(current)
                else:
                    raise RegistryError(
                        "该状态目录已登记为 %s，不能改挂到 %s" % (current, requested),
                        state_root=str(root), conflicting_project_id=str(current))
            project_id = requested or current or registry_mod.new_project_id()

            name = (display_name or marker.get("display_name") or root.name).strip()
            short = (short_name or marker.get("short_name") or root.name).strip()
            record_root = str((existing or {}).get("state_root")
                              or marker.get("state_root")
                              or registry_mod.canonical_root(root))
            record_workspace = str((existing or {}).get("workspace_root")
                                   or marker.get("workspace_root")
                                   or registry_mod.canonical_root(workspace))
            record_aliases = list(aliases or marker.get("aliases") or [])
            if existing is None and not marker.get("project_id"):
                # Compatibility aliases for the pre-registry deterministic ids.
                key = registry_mod.state_key(record_root)
                legacy = registry_mod.legacy_project_id(record_root)
                s03 = "prj_" + hashlib.sha256(("s03|" + key).encode("utf-8")).hexdigest()[:16]
                for alias in (legacy, s03):
                    if alias not in record_aliases:
                        record_aliases.append(alias)
            record = {
                "schema": registry_mod.IDENTITY_SCHEMA,
                "project_id": project_id,
                "display_name": name,
                "short_name": short,
                "aliases": record_aliases,
                "state_root": record_root,
                "workspace_root": record_workspace,
                "state_rel": self._state_rel(Path(record_root)),
                "kind": kind or ("managed" if not external else "external"),
                "origin": origin,
                "registered": True,
                "authorization": {
                    "kind": "user_explicit" if authorize else ("default_root" if not external else origin),
                    "note": note,
                    "at": _now(),
                },
                "created_at": (existing or marker or {}).get("created_at") or _now(),
            }
            # ``ensure_record`` keeps the first id for this root and demotes a
            # competing fresh id to an alias, so concurrent registration
            # converges instead of overwriting.
            row, _created = self.registry.ensure_record(
                record, allow_name_conflict=allow_name_conflict,
                claim_names=bool(display_name or short_name))
            registry_mod.write_marker(root, row, only_if_changed=True)
            return self.record(row, resolved_by="register", query=str(root))

    def _init_lock_path(self, root: Path) -> Path:
        return Path(root).parent / (".%s.init.lock" % Path(root).name)

    def _row_exists_quietly(self, state_root: str | Path) -> bool:
        """Best-effort read used only on a failure path (never waits on a lock)."""
        try:
            doc = json.loads(self.registry.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        key = registry_mod.state_key(state_root)
        return any(isinstance(r, dict)
                   and registry_mod.state_key(r.get("state_root") or r.get("path") or "") == key
                   for r in (doc.get("projects") or []))

    def _state_rel(self, root: Path) -> str:
        try:
            return str(root.relative_to(self.data_root)).replace("\\", "/")
        except ValueError:
            return str(root)

    # ---------------------------------------------------------------- init
    def init_project(self, *, goal: str = "", project: str | None = None,
                     workspace: str | None = None, display_name: str | None = None,
                     state_root: str | None = None, authorize_external: bool = False,
                     note: str | None = None) -> dict:
        from personal import core  # local import: identity math stays testable alone

        state_target, workspace_target = self._plan_init(
            project=project, workspace=workspace, display_name=display_name,
            state_root=state_root, goal=goal)

        # Serialise first-touch initialisation per state root.  Without this
        # lock two processes can both pass the exists() check and the loser's
        # rollback deletes the winner's fresh directory.  ``register`` takes
        # the same lock and re-enters this thread.
        lock_path = self._init_lock_path(state_target)
        with registry_mod._FileLock(lock_path, purpose="init",
                                    owner_meta={"state_root": str(state_target)},
                                    error_cls=IdentityBusy):
            return self._init_project_locked(
                core, state_target, workspace_target, goal=goal,
                display_name=display_name, note=note,
                authorize_external=authorize_external)

    def _init_project_locked(self, core, state_target, workspace_target, *,
                             goal, display_name, note, authorize_external) -> dict:
        if self.state_file(state_target).is_file():
            record = self.registry.find_by_path(state_target)
            marker = registry_mod.read_marker(state_target)
            needs_repair = (
                record is None
                or not marker
                or str(marker.get("project_id") or "") != str(record.get("project_id") or "")
                or sorted(str(a) for a in (marker.get("aliases") or []) if a)
                != sorted(str(a) for a in (record.get("aliases") or []) if a))
            if needs_repair:
                # Row exists but the marker is missing/stale (split identity,
                # crash between registry commit and marker replace): reconcile
                # instead of returning the row while leaving marker A on disk.
                record = self.register(
                    state_root=state_target, workspace_root=workspace_target,
                    display_name=display_name,
                    authorize=authorize_external or not self.is_default_root_path(state_target),
                    origin="project_init", kind=None, note=note, allow_name_conflict=True)
            return {"ok": True, "already_initialized": True, "created": False,
                    "project_id": record["project_id"],
                    "state_root": record["state_root"],
                    "workspace_root": record["workspace_root"],
                    "display_name": record["display_name"], "short_name": record["short_name"],
                    "identity": record}

        created_root = not state_target.exists()
        try:
            state_target.mkdir(parents=True, exist_ok=True)
            init_result = core.project_init(state_target, goal or "")
        except Exception as exc:
            # A writer outside this lock may have completed the same project
            # between our check and the create; join it instead of rolling
            # back someone else's state.
            if self.state_file(state_target).is_file():
                record = self.registry.find_by_path(state_target) or self.register(
                    state_root=state_target, workspace_root=workspace_target,
                    display_name=display_name,
                    authorize=authorize_external or not self.is_default_root_path(state_target),
                    origin="project_init", note=note, allow_name_conflict=True)
                return {"ok": True, "already_initialized": True, "created": False,
                        "project_id": record["project_id"],
                        "state_root": record["state_root"],
                        "workspace_root": record["workspace_root"],
                        "display_name": record["display_name"],
                        "short_name": record["short_name"],
                        "identity": record, "recovered": ["lost_create_race"]}
            if created_root:
                self._rollback_dir(state_target)
            raise InitFailed("初始化失败：%s" % exc, state_root=str(state_target),
                             error=type(exc).__name__) from exc

        try:
            record = self.register(
                state_root=state_target, workspace_root=workspace_target,
                display_name=display_name,
                authorize=authorize_external or not self.is_default_root_path(state_target),
                origin="project_init", note=note, allow_name_conflict=True)
        except Exception as exc:
            # A failed registration must not leave a half-registered project.
            # If the row was already committed but the marker replace hit a
            # foreign handle, rolling the directory back would leave a row
            # without state; keep both and let the retry repair the marker.
            committed = self._row_exists_quietly(state_target)
            if created_root and not committed:
                self._rollback_dir(state_target)
            if isinstance(exc, (RegistryBusy, IdentityBusy, IdentityConflict)):
                # A retryable resource conflict keeps its own code; masking it
                # as E_INIT_FAILED would hide that a plain retry can succeed.
                raise
            raise InitFailed("登记失败，已回滚初始化目录：%s" % exc,
                             state_root=str(state_target),
                             error=type(exc).__name__) from exc

        return {"ok": True, "already_initialized": False, "created": True,
                "project_id": record["project_id"],
                "state_root": record["state_root"],
                "workspace_root": record["workspace_root"],
                "display_name": record["display_name"], "short_name": record["short_name"],
                "state_file": str(self.state_file(state_target)),
                "core": init_result, "identity": record}

    def _plan_init(self, *, project: str | None, workspace: str | None,
                   display_name: str | None, state_root: str | None,
                   goal: str) -> tuple[Path, Path]:
        ws = None
        if workspace:
            ws = Path(paths.norm_display(paths.clean(workspace)))
            if not paths.is_absolute(str(ws)):
                raise PathInvalid("workspace 必须是绝对路径：%s" % workspace, workspace=str(workspace))
            if not ws.exists() or not ws.is_dir():
                raise NotFound("workspace 不存在：%s" % ws, workspace=str(ws))
            if paths.is_reparse(ws):
                raise ReparseRejected("workspace 是 reparse point：%s" % ws, workspace=str(ws))

        if state_root:
            root = Path(paths.norm_display(paths.clean(state_root)))
            if not paths.is_absolute(str(root)):
                raise PathInvalid("state_root 必须是绝对路径：%s" % state_root)
        elif project:
            raw = paths.clean(project)
            if paths.is_absolute(raw) or paths.has_separator(raw):
                raise PathInvalid("project 只接受短名；路径请用 state_root/workspace：%s" % project,
                                  project=project, hint="use state_root for a path")
            root = self.projects_root / paths.safe_dir_name(raw)
        else:
            base_name = (Path(ws).name if ws else paths.safe_dir_name(display_name or goal or "project"))
            root = self.projects_root / paths.safe_dir_name(base_name)

        if root.exists() and self.state_file(root).is_file():
            marker = registry_mod.read_marker(root)
            other_ws = marker.get("workspace_root")
            if ws and other_ws and paths.norm_key(ws) != paths.norm_key(other_ws):
                raise DuplicateName(
                    "state_root 已属于另一个工作区：%s（%s）" % (root, other_ws),
                    state_root=str(root), existing_workspace=other_ws, requested=str(ws),
                )
            return root, Path(other_ws) if other_ws else (ws or root)

        if ws and paths.norm_key(root) != paths.norm_key(ws) and paths.is_under(root, ws):
            raise PathInvalid("state_root 不能位于 workspace 内部：%s" % root,
                              state_root=str(root), workspace=str(ws))
        return root, ws or root

    @staticmethod
    def _rollback_dir(path: Path) -> None:
        try:
            shutil.rmtree(str(path), ignore_errors=True)
        except OSError:
            pass

    # ------------------------------------------------------------- helpers
    def _suggest(self, text: str) -> list:
        needle = (text or "").casefold()
        if not needle:
            return []
        out = []
        for row in self.list_projects():
            hay = " ".join(str(row.get(k) or "") for k in
                           ("project_id", "short_name", "display_name", "state_root")).casefold()
            if needle in hay:
                out.append({"project_id": row.get("project_id"),
                            "display_name": row.get("display_name"),
                            "state_root": row.get("state_root")})
        return out[:5]


def query_of(raw: str) -> str:
    return raw


def resolve(query: str | Path, **kwargs) -> dict:
    return Resolver(kwargs.pop("data_root", None)).resolve(query, **kwargs)


def list_projects(**kwargs) -> list:
    data_root = kwargs.pop("data_root", None)
    return Resolver(data_root).list_projects(**kwargs)


def register(**kwargs) -> dict:
    data_root = kwargs.pop("data_root", None)
    return Resolver(data_root).register(**kwargs)


def init_project(**kwargs) -> dict:
    data_root = kwargs.pop("data_root", None)
    return Resolver(data_root).init_project(**kwargs)


def read_state_identity(state_root: str | Path) -> dict:
    marker = registry_mod.read_marker(state_root)
    if marker:
        return marker
    state = Path(state_root) / registry_mod.STATE_NAME / STATE_FILE
    if state.is_file():
        try:
            doc = json.loads(state.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return {"project_id": None, "state_root": str(state_root),
                "workspace_root": str(state_root), "goal": doc.get("goal")}
    return {}


__all__ = ["Resolver", "resolve", "list_projects", "register", "init_project",
           "default_data_root", "read_state_identity", "STATE_FILE"]
