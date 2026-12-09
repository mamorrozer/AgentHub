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
                   sha256_file, validate_rel, write_json, writer_lock)

_LOCK = threading.RLock()
PENDING_TTL_MINUTES = 60
MAX_COPY_BYTES = 512 * 1024 * 1024

SYNC_SCHEMA = "agenthub.s03.n02-sync/1"
N02_RETRY_HINT = "python -m agenthub_projects refresh"


def _n02_project_sync(project_id: str) -> dict:
    """Project exactly this project into the N02 allowlist; never raises.

    A sync fault must not undo an otherwise valid import, and it must not be
    silent either: the result is returned *and* persisted in the S03 profile so
    a later task-scan rejection has a recorded cause.
    """
    result = {"schema": SYNC_SCHEMA, "ok": False, "project_id": None,
              "code": "N02_SYNC_UNAVAILABLE", "failed": [],
              "error": "agenthub_integration.project_bridge unavailable",
              "retry": N02_RETRY_HINT, "at": now_iso()}
    try:
        from agenthub_integration import project_bridge
        raw = project_bridge.sync_n02(project_id)
    except Exception as exc:  # noqa: BLE001 - reported, never silent
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    if isinstance(raw, dict):
        result.update(raw)
    result["schema"] = SYNC_SCHEMA
    ok = bool(raw.get("ok")) if isinstance(raw, dict) else False
    result["ok"] = ok
    if ok:  # a success must not keep the placeholder's diagnosis fields
        result["code"] = (raw.get("code") if isinstance(raw, dict) else None) or "N02_REGISTERED"
        result["error"] = ""
    result["retry"] = N02_RETRY_HINT
    result.setdefault("at", now_iso())
    return result


def _n02_state(result: dict) -> dict:
    """The durable, compact diagnosis stored in the S03 profile."""
    return {"ok": bool(result.get("ok")),
            "project_id": result.get("project_id"),
            "code": result.get("code") or ("N02_REGISTERED" if result.get("ok") else "N02_NOT_REGISTERED"),
            "error": result.get("error") or "",
            "failed": result.get("failed") or [],
            "retry": result.get("retry") or N02_RETRY_HINT,
            "at": result.get("at") or now_iso()}


def _n02_reconcile() -> dict:
    """Whole-catalog retry: same function the import uses, no second path."""
    result = {"schema": SYNC_SCHEMA, "ok": False, "added": [], "kept": [], "failed": [],
              "synced": [], "code": "N02_SYNC_UNAVAILABLE",
              "error": "agenthub_integration.project_bridge unavailable",
              "retry": N02_RETRY_HINT, "at": now_iso()}
    try:
        from agenthub_integration import project_bridge
        raw = project_bridge.sync_n02()
    except Exception as exc:  # noqa: BLE001
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    if isinstance(raw, dict):
        result.update(raw)
    result["schema"] = SYNC_SCHEMA
    ok = bool(raw.get("ok")) if isinstance(raw, dict) else False
    result["ok"] = ok
    if ok:
        result["code"] = (raw.get("code") if isinstance(raw, dict) else None) or "N02_REGISTERED"
        result["error"] = ""
    result["retry"] = N02_RETRY_HINT
    result.setdefault("at", now_iso())
    try:  # record per-project state in the existing catalog (no new file)
        document = _catalog()
        failed_by = {item.get("s03_project_id"): item
                     for item in result.get("failed") or [] if item.get("s03_project_id")}
        synced = set(result.get("synced") or [])
        for pid, profile in (document.get("projects") or {}).items():
            if not isinstance(profile, dict):
                continue
            nid = project_bridge.n02_id(pid)
            if nid in synced:
                profile["n02_sync"] = _n02_state({
                    "ok": True, "project_id": nid, "at": result.get("at"),
                    "code": "N02_REGISTERED", "error": "",
                    "failed": []})
            elif pid in failed_by:
                profile["n02_sync"] = _n02_state({**failed_by[pid], "ok": False,
                                                  "project_id": nid,
                                                  "at": result.get("at")})
        _save_catalog(document)
    except Exception:  # noqa: BLE001 - bookkeeping must not fail the retry
        pass
    return result


