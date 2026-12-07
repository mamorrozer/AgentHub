# -*- coding: utf-8 -*-
"""Task pack: the machine-readable half of a hand-off.

One pack, two meanings:

``dispatch``  baseline = the state before work starts; ``ownership.owned`` is
              the only writable region.  Writing an input or baseline file is
              refused even if a glob would match it.

``backfill``  baseline = the delivery/evidence binding set of an existing
              task; ``ownership.owned`` is empty by construction because the
              tool never grants a historical task permission to modify
              anything.  ``observed_scope`` is read-only observation.
"""
from __future__ import annotations

from pathlib import Path

from . import (SCHEMA_TASKPACK, READ_ONLY_KINDS, baseline as baseline_mod,
               util)

FORBIDDEN = [
    "release/** (正式发行树只读)",
    "**/.env",
    "**/credentials*",
    "**/*.key",
    "**/*.pem",
    "**/cookies*",
    "**/.venv/**",
    "**/.git/**",
]


class PackError(ValueError):
    pass


def _root_for(batch: dict, root_name: str) -> Path:
    return baseline_mod.resolve_base(batch, root_name)


def _ownership(batch: dict, task: dict, base: dict, inputs: list) -> dict:
    mode = task["mode"]
    read_only = ["%s:%s" % (base.get("root_kind") or "release", p)
                 for p in base["paths"]] + \
                ["%s:%s" % (i["root"], i["path"]) for i in inputs]
    if mode == "dispatch":
        owned = list(task["owned_files"])
        return {
            "mode": mode,
            "owned": owned,
            "observed_scope": [],
            "declared_owned_ignored": [],
            "read_only": read_only,
            "forbidden": list(FORBIDDEN),
            "write_authority": {
                "mode": "dispatch",
                "may_write": owned,
                "may_read": read_only + owned,
                "may_observe": [],
                "granted_by": "manifest owned_files",
            },
        }
    return {
        "mode": mode,
        "owned": [],
        "observed_scope": list(task["observed_scope"]),
        "declared_owned_ignored": list(task["declared_owned"]),
        "read_only": read_only,
        "forbidden": list(FORBIDDEN),
        "write_authority": {
            "mode": "backfill",
            "may_write": [],
            "may_read": read_only + list(task["observed_scope"]),
            "may_observe": list(task["observed_scope"]),
            "granted_by": "NONE — historical registration only",
        },
    }


def _verification(task: dict, reuse) -> dict:
    if task["mode"] == "backfill":
        return {
            "schema": "n04.verification-policy/1",
            "level": "L0",
            "independent_review_required": False,
            "local_test_required": False,
            "reasons": ["backfill: the delivery already exists; this tool "
                        "registers evidence and never re-runs it"],
            "degraded": False,
            "source": "aa04.mode=backfill",
        }
    writes = task["kind"] not in READ_ONLY_KINDS
    if reuse.verification:
        # Level comes from the manifest risk/kind only.  Constraint text such as
        # "do not modify release/" is a prohibition, not a sensitive scope.
        level = reuse.verification.evaluate({
            "file_write": writes, "read_only": not writes,
            "kind": task["kind"], "risk": task["risk"], "flags": None,
        })
        level = dict(level)
        level["source"] = "n04.verification.evaluate"
        return level
    return {"schema": "n04.verification-policy/1", "level": "L1",
            "independent_review_required": task["risk"] in ("high", "critical"),
            "local_test_required": True,
            "reasons": ["degraded: n04 verification unavailable"],
            "degraded": True, "source": "fallback"}


