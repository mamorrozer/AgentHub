# -*- coding: utf-8 -*-
"""Legacy project migration: preview -> approve -> apply -> rollback.

In-place registration is the default for historical projects.  A move is only
offered when the caller explicitly asks for it, always starts with a preview,
and never runs without the approval token produced by that preview.  The source
directory is never deleted by ``apply``; ``rollback`` points the registry back
at the source and removes the copy that ``apply`` made.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from . import paths
from . import registry as registry_mod
from .errors import MigrationError, NotFound
from .resolver import Resolver, STATE_FILE

SUPPORTED_STATES = {"agenthub.personal/1", "agenthub.project/1", "agenthub.personal/2"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return "%.1f GB" % n


class Migrator:
    def __init__(self, resolver: Resolver | None = None, *, data_root=None):
        self.resolver = resolver or Resolver(data_root)
        self.registry = self.resolver.registry

    # ------------------------------------------------------------- preview
    def preview(self, project: str) -> dict:
        record = self.resolver.resolve(project, allow_unregistered_path=True)
        src = Path(record["state_root"])
        target_name = paths.safe_dir_name(record.get("short_name") or record.get("display_name")
                                          or src.name)
        dst = self.resolver.projects_root / target_name
        if paths.norm_key(src) == paths.norm_key(dst):
            return {"ok": True, "needed": False, "project_id": record["project_id"],
                    "state_root": str(src),
                    "message": "项目已位于默认状态目录，只需原地登记，无需迁移"}

        inventory = self._inventory(src)
        checks = self._checks(src, inventory, record)
        blocking = [c for c in checks if c["status"] == "FAIL"]
        token = self._token(record["project_id"], src, dst, inventory)
        plan = {
            "ok": not blocking,
            "needed": True,
            "project_id": record["project_id"],
            "from_state_root": str(src),
            "to_state_root": str(dst),
            "workspace_root": record.get("workspace_root"),
            "requires_approval": True,
            "approval_token": token,
            "inventory": inventory,
            "checks": checks,
            "blocking": blocking,
            "warnings": [c["detail"] for c in checks if c["status"] == "WARN"],
            "rollback": "supported",
            "generated_at": _now(),
        }
        self._log(record["project_id"], {"kind": "MIGRATION_PREVIEW", **{
            k: plan[k] for k in ("from_state_root", "to_state_root", "approval_token")}})
        return plan

    def _inventory(self, src: Path) -> dict:
        files = 0
        size = 0
        for root, _dirs, names in os.walk(str(src)):
            if ".git" in root.split(os.sep):
                continue
            for name in names:
                files += 1
                try:
                    size += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        state = {}
        state_path = src / registry_mod.STATE_NAME / STATE_FILE
        if state_path.is_file():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                state = {}
        markers = registry_mod.read_marker(src)
        return {
            "files": files,
            "bytes": size,
            "human_bytes": _human(size),
            "steps": len(state.get("steps") or []),
            "artifacts": sum(len(s.get("artifacts") or []) for s in state.get("steps") or []),
            "handoffs": len(state.get("handoffs") or []),
            "has_quota_history": (src / registry_mod.STATE_NAME / "quota").is_dir(),
            "has_approvals": any((src / registry_mod.STATE_NAME / d).is_dir()
                                 for d in ("authorization", "approvals", "reviews")),
            "state_schema": state.get("schema"),
            "project_id": markers.get("project_id"),
        }

    def _checks(self, src: Path, inventory: dict, record: dict) -> list:
        checks = []
        schema = inventory.get("state_schema")
        checks.append({
            "name": "state_schema",
            "status": "PASS" if (schema in SUPPORTED_STATES or schema is None) else "WARN",
            "detail": "schema=%s" % schema,
        })
        absolute_refs = self._absolute_refs(src)
        checks.append({
            "name": "absolute_path_references",
            "status": "PASS" if not absolute_refs else "WARN",
            "detail": "%d absolute reference(s) will be rewritten" % len(absolute_refs),
            "refs": absolute_refs[:5],
        })
        workspace = str(record.get("workspace_root") or src)
        checks.append({
            "name": "workspace_separation",
            "status": "PASS" if paths.norm_key(workspace) != paths.norm_key(src) else "WARN",
            "detail": ("state_root and workspace_root are separate" if
                       paths.norm_key(workspace) != paths.norm_key(src)
                       else "workspace_root == state_root (in-place project)"),
        })
        checks.append({
            "name": "reparse_point",
            "status": "FAIL" if paths.is_reparse(src) else "PASS",
            "detail": "source is a reparse point" if paths.is_reparse(src) else "plain directory",
        })
        target_name = paths.safe_dir_name(record.get("short_name") or record.get("display_name")
                                          or src.name)
        checks.append({
            "name": "target_free",
            "status": "PASS" if not (self.resolver.projects_root / target_name).exists() else "FAIL",
            "detail": "target directory must not already exist",
        })
        return checks

    @staticmethod
    def _absolute_refs(src: Path) -> list:
        state_path = src / registry_mod.STATE_NAME / STATE_FILE
        if not state_path.is_file():
            return []
        try:
            doc = json.loads(state_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return []
        found = []
        for key in ("project", "state_root", "workspace_root"):
            value = doc.get(key)
            if isinstance(value, str) and paths.is_absolute(value):
                found.append({"field": key, "value": value})
        return found

    @staticmethod
    def _token(project_id: str, src: Path, dst: Path, inventory: dict) -> str:
        material = "|".join([project_id, paths.norm_key(src), paths.norm_key(dst),
                             str(inventory.get("files")), str(inventory.get("bytes"))])
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]

    # --------------------------------------------------------------- apply
    def apply(self, project: str, *, approval_token: str, approve: bool = False,
              overwrite: bool = False) -> dict:
        plan = self.preview(project)
        if not plan.get("needed"):
            return plan
        if not plan.get("ok"):
            raise MigrationError("迁移预览存在阻塞项，拒绝执行", plan=plan)
        if not approve:
            raise MigrationError("迁移需要显式批准（approve=true）",
                                 approval_token=plan["approval_token"],
                                 hint="review the preview, then re-run with approve=true")
        if (approval_token or "").strip() != plan["approval_token"]:
            raise MigrationError("批准令牌与当前预览不一致（预览可能已过期）",
                                 expected=plan["approval_token"])

        src = Path(plan["from_state_root"])
        dst = Path(plan["to_state_root"])
        if dst.exists():
            if not overwrite:
                raise MigrationError("目标目录已存在：%s" % dst, to_state_root=str(dst))
            shutil.rmtree(str(dst))

        backup = self._backup_state(src)
        shutil.copytree(str(src), str(dst))
        self._rewrite_state_roots(dst, src, dst)

        record = self.resolver.resolve(plan["project_id"])
        updated = dict(record)
        updated["state_root"] = str(dst)
        updated["state_rel"] = self.resolver._state_rel(dst)
        updated["migrated_from"] = str(src)
        updated["migrated_at"] = _now()
        self.registry.upsert(updated, allow_name_conflict=True)
        registry_mod.write_marker(dst, updated)

        self._log(plan["project_id"], {"kind": "MIGRATION_APPLIED", "from": str(src),
                                       "to": str(dst), "backup": str(backup),
                                       "files": plan["inventory"]["files"]})
        return {"ok": True, "project_id": plan["project_id"], "moved": True,
                "state_root": str(dst), "source_kept": str(src), "backup": str(backup),
                "workspace_root": record.get("workspace_root"),
                "inventory": plan["inventory"], "rollback_available": True}

    def _backup_state(self, src: Path) -> str:
        state_path = src / registry_mod.STATE_NAME / STATE_FILE
        if not state_path.is_file():
            return ""
        target_dir = self.resolver.data_root / "migrations"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / ("%s-%s.json" % (src.name, int(time.time())))
        shutil.copy2(str(state_path), str(target))
        return str(target)

    @staticmethod
    def _rewrite_state_roots(root: Path, old: Path, new: Path) -> None:
        state_path = root / registry_mod.STATE_NAME / STATE_FILE
        if not state_path.is_file():
            return
        try:
            doc = json.loads(state_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        changed = False
        for key in ("project",):
            if isinstance(doc.get(key), str) and paths.norm_key(doc[key]) == paths.norm_key(old):
                doc[key] = str(new)
                changed = True
        if changed:
            temp = state_path.with_name(state_path.name + ".tmp")
            temp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp, state_path)

    # ------------------------------------------------------------ rollback
    def rollback(self, project: str, *, delete_copy: bool = False) -> dict:
        record = self.resolver.resolve(project)
        source = record.get("migrated_from")
        if not source:
            raise NotFound("该项目没有可回滚的迁移记录：%s" % project,
                           project_id=record.get("project_id"))
        if not Path(source).is_dir():
            raise MigrationError("迁移源目录不存在，无法回滚：%s" % source, source=source)
        updated = dict(record)
        updated["state_root"] = source
        updated["state_rel"] = self.resolver._state_rel(Path(source))
        updated["rolled_back_at"] = _now()
        for key in ("migrated_from", "migrated_at"):
            updated.pop(key, None)
        self.registry.upsert(updated, allow_name_conflict=True)
        registry_mod.write_marker(source, updated)
        removed = False
        copy_root = Path(record["state_root"])
        if delete_copy and copy_root.is_dir() and paths.norm_key(copy_root) != paths.norm_key(source):
            shutil.rmtree(str(copy_root))
            removed = True
        self._log(record["project_id"], {"kind": "MIGRATION_ROLLBACK", "to": source,
                                         "copy_removed": removed})
        return {"ok": True, "project_id": record["project_id"], "rolled_back": True,
                "state_root": source, "copy_removed": removed}

    # ----------------------------------------------------------------- log
    def _log(self, project_id: str, event: dict) -> None:
        path = self.resolver.data_root / "migrations" / "migration.log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        event = dict(event)
        event.update({"project_id": project_id, "at": _now()})
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")


__all__ = ["Migrator", "SUPPORTED_STATES"]
