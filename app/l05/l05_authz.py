# -*- coding: utf-8 -*-
"""File permission revocation against two real stores.

Revocation is not a panel flag:

* ``personal.authorization`` project policy disables the clients;
* the K07 ``PolicyStore`` file (``tools/local_bridge/config/projects.json``)
  loses the project entry, so the next ``read_file`` returns ``E_PROJECT``.

Restore is deliberately narrow.  It only undoes fields that still carry the
exact revoke marker written by this operation.  Any newer policy change made
after the revoke is preserved; it is never overwritten from a backup blob.
"""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime
from pathlib import Path

from . import l05_core, l05_paths, l05_probe

ONLINE_CLIENTS = ("codex", "deepseek", "doubao", "workbuddy", "opencode",
                  "antigravity", "local")


def _project(project: str) -> Path:
    target = l05_probe._project_bounds(project)
    if target is None:
        raise ValueError("项目不在 L05 授权数据区: %s" % project)
    return target


def _local_policy(project: Path) -> Path:
    return project / ".agenthub_personal" / "worker_policy.json"


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _record() -> dict:
    doc = l05_core.read_json(l05_paths.revocations_path(), {})
    if not isinstance(doc, dict):
        doc = {}
    doc.setdefault("schema", "agenthub.l05.revocations/2")
    doc.setdefault("projects", {})
    return doc


def _save_record(doc: dict) -> None:
    doc["updated_at"] = l05_core.now_iso()
    l05_core.write_json(l05_paths.revocations_path(), doc)


def _overlaps(root: str, target: Path) -> bool:
    try:
        a = Path(root).resolve()
        b = target.resolve()
        return os.path.commonpath([str(a), str(b)]) in (str(a), str(b))
    except (OSError, ValueError):
        return False


def _k07_entry(doc: dict, target: Path) -> tuple[int, dict] | tuple[None, None]:
    for index, entry in enumerate(doc.get("projects") or []):
        if not isinstance(entry, dict):
            continue
        roots = entry.get("roots") or []
        for root in roots:
            path = root.get("path") if isinstance(root, dict) else root
            if path and _overlaps(str(path), target):
                return index, entry
    return None, None


def _k07_snapshot(target: Path) -> dict:
    path = l05_paths.local_bridge_policy()
    doc = _read(path)
    index, entry = _k07_entry(doc, target)
    return {"path": l05_core.redact(str(path)), "exists": path.is_file(),
            "project_present": entry is not None,
            "project_id": entry.get("id") if entry else None,
            "project_count": len(doc.get("projects") or [])}


def _k07_revoke(target: Path) -> dict:
    path = l05_paths.local_bridge_policy()
    doc = _read(path)
    index, entry = _k07_entry(doc, target)
    if entry is None:
        return {"state": "not_present", "removed": False}
    removed = copy.deepcopy(entry)
    projects = [row for row in (doc.get("projects") or []) if row is not entry]
    doc["projects"] = projects
    doc["revision"] = "l05-revoke-" + datetime.now().strftime("%Y%m%d_%H%M%S")
    l05_core.write_json(path, doc)
    return {"state": "removed", "removed": True, "index": int(index),
            "entry": removed, "id": removed.get("id"),
            "path": l05_core.redact(str(path)),
            "file_existed": True,
            "project_count_after": len(projects)}


def _k07_restore(target: Path, saved: dict) -> dict:
    path = l05_paths.local_bridge_policy()
    doc = _read(path)
    if not doc:
        doc = {"schema": "ah-lb.config/2", "revision": "restored", "projects": []}
    projects = doc.setdefault("projects", [])
    if _k07_entry(doc, target)[1] is not None:
        return {"state": "skipped_newer_entry", "restored": False,
                "reason": "撤销后已有新的 K07 项目条目；不覆盖"}
    entry = saved.get("entry")
    if not isinstance(entry, dict):
        return {"state": "skipped_missing_record", "restored": False}
    index = max(0, min(int(saved.get("index") or len(projects)), len(projects)))
    projects.insert(index, copy.deepcopy(entry))
    doc["revision"] = "l05-restore-" + datetime.now().strftime("%Y%m%d_%H%M%S")
    l05_core.write_json(path, doc)
    return {"state": "restored", "restored": True, "index": index,
            "id": entry.get("id")}


def auth_state(project: str) -> dict:
    """Read the effective authorization without guessing."""
    try:
        target = _project(project)
    except ValueError as exc:
        return {"project": project, "known": False, "state": "unknown",
                "reason": str(exc), "revoked": False, "clients": []}
    policy = l05_core.mod("authorization").load_project_policy(target)
    block = policy.get("block") or {}
    revoked = bool(block.get("_l05_revoked"))
    clients = []
    for client in ONLINE_CLIENTS:
        cfg = block.get(client) if isinstance(block.get(client), dict) else {}
        if cfg:
            clients.append({"client": client, "enabled": bool(cfg.get("enabled")),
                            "enabled_by": cfg.get("enabled_by") or ""})
    if revoked:
        state, reason = "revoked", "项目授权已撤销（核心 authorization 判定客户端禁用）"
    elif clients and not any(c["enabled"] for c in clients):
        state, reason = "restricted", "项目授权策略禁用了全部客户端"
    elif policy.get("known"):
        state, reason = "authorized", "核心授权策略存在项目块"
    else:
        state, reason = "unknown", str(policy.get("reason") or "项目未在授权策略中声明")
    return {"project": project, "known": bool(policy.get("known")),
            "state": state, "reason": reason, "revoked": revoked,
            "policy_source": l05_core.redact(policy.get("source") or ""),
            "clients": clients, "k07": _k07_snapshot(target)}