def _n02_health() -> dict:
    """Cheap, read-only drift view for health/diagnosis (never writes)."""
    out = {"config": "", "registered": 0, "catalog_active": 0, "drift": [],
           "state": "unknown"}
    try:
        from agenthub_integration import project_bridge
        rows = project_bridge.load_catalog()
        active = [row["n02_id"] for row in rows if row.get("n02_id")]
        config = project_bridge.n02_config_path()
        out["config"] = str(config)
        out["catalog_active"] = len(active)
        if not config.is_file():
            out["state"] = "config_missing"
            out["drift"] = active
            return out
        document = json.loads(config.read_text(encoding="utf-8-sig"))
        projects = document.get("projects") or {}
        out["registered"] = len(projects)
        out["drift"] = [pid for pid in active if pid not in projects]
        out["state"] = "ok" if not out["drift"] else "drift"
    except Exception as exc:  # noqa: BLE001
        out["state"] = "error"
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def _n02_detail(profile: dict) -> dict:
    """Per-project diagnosis for detail/CLI/Panel, using the same allowlist."""
    result = {"registered": False, "project_id": None,
              "sync": profile.get("n02_sync") or {}, "retry": N02_RETRY_HINT}
    try:
        from agenthub_integration import project_bridge
        state = project_bridge.is_registered(str(profile.get("project_id") or ""))
        result.update(state)
    except Exception as exc:  # noqa: BLE001
        result["code"] = "N02_SYNC_UNAVAILABLE"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
    return result


def _project_consistency(profile: dict, project_path: Path) -> dict:
    """One verdict across the five views an import must leave in agreement.

    ``catalog`` / ``registry`` / ``grant`` / ``k07`` / ``n02`` are checked by
    reading the same authorities the product uses; a missing projection is
    never papered over by a later ``refresh``.
    """
    project_id = str(profile.get("project_id") or "")
    catalog = bool(_profiles().get(project_id))
    try:
        entry = registry.find_entry(project_path)
        registered = bool(entry and entry.get("registered", True) is not False)
    except Exception:  # noqa: BLE001 - unreadable registry is a failed view
        registered = False
    try:
        grant_active = bool(grants.active_for(project_id))
    except Exception:  # noqa: BLE001
        grant_active = False
    k07_id = str((profile.get("k07") or {}).get("project_id") or "")
    try:
        k07_present = bool(k07_id and k07.membership(k07_id).get("present"))
    except Exception:  # noqa: BLE001
        k07_present = False
    try:
        from agenthub_integration import project_bridge
        n02_present = bool(project_bridge.is_registered(project_id).get("registered"))
    except Exception:  # noqa: BLE001
        n02_present = False
    consistent = all((catalog, registered, grant_active, k07_present, n02_present))
    code = "VIEWS_CONSISTENT"
    if not consistent:
        missing = [name for name, ok in (("catalog", catalog), ("registry", registered),
                                         ("grant", grant_active), ("k07", k07_present),
                                         ("n02", n02_present)) if not ok]
        code = "VIEWS_INCONSISTENT:" + ",".join(missing)
    return {"catalog": catalog, "registry": registered, "grant": grant_active,
            "k07": k07_present, "n02": n02_present,
            "consistent": bool(consistent), "code": code,
            "checked_at": now_iso()}


