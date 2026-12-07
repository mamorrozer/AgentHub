# -*- coding: utf-8 -*-
"""K07 policy projection and probe.

K07 (``tools/local_bridge``) remains the only file-read authority.  This module
generates an ``ah-lb.config/2`` document from active grants, runs K07's own
``tools/policy-lint.mjs`` to validate it, and invokes K07's ``resolveTarget`` /
``readStable`` through a tiny Node probe.  If validation fails, the policy is
not installed and the grant is not reported as active.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from .util import S03Error, digest_json, now_iso, read_json, write_json

CONFIG_SCHEMA = "ah-lb.config/2"
DEFAULT_FILTERS = {
    "contentGuard": "deny",
    "denyNames": [
        ".env", ".env.local", ".npmrc", ".pypirc", ".netrc", "_netrc",
        ".git-credentials", ".htpasswd", ".pgpass", "id_rsa", "id_ed25519",
        "credentials.json", "secrets.json", "auth.json", "cookies.txt",
    ],
    "denyExtensions": [".pem", ".key", ".pfx", ".p12", ".jks", ".keystore",
                       ".kdbx", ".ppk", ".ovpn", ".keychain"],
}
LIMITS = {
    "maxFileBytes": 2_000_000, "maxReadLines": 2_000,
    "maxSearchResults": 200, "maxDepth": 12, "maxResponseBytes": 1_000_000,
    "maxConcurrent": 8, "maxSearchMs": 5_000, "maxScanFiles": 5_000,
    "auditMaxBytes": 1_000_000,
}


def root() -> Path | None:
    for key in ("AGENTHUB_K07_ROOT", "S03_K07_ROOT"):
        value = os.environ.get(key, "").strip().strip('"')
        if value:
            candidate = Path(value).expanduser().resolve()
            return candidate if (candidate / "src" / "policy.mjs").is_file() else None
    candidate = Path(__file__).resolve().parents[1] / "tools" / "local_bridge"
    if (candidate / "src" / "policy.mjs").is_file():
        return candidate.resolve()
    return None


def node_bin() -> str | None:
    value = os.environ.get("AGENTHUB_NODE", "").strip().strip('"')
    if value:
        return value
    return shutil.which("node")


def available() -> dict:
    k07 = root()
    node = node_bin()
    return {
        "available": bool(k07 and node),
        "k07_root": str(k07) if k07 else None,
        "node": node,
        "policy_path": str(_policy_path()),
        "probe": str(_probe_path()),
    }


def _policy_path() -> Path:
    from .util import k07_config_path
    return k07_config_path()


def _probe_path() -> Path:
    return Path(__file__).resolve().parent / "tools" / "k07_probe.mjs"


def project_id_for(source_digest: str, grant_id: str = "") -> str:
    digest = digest_json({"source": source_digest, "grant": grant_id})
    return "s03-" + digest[:8]


def _roots_for(grant: dict, profile: dict) -> list[dict]:
    target = Path((profile.get("target") or {}).get("path") or "")
    workspace = grant.get("workspace")
    roots: list[dict] = []
    read_source = grant.get("read_source", True) is not False
    if read_source and target.is_dir():
        roots.append({"alias": "project", "path": str(target)})
    if grant.get("mode") in ("files_writable", "task_workspace") and workspace:
        if Path(workspace).is_dir():
            roots.append({"alias": "workspace", "path": str(workspace)})
    if not roots and target.is_dir():
        roots.append({"alias": "project", "path": str(target)})
    return roots


def build_policy(profiles: dict, grants: list[dict], *, revision: str = "") -> dict:
    entries = []
    for grant in grants:
        if grant.get("status") != "active":
            continue
        profile = profiles.get(grant.get("project_id"))
        if not profile or profile.get("status") != "active":
            continue
        roots = _roots_for(grant, profile)
        if not roots:
            continue
        filters = dict(DEFAULT_FILTERS)
        filters["denyNames"] = list(DEFAULT_FILTERS["denyNames"]) + list(
            grant.get("deny_names") or [])
        entries.append({
            "id": grant["k07_project_id"],
            "displayName": str(profile.get("display_name") or grant["project_id"])[:120],
            "readOnly": True,
            "roots": roots,
            "limits": dict(LIMITS),
            "filters": filters,
            "index": {"enabled": False, "maxFiles": 2000},
        })
    document = {
        "schema": CONFIG_SCHEMA,
        "revision": revision or "s03-" + digest_json({"grants": [
            {"id": g.get("grant_id"), "status": g.get("status"),
             "mode": g.get("mode")} for g in grants]})[:12],
        "projects": entries,
        "defaults": {"limits": dict(LIMITS), "filters": dict(DEFAULT_FILTERS)},
        "agentHub": {"enabled": False, "idPrefix": "ah",
                     "includeUnregistered": False, "registry": "", "releaseRoot": ""},
    }
    return document


def validate(path: str | Path | None = None) -> dict:
    k07 = root()
    node = node_bin()
    config = Path(path or _policy_path())
    if not k07 or not node:
        return {"ok": False, "code": "K07_UNAVAILABLE",
                "error": "K07 root 或 node 不可用",
                "k07_root": str(k07) if k07 else None, "node": node}
    env = dict(os.environ)
    env["AH_LB_CONFIG"] = str(config)
    env["AH_LB_AUDIT"] = str(config.parent.parent / "audit" / "audit.jsonl")
    env["AH_LB_INDEX_DIR"] = str(config.parent / "index")
    try:
        proc = subprocess.run(
            [node, str(k07 / "tools" / "policy-lint.mjs"), str(config)],
            cwd=str(k07), capture_output=True, text=True, timeout=40,
            encoding="utf-8", errors="replace", env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "code": "K07_LINT_FAILED", "error": str(exc)}
    snapshot = None
    try:
        snapshot = json.loads((proc.stdout or "").strip() or "null")
    except ValueError:
        snapshot = None
    errors = (snapshot or {}).get("projectErrors") or []
    ok = proc.returncode == 0 and snapshot is not None and not (snapshot or {}).get("failClosed") \
        and not errors
    return {
        "ok": bool(ok),
        "code": "K07_POLICY_OK" if ok else "K07_POLICY_INVALID",
        "exit_code": proc.returncode,
        "stderr": (proc.stderr or "").strip()[-1000:],
        "snapshot": snapshot,
        "config_path": str(config),
        "checked_at": now_iso(),
    }


def apply(profiles: dict, grants: list[dict]) -> dict:
    """Build + validate + atomically install the K07 policy."""
    k07 = root()
    node = node_bin()
    if not k07 or not node:
        return {"ok": False, "code": "K07_UNAVAILABLE",
                "error": "K07 root 或 node 不可用，授权未投影到 K07；源文件读取仍为默认拒绝。"}
    config = _policy_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    document = build_policy(profiles, grants)
    document["revision"] = "s03-" + digest_json(document)[:12]
    # AD05/C2: one fixed staged name meant two concurrent applies validated each
    # other's document and the loser's ``os.replace`` hit a file the winner had
    # already consumed (WinError 2 / ENOENT).  One staging file per writer keeps
    # the validate-then-install sequence local to that writer.
    staged = config.with_name("projects.staged.%d.%d.json" % (os.getpid(), time.time_ns()))
    write_json(staged, document)
    result = validate(staged)
    if not result.get("ok"):
        try:
            staged.unlink()
        except OSError:
            pass
        return {"ok": False, "code": result.get("code") or "K07_POLICY_INVALID",
                "error": "K07 策略校验失败；未安装新策略",
                "validation": result, "document": document}
    history = config.parent / "history"
    history.mkdir(parents=True, exist_ok=True)
    if config.is_file():
        try:
            (history / ("projects-%s.json" % now_iso().replace(":", "-").replace(".", "-"))).write_text(
                config.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    os.replace(str(staged), str(config))
    final = validate(config)
    snapshot = final.get("snapshot") or {}
    return {
        "ok": bool(final.get("ok")),
        "code": final.get("code") or "K07_POLICY_OK",
        "config_path": str(config),
        "revision": snapshot.get("revision") or document["revision"],
        "projects": len(snapshot.get("projects") or []),
        "project_errors": snapshot.get("projectErrors") or [],
        "fail_closed": bool(snapshot.get("failClosed")),
        "validation": final,
        "installed_at": now_iso(),
    }


def _run_probe(mode: str, project_id: str, rel_path: str = "") -> dict:
    k07 = root()
    node = node_bin()
    if not k07 or not node:
        return {"ok": False, "code": "K07_UNAVAILABLE", "error": "K07 或 node 不可用"}
    if not _policy_path().is_file():
        return {"ok": False, "code": "K07_NO_POLICY", "error": "K07 策略尚未生成"}
    args = [node, str(_probe_path()), str(k07), str(_policy_path()), mode, project_id]
    if rel_path:
        args.append(rel_path)
    env = dict(os.environ)
    env["AH_LB_CONFIG"] = str(_policy_path())
    try:
        proc = subprocess.run(args, cwd=str(k07), capture_output=True, text=True,
                              timeout=30, encoding="utf-8", errors="replace", env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "code": "K07_PROBE_FAILED", "error": str(exc)}
    text = (proc.stdout or "").strip()
    try:
        document = json.loads(text.splitlines()[-1] if text else "{}")
    except (ValueError, IndexError):
        document = {"ok": False, "code": "K07_PROBE_BAD_OUTPUT",
                    "error": text[-500:] or (proc.stderr or "")[-500:]}
    document.setdefault("exit_code", proc.returncode)
    return document


def probe_read(project_id: str, rel_path: str, root: str = "") -> dict:
    requested = ("%s:%s" % (root, rel_path)) if root else rel_path
    return _run_probe("read", project_id, requested)


def probe_escape(project_id: str, rel_path: str = r"..\..\outside.txt") -> dict:
    return _run_probe("escape", project_id, rel_path)


def probe_sensitive(project_id: str, rel_path: str = ".env") -> dict:
    return _run_probe("sensitive", project_id, rel_path)


def probe_projects() -> dict:
    return _run_probe("projects", "")


def membership(project_id: str) -> dict:
    """Read the installed policy and report whether a K07 project is present."""
    config = _policy_path()
    document = read_json(config, {}) or {}
    projects = document.get("projects") if isinstance(document, dict) else []
    row = next((item for item in (projects or []) if item.get("id") == project_id), None)
    return {"present": bool(row), "entry": row,
            "policy_path": str(config),
            "revision": document.get("revision") if isinstance(document, dict) else "",
            "project_count": len(projects or [])}


def status() -> dict:
    info = available()
    config = _policy_path()
    if not info["available"]:
        return {**info, "ok": False, "code": "K07_UNAVAILABLE",
                "fail_closed": True, "project_count": 0, "revision": "",
                "note": "K07/node 不可用；文件读取保持默认拒绝"}
    if not config.is_file():
        return {**info, "ok": True, "code": "K07_NO_POLICY", "fail_closed": True,
                "project_count": 0, "revision": "", "config_exists": False,
                "note": "尚未生成策略；K07 会以 0 工程默认拒绝"}
    validation = validate(config)
    snapshot = validation.get("snapshot") or {}
    return {**info, "ok": bool(validation.get("ok")),
            "code": validation.get("code"),
            "fail_closed": bool(snapshot.get("failClosed", True)),
            "project_count": len(snapshot.get("projects") or []),
            "project_errors": snapshot.get("projectErrors") or [],
            "revision": snapshot.get("revision") or "",
            "config_exists": True,
            "checked_at": validation.get("checked_at")}