def build(batch: dict, task: dict, reuse, receipt_index: dict | None = None) -> dict:
    """Build one pack.  ``reuse`` is a :class:`reuse.Reuse` façade."""
    receipt_index = receipt_index or {}
    inputs = []
    for item in task["inputs"]:
        base = _root_for(batch, item["root"])
        path = base / item["path"]
        if not path.is_file():
            raise PackError("%s: declared input missing: %s (%s)"
                            % (task["task_id"], item["path"], base))
        excerpt = util.excerpt(path)
        inputs.append({
            "path": item["path"],
            "root": item["root"],
            "absolute": str(path),
            "role": item["role"],
            "bytes": path.stat().st_size,
            "chars": util.char_count_file(path),
            "sha256": util.sha256_file(path),
            "excerpt": excerpt["text"],
            "excerpt_lines": excerpt["lines"],
            "total_lines": excerpt["total_lines"],
            "excerpt_truncated": excerpt["truncated"],
        })
    input_digest = util.digest_manifest(
        [{"path": "%s:%s" % (row["root"], row["path"]), "sha256": row["sha256"]}
         for row in inputs])

    base = baseline_mod.compute(batch, task)
    if base["missing_paths"]:
        raise PackError("%s: baseline path missing: %s"
                        % (task["task_id"], base["missing_paths"]))
    base["role"] = ("pre-work state" if task["mode"] == "dispatch"
                    else "delivery/evidence binding set (already exists)")

    ownership = _ownership(batch, task, base, inputs)
    level = _verification(task, reuse)

    deps = []
    for dep in task["depends_on"]:
        state = (receipt_index.get(dep) or {}).get("state") or "NO_RESULT"
        deps.append({"ref": dep, "kind": "local", "observed_state": state})
    for item in task["external_dependencies"]:
        deps.append({"ref": item["ref"], "kind": "external", "state": item["state"],
                     "evidence": item["evidence"], "note": item["note"],
                     "evidence_exists": bool(item["evidence"]) and
                     (Path(batch["project_root"]) / item["evidence"]).is_file()})

    workspace = task["workspace"]
    if not workspace:
        if task["mode"] == "backfill":
            raise PackError("%s: backfill needs an explicit workspace" % task["task_id"])
        workspace = "lab/post_release/AA04_MANUAL_COLLAB/demo_workspaces/%s" % \
            task["task_id"]
    identity = {
        "project": "AgentHub",
        "source_task_id": task["source_task_id"],
        "task_id": task["task_id"],
        "mode": task["mode"],
        "workspace": workspace,
    }
    if reuse.w13_ids:
        identity["uid"] = reuse.w13_ids.task_uid(
            "agenthub", task["source_task_id"] or task["task_id"],
            "backlog:%s" % (task["source_task_id"] or task["task_id"]))
    else:
        identity["uid"] = "sha_" + util.digest_of(
            {"p": "agenthub", "t": task["task_id"]})[:16]

    snapshot = None
    if task["mode"] == "backfill":
        declared = task["snapshot"] or {}
        snapshot = {
            "declared": declared or None,
            "run_id": (declared or {}).get("run_id") or "",
            "binding": ("FROZEN_SNAPSHOT" if (declared or {}).get("baseline_digest")
                        else "LIVE_BINDING"),
            "archive_dir_hint": "snapshots/%s/%s" % (batch["batch_id"],
                                                     task["task_id"]),
            "note": ("frozen run-level snapshot: historical receipts stay "
                     "re-checkable even if the live workspace moves on"),
        }

    pack = {
        "schema": SCHEMA_TASKPACK,
        "batch_id": batch["batch_id"],
        "batch_name": batch["name"],
        "task_id": task["task_id"],
        "title": task["title"],
        "goal": task["goal"],
        "template": task["template"],
        "mode": task["mode"],
        "kind": task["kind"],
        "risk": task["risk"],
        "priority": task["priority"],
        "executor": task["executor"],
        "identity": identity,
        "baseline": base,
        "inputs": inputs,
        "input_digest": input_digest,
        "ownership": ownership,
        "snapshot": snapshot,
        "adapt": task["adapt"],
        "constraints": list(task["constraints"]),
        "acceptance": list(task["acceptance"]),
        "delivery": list(task["delivery"]),
        "interface": task["interface"],
        "dependencies": {
            "local": task["depends_on"],
            "external": task["external_dependencies"],
            "snapshot": deps,
        },
        "verification": level,
        "known_limitations": list(task["known_limitations"]),
        "provenance": {
            "release_root": reuse.map["release_root"],
            "reused": reuse.provenance()["sources"],
            "reuse_ok": reuse.provenance()["ok"],
        },
        "project_root": batch["project_root"],
        "manifest_sha256": batch["manifest_sha256"],
        "created_at": util.now_iso(),
        "limits": [
            "本包是人工转交材料，不是审批、不是派发、不是执行记录。",
            "字符数不是 Token；Token 未观测一律 UNKNOWN。",
            "包内摘录只用于定位，验收必须打开原文。",
        ],
    }
    pack["pack_digest"] = pack_digest(pack)
    return pack


