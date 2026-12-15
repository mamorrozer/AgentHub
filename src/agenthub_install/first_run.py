"""G06/H07 first-run config wizard (CLI only, no UI). Never writes credentials.

Default is offline: agents=["local"], mode=PERSONAL_LOCAL. The client the friend intends to use
is recorded in the receipt, not silently enabled. If the requested client is not available on
this machine, the wizard says so explicitly and keeps the Local offline configuration.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from . import clients

CLIENT_AGENTS = {
    "local": ["local"],
    "codex": ["local", "codex"],
    "antigravity": ["local", "antigravity"],
    "doubao": ["local", "doubao"],
    "multi": ["local", "codex", "antigravity", "doubao"],
}
MODE_ALIASES = {"offline": False, "online": True, "low_cost": True, "efficiency": True,
                "personal_local": False}
OFFLINE_NOTES = ("默认离线：只有 agents 中出现非 local 客户端时才会请求在线模型；"
                 "在线前请自行登录官方客户端并确认比赛/订阅规则允许。")


def build_config(template: dict, *, client: str = "local", online: bool = False) -> dict:
    client = (client or "local").lower()
    if client not in CLIENT_AGENTS:
        raise ValueError("UNKNOWN_CLIENT:%s" % client)
    doc = json.loads(json.dumps(template, ensure_ascii=False))
    doc["mode"] = "PERSONAL_LOCAL"
    doc["agents"] = list(CLIENT_AGENTS[client]) if online else ["local"]
    notes = list(doc.get("notes") or [])
    notes.append("首次配置向导：preferred_client=%s, online=%s；未写入任何凭据。" % (client, online))
    notes.append(OFFLINE_NOTES)
    doc["notes"] = notes
    return doc


def _initialize_data_root(app_root: Path, data_root: Path, *, fresh: bool) -> dict:
    # New empty roots are initialized through AF05's snapshot and verify path.
    marker = data_root / ".ahmig" / "authorization_epoch.json"
    try:
        entries = list(data_root.iterdir())
    except OSError as exc:
        return {"ok": False, "error": "DATA_ROOT_UNREADABLE", "detail": str(exc)}
    if fresh:
        unexpected = [path.name for path in entries if path.name != "data_root.meta.json"]
        if unexpected:
            return {"ok": False, "error": "DATA_ROOT_CHANGED_DURING_SETUP",
                    "detail": {"unexpected_entries": unexpected}}
    elif not marker.is_file():
        return {"ok": False, "error": "DATA_ROOT_MIGRATION_REQUIRED",
                "detail": "Existing data was preserved. Run the AF05 inspect and preflight workflow before migration."}
    migration_path = app_root / "tools" / "af05_migration"
    if not (migration_path / "ahmig" / "__init__.py").is_file():
        return {"ok": False, "error": "AF05_UNAVAILABLE",
                "detail": "The bundled AF05 migration package is missing."}
    import_path = str(migration_path)
    added_path = import_path not in sys.path
    if added_path:
        sys.path.insert(0, import_path)
    try:
        from ahmig import upgrade
        request = {"data_root": str(data_root), "app_root": str(app_root)}
        if not fresh:
            result = upgrade({**request, "mode": "verify"})
            if not result.get("ok"):
                return {"ok": False, "error": "DATA_ROOT_AUTHORIZATION_UNVERIFIED", "detail": result}
            version_doc = json.loads((app_root / "VERSION.json").read_text(encoding="utf-8-sig"))
            from agenthub_data_root import write_config as write_data_root
            write_data_root(app_root, data_root, force=True, version=version_doc,
                            selected_by="installer", write_meta=True)
            return {"ok": True, "status": "ALREADY_INITIALIZED"}
        version_doc = json.loads((app_root / "VERSION.json").read_text(encoding="utf-8-sig"))
        result = upgrade({**request, "mode": "apply", "target_build": version_doc.get("build_id")})
        if not result.get("ok") or not marker.is_file():
            return {"ok": False, "error": "DATA_ROOT_INITIALIZATION_FAILED", "detail": result}
        verified = upgrade({**request, "mode": "verify"})
        if not verified.get("ok"):
            return {"ok": False, "error": "DATA_ROOT_INITIALIZATION_UNVERIFIED", "detail": verified}
        return {"ok": True, "status": result.get("status"), "snapshot": result.get("snapshot"),
                "authorization_gate": result.get("authorization_gate")}
    except Exception as exc:
        return {"ok": False, "error": "DATA_ROOT_INITIALIZATION_FAILED",
                "detail": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        if added_path:
            try:
                sys.path.remove(import_path)
            except ValueError:
                pass

def write_config(root, *, client: str = "local", mode: str = "offline", workspace: str = "demo/workspace",
                 force: bool = False, data_root: str | None = None,
                 force_data_root: bool = False, keep_data_root: bool = False,
                 probe_fn=None) -> dict:
    root = Path(root).resolve()
    from agenthub_data_root import (DataRootRefusal, suggested_root,
                                    write_config as write_data_root)
    mode_key = (mode or "offline").lower()
    if mode_key not in MODE_ALIASES:
        return {"ok": False, "error": "UNKNOWN_MODE:%s" % mode, "allowed": sorted(MODE_ALIASES)}
    online = MODE_ALIASES[mode_key]
    target = root / "config.json"
    if target.is_file() and not force:
        return {"ok": False, "error": "CONFIG_EXISTS", "path": str(target),
                "hint": "加 --force 覆盖，或保留现有配置"}
    template_path = root / "config" / "config.example.json"
    if not template_path.is_file():
        template_path = root / "config.example.json"
    if not template_path.is_file():
        return {"ok": False, "error": "TEMPLATE_MISSING", "path": str(template_path)}
    template = json.loads(template_path.read_text(encoding="utf-8-sig"))
    doc = build_config(template, client=client, online=online)
    probe = probe_fn or clients.probe
    client_doc = probe(client, root) if client != "local" else probe("local", root)
    degraded = bool(online and client != "local" and client_doc.get("status") != clients.AVAILABLE)
    warnings = []
    if client != "local" and client_doc.get("status") != clients.AVAILABLE:
        label = clients.CLIENT_LABELS.get(client, client)
        warnings = [
            "客户端 %s 当前不可用：%s" % (label, client_doc.get("detail") or "未确认"),
            "提示：%s" % client_doc.get("hint", ""),
            "已保持纯 Local 离线配置；客户端可用后重新运行 wizard.cmd --client %s --force。" % client,
        ]
    if degraded:
        # Never enable an unconfirmed client just because --mode online was passed.
        doc["agents"] = ["local"]
        doc["notes"].append("客户端 %s 不可用：已降级为 Local 离线配置，未启用在线模型。" % client)
    if client != "local":
        doc["notes"].append("客户端探测：%s -> %s；%s" % (
            client, client_doc.get("status"), client_doc.get("detail", "")))
    if workspace:
        doc["workspace_root"] = str(workspace).replace("\\", "/")
        # A first-run config that points at a missing workspace makes the
        # panel look broken. Create it for relative paths; absolute paths are
        # left to the user so the config can never escape the project root.
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            try:
                (root / workspace_path).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # --- external data root: explicit, version-bound, never migrated -------
    data_selection = {}
    try:
        existing = root / "config" / "data_root.json"
        if existing.is_file() and (keep_data_root or (not data_root and force)):
            # C3: ``--force`` re-runs the wizard for the *program* config only.
            # Without an explicit --data-root it must not silently switch the
            # user's data root to the default suggestion (that would look like
            # a migration without copying a single byte).
            data_selection = {"ok": True, "conserved": True, "config": str(existing),
                              "reason": "kept by --force without --data-root"
                              if not keep_data_root else "kept by --keep-data-root"}
        else:
            from agenthub_data_root import prepare_selection
            selected = Path(data_root).expanduser() if data_root else suggested_root()
            selected = prepare_selection(root, selected, create=True)
            fresh_root = not any(selected.iterdir())
            data_selection = write_data_root(root, selected, force=(force or force_data_root),
                                             selected_by="installer", write_meta=fresh_root)
            initialization = _initialize_data_root(root, selected, fresh=fresh_root)
            data_selection["initialization"] = initialization
            if not initialization.get("ok"):
                return {"ok": False, "error": initialization["error"],
                        "detail": initialization.get("detail"),
                        "config_written": str(target)}
    except DataRootRefusal as exc:
        return {"ok": False, "error": exc.code, "detail": exc.message,
                "config_written": str(target)}
    receipt = {"schema": "agenthub.first-run/1", "preferred_client": client,
               "mode_requested": mode_key, "online_enabled": online and not degraded,
               "effective_mode": doc["mode"], "agents": doc["agents"],
               "workspace_root": doc["workspace_root"],
               "client_status": client_doc.get("status"),
               "client_detail": client_doc.get("detail", ""),
               "client_hint": client_doc.get("hint", ""),
               "degraded_to_local": degraded, "warnings": warnings,
               "data_root": data_selection,
               "credentials_written": False, "created": str(target)}
    (root / "first_run.receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "config": doc, "receipt": receipt}
