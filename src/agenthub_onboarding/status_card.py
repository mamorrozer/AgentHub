# -*- coding: utf-8 -*-
"""One status card: version, build, data root, running instance.

The facts come from ``VERSION.json``, the data-root authority, the shipped pid
record and a real HTTP probe; nothing is inferred from a folder name.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from . import SCHEMA_STATUS, contracts, paths_probe, port_owner


def _pid_record(root) -> dict:
    try:
        from agenthub_ux import lifecycle
        doc = lifecycle.read_pid()
        if doc:
            return doc
    except Exception:  # noqa: BLE001
        pass
    for candidate in (Path(root) / ".af04_state" / "l05.pid.json",):
        try:
            return json.loads(candidate.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
    return {}


def _service_state(root) -> Path:
    try:
        from agenthub_data_root import resolve
        return resolve("service") / "l05_ctl"
    except Exception:  # noqa: BLE001
        return Path(root) / ".af04_state"


def _health(port: int) -> bool:
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/" % int(port), timeout=2.0) as resp:
            body = resp.read(1024)
            return resp.status == 200 and (b"AgentHub" in body or b"L05" in body)
    except Exception:  # noqa: BLE001
        return False


def _human(epoch) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(epoch)))
    except (TypeError, ValueError, OSError):
        return ""


def build(root) -> dict:
    root = Path(root).resolve()
    version = paths_probe.version_facts(root)
    data = paths_probe.data_root_state(root)
    port_doc = paths_probe.panel_port(root)
    owner = port_owner.classify(port_doc["port"], root)
    record = _pid_record(root)
    state = _service_state(root)
    owned_self = owner.get("owned") == "SELF_ROOT"
    health = _health(port_doc["port"]) if owned_self else False
    running = ("RUNNING" if (owned_self and health) else
               ("STALE" if owned_self else "STOPPED"))
    return {
        "schema": SCHEMA_STATUS, "version": version,
        "install": {"root": str(root), "profile": paths_probe.path_profile(root)},
        "python": {"running": sys.version.split()[0], "venv": paths_probe.venv_state(root)},
        "data_root": data,
        "instance": {"state": running, "port": port_doc["port"], "port_source": port_doc["source"],
                     "owner": owner.get("owned"), "owner_detail": owner.get("detail") or "",
                     "pid": record.get("pid"),
                     "instance_id": record.get("instance_id") or "",
                     "started_at": _human(record.get("started_at")),
                     "health": health, "url": "http://127.0.0.1:%d" % port_doc["port"],
                     "pid_record": str(state / "l05.pid.json"),
                     "log": str(state / "l05.log")},
        "collab": contracts.collab_entry(root, Path(data["path"]) if data.get("path") else None),
        "migration": contracts.migration_contract(root, Path(data["path"]) if data.get("path") else None),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def render(doc: dict) -> str:
    inst = doc["instance"]
    data = doc["data_root"]
    ver = doc["version"]
    lines = [
        "AgentHub %s  ·  build %s  ·  channel %s" % (ver["version"], ver["build_id"], ver["channel"]),
        "安装位置 : %s  [%s]" % (doc["install"]["root"], doc["install"]["profile"]["label"]),
        "数据根   : %s" % (data.get("path") if data.get("resolved") else
                          "未选择（建议 %s）" % data.get("suggestion")),
        "Python   : %s  ·  venv %s" % (doc["python"]["running"], doc["python"]["venv"]["python"]),
        "运行实例 : %s  ·  pid %s  ·  instance %s" % (
            inst["state"], inst["pid"] or "-", inst["instance_id"] or "-"),
        "端口     : %d (%s)  %s" % (inst["port"], inst["port_source"], inst["owner"]),
        "启动时间 : %s" % (inst["started_at"] or "-"),
        "控制台   : %s" % inst["url"],
    ]
    if inst.get("owner") == "ADJACENT_INSTANCE":
        lines.append("端口归属 : 相邻实例占用（%s）；本安装没有启动" % (inst.get("owner_detail") or "另一个 AgentHub 根"))
    elif inst.get("owner") == "FOREIGN_APP":
        lines.append("端口归属 : 其他程序占用（%s）；本安装没有启动" % (inst.get("owner_detail") or "非 AgentHub 进程"))
    lines += [
        "协作入口 : %s" % doc["collab"]["detail"],
        "迁移合同 : %s" % doc["migration"]["detail"],
        "",
        "复制脱敏诊断: diagnose.cmd --copy     查看原因: doctor.cmd --explain",
    ]
    return "\n".join(lines)