def pack_digest(pack: dict) -> str:
    keys = ("batch_id", "task_id", "title", "goal", "template", "mode", "kind",
            "risk", "priority", "executor", "identity", "baseline",
            "input_digest", "inputs", "ownership", "snapshot", "adapt",
            "constraints", "acceptance", "delivery", "interface",
            "dependencies", "verification")
    view = {key: pack[key] for key in keys}
    view["inputs"] = [{"path": i["path"], "root": i["root"], "sha256": i["sha256"]}
                      for i in pack["inputs"]]
    view["baseline"] = {k: pack["baseline"][k] for k in
                        ("root_kind", "paths", "digest", "file_count")}
    view["ownership"] = {k: pack["ownership"][k] for k in
                         ("mode", "owned", "observed_scope", "read_only",
                          "declared_owned_ignored", "write_authority")}
    return util.digest_of(view)


def _covers(left: str, right: str) -> bool:
    left, right = util.norm_rel(left), util.norm_rel(right)
    if left == right:
        return True
    lp, rp = util.prefix_of(left), util.prefix_of(right)
    if left.endswith("/**") and (right == lp or right.startswith(lp + "/")):
        return True
    if right.endswith("/**") and (left == rp or left.startswith(rp + "/")):
        return True
    return False


def _protected_project_paths(pack: dict, task: dict) -> list[str]:
    """Paths in the project namespace that a dispatch writer must not claim."""
    rows = []
    if pack["baseline"].get("root_kind") == "project":
        rows += list(pack["baseline"]["paths"])
    for item in task["inputs"]:
        if item["root"] == "project":
            rows.append(item["path"])
    return rows


def verify(pack: dict, batch: dict) -> dict:
    """Pack self-check before it is handed to a new conversation."""
    checks = []
    for item in pack["inputs"]:
        path = Path(item["absolute"])
        ok = path.is_file() and util.sha256_file(path) == item["sha256"]
        checks.append({"id": "input:%s" % item["path"], "ok": ok,
                       "detail": "sha256 bound at export"})

    mode = pack["mode"]
    for pattern in pack["ownership"]["owned"]:
        ok = not any(part in ("..", "") for part in pattern.split("/")) and \
            ":" not in pattern and not pattern.startswith("/")
        release_write = pattern == "release" or pattern.startswith("release/")
        checks.append({"id": "owned:%s" % pattern, "ok": ok and not release_write,
                       "detail": "release tree is read-only" if release_write else ""})

    if mode == "backfill":
        checks.append({"id": "backfill:no-write",
                       "ok": not pack["ownership"]["owned"],
                       "detail": "a historical pack never carries write authority"})
        for pattern in pack["ownership"]["observed_scope"]:
            safe = not any(part in ("..", "") for part in pattern.split("/")) and \
                ":" not in pattern and not pattern.startswith("/")
            release = pattern == "release" or pattern.startswith("release/")
            broad = util.prefix_of(pattern) in ("", ".", "**", "*", "lab")
            checks.append({"id": "scope:%s" % pattern,
                           "ok": safe and not release and not broad,
                           "detail": ("release tree is never a delivery region"
                                      if release else "scope too broad" if broad else "")})
    else:
        task = {"inputs": [{"path": i["path"], "root": i["root"]}
                           for i in pack["inputs"]]}
        protected = _protected_project_paths(pack, task)
        for pattern in pack["ownership"]["owned"]:
            clash = [p for p in protected if _covers(pattern, p)]
            checks.append({
                "id": "owned-covers-read-only:%s" % pattern,
                "ok": not clash,
                "detail": ("glob also covers declared read-only path(s): %s"
                           % ", ".join(clash[:4]) if clash else ""),
            })

    if pack.get("snapshot") and pack["snapshot"].get("declared"):
        declared = pack["snapshot"]["declared"]
        if declared.get("baseline_digest"):
            checks.append({
                "id": "snapshot:baseline-binding",
                "ok": declared["baseline_digest"] == pack["baseline"]["digest"],
                "detail": "declared snapshot baseline %s vs computed %s"
                          % (declared["baseline_digest"][:16],
                             pack["baseline"]["digest"][:16]),
            })
        result_abs = Path(batch["project_root"]) / declared["result_path"]
        if declared.get("result_sha256"):
            checks.append({
                "id": "snapshot:result-binding",
                "ok": result_abs.is_file() and
                      util.sha256_file(result_abs) == declared["result_sha256"],
                "detail": "declared snapshot result sha256 must match the file",
            })

    drift = baseline_mod.drift(pack, batch)
    checks.append({"id": "baseline:no-drift", "ok": drift["status"] == "MATCH",
                   "detail": drift["status"]})
    checks.append({"id": "pack:goal", "ok": bool(pack["goal"].strip()),
                   "detail": "goal must not be empty"})
    checks.append({"id": "pack:acceptance", "ok": len(pack["acceptance"]) >= 2,
                   "detail": "%d acceptance items" % len(pack["acceptance"])})
    checks.append({"id": "pack:delivery", "ok": len(pack["delivery"]) >= 2,
                   "detail": "%d delivery items" % len(pack["delivery"])})
    return {"schema": "aa04.pack-check/1", "task_id": pack["task_id"],
            "mode": mode, "checks": checks, "ok": all(c["ok"] for c in checks),
            "failed": [c["id"] for c in checks if not c["ok"]],
            "drift": drift}