def _existing_profile(catalogue_id: str) -> dict | None:
    """Find the active profile for one source identity (B3 duplicate import).

    The catalog is keyed by the canonical identity id, while the scanner reports
    the *catalogue* id.  Looking up only by the latter never matched, so the
    "same source already registered" branch in ``import_preview`` was dead code
    and a second import minted a second canonical id - two registrations, later
    two N02 entries, for one project.  Match on the catalogue id as well; this
    reads the S03 catalog only and does not touch the identity resolver.
    """
    profiles = _profiles()
    hit = profiles.get(catalogue_id)
    if isinstance(hit, dict) and hit.get("status") == "active":
        return hit
    for profile in profiles.values():
        if not isinstance(profile, dict):
            continue
        if (profile.get("catalogue_project_id") == catalogue_id
                and profile.get("status") == "active"):
            return profile
    return None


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
    if not re.fullmatch(r"imp_[0-9a-f]{16}", str(token)):
        raise S03Error("导入票据格式无效", "E_TOKEN_INVALID")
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
        existing = _existing_profile(profile_id)
        if existing:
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
    # C3: one import is a whole transaction over catalog/registry/grants/K07/N02.
    with _LOCK, writer_lock():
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
            # C3 duplicate gate: two concurrent imports of one source used to
            # mint two profiles because the check in import_preview ran before
            # the writer gate.  Inside the gate the second one is an explicit
            # refusal, never a second registration.
            for _pid, _existing in _profiles().items():
                if (_existing.get("catalogue_project_id") == scan["project_id"]
                        or _existing.get("project_id") == requested_id):
                    if _existing.get("status") == "active":
                        raise S03Error("该源目录已经登记（%s），未重复导入" % _pid,
                                       "E_ALREADY_REGISTERED", project_id=_pid,
                                       target=(_existing.get("target") or {}).get("path"))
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
            # C3: an import that cannot write its grant/K07 projection is an
            # explicit refusal, not an "ok" record that points at nothing.
            warning = "%s: %s" % (exc.code, exc)
            profile["status"] = "import_rejected"
            profile["rejection"] = {"code": exc.code, "error": str(exc),
                                    "at": now_iso(), "stage": "grant_k07"}
            profile["k07"] = {"project_id": None, "error": warning}
            profile["grant"] = {"active_id": None}
            profile["n02_sync"] = {"ok": False, "code": "NOT_ATTEMPTED_REJECTED",
                                   "error": "授权投影失败，未向 N02 登记", "at": now_iso()}
            _save_profile(profile)
            try:
                registry.unregister(project_path, reason="s03_import_rejected")
            except Exception:  # noqa: BLE001 - registry is best-effort here
                pass
            return {"ok": False, "status": "REJECTED", "code": "E_IMPORT_REJECTED",
                    "project_id": canonical_id, "profile": profile,
                    "warning": warning, "grant": None, "identity": identity_link,
                    "n02_sync": profile["n02_sync"], "task_ready": False,
                    "consistency": {"catalog": True, "registry": False,
                                    "grant": False, "k07": False, "n02": False,
                                    "consistent": False,
                                    "code": "IMPORT_REJECTED_AUTHORIZATION"},
                    "message": "导入被明确拒绝：%s（工程目录已保留，可在修复后重试）" % warning}
        profile["grant"] = {"active_id": (grant_result or {}).get("grant", {}).get("grant_id")}
        _save_profile(profile)
        try:
            core.append_event(project_path, {
                "kind": "S03_PROJECT_IMPORTED", "source": str(source),
                "project_id": canonical_id, "import_mode": import_mode,
                "read_only": True})
        except Exception:  # noqa: BLE001 - metadata event must not fail the import
            pass
        # B3: the import itself is S03-only by design; the N02 allowlist is a
        # projection of that authority and has to be written here, once, for
        # every entry point (HTTP, CLI, ui_server).  A sync fault never rolls the
        # import back, but it is reported and persisted instead of hidden.
        n02_sync = _n02_project_sync(canonical_id)
        profile["n02_sync"] = _n02_state(n02_sync)
        _save_profile(profile)
        consistency = _project_consistency(profile, project_path)
        profile["consistency"] = consistency
        _save_profile(profile)
        task_ready = bool(consistency.get("consistent"))
        n02_warning = ""
        if not task_ready:
            n02_warning = ("导入已写入，但授权/登记视图不一致（%s）："
                           "修复后运行 %s 重试" % (consistency.get("code") or "NOT_READY",
                                                   N02_RETRY_HINT))
        try:
            pending_path.unlink()
        except OSError:
            pass
        if warning or not task_ready:
            message = "导入完成，但尚未就绪；" + "；".join(
                item for item in (warning, n02_warning) if item)
        else:
            message = "导入完成；只读授权已生效（K07 校验通过），N02 已登记该工程"
        return {"ok": task_ready,
                "status": "READY" if task_ready else "REGISTERED_NOT_READY",
                "code": "IMPORT_READY" if task_ready else "E_IMPORT_NOT_READY",
                "project_id": canonical_id,
                "profile": profile, "grant": grant_result,
                "identity": identity_link,
                "warning": warning, "n02_sync": n02_sync,
                "consistency": consistency,
                "task_ready": task_ready, "scan": _trim_scan(scan),
                "message": message}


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
            "n02": _n02_detail(profile),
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
    with _LOCK, writer_lock():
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
    with _LOCK, writer_lock():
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
    with _LOCK, writer_lock():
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
                document = grants._doc()
                for pending in document["grants"]:
                    if pending.get("grant_id") == grant["grant_id"]:
                        pending.update(status="revoked", revoked_at=now_iso(), revoke_reason="safe exit")
                grants._save(document)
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
            "n02": _n02_health(),
            "registry": registry.count_registered(),
            "node": k07.node_bin(),
            "modes": list(MODES),
            "no_os_isolation": True,
            "limits": __import__("agenthub_projects").LIMITATIONS,
            "generated_at": now_iso(),
        }


