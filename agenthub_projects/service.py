# -*- coding: utf-8 -*-
"""S03 orchestration: import wizard, permission lifecycle, timeline, safe exit.

The service composes existing components only:

* ``personal.core.project_init`` / ``personal.workbench`` registry for projects;
* ``agenthub_projects.grants`` for the local lease ledger;
* K07 for the effective read scope;
* ``personal.core`` / Controller / project memory for the timeline.

It does not run project code, does not call an online Worker, and does not
delete project files on exit.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import MODES, SCHEMA_CATALOG, SCHEMA_PROFILE, __version__, grants, k07, registry, scanner, templates, timeline
from .util import (S03Error, data_root, digest_json, is_expired,
                   is_symlink_or_reparse, lstat, now_iso, read_json, s03_root,
                   sha256_file, validate_rel, write_json)

_LOCK = threading.RLock()
PENDING_TTL_MINUTES = 60
MAX_COPY_BYTES = 512 * 1024 * 1024


def _catalog_path() -> Path:
    return s03_root() / "catalog.json"


def _catalog() -> dict:
    document = read_json(_catalog_path(), {}) or {}
    if not isinstance(document.get("projects"), dict):
        document = {"schema": SCHEMA_CATALOG, "projects": {}, "created_at": now_iso()}
    return document


def _save_catalog(document: dict) -> None:
    document["schema"] = SCHEMA_CATALOG
    document["updated_at"] = now_iso()
    write_json(_catalog_path(), document)


def _profiles() -> dict:
    return {project_id: profile for project_id, profile in _catalog()["projects"].items()
            if isinstance(profile, dict)}


def _profile(project_id: str) -> dict:
    key = str(project_id or "").strip()
    profiles = _profiles()
    profile = profiles.get(key)
    if not profile:
        # U07: accept the canonical project id (prj_...) or a registered alias,
        # not only the S03 source-profile id.
        try:
            from agenthub_project_identity import Resolver
            record = Resolver().resolve(key, allow_unregistered_path=True)
            state = record.get("state_root")
            for candidate in profiles.values():
                target = (candidate.get("target") or {}).get("path")
                if target and os.path.normcase(os.path.normpath(target)) == \
                        os.path.normcase(os.path.normpath(str(state))):
                    return candidate
        except Exception:  # noqa: BLE001 - keep the original not-found error
            pass
    if not profile:
        raise S03Error("项目不存在: %s" % project_id, "E_PROJECT_NOT_FOUND")
    return profile


def _canonical_identity(target) -> dict:
    """Canonical project_id for an S03 target path (empty when unknown)."""
    if not target:
        return {}
    try:
        from agenthub_project_identity import Resolver
        record = Resolver().resolve(str(target), allow_unregistered_path=True)
        return {"project_id": record.get("project_id"),
                "state_root": record.get("state_root"),
                "workspace_root": record.get("workspace_root"),
                "registered": record.get("registered")}
    except Exception:  # noqa: BLE001
        return {}


def _save_profile(profile: dict) -> None:
    document = _catalog()
    profile["updated_at"] = now_iso()
    document["projects"][profile["project_id"]] = profile
    _save_catalog(document)


def _slug(text: str, fallback: str = "project") -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(text or "").strip())
    cleaned = cleaned.strip("_")[:32]
    return cleaned or fallback


def _trim_scan(scan: dict) -> dict:
    return {
        "schema": scan.get("schema"),
        "source": scan.get("source"),
        "project_id": scan.get("project_id"),
        "read_only": scan.get("read_only"),
        "executed": scan.get("executed"),
        "commands_executed": scan.get("commands_executed"),
        "totals": scan.get("totals"),
        "structure": scan.get("structure"),
        "readme": scan.get("readme"),
        "stack": scan.get("stack"),
        "build": scan.get("build"),
        "tests": scan.get("tests"),
        "git": scan.get("git"),
        "languages": scan.get("languages"),
        "entrypoints": scan.get("entrypoints"),
        "exclusions": scan.get("exclusions"),
        "reparse": scan.get("reparse"),
        "hardlink": scan.get("hardlink"),
        "truncated": scan.get("truncated"),
        "truncation_reason": scan.get("truncation_reason"),
        "limits": scan.get("limits"),
        "fingerprint": {
            "digest": (scan.get("fingerprint") or {}).get("digest"),
            "file_count": (scan.get("fingerprint") or {}).get("file_count"),
            "total_bytes": (scan.get("fingerprint") or {}).get("total_bytes"),
            "complete": (scan.get("fingerprint") or {}).get("complete"),
            "sampled": (scan.get("fingerprint") or {}).get("sampled"),
        },
        "notes": scan.get("notes"),
    }


def _pending_path(token: str) -> Path:
    return s03_root() / "pending_imports" / ("%s.json" % token)


def _check_source_overlap(source: Path) -> None:
    data = data_root()
    source_key = os.path.normcase(str(source))
    data_key = os.path.normcase(str(data))
    if data_key == source_key or data_key.startswith(source_key.rstrip("\\") + "\\"):
        raise S03Error("数据根位于源目录内；导入会把 AgentHub 状态与 K07 配置卷入源码树",
                       "E_POLICY_STATE")


def _conflicts(source: Path) -> list[dict]:
    items = []
    if (source / ".agenthub_personal" / "state.json").is_file():
        items.append({"path": ".agenthub_personal/state.json", "kind": "already_initialized",
                      "blocking": False,
                      "note": "已初始化；将直接登记现有项目，不覆盖 state.json"})
    for rel in ("inputs/goal.md", "inputs/contract.md"):
        if (source / rel).is_file():
            items.append({"path": rel, "kind": "agenthub_metadata_collision",
                          "blocking": True,
                          "note": "core.project_init 会写同名文件；请改名或导入子目录"})
    return items


def _blocking(conflicts: list[dict]) -> list[dict]:
    return [item for item in conflicts if item.get("blocking")]


def _target_for(source: Path, name: str, project_id: str, import_mode: str) -> Path:
    if import_mode == "attach":
        return source
    base = data_root() / "projects"
    base.mkdir(parents=True, exist_ok=True)
    candidate = base / ("s03_%s_%s" % (_slug(name, "project"), project_id[-8:]))
    if not candidate.exists():
        return candidate
    for index in range(2, 20):
        alt = candidate.with_name(candidate.name + "_%d" % index)
        if not alt.exists():
            return alt
    raise S03Error("无法分配导入目录名", "E_TARGET_EXISTS")


def scan_project(source) -> dict:
    return scanner.scan(Path(source))


def import_preview(source, *, name: str = "", goal: str = "",
                   import_mode: str = "copy") -> dict:
    with _LOCK:
        source_text = str(source or "").strip()
        if not source_text:
            raise S03Error("需要选择要导入的目录", "E_BAD_REQUEST")
        if import_mode not in ("copy", "attach"):
            raise S03Error("import_mode 只接受 copy / attach", "E_BAD_MODE")
        path = Path(source_text).expanduser()
        scan = scanner.scan(path)
        _check_source_overlap(Path(scan["source"]))
        profile_id = scan["project_id"]
        existing = _profiles().get(profile_id)
        if existing and existing.get("status") == "active":
            return {"ok": True, "schema": "agenthub.s03.import-plan/1",
                    "already_registered": True, "project_id": profile_id,
                    "profile": existing,
                    "message": "同一源码身份已登记；没有重复写入",
                    "scan": _trim_scan(scan)}
        conflicts = _conflicts(Path(scan["source"]))
        target = _target_for(Path(scan["source"]), name or Path(scan["source"]).name,
                             profile_id, import_mode)
        goal_text = str(goal or "").strip() or _goal_from_scan(scan)
        token = "imp_" + secrets.token_hex(8)
        pending = {
            "schema": "agenthub.s03.import-pending/1",
            "token": token,
            "source": scan["source"],
            "project_id": profile_id,
            "identity_digest": scan["identity"]["digest"],
            "fingerprint_digest": scan["fingerprint"]["digest"],
            "name": name or Path(scan["source"]).name,
            "goal": goal_text,
            "import_mode": import_mode,
            "target": str(target),
            "created_at": now_iso(),
            "expires_at": (datetime.now(timezone.utc) + timedelta(
                minutes=PENDING_TTL_MINUTES)).isoformat(),
        }
        write_json(_pending_path(token), pending)
        write_plan = []
        if import_mode == "copy":
            write_plan.append({"path": str(target), "kind": "project_copy",
                               "note": "排除凭据/构建产物/虚拟环境/缓存/.git 后复制；不执行源码"})
        else:
            write_plan.append({"path": str(Path(scan["source"]) / ".agenthub_personal"),
                               "kind": "agenthub_metadata",
                               "note": "在原目录新增 AgentHub 状态；不改动既有项目文件"})
        return {
            "ok": True,
            "schema": "agenthub.s03.import-plan/1",
            "token": token,
            "project_id": profile_id,
            "source": scan["source"],
            "target": str(target),
            "import_mode": import_mode,
            "name": pending["name"],
            "goal": goal_text,
            "identity": scan["identity"],
            "scan": scan,
            "conflicts": conflicts,
            "blocking_conflicts": _blocking(conflicts),
            "can_apply": not _blocking(conflicts),
            "writes": write_plan,
            "read_only_scan": True,
            "executed": False,
            "requires_local_approval": False,
            "grants": {
                "default_mode": "read_only",
                "note": "导入后自动启用只读授权；任何可写模式仍需本机 CLI 审批票据",
            },
            "next": ("python -m agenthub_projects import-apply %s" % token),
        }


def _goal_from_scan(scan: dict) -> str:
    readme = scan.get("readme") or {}
    stack = (scan.get("stack") or {}).get("primary_label") or "工程"
    summary = readme.get("summary") or ""
    if summary:
        return ("导入%s（%s）：%s" % (stack, scan.get("source"), summary))[:400]
    return "导入%s（%s），先做只读事实清点与可运行性核验。" % (stack, scan.get("source"))


def _copy_tree(source: Path, target: Path) -> dict:
    copied = 0
    bytes_copied = 0
    skipped = {"secret": 0, "build": 0, "venv": 0, "cache": 0, "deps": 0,
               "vcs": 0, "large_file": 0, "reparse": 0, "hardlink": 0,
               "agenthub_state": 0, "special": 0}
    errors: list[dict] = []
    stack = [(source, "")]
    while stack:
        directory, rel_dir = stack.pop()
        try:
            entries = sorted(os.scandir(str(directory)), key=lambda item: item.name.lower())
        except OSError as exc:
            errors.append({"path": rel_dir, "error": str(exc)})
            continue
        for entry in entries:
            rel = ("%s/%s" % (rel_dir, entry.name)) if rel_dir else entry.name
            try:
                info = lstat(Path(entry.path))
            except OSError:
                skipped["special"] += 1
                continue
            if is_symlink_or_reparse(info):
                skipped["reparse"] += 1
                continue
            lower = entry.name.lower()
            if info.st_mode & 0o170000 == 0o040000:
                category = scanner.EXCLUDED_DIR_CATEGORY.get(lower)
                if category:
                    skipped[category] += 1
                    continue
                (target / rel).mkdir(parents=True, exist_ok=True)
                stack.append((Path(entry.path), rel))
                continue
            if info.st_mode & 0o170000 != 0o100000:
                skipped["special"] += 1
                continue
            if getattr(info, "st_nlink", 1) > 1:
                skipped["hardlink"] += 1
                continue
            if scanner._is_secret(entry.name):
                skipped["secret"] += 1
                continue
            if scanner._is_large_artifact(entry.name, info.st_size):
                skipped["large_file"] += 1
                continue
            if bytes_copied + info.st_size > MAX_COPY_BYTES:
                raise S03Error("导入超过复制上限（%d bytes）" % MAX_COPY_BYTES,
                               "E_IMPORT_TOO_BIG", copied=copied, bytes=bytes_copied)
            destination = target / rel
            if destination.exists():
                skipped["agenthub_state"] += 1
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(entry.path, destination)
            copied += 1
            bytes_copied += info.st_size
    return {"copied_files": copied, "copied_bytes": bytes_copied,
            "skipped": skipped, "errors": errors[:10]}


def _link_identity(project_path: Path, source: Path, project_id: str,
                   display_name: str, import_mode: str) -> dict:
    """Bind the S03 id to the identity registry at the write path.

    The registry keeps one record per state root.  Passing S03's id makes the
    MCP/CLI/Panel resolver return the same ``project_id`` the console shows,
    instead of a second id minted at registration time.
    """
    try:
        from agenthub_project_identity import Resolver
        resolver = Resolver()
        record = resolver.register(
            state_root=project_path, workspace_root=project_path,
            display_name=display_name, origin="s03_import", authorize=True,
            project_id=project_id, allow_name_conflict=True)
        return {"ok": True, "project_id": record["project_id"],
                "state_root": record["state_root"],
                "workspace_root": record["workspace_root"],
                "origin": "s03_import", "import_mode": import_mode,
                "source": str(source)}
    except Exception as exc:  # noqa: BLE001 - reported, never silent
        return {"ok": False, "project_id": project_id,
                "error": "%s: %s" % (type(exc).__name__, exc),
                "state_root": str(project_path), "import_mode": import_mode}


def import_apply(token: str, *, approver: str = "local-import") -> dict:
    with _LOCK:
        token = str(token or "").strip()
        if not token.startswith("imp_"):
            raise S03Error("导入票据格式不正确", "E_TICKET_INVALID")
        pending_path = _pending_path(token)
        pending = read_json(pending_path, {})
        if not isinstance(pending, dict) or not pending.get("project_id"):
            raise S03Error("导入票据不存在或已使用", "E_TICKET_INVALID")
        if is_expired(pending.get("expires_at")):
            raise S03Error("导入票据已过期", "E_TICKET_EXPIRED")
        source = Path(pending["source"])
        scan = scanner.scan(source)
        if scan["identity"]["digest"] != pending["identity_digest"]:
            raise S03Error("源目录身份在预览后发生变化；请重新扫描", "E_SOURCE_CHANGED")
        if scan["fingerprint"]["digest"] != pending["fingerprint_digest"]:
            raise S03Error("源文件内容在预览后发生变化；请重新扫描", "E_SOURCE_CHANGED")
        conflicts = _blocking(_conflicts(source))
        if conflicts:
            raise S03Error("源目录存在与 AgentHub 元数据冲突的文件: %s"
                           % ", ".join(item["path"] for item in conflicts),
                           "E_IMPORT_CONFLICT", conflicts=conflicts)
        target = Path(pending["target"]).resolve()
        import_mode = pending["import_mode"]
        already = (source / ".agenthub_personal" / "state.json").is_file()
        core = _core()
        if import_mode == "copy":
            if target.exists() and any(target.iterdir()):
                raise S03Error("导入目标已存在且非空: %s" % target, "E_TARGET_EXISTS")
            target.mkdir(parents=True, exist_ok=True)
            core.project_init(target, pending["goal"])
            copy = _copy_tree(source, target)
        else:
            copy = {"copied_files": 0, "copied_bytes": 0,
                    "skipped": {}, "errors": []}
            if not already:
                core.project_init(source, pending["goal"])
        project_path = target if import_mode == "copy" else source
        try:
            template_id = templates.build(scan)["suggested_workflow"]
            # X03: prefer the source marker's canonical id; the S03 content id is
            # only a fallback alias when the source carries no identity marker.
            # S03 must never mint a second id for a state root that already has
            # one, and the register call adopts this exact id in one transaction.
            requested_id = scan["project_id"]
            try:
                from agenthub_project_identity import registry as _idreg
                _marker = _idreg.read_marker(project_path)
                requested_id = str(_marker.get("project_id") or requested_id)
            except Exception:  # noqa: BLE001 - missing marker falls back to scan id
                pass
            registration = registry.register(
                project_path, pending["name"], pending["goal"], template_id,
                project_id=requested_id)
            canonical_id = str((registration or {}).get("project_id") or requested_id)
        except S03Error:
            raise
        # Issue #1: bind every downstream record to the single canonical id.
        identity_link = _link_identity(project_path, source, canonical_id,
                                       pending["name"], import_mode)
        profile = {
            "schema": SCHEMA_PROFILE,
            "project_id": canonical_id,
            "catalogue_project_id": scan["project_id"],
            "display_name": pending["name"],
            "goal": pending["goal"],
            "status": "active",
            "origin": "s03_import",
            "import_mode": import_mode,
            "source": {"path": str(source), "identity_digest": scan["identity"]["digest"],
                       "identity": scan["identity"]},
            "source_identity_digest": scan["identity"]["digest"],
            "target": {"path": str(project_path), "mode": import_mode,
                       "registry_key": registry.rel(project_path)},
            "stack": scan["stack"],
            "build": scan["build"],
            "tests": scan["tests"],
            "readme": scan["readme"],
            "git": scan["git"],
            "languages": scan["languages"],
            "exclusions": scan["exclusions"],
            "reparse": scan["reparse"],
            "hardlink": scan["hardlink"],
            "scan_summary": _trim_scan(scan),
            "identity": identity_link,
            "fingerprint": {
                "entries": scan["fingerprint"]["entries"],
                "digest": scan["fingerprint"]["digest"],
                "complete": scan["fingerprint"]["complete"],
                "sampled": scan["fingerprint"]["sampled"],
                "file_count": scan["fingerprint"]["file_count"],
                "total_bytes": scan["fingerprint"]["total_bytes"],
            },
            "templates": templates.build(scan),
            "copy": copy,
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        _save_profile(profile)
        profiles = _profiles()
        grant_result = None
        warning = ""
        try:
            preview = grants.preview(profile, mode="read_only", approver_hint=approver)
            grant_result = grants.approve(preview["ticket"], approver, profiles)
            profile["k07"] = {"project_id": preview["grant"]["k07_project_id"],
                              "revision": (grant_result.get("k07") or {}).get("revision")}
        except S03Error as exc:
            warning = "%s: %s" % (exc.code, exc)
            profile["k07"] = {"project_id": None, "error": warning}
        profile["grant"] = {"active_id": (grant_result or {}).get("grant", {}).get("grant_id")}
        _save_profile(profile)
        try:
            core.append_event(project_path, {
                "kind": "S03_PROJECT_IMPORTED", "source": str(source),
                "project_id": canonical_id, "import_mode": import_mode,
                "read_only": True})
        except Exception:  # noqa: BLE001 - metadata event must not fail the import
            pass
        try:
            pending_path.unlink()
        except OSError:
            pass
        return {"ok": True, "project_id": canonical_id,
                "profile": profile, "grant": grant_result,
                "identity": identity_link,
                "warning": warning, "scan": _trim_scan(scan),
                "message": "导入完成；只读授权已生效（K07 校验通过）" if not warning
                else "导入完成，但只读授权未生效；源文件仍默认拒绝"}


def import_now(source, **kwargs) -> dict:
    preview = import_preview(source, name=kwargs.get("name", ""),
                             goal=kwargs.get("goal", ""),
                             import_mode=kwargs.get("import_mode", "copy"))
    if preview.get("already_registered"):
        return preview
    if not preview.get("can_apply"):
        raise S03Error("存在阻塞冲突，未导入", "E_IMPORT_CONFLICT",
                       conflicts=preview.get("blocking_conflicts"))
    return import_apply(preview["token"], approver=kwargs.get("approver", "local-import"))


def _core():
    try:
        from personal import core  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise S03Error("既有 core 不可用: %s" % exc, "CORE_UNAVAILABLE") from exc
    return core


def list_projects() -> dict:
    with _LOCK:
        catalog = _catalog()
        grants.list_grants()
        k07_status = k07.status()
        rows = []
        for project_id, profile in catalog["projects"].items():
            if not isinstance(profile, dict):
                continue
            target = (profile.get("target") or {}).get("path")
            entry = None
            if target:
                try:
                    entry = registry.find_entry(Path(target))
                except Exception:  # noqa: BLE001
                    entry = None
            active = grants.active_for(project_id)
            canon = _canonical_identity(target) if target else {}
            rows.append({
                "project_id": project_id,
                "canonical_project_id": canon.get("project_id") or (entry or {}).get("project_id"),
                "state_root": canon.get("state_root") or target,
                "workspace_root": canon.get("workspace_root") or target,
                "display_name": profile.get("display_name"),
                "goal": profile.get("goal"),
                "status": profile.get("status"),
                "stack": (profile.get("stack") or {}).get("primary_label"),
                "stack_id": (profile.get("stack") or {}).get("primary"),
                "source": (profile.get("source") or {}).get("path"),
                "target": target,
                "import_mode": profile.get("import_mode"),
                "registered": bool(entry and entry.get("registered", True) is not False),
                "grant": {
                    "mode": (active or {}).get("mode"),
                    "status": (active or {}).get("status"),
                    "expires_at": (active or {}).get("expires_at"),
                    "grant_id": (active or {}).get("grant_id"),
                },
                "k07": k07.membership((profile.get("k07") or {}).get("project_id") or ""),
                "updated_at": profile.get("updated_at"),
            })
        rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        return {
            "schema": "agenthub.s03.projects-list/1",
            "version": __version__,
            "data_root": str(data_root()),
            "catalog": str(_catalog_path()),
            "count": len(rows),
            "projects": rows,
            "k07": k07_status,
            "registry": registry.count_registered(),
            "limits": {"modes": list(MODES)},
        }


def project_detail(project_id: str, *, include_timeline: bool = True) -> dict:
    with _LOCK:
        profile = _profile(project_id)
        target = Path((profile.get("target") or {}).get("path") or "")
        entry = None
        if target.is_dir():
            try:
                entry = registry.find_entry(target)
            except Exception:  # noqa: BLE001
                entry = None
        grant_summary = grants.summary_for(project_id)
        k07_id = (profile.get("k07") or {}).get("project_id")
        k07_member = k07.membership(k07_id) if k07_id else {"present": False}
        active = grant_summary.get("active")
        read_access = bool(k07_member.get("present") and active
                           and active.get("mode") in MODES
                           and not is_expired(active.get("expires_at")))
        public_profile = _public_profile(profile)
        detail = {
            "schema": "agenthub.s03.project-detail/1",
            "version": __version__,
            "project_id": project_id,
            "profile": public_profile,
            "templates": public_profile.get("templates") or {},
            "registry": {"registered": bool(entry and entry.get("registered", True) is not False),
                         "entry": entry},
            "grants": grant_summary,
            "k07": k07_member,
            "access": {
                "read": read_access,
                "write": bool(active and active.get("mode") != "read_only"),
                "write_scope": "exclusive_workspace_only",
                "source_mutation": False,
            },
            "timeline": timeline.build(profile) if include_timeline else None,
            "limitations": __import__("agenthub_projects").LIMITATIONS,
            "next": {
                "approve": "python -m agenthub_projects approve <ticket> --approver <name>",
                "exit": "python -m agenthub_projects exit %s" % project_id,
            },
        }
        return detail


def _public_profile(profile: dict) -> dict:
    document = dict(profile)
    fingerprint = dict(document.get("fingerprint") or {})
    fingerprint.pop("entries", None)
    document["fingerprint"] = fingerprint
    if not document.get("templates"):
        document["templates"] = templates.build(
            document.get("scan_summary") or document.get("scan") or {})
    return document


def grant_preview(project_id: str, *, mode: str, write_allow=None,
                  expires_hours=None, task_id: str = "", read_source: bool = True) -> dict:
    with _LOCK:
        profile = _profile(project_id)
        result = grants.preview(profile, mode=mode, write_allow=write_allow,
                                expires_hours=expires_hours, task_id=task_id,
                                read_source=read_source)
        return result


def grant_approve(ticket: str, approver: str) -> dict:
    with _LOCK:
        profiles = _profiles()
        result = grants.approve(ticket, approver, profiles)
        profile = profiles.get(result["grant"]["project_id"])
        if profile:
            profile["k07"] = {"project_id": result["grant"]["k07_project_id"],
                              "revision": (result.get("k07") or {}).get("revision")}
            profile["grant"] = {"active_id": result["grant"]["grant_id"]}
            _save_profile(profile)
        return result


def grant_revoke(grant_id: str, approver: str = "local-user",
                 reason: str = "local revoke") -> dict:
    with _LOCK:
        profiles = _profiles()
        result = grants.revoke(grant_id, approver, profiles, reason)
        profile = profiles.get(result["grant"]["project_id"])
        if profile:
            profile["k07"] = {"project_id": None,
                              "revision": (result.get("k07") or {}).get("revision")}
            profile["grant"] = {"active_id": None}
            _save_profile(profile)
        return result


def _verify_preserved(profile: dict, target: Path) -> dict:
    entries = (profile.get("fingerprint") or {}).get("entries") or []
    missing, changed = [], []
    for item in entries:
        rel = item.get("path")
        path = target / rel
        if not path.is_file():
            missing.append(rel)
            continue
        try:
            if path.stat().st_size != item.get("bytes") or sha256_file(path) != item.get("sha256"):
                changed.append(rel)
        except OSError:
            missing.append(rel)
    return {
        "checked_files": len(entries),
        "preserved_files": len(entries) - len(missing) - len(changed),
        "missing": missing[:20],
        "changed": changed[:20],
        "sampled": bool((profile.get("fingerprint") or {}).get("sampled")),
        "ok": not missing and not changed,
        "note": "按导入时记录的相对路径、字节数与 SHA-256 复核；未删除任何文件",
    }


def exit_project(project_id: str, *, revoke: bool = True) -> dict:
    with _LOCK:
        profile = _profile(project_id)
        if profile.get("status") == "exited":
            return {"ok": True, "already": True, "profile": _public_profile(profile),
                    "message": "项目已退出登记"}
        target = Path((profile.get("target") or {}).get("path") or "")
        validation = grants.list_grants(project_id)
        approver = "local-exit"
        if revoke:
            for grant in validation["active"]:
                try:
                    grants.revoke(grant["grant_id"], approver, _profiles(),
                                  "safe exit")
                except S03Error:
                    pass
            for grant in validation["pending"]:
                grant["status"] = "revoked"
                grant["revoked_at"] = now_iso()
                grant["revoke_reason"] = "safe exit"
                grants._save(grants._doc())
        registry_result = {"changed": False}
        if target.is_dir():
            registry_result = registry.unregister(target, reason="s03_safe_exit")
        preservation = _verify_preserved(profile, target) if target.is_dir() else {
            "ok": False, "checked_files": 0, "missing": ["<target missing>"],
            "note": "目标目录不可用"}
        profile["status"] = "exited"
        profile["exited_at"] = now_iso()
        profile["exit"] = {"registry": registry_result, "preservation": preservation,
                           "deleted_files": 0, "revoked_grants": revoke}
        _save_profile(profile)
        k07_result = k07.apply(_profiles(), grants._doc()["grants"])
        return {
            "ok": bool(preservation.get("ok")) and bool(k07_result.get("ok")),
            "project_id": project_id,
            "profile": _public_profile(profile),
            "registry": registry_result,
            "preservation": preservation,
            "k07": k07_result,
            "deleted_files": 0,
            "message": ("已解除登记并撤销授权；原项目文件保留，未删除任何文件"
                        if preservation.get("ok") else
                        "已解除登记；但文件复核不完整，请查看 preservation 明细"),
        }


def health() -> dict:
    with _LOCK:
        return {
            "schema": "agenthub.s03.health/1",
            "ok": True,
            "version": __version__,
            "python": __import__("sys").version.split()[0],
            "data_root": str(data_root()),
            "s03_root": str(s03_root()),
            "catalog": str(_catalog_path()),
            "k07": k07.status(),
            "registry": registry.count_registered(),
            "node": k07.node_bin(),
            "modes": list(MODES),
            "no_os_isolation": True,
            "limits": __import__("agenthub_projects").LIMITATIONS,
            "generated_at": now_iso(),
        }


def refresh() -> dict:
    with _LOCK:
        swept = grants.sweep()
        document = grants._doc()
        if swept.get("changed"):
            k07.apply(_profiles(), document["grants"])
        _cleanup_pending()
        return {"ok": True, "expired": swept.get("changed"),
                "grants": grants.list_grants()["counts"],
                "k07": k07.status(),
                "at": now_iso()}


def _cleanup_pending() -> None:
    folder = s03_root() / "pending_imports"
    if not folder.is_dir():
        return
    for path in folder.glob("*.json"):
        doc = read_json(path, {})
        if not isinstance(doc, dict) or is_expired(doc.get("expires_at")):
            try:
                path.unlink()
            except OSError:
                pass


def find_project(query: str) -> dict | None:
    text = str(query or "").strip()
    if not text:
        return None
    for project_id, profile in _profiles().items():
        target = str((profile.get("target") or {}).get("path") or "")
        if text in (project_id, target, profile.get("display_name")):
            return profile
    lowered = text.lower()
    for project_id, profile in _profiles().items():
        if lowered in str(profile.get("display_name") or "").lower():
            return profile
    return None
