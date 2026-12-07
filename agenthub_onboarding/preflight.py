# -*- coding: utf-8 -*-
"""The first-run card: every fact the user needs *before* typing a path."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import SCHEMA_PREFLIGHT, __version__, contracts, paths_probe, port_owner, support


def _clients(root) -> list[dict]:
    try:
        from agenthub_install import clients  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        return [{"name": "-", "status": "UNKNOWN", "detail": "%s: %s" % (type(exc).__name__, exc)}]
    rows = []
    for name in ("local", "codex", "antigravity", "doubao"):
        doc = clients.probe(name, root)
        rows.append({"name": name, "label": doc.get("label") or name,
                     "status": doc.get("status"), "detail": doc.get("detail") or "",
                     "hint": doc.get("hint") or "",
                     "executable": doc.get("executable") or ""})
    return rows


def _health(port: int) -> dict:
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=2.0) as resp:
            body = resp.read(2048)
            return {"ok": resp.status == 200 and (b"AgentHub" in body or b"L05" in body),
                    "http": resp.status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "%s: %s" % (type(exc).__name__, str(exc)[:120])}


def build(root, *, python_hint: str | None = None, port: int | None = None) -> dict:
    root = Path(root).resolve()
    interp = support.discover(root, prefer=python_hint)
    chosen = (interp.get("explicit") if python_hint else None) or interp.get("verified") or interp.get("unverified")
    gate = support.gate(chosen) if chosen else support.gate(None)
    data = paths_probe.data_root_state(root)
    port_doc = paths_probe.panel_port(root)
    if port:
        port_doc = {"port": int(port), "source": "argument"}
    owner = port_owner.classify(port_doc["port"], root)
    health = (_health(port_doc["port"]) if owner.get("owned") == "SELF_ROOT" else
              {"ok": False, "reason": "端口归属=%s" % owner.get("owned")})
    venv = paths_probe.venv_state(root)
    version = paths_probe.version_facts(root)
    collab = contracts.collab_entry(root, Path(data["path"]) if data.get("path") else None)
    migration = contracts.migration_contract(root, Path(data["path"]) if data.get("path") else None)
    return {
        "schema": SCHEMA_PREFLIGHT, "layer": __version__,
        "install": {"root": str(root), "profile": paths_probe.path_profile(root),
                    "inside_lab": "\\lab\\" in str(root).lower()},
        "version": version,
        "python": {"running": interp.get("running"), "chosen": chosen,
                   "gate": gate, "candidates": interp.get("candidates")},
        "data_root": data,
        "port": {"port": port_doc["port"], "source": port_doc["source"], "owner": owner,
                 "health": health, "alt": paths_probe.next_free_port(port_doc["port"])},
        "workspace": "demo/workspace",
        "venv": venv,
        "disk": paths_probe.disk(root),
        "clients": _clients(root),
        "collab": collab,
        "migration": migration,
        "ok": bool(gate.get("ok")),
    }


def _w(text: str) -> int:
    """Display width: CJK and full-width forms occupy two columns."""
    width = 0
    for ch in str(text):
        width += 2 if ("\u1100" <= ch <= "\u115f" or "\u2e80" <= ch <= "\ua4cf"
                       or "\uac00" <= ch <= "\ud7a3" or "\uf900" <= ch <= "\ufaff"
                       or "\ufe30" <= ch <= "\ufe4f" or "\uff00" <= ch <= "\uff60"
                       or "\uffe0" <= ch <= "\uffe6") else 1
    return width


def _pad(text: str, width: int) -> str:
    return str(text) + " " * max(0, width - _w(text))


def _row(label: str, value: str) -> str:
    return "  %s%s" % (_pad(label, 16), value)


def render(doc: dict) -> str:
    """Fixed-width text; ASCII frame so a CJK console never mis-aligns the box."""
    g = doc["python"]["gate"]
    chosen = doc["python"].get("chosen") or {}
    data = doc["data_root"]
    port = doc["port"]
    owner = port["owner"]
    ver = doc["version"]
    lines = [
        "+--------------------------------------------------------------",
        "| AgentHub %s  首次使用检查" % ver["version"],
        "| build %s   channel %s   layer %s" % (ver["build_id"], ver["channel"], doc["layer"]),
        "+--------------------------------------------------------------",
        _row("安装位置", doc["install"]["root"] + "  [" + doc["install"]["profile"]["label"] + "]"),
        _row("Python", "%s  %s  [%s]" % (
            chosen.get("v") or "未找到", (chosen.get("path") or chosen.get("executable") or ""),
            (chosen.get("support") or {}).get("state") or "MISSING")),
        _row("支持矩阵", "3.12 已实测 / 3.13 未验证（本包不宣称）"),
        _row("数据根", (data.get("path") if data.get("resolved") else
                        "未选择 → 建议 %s" % data.get("suggestion"))),
        _row("数据根路径", (data.get("profile") or {}).get("label", "") or "-"),
        _row("端口", "%d  (来源 %s)  %s%s" % (
            port["port"], port["source"], owner.get("owned", "?"),
            " · 健康" if port["health"].get("ok") else "")),
        _row("备选端口", str(port["alt"]) if port["alt"] else "无空闲备选"),
        _row("磁盘可用", "%.1f GB%s" % (doc["disk"].get("free_gb") or 0,
                                   "" if doc["disk"].get("enough_for_install") else "  [不足 3GB]")),
        _row("随包 wheels", "%d 个（离线安装）" % doc["venv"]["wheels"]),
        _row("依赖状态", "venv 已存在" if doc["venv"]["present"] else "尚未创建 .venv"),
        _row("协作入口 AE03", doc["collab"]["detail"]),
        _row("迁移合同 AF05", doc["migration"]["detail"]),
        "+--------------------------------------------------------------",
        "  客户端可用性（原因，不是数量）:",
    ]
    for row in doc["clients"]:
        lines.append("    %s%s  %s" % (_pad(row["label"], 22), _pad(row["status"], 16), row["detail"]))
        if row["status"] not in ("AVAILABLE",) and row["hint"]:
            lines.append("    %s→ %s" % (" " * 23, row["hint"]))
    lines.append("+--------------------------------------------------------------")
    if g.get("ok"):
        lines.append("  结论：可以继续（%s）" % g["code"])
    else:
        lines.append("  结论：停止（%s）" % g.get("code"))
        lines.append("  原因：%s" % g.get("message"))
        if g.get("fix"):
            lines.append("  处理：%s" % g["fix"])
    return "\n".join(lines)