def verify(project: str) -> dict:
    """Call the authority's evaluate() for every client and read K07."""
    target = _project(project)
    checks = []
    for client in ONLINE_CLIENTS:
        try:
            decision = l05_core.mod("authorization").evaluate(
                project=target, client=client, entrypoint="panel", role="execute")
            checks.append({"client": client, "allowed": bool(decision.get("allowed")),
                           "code": decision.get("code"),
                           "reason": decision.get("reason")})
        except Exception as exc:  # noqa: BLE001
            checks.append({"client": client, "allowed": False,
                           "code": "EVALUATE_FAILED", "reason": str(exc)})
    k07 = _k07_snapshot(target)
    return {"schema": "agenthub.l05.authz-verify/2",
            "all_denied": all(not c["allowed"] for c in checks),
            "k07": k07,
            "k07_denied": not k07.get("project_present", True),
            "checks": checks}


def revoke(project: str, reason: str, by: str) -> dict:
    if not str(reason or "").strip() or not str(by or "").strip():
        raise ValueError("撤销授权需要 reason 与 by")
    target = _project(project)
    policy_file = _local_policy(target)
    before = verify(project)
    original = policy_file.read_text(encoding="utf-8") if policy_file.is_file() else None

    document = _read(policy_file) or {
        "schema": "agenthub.external-workers.config/1", "projects": {}}
    projects = document.setdefault("projects", {})
    name = target.name
    existed = isinstance(projects.get(name), dict)
    block = copy.deepcopy(projects.get(name)) if existed else {}
    block["project_id"] = str(target).lower()
    clients_before = {}
    marker_at = l05_core.now_iso()
    for client in ONLINE_CLIENTS:
        clients_before[client] = copy.deepcopy(block.get(client))
        current = block.get(client) if isinstance(block.get(client), dict) else {}
        current["enabled"] = False
        current["enabled_by"] = "L05 owner revoke: %s" % by
        current["revoked_at"] = marker_at
        current["revoke_reason"] = str(reason)
        block[client] = current
    block["_l05_revoked"] = True
    block["_l05_revoked_at"] = marker_at
    block["_l05_revoked_by"] = str(by)
    block["_l05_revoke_reason"] = str(reason)
    projects[name] = block
    policy_file.parent.mkdir(parents=True, exist_ok=True)
    l05_core.write_json(policy_file, document)

    k07 = _k07_revoke(target)
    after = verify(project)
    record = _record()
    record["projects"][project] = {
        "at": marker_at, "by": str(by), "reason": str(reason),
        "marker_at": marker_at,
        "policy_file": l05_core.redact(str(policy_file)),
        "policy_file_rel": str(policy_file.relative_to(l05_paths.data_dir())),
        "core": {"file_existed": original is not None,
                 "block_existed": existed,
                 "clients_before": clients_before},
        "k07": k07,
        "before": before,
        "created": original is None,
    }
    _save_record(record)
    ok = after["all_denied"] and after["k07_denied"]
    l05_core.audit("files_revoke", project, "ok" if ok else "weak",
                   detail={"via": "core.authorization+k07", "reason": reason,
                           "by": by, "all_denied": after["all_denied"],
                           "k07_denied": after["k07_denied"]})
    return {"ok": ok, "project": project, "via": "core.authorization+k07",
            "policy_file": l05_core.redact(str(policy_file)),
            "k07": k07, "before": before, "after": after,
            "note": "核心项目授权与 K07 PolicyStore 同时撤销，并分别复核；不是面板隐藏。"}


def restore(project: str, by: str) -> dict:
    target = _project(project)
    record = _record()
    entry = (record.get("projects") or {}).get(project) or {}
    if not entry.get("marker_at"):
        raise ValueError("没有可恢复的新版撤销记录；旧备份不做整文件覆盖")
    policy_file = _local_policy(target)
    document = _read(policy_file)
    projects = document.setdefault("projects", {})
    block = projects.get(target.name)
    core_result = {"state": "skipped_newer_policy", "restored": False}
    if isinstance(block, dict) and block.get("_l05_revoked_at") == entry["marker_at"]:
        for client, previous in ((entry.get("core") or {}).get("clients_before") or {}).items():
            current = block.get(client)
            if not isinstance(current, dict):
                continue
            if current.get("enabled") is not False:
                continue
            if current.get("revoked_at") != entry["marker_at"]:
                continue
            if previous is None:
                block.pop(client, None)
            else:
                block[client] = copy.deepcopy(previous)
        for key in ("_l05_revoked", "_l05_revoked_at", "_l05_revoked_by",
                    "_l05_revoke_reason"):
            block.pop(key, None)
        if not block:
            projects.pop(target.name, None)
        policy_file.parent.mkdir(parents=True, exist_ok=True)
        l05_core.write_json(policy_file, document)
        core_result = {"state": "restored", "restored": True}
    elif isinstance(block, dict):
        core_result = {"state": "skipped_newer_policy", "restored": False,
                       "reason": "撤销后该项目的策略已被更新；不覆盖"}

    k07_result = {"state": "not_applicable", "restored": False}
    if (entry.get("k07") or {}).get("removed"):
        k07_result = _k07_restore(target, entry["k07"])

    if core_result["state"] == "skipped_newer_policy" and not k07_result.get("restored"):
        raise ValueError("恢复被拒绝：撤销后已有新策略变更，未覆盖。")

    record["projects"].pop(project, None)
    _save_record(record)
    after = verify(project)
    l05_core.audit("files_restore", project, "ok",
                   detail={"by": by, "core": core_result, "k07": k07_result},
                   actor=str(by or "l05-panel"))
    return {"ok": True, "project": project, "via": "core.authorization+k07",
            "core": core_result, "k07": k07_result, "after": after,
            "note": "只撤销带同一 marker 的字段；撤销后产生的新策略保持不变。"}