def refresh() -> dict:
    """Housekeeping + the retry path for a failed N02 projection.

    ``refresh`` is the existing verb on CLI/API/UI; it is not a second sync
    entry point - it calls the very function an import calls, over the whole
    catalog, so a project that failed to register can be repaired without
    re-importing it.
    """
    with _LOCK, writer_lock():
        swept = grants.sweep()
        document = grants._doc()
        if swept.get("changed"):
            k07.apply(_profiles(), document["grants"])
        _cleanup_pending()
        n02_sync = _n02_reconcile()
        return {"ok": bool(n02_sync.get("ok")), "expired": swept.get("changed"),
                "grants": grants.list_grants()["counts"],
                "k07": k07.status(),
                "n02_sync": n02_sync,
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


def ensure_demo_project(demo_path: Path | str) -> dict:
    """Register the seeded v030-demo in S03 catalog/grants/U07/K07/N02 idempotently."""
    target = Path(demo_path).resolve()
    if not target.is_dir():
        return {"ok": False, "state": "missing", "project_id": "v030-demo",
                "error": "demo path not found: %s" % target}
    with _LOCK, writer_lock():
        existing = next(
            (p for p in _profiles().values()
             if isinstance(p, dict) and p.get("origin") == "v030_bootstrap"
             and p.get("status") == "active"),
            None,
        )
        if existing and grants.active_for(existing["project_id"]):
            return {"ok": True, "state": "kept", "project_id": existing["project_id"]}
        goal = "AgentHub 本地离线演示项目（合成示例）"
        name = "v030-demo（演示示例）"
        if not (target / ".agenthub_personal" / "state.json").is_file():
            _core().project_init(target, goal)
        reg = registry.register(target, name, goal, "A_quick_fix")
        canonical_id = str((reg or {}).get("project_id") or "")
        if not canonical_id:
            return {"ok": False, "state": "error", "error": "registry failed to return project_id"}
        try:
            from agenthub_project_identity import Resolver
            Resolver().register(
                state_root=target, workspace_root=target,
                display_name=name, origin="v030_bootstrap",
                authorize=True, project_id=canonical_id, allow_name_conflict=True)
        except Exception:  # noqa: BLE001
            pass
        profile = existing if isinstance(existing, dict) else {}
        profile.update({
            "schema": SCHEMA_PROFILE,
            "project_id": canonical_id,
            "catalogue_project_id": canonical_id,
            "display_name": name,
            "goal": goal,
            "status": "active",
            "origin": "v030_bootstrap",
            "synthetic": True,
            "import_mode": "builtin_demo",
            "source": {"path": str(target), "identity_digest": "builtin-v030-demo"},
            "source_identity_digest": "builtin-v030-demo",
            "target": {"path": str(target), "mode": "builtin_demo",
                       "registry_key": registry.rel(target)},
            "stack": {"primary": "python", "primary_label": "Python 演示"},
            "created_at": profile.get("created_at") or now_iso(),
            "updated_at": now_iso(),
        })
        _save_profile(profile)
        profiles = _profiles()
        if not grants.active_for(canonical_id):
            preview = grants.preview(profile, mode="read_only", approver_hint="bootstrap")
            grant_res = grants.approve(preview["ticket"], "bootstrap", profiles)
            profile["k07"] = {"project_id": preview["grant"]["k07_project_id"],
                              "revision": (grant_res.get("k07") or {}).get("revision")}
            _save_profile(profile)
        n02_sync = _n02_project_sync(canonical_id)
        profile["n02_sync"] = _n02_state(n02_sync)
        _save_profile(profile)
        return {"ok": True, "state": "registered", "project_id": canonical_id,
                "n02_sync": n02_sync}
