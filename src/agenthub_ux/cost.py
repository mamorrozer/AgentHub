# -*- coding: utf-8 -*-
"""Low-cost mode switch (N05 config), with backup and audit.

Only two fields are ever written: ``enabled`` and (optionally) ``mode``.
Unknown keys, role policy, limits and pricing are preserved byte-for-byte
in value terms.  A backup is written before every change.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import identity, paths

SCHEMA = "agenthub.ux.cost/1"
ALLOWED_MODES = {"low_cost", "off"}


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def summary() -> dict:
    path = paths.cost_config()
    doc = _read(path)
    base = {
        "schema": SCHEMA,
        "available": isinstance(doc, dict),
        "config": paths.rel(path),
        "config_exists": path.is_file(),
        "enabled": bool((doc or {}).get("enabled")) if isinstance(doc, dict) else None,
        "mode": (doc or {}).get("mode") if isinstance(doc, dict) else None,
        "roles": sorted(((doc or {}).get("roles") or {}).keys()) if isinstance(doc, dict) else [],
        "switchable": isinstance(doc, dict),
        "note": ("低成本模式只决定路线/上下文/额度上限，不新建调度器、不写第二套账本；"
                 "真实账单仍然 UNKNOWN。"),
    }
    if not isinstance(doc, dict):
        base["fix"] = "集成 N05（config/cost_mode.json + agenthub_cost）后此处可切换"
    return base


def _audit(entry: dict) -> None:
    try:
        paths.ensure_state_dir()
        p = paths.state_dir() / "cost_mode_audit.jsonl"
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def set_enabled(enabled: bool, mode: str | None = None, path: Path | None = None) -> dict:
    path = Path(path) if path else paths.cost_config()
    doc = _read(path)
    if not isinstance(doc, dict):
        return {"ok": False, "error": "低成本模式未集成（缺少 %s）" % paths.rel(path),
                "fix": "由集成者合并 N05；不要手工伪造 config/cost_mode.json"}
    if doc.get("schema") != "agenthub.cost_mode/1":
        return {"ok": False, "error": "配置 schema 不匹配：%s" % doc.get("schema"),
                "fix": "用 N05 的配置覆盖，或先备份后人工检查"}
    if mode is not None and mode not in ALLOWED_MODES:
        return {"ok": False, "error": "只接受 low_cost / off 两种模式"}

    before = {"enabled": doc.get("enabled"), "mode": doc.get("mode")}
    changed = False
    if doc.get("enabled") is not bool(enabled):
        doc["enabled"] = bool(enabled)
        changed = True
    if mode is not None and doc.get("mode") != mode:
        doc["mode"] = mode
        changed = True
    if not changed:
        return {"ok": True, "changed": False, "state": summary()}

    backup_dir = paths.ensure_state_dir() / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = "%s-%03d" % (time.strftime("%Y%m%d-%H%M%S"),
                         time.time_ns() // 1_000_000 % 1000)
    backup = backup_dir / ("cost_mode-%s.json" % stamp)
    try:
        backup.write_bytes(path.read_bytes())
        tmp = path.with_suffix(".json.ux-tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        return {"ok": False, "error": "写入失败: %s" % exc,
                "fix": "检查 config 目录写权限；原文件未被替换"}

    _audit({"at": identity.now(), "before": before,
            "after": {"enabled": doc.get("enabled"), "mode": doc.get("mode")},
            "backup": paths.rel(backup), "by": "panel"})
    return {"ok": True, "changed": True, "backup": str(backup),
            "state": summary(),
            "message": "低成本模式已%s" % ("开启" if enabled else "关闭")}
