# -*- coding: utf-8 -*-
"""Dependency and interface handoff between task workspaces.

A dependent task never edits the upstream workspace.  It receives:

* a frozen baseline copy of the upstream source tree (by workspace seeding);
* a small handoff document with the upstream result path, digests and the exact
  artifacts (path + sha256) that the interface promises;
* reference copies under ``inputs/upstream/<task_id>/`` for audit only.

The handoff is deliberately small (target: <= 1200 characters for the
Markdown view); full details stay in JSON so the chat never needs the source.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import hashlib

MAX_CHARS = 1200


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(task: dict, upstream_results: dict) -> dict:
    inputs = []
    for dep in task.get("depends_on") or []:
        result = upstream_results.get(dep) or {}
        artifacts = result.get("artifacts") or []
        inputs.append({
            "task_id": dep,
            "status": result.get("status"),
            "source_digest": (result.get("baseline") or {}).get("source_digest"),
            "delivery_digest": (result.get("delivery") or {}).get("digest"),
            "result_path": result.get("delivery_paths", {}).get("result"),
            "artifacts": [{"path": a.get("path"), "sha256": a.get("sha256")}
                          for a in artifacts if a.get("path")],
        })
    return {
        "schema": "n04.handoff/1",
        "task_id": task.get("task_id"),
        "depends_on": list(task.get("depends_on") or []),
        "inputs": inputs,
        "owned_files": list(task.get("owned_files") or []),
        "interface": task.get("interface") or "",
    }


def render_markdown(handoff: dict) -> str:
    lines = ["# 任务接口与上游交接", "",
             "任务: `%s`" % handoff.get("task_id"), "",
             "## 拥有文件", ""]
    for path in handoff.get("owned_files") or []:
        lines.append("- `%s`" % path)
    lines += ["", "## 上游", ""]
    if not handoff.get("inputs"):
        lines.append("- 无（本任务从冻结基线开始）")
    for item in handoff.get("inputs") or []:
        lines.append("- `%s` 状态=%s baseline=%s 交付=%s" % (
            item["task_id"], item.get("status"),
            str(item.get("source_digest") or "")[:12],
            str(item.get("delivery_digest") or "")[:12]))
        for artifact in item.get("artifacts") or []:
            lines.append("  - `%s` sha256=%s" % (artifact["path"],
                                                  str(artifact["sha256"])[:16]))
    lines += ["", "## 规则", "",
              "- 只写本任务 owned_files 与 results/，不得改写上游冻结文件。",
              "- 交接只带路径、摘要和哈希，不复制源码正文。", ""]
    text = "\n".join(lines)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 40] + "\n... (truncated; see handoff.json)\n"
    return text


def write(workspace, handoff: dict) -> dict:
    workspace = Path(workspace)
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / "handoff.json").write_text(
        json.dumps(handoff, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    markdown = render_markdown(handoff)
    (inputs / "HANDOFF.md").write_text(markdown, encoding="utf-8", newline="\n")

    copied = []
    for item in handoff.get("inputs") or []:
        for artifact in item.get("artifacts") or []:
            source = Path(artifact.get("_source") or "")
            if not source.is_file():
                continue
            target = inputs / "upstream" / item["task_id"] / artifact["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            copied.append({"task_id": item["task_id"],
                           "path": artifact["path"],
                           "copy": target.relative_to(workspace).as_posix(),
                           "sha256": _sha256(target)})
    return {"schema": "n04.handoff-written/1",
            "markdown_chars": len(markdown),
            "history_duplicated": False,
            "copied": copied}


def attach_sources(handoff: dict, upstream_workspaces: dict) -> dict:
    """Add the absolute local source path used only for the audit copy."""
    for item in handoff.get("inputs") or []:
        workspace = upstream_workspaces.get(item["task_id"])
        for artifact in item.get("artifacts") or []:
            if workspace:
                artifact["_source"] = str(Path(workspace) / artifact["path"])
    return handoff
