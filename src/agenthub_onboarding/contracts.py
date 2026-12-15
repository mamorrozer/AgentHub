# -*- coding: utf-8 -*-
"""Read-only AE03 / AF05 integration hooks.

This layer only *reads* their declarations and never owns their logic:

* AE03 ``collab-entry/1``  - where the collaboration entry is, and whether it
  currently answers.  Missing file simply means AE03 is not merged yet.
* AF05 ``migration/1``     - whether data migration is supported here.  This
  layer never copies or moves user data; when a wizard changes the data root it
  only emits ``migration-request/1`` for AF05 to execute.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import SCHEMA_COLLAB, SCHEMA_MIGRATION, SCHEMA_MIGRATION_REQUEST


def _read(path: Path) -> dict | None:
    try:
        if not path.is_file():
            return None
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def collab_entry(root, data_root: Path | None) -> dict:
    """AE03 stub: report the entry and its reachability, never proxy it."""
    candidates = []
    if data_root:
        candidates.append(Path(data_root) / "config" / "collab_entry.json")
    candidates.append(Path(root) / "config" / "collab_entry.json")
    doc, used = None, ""
    for path in candidates:
        doc = _read(path)
        if doc:
            used = str(path)
            break
    if not doc:
        return {"schema": SCHEMA_COLLAB, "provider": "AE03", "installed": False,
                "state": "NOT_MERGED",
                "detail": "未发现 AE03 协作入口声明（config/collab_entry.json）；"
                          "安装/协作主界面不受影响。",
                "consumer_hint": "AE03 合并后写入 config/collab_entry.json 即自动显示。"}
    if doc.get("schema") != SCHEMA_COLLAB:
        return {"schema": SCHEMA_COLLAB, "provider": "AE03", "installed": False,
                "state": "SCHEMA_MISMATCH", "path": used,
                "detail": "协作入口声明 schema 不是 %s" % SCHEMA_COLLAB}
    url = str(doc.get("entry_url") or doc.get("url") or "")
    state, reason = "DECLARED", ""
    if doc.get("enabled", True) and url:
        ok, reason = _reachable(url)
        state = "REACHABLE" if ok else {
            "HTTP 401": "AUTH_REQUIRED", "HTTP 403": "ACCESS_DENIED",
        }.get(reason, "UNREACHABLE")
    return {"schema": SCHEMA_COLLAB, "provider": "AE03", "installed": True,
            "state": state, "enabled": bool(doc.get("enabled", True)),
            "entry_url": url, "entry_point": doc.get("entry_point") or "",
            "version": doc.get("version") or "", "path": used,
            "detail": {
                "REACHABLE": "协作入口可访问：" + url,
                "AUTH_REQUIRED": "协作入口已响应，需要身份验证（HTTP 401）。",
                "ACCESS_DENIED": "协作入口已响应，访问被拒绝（HTTP 403）。",
                "UNREACHABLE": "协作入口无法正常访问：" + reason,
                "DECLARED": "协作入口已声明（未启用或没有 URL）",
            }[state],
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _reachable(url: str, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return True, "HTTP %s" % resp.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return False, "HTTP %s" % exc.code
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:120])


def migration_contract(root, data_root: Path | None) -> dict:
    candidates = []
    if data_root:
        candidates.append(Path(data_root) / "config" / "migration.json")
    candidates.append(Path(root) / "config" / "migration.json")
    doc = None
    used = ""
    for path in candidates:
        doc = _read(path)
        if doc:
            used = str(path)
            break
    if not doc:
        return {"schema": SCHEMA_MIGRATION, "provider": "AF05", "installed": False,
                "supported": False, "state": "NOT_MERGED",
                "detail": "未发现 AF05 迁移合同（config/migration.json）；"
                          "本版本不会迁移任何用户数据。",
                "consumer_hint": "AF05 合并后声明 migration/1，wizard 换数据根时会生成迁移请求。"}
    return {"schema": SCHEMA_MIGRATION, "provider": "AF05", "installed": True,
            "supported": bool(doc.get("supported", True)),
            "strategy": doc.get("strategy") or "",
            "entry": doc.get("entry") or "",
            "state": "DECLARED" if doc.get("supported", True) else "UNSUPPORTED",
            "detail": ("AF05 迁移可用：%s" % (doc.get("entry") or doc.get("strategy") or "已声明")
                       if doc.get("supported", True) else
                       "AF05 声明不支持迁移；wizard 会拒绝更换数据根。"),
            "path": used}


def migration_request(root, *, old_root: str, new_root: str, reason: str) -> dict:
    """Emit a request for AF05; never migrates anything here."""
    path = Path(root) / ".af04_state" / "migration_request.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema": SCHEMA_MIGRATION_REQUEST, "requested_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "from": old_root, "to": new_root, "reason": reason,
           "consumer": "AF05", "status": "PENDING_AF05",
           "executed_by": "AF04: no migration performed"}
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "path": str(path), "doc": doc}