def render_markdown(pack: dict) -> str:
    baseline = pack["baseline"]
    own = pack["ownership"]
    lines = [
        "# 任务包 — %s（%s）" % (pack["title"], pack["task_id"]),
        "",
        "| 字段 | 值 |",
        "| --- | --- |",
        "| 任务 ID | `%s` |" % pack["task_id"],
        "| 批次 | `%s` |" % pack["batch_id"],
        "| 模式 | `%s` |" % pack["mode"],
        "| 模板 / 风险 / 优先级 | `%s` / `%s` / `%s` |"
        % (pack["template"], pack["risk"], pack["priority"]),
        "| 验证等级 | `%s` |" % pack["verification"]["level"],
        "| 基线摘要 | `%s`（%d 文件，%s） |"
        % (baseline["digest"], baseline["file_count"], baseline.get("role", "")),
        "| 输入摘要 | `%s` |" % pack["input_digest"],
        "| 包摘要 | `%s` |" % pack["pack_digest"],
        "",
        "## 目标",
        "",
        pack["goal"],
        "",
        "## 输入（只读）",
        "",
        "| 根 | 路径 | 角色 | sha256 |",
        "| --- | --- | --- | --- |",
    ]
    for item in pack["inputs"]:
        lines.append("| %s | `%s` | %s | `%s` |" % (
            item["root"], item["path"], item["role"], item["sha256"][:16]))
    lines += ["", "## 文件所有权（模式 `%s`）" % pack["mode"], ""]
    if pack["mode"] == "dispatch":
        lines += ["可写："] + ["- `%s`" % p for p in own["owned"]]
    else:
        lines += ["可写：**无**（回填只登记已存在的交付，不获得修改权限）"]
        if own["declared_owned_ignored"]:
            lines += ["", "清单声明的 owned（已忽略，不产生权限）："] + \
                ["- `%s`" % p for p in own["declared_owned_ignored"]]
        lines += ["", "观察范围（只读）："] + \
            ["- `%s`" % p for p in own["observed_scope"]]
    lines += ["", "只读基线："] + ["- `%s`" % p for p in own["read_only"]]
    lines += ["", "禁止："] + ["- `%s`" % p for p in own["forbidden"]]
    lines += ["", "## 约束", ""] + ["- %s" % c for c in pack["constraints"]]
    lines += ["", "## 验收", ""] + ["- [ ] %s" % a for a in pack["acceptance"]]
    lines += ["", "## 交付", ""] + ["- `%s`" % d for d in pack["delivery"]]
    lines += ["", "## 依赖快照", ""]
    for row in pack["dependencies"]["snapshot"]:
        lines.append("- `%s`（%s）: `%s`%s" % (
            row["ref"], row["kind"], row.get("observed_state") or row.get("state"),
            " — " + row["note"] if row.get("note") else ""))
    if pack.get("snapshot"):
        lines += ["", "## 证据快照绑定", "",
                  "- 绑定方式：`%s`" % pack["snapshot"]["binding"],
                  "- run_id：`%s`" % (pack["snapshot"]["run_id"] or "-"),
                  "- 归档建议：`%s`" % pack["snapshot"]["archive_dir_hint"]]
    lines += ["", "## 限制", ""] + ["- %s" % item for item in pack["limits"]]
    lines.append("")
    return "\n".join(lines)
