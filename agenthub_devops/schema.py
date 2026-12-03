# -*- coding: utf-8 -*-
"""Goal and module-task schemas.

A development goal is the only human input S09 needs.  Everything else —
module tasks, workspaces, contracts, patches, merge plans — is derived from it
deterministically, so two operators with the same goal produce the same task
ids and the same assignment keys.
"""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path

from agenthub_devops import compat, util

SCHEMA_GOAL = "s09.development-goal/1"
SCHEMA_TASK = "s09.module-task/1"

ALLOWED_PREFIXES = ("src/", "tests/", "docs/", "scripts/", "config/", "ui/",
                    "release/")
ALLOWED_ROOT_FILES = ("VERSION", "README.md", "CHANGELOG.md")


class SchemaError(ValueError):
    pass


def _str_list(value) -> list:
    return [str(item) for item in (value or []) if str(item).strip()]


def _normalize_interfaces(raw) -> dict:
    raw = raw or {}
    provides = []
    consumes = []
    for item in _str_list(raw.get("provides")):
        if ":" not in item:
            raise SchemaError("interface must look like 'src.mod:symbol': %r" % item)
        provides.append(item)
    for item in _str_list(raw.get("consumes")):
        if ":" not in item:
            raise SchemaError("interface must look like 'src.mod:symbol': %r" % item)
        consumes.append(item)
    return {"provides": sorted(set(provides)), "consumes": sorted(set(consumes))}


def _check_owned(path: str) -> str:
    rel = util.norm_rel(path)
    if rel in ALLOWED_ROOT_FILES:
        return rel
    if not any(rel.startswith(prefix) for prefix in ALLOWED_PREFIXES):
        raise SchemaError("owned file outside the allowed prefixes: %r" % rel)
    return rel


