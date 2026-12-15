# -*- coding: utf-8 -*-
"""Local grant ledger for S03 read/write scopes.

A grant never grants model execution and never widens K07: it can only request
a subset of the project root (read) or an exclusive task workspace (write).
Activation requires a local CLI approval ticket; the HTTP UI cannot approve.
The effective read scope is whatever K07 accepts after its own policy lint.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import secrets
from pathlib import Path

from . import k07
from .util import (S03Error, digest_json, is_expired, now_iso, parse_iso,
                   plus_hours, resolve_within, s03_root, validate_rel,
                   write_json, read_json)

SCHEMA = "agenthub.s03.grants/1"
PENDING_MINUTES = 30
DEFAULT_HOURS = {"read_only": 720, "files_writable": 24, "task_workspace": 8}
MAX_WRITE_HOURS = 168
MAX_WRITE_PATTERNS = 32
CREDENTIAL_NAMES = (".env", "*.pem", "*.key", "*.pfx", "*.p12", "*.jks",
                    "*.keystore", "*.kdbx", "id_rsa*", "id_ed25519*",
                    "credentials*.json", "secrets*.json", ".npmrc", ".pypirc",
                    ".netrc", "*.keychain")


def _path() -> Path:
    return s03_root() / "grants.json"


def _doc() -> dict:
    document = read_json(_path(), {}) or {}
    if not isinstance(document.get("grants"), list):
        document = {"schema": SCHEMA, "grants": [], "updated_at": now_iso()}
    return document


def _save(document: dict) -> None:
    document["schema"] = SCHEMA
    document["updated_at"] = now_iso()
    write_json(_path(), document)


def _new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(6)


def sweep(document: dict | None = None, *, save: bool = True) -> dict:
    document = document if document is not None else _doc()
    changed = []
    now = now_iso()
    for grant in document["grants"]:
        if grant.get("status") == "active" and is_expired(grant.get("expires_at")):
            grant["status"] = "expired"
            grant["expired_at"] = now
            grant.setdefault("history", []).append(
                {"at": now, "action": "expire", "actor": "clock", "detail": grant.get("expires_at")})
            changed.append(grant["grant_id"])
        if grant.get("status") == "pending" and is_expired(grant.get("ticket_expires_at")):
            grant["status"] = "expired"
            grant["expired_at"] = now
            changed.append(grant["grant_id"])
    if changed and save:
        _save(document)
    return {"changed": changed, "document": document}


def list_grants(project_id: str | None = None) -> dict:
    document = sweep()["document"]
    rows = [grant for grant in document["grants"]
            if not project_id or grant.get("project_id") == project_id]
    rows.sort(key=lambda grant: str(grant.get("created_at") or ""), reverse=True)
    return {
        "schema": SCHEMA,
        "path": str(_path()),
        "grants": rows,
        "active": [grant for grant in rows if grant.get("status") == "active"],
        "pending": [grant for grant in rows if grant.get("status") == "pending"],
        "counts": {
            "total": len(rows),
            "active": sum(1 for g in rows if g.get("status") == "active"),
            "pending": sum(1 for g in rows if g.get("status") == "pending"),
            "revoked": sum(1 for g in rows if g.get("status") == "revoked"),
            "expired": sum(1 for g in rows if g.get("status") == "expired"),
        },
    }


def active_for(project_id: str) -> dict | None:
    document = sweep()["document"]
    for grant in document["grants"]:
        if grant.get("project_id") == project_id and grant.get("status") == "active":
            return grant
    return None


def by_id(grant_id: str) -> dict | None:
    document = sweep()["document"]
    for grant in document["grants"]:
        if grant.get("grant_id") == grant_id:
            return grant
    return None


def _workspace_for(profile: dict, grant_id: str) -> Path:
    k07_id = "s03-" + digest_json({"source": profile.get("source_identity_digest"),
                                   "grant": grant_id})[:8]
    root = s03_root() / "workspaces" / k07_id / grant_id
    return root


def _validate_patterns(patterns: list[str]) -> list[str]:
    cleaned = []
    for pattern in patterns or []:
        raw = str(pattern or "").replace("\\", "/").strip()
        if not raw:
            continue
        if raw.endswith("/**"):
            base = validate_rel(raw[:-3])
            raw = base + "/**"
        elif raw.endswith("/"):
            raw = validate_rel(raw[:-1]) + "/"
        elif "*" in raw or "?" in raw:
            # Validate the literal prefix before the first wildcard.
            prefix = raw.split("*", 1)[0].split("?", 1)[0].rstrip("/")
            if prefix:
                validate_rel(prefix)
        else:
            raw = validate_rel(raw)
        if raw not in cleaned:
            cleaned.append(raw)
    if len(cleaned) > MAX_WRITE_PATTERNS:
        raise S03Error("可写路径规则过多（上限 %d）" % MAX_WRITE_PATTERNS,
                       "E_WRITE_TOO_BROAD")
    return cleaned


def _match_allow(rel: str, patterns: list[str]) -> bool:
    clean = rel.replace("\\", "/")
    for pattern in patterns:
        if pattern.endswith("/**"):
            base = pattern[:-3]
            if clean == base or clean.startswith(base + "/"):
                return True
        elif pattern.endswith("/"):
            if clean.startswith(pattern):
                return True
        elif (len(clean.split("/")) == len(pattern.split("/"))
              and all(fnmatch.fnmatchcase(part, rule)
                      for part, rule in zip(clean.split("/"), pattern.split("/")))):
            return True
        elif clean == pattern:
            return True
    return False


def _is_credential(rel: str) -> bool:
    parts = rel.replace("\\", "/").lower().split("/")
    name = parts[-1]
    return (any(part in {".git", ".ssh", ".gnupg"} for part in parts)
            or name.startswith(".env.")
            or any(fnmatch.fnmatch(name, pattern) for pattern in CREDENTIAL_NAMES))


def preview(profile: dict, *, mode: str, write_allow: list[str] | None = None,
            expires_hours: float | None = None, task_id: str = "",
            read_source: bool = True, approver_hint: str = "") -> dict:
    from . import MODES
    if mode not in MODES:
        raise S03Error("未知授权模式: %s" % mode, "E_BAD_MODE")
    if profile.get("status") != "active":
        raise S03Error("项目未处于 active 状态", "E_PROJECT_INACTIVE")
    patterns = _validate_patterns(write_allow or [])
    if mode == "read_only" and patterns:
        raise S03Error("只读模式不允许可写路径", "E_MODE_CONFLICT")
    if mode in ("files_writable", "task_workspace") and not patterns:
        raise S03Error("可写模式至少需要一条相对路径规则", "E_WRITE_SCOPE_REQUIRED")
    if expires_hours is None:
        expires_hours = DEFAULT_HOURS[mode]
    if mode != "read_only":
        if expires_hours is None or float(expires_hours) <= 0:
            raise S03Error("可写授权必须设置有效期", "E_EXPIRY_REQUIRED")
        if float(expires_hours) > MAX_WRITE_HOURS:
            raise S03Error("可写授权有效期不得超过 %d 小时" % MAX_WRITE_HOURS,
                           "E_EXPIRY_TOO_LONG")
    current = active_for(profile["project_id"])
    if current and current.get("k07_project_id"):
        replace_id = current["grant_id"]
    else:
        replace_id = ""
    grant_id = _new_id("g-")
    k07_id = "s03-" + digest_json({"source": profile.get("source_identity_digest"),
                                   "grant": grant_id})[:8]
    ticket = secrets.token_hex(8)
    workspace = ""
    if mode != "read_only":
        workspace = str(_workspace_for(profile, grant_id))
    target = str(Path((profile.get("target") or {}).get("path") or ""))
    proposed_reads = []
    if read_source:
        proposed_reads.append({"alias": "project", "path": target})
    if workspace:
        proposed_reads.append({"alias": "workspace", "path": workspace})
    grant = {
        "schema": "agenthub.s03.grant/1",
        "grant_id": grant_id,
        "project_id": profile["project_id"],
        "project_path": target,
        "mode": mode,
        "status": "pending",
        "read_source": bool(read_source),
        "write_allow": patterns,
        "workspace": workspace,
        "task_id": task_id or ("task-" + secrets.token_hex(3)),
        "k07_project_id": k07_id,
        "expires_hours": expires_hours,
        "expires_at": plus_hours(expires_hours),
        "ticket": ticket,
        "ticket_expires_at": plus_hours(PENDING_MINUTES / 60.0),
        "requested_at": now_iso(),
        "created_at": now_iso(),
        "requested_by": approver_hint or "local-ui",
        "approval_method": "local-cli",
        "deny_names": [],
        "history": [{"at": now_iso(), "action": "request", "actor": approver_hint or "local-ui",
                     "detail": mode}],
        "supersedes": replace_id,
    }
    document = sweep()["document"]
    for old in document["grants"]:
        if old.get("project_id") == profile["project_id"] and old.get("status") == "pending":
            old["status"] = "superseded"
            old.setdefault("history", []).append(
                {"at": now_iso(), "action": "supersede", "actor": "new-preview",
                 "detail": grant_id})
    document["grants"].append(grant)
    _save(document)
    scan = profile.get("scan_summary") or {}
    risks = {
        "os_isolation": False,
        "source_write": False,
        "write_scope": "exclusive_workspace_only",
        "credentials_excluded": (scan.get("exclusions") or {}).get("counts", {}).get("secret", 0),
        "reparse_points": (scan.get("reparse") or {}).get("count", 0),
        "hardlinks": (scan.get("hardlink") or {}).get("count", 0),
        "large_artifacts": (scan.get("exclusions") or {}).get("counts", {}).get("large_file", 0),
        "truncated_scan": bool(scan.get("truncated")),
        "notes": [
            "应用层路径租约，不是 OS 隔离。",
            "源工程始终只读；可写模式只写入独占工作区。",
            "K07 仍按自己的 policy-lint 结果决定读取范围。",
            "重新审批会撤销当前活动授权；旧授权立即失效。",
        ],
    }
    return {
        "schema": "agenthub.s03.grant-preview/1",
        "ok": True,
        "project_id": profile["project_id"],
        "grant": grant,
        "ticket": ticket,
        "requires_local_approval": True,
        "approval": {
            "entrypoint": "local-cli",
            "command": ("python -m agenthub_projects approve %s"
                        % ticket),
            "note": "HTTP API 与 UI 没有批准动作；只能在真实终端执行。",
        },
        "diff": {
            "current_grant_id": replace_id,
            "current_mode": (current or {}).get("mode"),
            "proposed_mode": mode,
            "read_roots": proposed_reads,
            "write_allow": patterns,
            "workspace": workspace,
            "expires_at": grant["expires_at"],
            "ticket_expires_at": grant["ticket_expires_at"],
        },
        "risks": risks,
    }


def approve(ticket: str, approver: str, profiles: dict) -> dict:
    document = sweep()["document"]
    grant = next((item for item in document["grants"]
                  if item.get("ticket") == ticket
                  and item.get("status") == "pending"), None)
    if not grant:
        raise S03Error("审批单不存在、已过期或已使用", "E_TICKET_INVALID")
    if is_expired(grant.get("ticket_expires_at")):
        grant["status"] = "expired"
        _save(document)
        raise S03Error("审批单已过期", "E_TICKET_EXPIRED")
    profile = profiles.get(grant["project_id"])
    if not profile or profile.get("status") != "active":
        raise S03Error("项目不存在或已退出", "E_PROJECT_INACTIVE")
    if grant["mode"] != "read_only":
        workspace = Path(grant["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "inputs").mkdir(exist_ok=True)
        (workspace / "outputs").mkdir(exist_ok=True)
        try:
            (workspace / "LEASE.md").write_text(
                "# S03 任务独占工作区\n\n"
                "本目录只用于该任务的写入；源工程未被本授权修改。\n"
                "授权模式：%s\n可写规则：%s\n" % (
                    grant["mode"], ", ".join(grant["write_allow"])),
                encoding="utf-8")
        except OSError:
            pass
    for other in document["grants"]:
        if (other["grant_id"] != grant["grant_id"]
                and other.get("project_id") == grant["project_id"]
                and other.get("status") == "active"):
            other["status"] = "revoked"
            other["revoked_at"] = now_iso()
            other.setdefault("history", []).append(
                {"at": now_iso(), "action": "revoke", "actor": "mode-change",
                 "detail": "replaced by %s" % grant["grant_id"]})
    grant["status"] = "active"
    grant["approved_at"] = now_iso()
    grant["approver"] = str(approver or "local-user")
    grant["approval_method"] = "local-cli"
    grant["expires_at"] = plus_hours(grant.get("expires_hours"))
    grant.setdefault("history", []).append(
        {"at": now_iso(), "action": "approve", "actor": grant["approver"],
         "detail": "local CLI approval"})
    _save(document)
    policy = k07.apply(profiles, document["grants"])
    if not policy.get("ok"):
        grant["status"] = "blocked"
        grant["block_reason"] = policy.get("code")
        _save(document)
        raise S03Error("K07 策略校验失败，授权未生效: %s"
                       % (policy.get("validation", {}).get("stderr") or policy.get("error")),
                       "K07_POLICY_INVALID", policy=policy)
    grant["k07_revision"] = policy.get("revision")
    _save(document)
    return {"ok": True, "grant": grant, "k07": policy,
            "message": "本地审批完成；授权已投影到 K07"}


def revoke(grant_id: str, approver: str, profiles: dict, reason: str = "local revoke") -> dict:
    document = sweep()["document"]
    grant = next((item for item in document["grants"]
                  if item.get("grant_id") == grant_id), None)
    if not grant:
        raise S03Error("授权不存在: %s" % grant_id, "E_GRANT_NOT_FOUND")
    if grant.get("status") == "revoked":
        return {"ok": True, "grant": grant, "already": True}
    grant["status"] = "revoked"
    grant["revoked_at"] = now_iso()
    grant["revoked_by"] = str(approver or "local-user")
    grant["revoke_reason"] = reason
    grant.setdefault("history", []).append(
        {"at": now_iso(), "action": "revoke", "actor": grant["revoked_by"], "detail": reason})
    _save(document)
    policy = k07.apply(profiles, document["grants"])
    grant["k07_revision"] = policy.get("revision")
    _save(document)
    return {"ok": bool(policy.get("ok")), "grant": grant, "k07": policy,
            "message": "撤销完成；后续 K07 调用按新 revision 拒绝"}


def check_write(grant: dict | None, rel_path: str) -> dict:
    if not grant:
        raise S03Error("项目没有活动授权", "E_NO_GRANT")
    if grant.get("status") == "revoked":
        raise S03Error("授权已撤销", "E_GRANT_REVOKED")
    if grant.get("status") == "expired" or is_expired(grant.get("expires_at")):
        raise S03Error("授权已过期", "E_GRANT_EXPIRED")
    if grant.get("status") != "active":
        raise S03Error("授权状态不是 active: %s" % grant.get("status"), "E_GRANT_INACTIVE")
    if grant.get("mode") == "read_only":
        raise S03Error("该授权是只读模式，不包含写权限", "E_WRITE_NOT_GRANTED")
    rel = validate_rel(rel_path)
    if _is_credential(rel):
        raise S03Error("凭据/密钥路径不允许写入", "E_SENSITIVE_WRITE")
    if not _match_allow(rel, grant.get("write_allow") or []):
        raise S03Error("路径不在可写规则内: %s" % rel, "E_WRITE_NOT_GRANTED")
    workspace = grant.get("workspace")
    if not workspace or not Path(workspace).is_dir():
        raise S03Error("任务独占工作区不存在", "E_WORKSPACE_MISSING")
    root = (s03_root() / "workspaces").resolve()
    key = Path(workspace).resolve()
    if not key.is_relative_to(root):
        raise S03Error("工作区不在 AgentHub 独占目录内", "E_WORKSPACE_OUTSIDE")
    target = resolve_within(Path(workspace), rel)
    return {"ok": True, "rel": rel, "target": str(target),
            "workspace": str(workspace), "mode": grant.get("mode"),
            "note": "写入只能落在独占工作区；源工程路径不会被返回"}


def write_text(grant: dict | None, rel_path: str, text: str) -> dict:
    check = check_write(grant, rel_path)
    target = Path(check["target"])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return {**check, "bytes": target.stat().st_size,
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}


def summary_for(project_id: str) -> dict:
    listing = list_grants(project_id)
    active = listing["active"][0] if listing["active"] else None
    pending = [g for g in listing["pending"] if g.get("status") == "pending"]
    return {
        "active": active,
        "pending": pending[:4],
        "counts": listing["counts"],
        "history": [g for g in listing["grants"] if g.get("status") != "pending"][:8],
    }


def check_project_grant(project_id: str) -> dict:
    grant = active_for(project_id)
    if not grant:
        return {"ok": False, "code": "E_NO_GRANT", "grant": None}
    if is_expired(grant.get("expires_at")):
        sweep()
        return {"ok": False, "code": "E_GRANT_EXPIRED", "grant": grant}
    return {"ok": True, "code": "OK", "grant": grant}


def check_access(project_id: str, *, need: str = "read",
                 rel_paths: list[str] | None = None) -> dict:
    """Enforce S03 grant across S02/S06/S09/N02 boundaries."""
    listing = list_grants(project_id)
    grant = listing["active"][0] if listing["active"] else None
    if not grant:
        latest = listing["grants"][0] if listing["grants"] else None
        status = (latest or {}).get("status")
        if status == "revoked":
            return {"allowed": False, "ok": False, "code": "S03_GRANT_REVOKED",
                    "reason": "S03 项目授权已撤销：%s" % project_id, "grant": latest}
        if status == "expired":
            return {"allowed": False, "ok": False, "code": "S03_GRANT_EXPIRED",
                    "reason": "S03 项目授权已过期：%s" % project_id, "grant": latest}
        return {"allowed": False, "ok": False, "code": "S03_GRANT_REQUIRED",
                "reason": "S03 项目没有有效授权：%s" % project_id, "grant": None}
    if need == "write":
        if grant.get("mode") not in ("files_writable", "task_workspace"):
            return {"allowed": False, "ok": False, "code": "S03_WRITE_NOT_GRANTED",
                    "reason": "当前 S03 授权模式为 %s，不允许回写源项目" % grant.get("mode"),
                    "grant": grant}
        allow = grant.get("write_allow") or []
        for raw in rel_paths or []:
            try:
                rel = validate_rel(raw)
            except S03Error as exc:
                return {"allowed": False, "ok": False, "code": exc.code,
                        "reason": str(exc), "grant": grant}
            if _is_credential(rel):
                return {"allowed": False, "ok": False, "code": "S03_SENSITIVE_WRITE",
                        "reason": "凭据/密钥路径禁止写入：%s" % rel, "grant": grant}
            if not _match_allow(rel, allow):
                return {"allowed": False, "ok": False, "code": "S03_WRITE_SCOPE_DENIED",
                        "reason": "路径不在 S03 可写授权范围内：%s" % rel, "grant": grant}
    return {"allowed": True, "ok": True, "code": "OK", "grant": grant,
            "grant_id": grant.get("grant_id"), "mode": grant.get("mode")}


def _serialized(fn):
    from functools import wraps
    @wraps(fn)
    def wrapped(*args, **kwargs):
        from .util import writer_lock
        with writer_lock():
            return fn(*args, **kwargs)
    return wrapped


for _name in ("sweep", "preview", "approve", "revoke", "write_text"):
    globals()[_name] = _serialized(globals()[_name])
