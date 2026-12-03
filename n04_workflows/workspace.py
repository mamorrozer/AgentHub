# -*- coding: utf-8 -*-
"""Create an independent task workspace from a frozen source snapshot.

Layout::

    tasks/<task_id>/
      src/ tests/ docs/ VERSION README.md   <- frozen baseline (read-only in spirit)
      tools/                                <- deterministic Local helpers
      inputs/                               <- payloads, interface, handoff
      results/                              <- evidence, logs
      workflow.json
      task.json
      .agenthub_personal/                   <- L04/Controller state (single truth)
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from n04_workflows import handoff as handoff_mod
from n04_workflows import hashing, payloads

SOURCE_ITEMS = ("src", "tests", "docs", "VERSION", "README.md")


def workspace_path(root, task_id: str) -> Path:
    return Path(root) / "tasks" / str(task_id)


def _copy_item(source: Path, target: Path) -> None:
    if source.is_dir():
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)
    elif source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def _copy_source(source_root: Path, workspace: Path) -> None:
    for name in SOURCE_ITEMS:
        source = Path(source_root) / name
        if source.exists():
            _copy_item(source, workspace / name)


def _copy_tools(root: Path, workspace: Path) -> list:
    source = Path(root) / "task_tools"
    target = workspace / "tools"
    target.mkdir(parents=True, exist_ok=True)
    names = []
    for path in sorted(source.glob("*.py")):
        shutil.copyfile(path, target / path.name)
        names.append(path.name)
    return names


def _copy_payloads(root: Path, workspace: Path, template: str) -> list:
    source = Path(root) / "payloads" / template
    target = workspace / "inputs" / "payloads" / template
    target.mkdir(parents=True, exist_ok=True)
    names = []
    if source.is_dir():
        for path in sorted(source.glob("*")):
            if path.is_file():
                shutil.copyfile(path, target / path.name)
                names.append(path.name)
    return names


def _interface_text(task: dict, baseline: dict) -> str:
    lines = ["# 任务接口 — %s" % task.get("task_id"), "",
             "模板: `%s`" % task.get("template"),
             "验证等级: `%s`" % task.get("verification_level"),
             "基线摘要: `%s`" % baseline.get("digest"), "",
             "## 文件所有权", ""]
    for path in task.get("owned_files") or []:
        lines.append("- `%s`" % path)
    lines += ["", "## 上游依赖", ""]
    if task.get("depends_on"):
        for dep in task["depends_on"]:
            lines.append("- `%s`" % dep)
    else:
        lines.append("- 无（从冻结基线开始）")
    lines += ["", "## 边界", "",
              "- 不写 owned_files 之外的文件；results/ 与 inputs/ 为任务私有。",
              "- 不复制源码正文到聊天；交接只使用路径、摘要和哈希。",
              "- 不发起真实在线模型请求；本轮 Worker 全部为虚拟假 Worker。", ""]
    return "\n".join(lines)


def prepare(root, task: dict, workflow: dict, *, source_root,
            upstream_workspace=None, upstream_results=None) -> dict:
    root = Path(root).resolve()
    workspace = workspace_path(root, task["task_id"])
    created = not workspace.exists()
    if created:
        workspace.mkdir(parents=True)
        if upstream_workspace:
            _copy_source(Path(upstream_workspace), workspace)
        else:
            _copy_source(Path(source_root), workspace)
    (workspace / "inputs").mkdir(parents=True, exist_ok=True)
    (workspace / "results" / "logs").mkdir(parents=True, exist_ok=True)

    _copy_tools(root, workspace)
    _copy_payloads(root, workspace, task["template"])

    (workspace / "workflow.json").write_text(
        json.dumps(workflow, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    (workspace / "task.json").write_text(
        json.dumps(task, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")

    baseline_path = workspace / "inputs" / "baseline_manifest.json"
    if created or not baseline_path.is_file():
        manifest = hashing.file_manifest(workspace)
        baseline = {"schema": "n04.baseline/1",
                    "source": str(upstream_workspace or source_root),
                    "depends_on": list(task.get("depends_on") or []),
                    "digest": hashing.digest_of_manifest(manifest),
                    "file_count": len(manifest),
                    "files": manifest,
                    "created_at": hashing.now()}
        hashing.write_json(baseline_path, baseline)
    else:
        baseline = hashing.read_json(baseline_path)

    handoff_doc = handoff_mod.build(task, upstream_results or {})
    sources = {}
    for dep in task.get("depends_on") or []:
        sources[dep] = str(workspace_path(root, dep))
    handoff_mod.attach_sources(handoff_doc, sources)
    handoff_info = handoff_mod.write(workspace, handoff_doc)

    interface = _interface_text(task, baseline)
    (workspace / "inputs" / "interface.md").write_text(
        interface, encoding="utf-8", newline="\n")
    return {"workspace": str(workspace), "created": created,
            "baseline": baseline, "handoff": handoff_info,
            "workflow_path": str(workspace / "workflow.json")}


def delivery_digest(workspace) -> dict:
    workspace = Path(workspace)
    manifest = hashing.file_manifest(workspace)
    return {"digest": hashing.digest_of_manifest(manifest),
            "file_count": len(manifest), "files": manifest,
            "measured_at": hashing.now()}


def modified_files(workspace, baseline: dict) -> list:
    workspace = Path(workspace)
    base = {row["path"]: row["sha256"] for row in baseline.get("files") or []}
    current = {row["path"]: row for row in hashing.file_manifest(workspace)}
    changed = []
    for path in sorted(current):
        if path not in base or base[path] != current[path]["sha256"]:
            changed.append(current[path])
    for path in sorted(base):
        if path not in current:
            changed.append({"path": path, "sha256": "",
                            "bytes": 0, "deleted": True})
    return changed
