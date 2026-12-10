# -*- coding: utf-8 -*-
"""First-run wizard: show every fact, then write config.json.

The shipped wizard wrote the config first and printed a path only on failure.
Here the card comes first (install path, interpreter, data root class, port),
the answers are validated before anything is written, and a data-root change
never migrates data: it only emits an AF05 request.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import contracts, paths_probe, preflight, support


def _ask(prompt: str, default: str) -> str:
    raw = input("%s [%s]: " % (prompt, default))
    return raw.strip() or default


def _cancelled() -> dict:
    print("\n[CANCELLED] 未写入配置；安装本身不受影响。")
    return {"ok": False, "code": "E_CANCELLED_BY_USER"}


def _invalid_port() -> dict:
    print("[STOP] E_PORT_INVALID  控制台端口必须是 1 至 65535 的整数。")
    print("[FIX ] 重新运行 wizard.cmd --port 8781；本次未写入配置。")
    return {"ok": False, "code": "E_PORT_INVALID"}


def _validate_data_root(root: Path, value: str) -> dict:
    path = Path(value).expanduser()
    if not path.is_absolute():
        return {"ok": False, "code": "E_DATA_ROOT_RELATIVE",
                "message": "数据根必须是绝对路径：%s" % value,
                "fix": "例如 %LOCALAPPDATA%\\AgentHub\\data\\v0.4.2"}
    text = str(path)
    if path.drive and len(text.rstrip("\\/")) <= len(path.drive.rstrip("\\/")):
        return {"ok": False, "code": "E_DATA_ROOT_TOO_BROAD",
                "message": "数据根不能是盘符根目录：%s" % path,
                "fix": "换一个专用子目录。"}
    try:
        path.resolve().relative_to(root.resolve())
        return {"ok": False, "code": "E_DATA_ROOT_INSIDE_APP",
                "message": "数据根不能放在程序目录内部（升级会覆盖用户数据）：%s" % path,
                "fix": "放到程序目录之外，例如 %%LOCALAPPDATA%%\\AgentHub\\data\\<version>。"}
    except ValueError:
        pass
    except OSError:
        pass
    return {"ok": True, "path": path, "profile": paths_probe.path_profile(path),
            "writable": paths_probe._writable(path)}


def run(root, *, client: str = "local", mode: str = "offline", workspace: str = "demo/workspace",
        data_root: str | None = None, port: int | None = None, yes: bool = False,
        dry_run: bool = False, force: bool = False, allow_data_root_change: bool = False,
        python_hint: str | None = None) -> dict:
    root = Path(root).resolve()
    if port is not None:
        try:
            port = int(port)
        except (ValueError, TypeError):
            return _invalid_port()
        if not 1 <= port <= 65535:
            return _invalid_port()
    card = preflight.build(root, python_hint=python_hint, port=port)
    print(preflight.render(card))
    print("")
    if not card["python"]["gate"].get("ok"):
        print("[STOP] %s  %s" % (card["python"]["gate"]["code"], card["python"]["gate"].get("message")))
        print("[FIX ] %s" % card["python"]["gate"].get("fix"))
        return {"ok": False, "code": card["python"]["gate"]["code"], "card": card}

    existing = paths_probe.data_root_state(root)
    current = existing.get("path") if existing.get("resolved") else ""
    suggested = str(existing.get("suggestion") or paths_probe.suggested_root(root))
    default_root = current or suggested
    default_port = int(card["port"]["port"])

    try:
        if yes:
            answers = {"client": client, "mode": mode, "workspace": workspace,
                       "data_root": data_root or default_root, "port": int(port or default_port)}
        else:
            print("客户端 local=纯离线 / codex / antigravity / doubao / multi")
            print("模式   offline（默认，只有 local）/ online（会请求在线模型）")
            answers = {
                "client": _ask("客户端", client),
                "mode": _ask("模式", mode),
                "workspace": _ask("工作区（相对程序目录）", workspace),
                "data_root": _ask("数据根（绝对路径，不迁移旧数据）", data_root or default_root),
                "port": int(_ask("控制台端口", str(port or default_port)) or default_port),
            }
    except (EOFError, KeyboardInterrupt):
        return _cancelled()
    except (ValueError, TypeError):
        return _invalid_port()
    if not 1 <= answers["port"] <= 65535:
        return _invalid_port()
    client_key = str(answers["client"]).lower()
    mode_key = str(answers["mode"]).lower()
    from agenthub_install import first_run  # noqa: WPS433
    if client_key not in first_run.CLIENT_AGENTS:
        print("[STOP] E_UNKNOWN_CLIENT  允许：%s" % ", ".join(sorted(first_run.CLIENT_AGENTS)))
        return {"ok": False, "code": "E_UNKNOWN_CLIENT"}
    if mode_key not in first_run.MODE_ALIASES:
        print("[STOP] E_UNKNOWN_MODE  允许：%s" % ", ".join(sorted(first_run.MODE_ALIASES)))
        return {"ok": False, "code": "E_UNKNOWN_MODE"}

    checked = _validate_data_root(root, answers["data_root"])
    if not checked.get("ok"):
        print("[STOP] %s  %s" % (checked["code"], checked["message"]))
        print("[FIX ] %s" % checked["fix"])
        return {"ok": False, "code": checked["code"], "card": card}
    chosen_root = checked["path"]
    changed = bool(current) and str(current).lower() != str(chosen_root).lower()
    migration = card["migration"]
    request = None
    if changed:
        print("")
        print("[注意] 数据根将从 %s 改为 %s；本向导不会迁移任何用户数据。" % (current, chosen_root))
        if not migration.get("supported") and not allow_data_root_change:
            print("[STOP] E_DATA_ROOT_CHANGE_UNSUPPORTED  AF05 迁移合同未声明支持，且未显式确认换根。")
            print("[FIX ] 保留原数据根；确需换到空目录：wizard.cmd --allow-data-root-change")
            return {"ok": False, "code": "E_DATA_ROOT_CHANGE_UNSUPPORTED", "card": card}
        if not allow_data_root_change:
            print("[STOP] E_MIGRATION_REQUIRED  旧数据仍在 %s；请先由 AF05 迁移，或显式换到空目录。" % current)
            print("[FIX ] wizard.cmd --allow-data-root-change（旧数据保持原样，不删除）")
            return {"ok": False, "code": "E_MIGRATION_REQUIRED", "card": card}

    print("")
    print("将写入：")
    print("  配置   : %s" % (root / "config.json"))
    print("  数据根 : %s  [%s]" % (chosen_root, checked["profile"]["label"]))
    print("  端口   : %d" % int(answers["port"]))
    print("  客户端 : %s   模式 : %s   工作区 : %s" % (client_key, mode_key, answers["workspace"]))
    if dry_run:
        print("[DRY-RUN] 未写入任何文件。")
        return {"ok": True, "dry_run": True, "card": card, "answers": answers,
                "data_root_profile": checked["profile"]}
    if not yes:
        try:
            proceed = _ask("确认写入？输入 yes 继续，直接回车取消", "")
        except (EOFError, KeyboardInterrupt):
            return _cancelled()
        if proceed.lower() not in ("yes", "y", "确认"):
            return _cancelled()

    if changed:
        request = contracts.migration_request(root, old_root=current, new_root=str(chosen_root),
                                              reason="wizard data-root change")
        print("[迁移] 已生成 AF05 请求：%s" % request["path"])
    doc = first_run.write_config(str(root), client=client_key, mode=mode_key,
                                 workspace=answers["workspace"], force=force,
                                 data_root=str(chosen_root),
                                 force_data_root=changed,
                                 keep_data_root=False)
    if not doc.get("ok"):
        if doc.get("error") == "CONFIG_EXISTS":
            print("[STOP] E_CONFIG_EXISTS  config.json 已存在，未覆盖：%s" % doc.get("path"))
            print("[FIX ] 保留现有配置；确需重写时 wizard.cmd --force")
            if request:
                try:
                    Path(request["path"]).unlink()
                    print("[迁移] 未写入配置，已撤销刚生成的 AF05 请求。")
                except OSError:
                    pass
        else:
            print("[STOP] %s  %s" % (doc.get("error"), doc.get("detail") or doc.get("hint") or ""))
        return {"ok": False, "code": doc.get("error"), "detail": doc}

    paths_probe.write_panel_port(root, int(answers["port"]))
    receipt = doc.get("receipt") or {}
    print("")
    print("[OK] config.json 已写入：%s" % doc.get("receipt", {}).get("created", root / "config.json"))
    print("     agents=%s  mode=%s  在线=%s" % (",".join(receipt.get("agents") or []),
                                            receipt.get("effective_mode"),
                                            receipt.get("online_enabled")))
    if receipt.get("degraded_to_local"):
        print("     [降级] 请求的客户端不可用，已保持纯 Local 离线配置。")
    for row in card["clients"]:
        if client_key == row["name"] or (client_key == "multi" and row["status"] != "AVAILABLE"):
            print("     %s: %s  %s" % (row["label"], row["status"], row["detail"]))
    print("     数据根回执：%s" % json.dumps(receipt.get("data_root") or {}, ensure_ascii=False)[:300])
    if request:
        print("[迁移] 旧数据未改动；AF05 请求：%s" % request["path"])
    print("")
    print("[NEXT] start.cmd  →  启动后显示版本、实例、数据根与诊断入口")
    # v0.4.2 integration: a merged tree must advertise its own capabilities.
    # Declarations are written once, only when the module really imports.
    from . import declarations  # noqa: WPS433
    declared = declarations.ensure(root, chosen_root, int(answers["port"]))
    collab_state = contracts.collab_entry(root, chosen_root)
    migration_state = contracts.migration_contract(root, chosen_root)
    print("[声明] AE03 协作入口=%s  AF05 迁移=%s"
          % (collab_state.get("state"), migration_state.get("state")))
    return {"ok": True, "config": str(root / "config.json"), "receipt": receipt,
            "data_root": str(chosen_root), "port": int(answers["port"]),
            "client": client_key, "mode": mode_key, "migration_request": request,
            "declarations": declared,
            "data_root_profile": checked["profile"], "card_summary": {
                "install": card["install"], "python": card["python"].get("chosen", {}).get("v"),
                "collab": collab_state.get("state"),
                "migration": migration_state.get("state")}}