def validate_goal(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise SchemaError("goal must be a JSON object")
    if doc.get("schema") not in (None, SCHEMA_GOAL):
        raise SchemaError("goal schema must be %s" % SCHEMA_GOAL)
    goal_id = str(doc.get("goal_id") or "").strip()
    if not goal_id:
        raise SchemaError("goal_id is required")
    baseline = doc.get("baseline") or {}
    if not str(baseline.get("source") or "").strip():
        raise SchemaError("baseline.source is required")
    modules = doc.get("modules") or []
    if not modules:
        raise SchemaError("goal has no modules")

    normalized = []
    seen_ids = set()
    seen_tasks = set()
    for raw in modules:
        module_id = str(raw.get("module_id") or "").strip()
        if not module_id:
            raise SchemaError("module without module_id")
        if module_id in seen_ids:
            raise SchemaError("duplicate module_id %r" % module_id)
        seen_ids.add(module_id)
        task_id = str(raw.get("task_id") or ("T_" + module_id)).strip()
        if task_id in seen_tasks:
            raise SchemaError("duplicate task_id %r" % task_id)
        seen_tasks.add(task_id)
        title = str(raw.get("title") or module_id).strip()
        kind = str(raw.get("kind") or "build").strip().lower()
        if kind not in ("build", "fix", "test", "docs", "release"):
            raise SchemaError("unknown module kind %r" % kind)
        owned = [_check_owned(item) for item in raw.get("owned_files") or []]
        if not owned and kind in ("build", "fix", "docs"):
            raise SchemaError("%s must own at least one file" % module_id)
        item = {
            "module_id": module_id,
            "task_id": task_id,
            "title": title,
            "goal": str(raw.get("goal") or title).strip(),
            "kind": kind,
            "risk": str(raw.get("risk") or "low").strip().lower(),
            "stage": str(raw.get("stage") or "development").strip().lower(),
            "owned_files": sorted(set(owned)),
            "depends_on": _str_list(raw.get("depends_on")),
            "interfaces": _normalize_interfaces(raw.get("interfaces")),
            "definition_of_done": _str_list(raw.get("definition_of_done")),
            "known_limitations": _str_list(raw.get("known_limitations")),
            "owner": str(raw.get("owner") or ("dev-" + module_id.lower())),
            "flags": _str_list(raw.get("flags")),
            "permissions": bool(raw.get("permissions")),
            "budget": bool(raw.get("budget")),
            "privacy": bool(raw.get("privacy")),
            "release": bool(raw.get("release")),
            "isolation": str(raw.get("isolation") or "").strip().lower(),
            "allow_overlap": bool(raw.get("allow_overlap")),
            "overlap_reason": str(raw.get("overlap_reason") or "").strip(),
        }
        normalized.append(item)

    # dependencies may name a module_id or a task_id; store task_id.
    by_module = {item["module_id"]: item["task_id"] for item in normalized}
    for item in normalized:
        deps = []
        for dep in item["depends_on"]:
            target = by_module.get(dep, dep)
            if target not in {row["task_id"] for row in normalized}:
                raise SchemaError("%s depends on unknown module %r"
                                  % (item["module_id"], dep))
            if target == item["task_id"]:
                raise SchemaError("%s depends on itself" % item["module_id"])
            deps.append(target)
        item["depends_on"] = sorted(set(deps))

    repo_raw = str((doc.get("isolation") or {}).get("repo")
                   or baseline.get("source") or "").strip()
    result = {
        "schema": SCHEMA_GOAL,
        "goal_id": goal_id,
        "title": str(doc.get("title") or goal_id).strip(),
        "summary": str(doc.get("summary") or "").strip(),
        "baseline": {
            "source": util.norm_rel(baseline.get("source")) or ".",
            "items": list(baseline.get("items") or util.DEFAULT_BASELINE_ITEMS),
            "freeze": bool(baseline.get("freeze", True)),
        },
        "isolation": {
            "default_mode": str((doc.get("isolation") or {}).get("default_mode")
                                or "copy").strip().lower(),
            "per_module": dict((doc.get("isolation") or {}).get("per_module") or {}),
            "repo": util.norm_rel(repo_raw) if repo_raw else "",
        },
        "release": {
            "dir": util.norm_rel((doc.get("release") or {}).get("dir") or "release"),
            "integrator": str((doc.get("release") or {}).get("integrator")
                              or "integrator-01").strip(),
            "single_writer": bool((doc.get("release") or {}).get("single_writer", True)),
        },
        "test": {
            "command": list((doc.get("test") or {}).get("command")
                            or ["@PYTHON@", "-m", "unittest", "discover", "-s",
                                "tests", "-v"]),
            "timeout": int((doc.get("test") or {}).get("timeout") or 120),
        },
        "modules": normalized,
        "notes": str(doc.get("notes") or "").strip(),
    }
    if result["isolation"]["default_mode"] not in ("copy", "worktree"):
        raise SchemaError("isolation must be copy or worktree")
    result["order"] = topological(result["modules"])
    return result


def topological(modules: list) -> list:
    tasks = {row["task_id"]: row for row in modules}
    deps = {row["task_id"]: set(row["depends_on"]) for row in modules}
    order = []
    remaining = dict(deps)
    while remaining:
        ready = sorted(task_id for task_id, parents in remaining.items()
                       if not parents)
        if not ready:
            raise SchemaError("dependency cycle among %s" % sorted(remaining))
        for task_id in ready:
            order.append(task_id)
            remaining.pop(task_id)
        for parents in remaining.values():
            parents.difference_update(ready)
    return order


def load_goal(path) -> dict:
    doc = util.read_json(path, {})
    if not doc:
        raise SchemaError("goal file is missing or not JSON: %s" % path)
    return validate_goal(doc)


def module_of(goal: dict, task_id: str) -> dict:
    for row in goal["modules"]:
        if row["task_id"] == task_id or row["module_id"] == task_id:
            return row
    raise SchemaError("unknown module %r" % task_id)


def task_ids(goal: dict) -> list:
    return [row["task_id"] for row in goal["modules"]]


def isolation_mode(goal: dict, module: dict) -> str:
    per = goal["isolation"].get("per_module") or {}
    mode = (per.get(module["task_id"]) or per.get(module["module_id"])
            or module.get("isolation") or goal["isolation"]["default_mode"])
    mode = str(mode).strip().lower()
    if mode not in ("copy", "worktree"):
        raise SchemaError("unknown isolation mode %r" % mode)
    return mode


def owns(module: dict, rel: str) -> bool:
    rel = util.norm_rel(rel)
    for pattern in module.get("owned_files") or []:
        if fnmatch.fnmatch(rel, util.norm_rel(pattern)):
            return True
    return False


def verify_ownership_config(goal: dict) -> dict:
    """No two modules may own the same path unless both declare the overlap.

    S09 defaults to exclusive ownership: a shared file must be an explicit,
    documented decision (``allow_overlap``), because it guarantees a merge
    conflict that a person has to resolve.
    """
    owners = {}
    for module in goal["modules"]:
        for pattern in module["owned_files"]:
            owners.setdefault(util.norm_rel(pattern), []).append(module)
    overlaps = {}
    for path, modules in sorted(owners.items()):
        ids = sorted({row["task_id"] for row in modules})
        if len(ids) < 2:
            continue
        overlaps[path] = ids
        for row in modules:
            if not row.get("allow_overlap"):
                raise SchemaError(
                    "%s owns shared file %s without allow_overlap"
                    % (row["task_id"], path))
    return {"schema": "s09.ownership-config/1", "files": len(owners),
            "owners": {path: [row["task_id"] for row in modules]
                       for path, modules in owners.items()},
            "declared_overlaps": overlaps, "ok": True}


def contract(goal: dict) -> dict:
    """The interface contract every developer receives."""
    rows = []
    for module in goal["modules"]:
        level = compat.verification_level(module)
        rows.append({
            "module_id": module["module_id"],
            "task_id": module["task_id"],
            "title": module["title"],
            "kind": module["kind"],
            "owner": module["owner"],
            "owned_files": module["owned_files"],
            "depends_on": module["depends_on"],
            "provides": module["interfaces"]["provides"],
            "consumes": module["interfaces"]["consumes"],
            "verification_level": level["level"],
            "independent_review_required": level["independent_review_required"],
            "definition_of_done": module["definition_of_done"],
        })
    return {
        "schema": "s09.interface-contract/1",
        "goal_id": goal["goal_id"],
        "baseline_items": goal["baseline"]["items"],
        "test_command": goal["test"]["command"],
        "modules": rows,
        "rules": [
            "只写自己的 owned_files；其余路径只读。",
            "不得改动基线文件内容以外的新增文件之外路径。",
            "接口用 'src.mod:symbol' 表示；未在契约声明的符号不得被依赖。",
            "提交候选补丁时给出 base_digest，基线变化即视为漂移。",
        ],
    }


def render_contract_markdown(goal: dict) -> str:
    doc = contract(goal)
    lines = ["# 接口契约 — %s" % doc["goal_id"], "",
             "基线范围: %s" % ", ".join("`%s`" % item for item in doc["baseline_items"]),
             "", "| 模块 | 负责人 | 拥有文件 | 提供接口 | 依赖接口 | 依赖模块 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for row in doc["modules"]:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            row["module_id"], row["owner"],
            ", ".join("`%s`" % item for item in row["owned_files"]),
            ", ".join("`%s`" % item for item in row["provides"]) or "—",
            ", ".join("`%s`" % item for item in row["consumes"]) or "—",
            ", ".join(row["depends_on"]) or "—"))
    lines += ["", "## 规则", ""]
    lines += ["- %s" % rule for rule in doc["rules"]]
    lines += ["", "## 测试", "", "```text",
              " ".join(doc["test_command"]), "```", ""]
    return "\n".join(lines)


TASK_BRIEF = """# 开发任务书 — {title} ({module_id})

任务 ID: `{task_id}`  ·  负责人: `{owner}`  ·  基线: `{baseline_digest}`

## 目标

{goal}

## 允许修改的文件（超出即拒绝）

{owned}

## 接口

- 提供: {provides}
- 依赖: {consumes}

## 完成定义

{definition}

## 工作方式

1. 你的工作区: `{workspace}`（隔离模式 `{mode}`，从冻结基线创建）。
2. 只在允许文件内改动；运行 `{test_command}` 必须全绿。
3. 完成后运行 `python -m agenthub_devops.cli patch-create --task {task_id} --patch-id {patch_id}`，
   它会把工作区改动生成为 unified diff 并登记哈希。
4. 不要合并别人的补丁，不要写 `{release_dir}`；集成只由集成者执行。

## 禁止

- 修改基线以外路径、删除他人文件、写入凭据或运行数据。
- 直接 push GitHub、修改正式安装目录、调用真实在线 Worker。
"""


def render_task_brief(goal: dict, module: dict, *, workspace: str = "",
                      baseline_digest: str = "", patch_id: str = "") -> str:
    def _fmt(items):
        return ", ".join("`%s`" % item for item in items) if items else "（无）"

    definition = module["definition_of_done"] or [
        "实现目标并通过本模块测试",
        "不修改 owned_files 之外的任何文件",
        "候选补丁哈希可在集成前复核",
    ]
    return TASK_BRIEF.format(
        title=module["title"], module_id=module["module_id"],
        task_id=module["task_id"], owner=module["owner"],
        baseline_digest=util.short(baseline_digest, 16) or "（准备后写入）",
        goal=module["goal"], owned=_fmt(module["owned_files"]),
        provides=_fmt(module["interfaces"]["provides"]),
        consumes=_fmt(module["interfaces"]["consumes"]),
        definition="\n".join("%d. %s" % (index + 1, item)
                             for index, item in enumerate(definition)),
        workspace=workspace or "（运行 prepare 后写入）",
        mode=isolation_mode(goal, module),
        test_command=" ".join(goal["test"]["command"]),
        patch_id=patch_id or ("P_" + module["module_id"] + "_v1"),
        release_dir=goal["release"]["dir"],
    )


def goal_path(root) -> Path:
    return Path(root) / "goals"


def write_goal(root, doc: dict) -> Path:
    validated = validate_goal(doc)
    return util.write_json(Path(root) / "goals" / ("%s.json" % validated["goal_id"]),
                           validated)
