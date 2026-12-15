# -*- coding: utf-8 -*-
"""Reports and the SHA-256 artifact index.

Three deliverables, all reproducible from the same snapshot:

* ``concise`` — one screen: counts, what needs a decision, what failed, what runs;
* ``full`` — every task with its plan, DAG, budget, approval, artifacts, failure;
* ``index`` — every artifact with its recorded hash and a re-computed hash
  (``verified`` / ``mismatch`` / ``missing`` / ``unreadable``).

Nothing is "computed" from a UI value: hashes are re-read from disk here.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from . import artifact_state, paths

SCHEMA = "agenthub.taskcenter.report/1"
INDEX_SCHEMA = "agenthub.taskcenter.artifact-index/1"


def _ts() -> str:
    # Microseconds: two panels writing the same scope in one second used to
    # share a filename, so the second write silently replaced the first.
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def _write_text(target: Path, text: str) -> None:
    """Temp + replace with a short retry for Windows sharing violations."""
    temp = target.with_name("%s.tmp.%d" % (target.name, os.getpid()))
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    for attempt in range(6):
        try:
            os.replace(temp, target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.05)


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _short(value, size: int = 12) -> str:
    text = str(value or "")
    return text[:size] if text else "—"


def verify_artifact(config, task: dict, artifact: dict) -> dict:
    rel = artifact.get("rel_path") or ""
    expected = str(artifact.get("sha256") or "")
    source = config.source(task["source"])
    if source is None:
        return {"task_id": task["task_id"], "source": task["source"],
                "name": artifact.get("name"), "rel_path": str(rel).replace("\\", "/"),
                "step_id": artifact.get("step_id"), "bytes": artifact.get("bytes"),
                "sha256": expected, "status": "missing", "path": "", "actual": ""}
    report = artifact_state.inspect(
        source, task["task_id"],
        [{"name": artifact.get("name"), "step_id": artifact.get("step_id"),
          "rel_path": rel, "sha256": expected, "bytes": artifact.get("bytes")}],
        project_id=task.get("project_id") or "", verify_hashes=True)
    item = dict(report["items"][0])
    item.update(task_id=task["task_id"], source=task["source"])
    return item


def hash_index(config, collection: dict) -> dict:
    items = []
    for task in collection.get("tasks") or []:
        for artifact in task.get("artifacts") or []:
            items.append(verify_artifact(config, task, artifact))
        result = task.get("result") or {}
        if result.get("present") and result.get("rel_path"):
            items.append(verify_artifact(config, task, {
                "name": Path(result["rel_path"]).name, "rel_path": result["rel_path"],
                "step_id": "result", "sha256": result.get("sha256"),
                "bytes": result.get("bytes")}))
    counts = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {"schema": INDEX_SCHEMA, "generated_at": _iso(),
            "counts": counts, "items": items,
            "rule": "哈希来自账本/ RESULT.json 记录，并在本机重新计算；不一致即 mismatch"}


def index_markdown(index: dict) -> str:
    lines = ["# 产物哈希索引 (SHA-256)", "",
             "生成时间：%s" % index["generated_at"], "",
             "统计：%s" % json.dumps(index["counts"], ensure_ascii=False, sort_keys=True), "",
             "| 任务 | 产物 | 字节 | SHA-256 | 复核 |",
             "| --- | --- | ---: | --- | --- |"]
    for item in index["items"]:
        lines.append("| %s | %s | %s | `%s` | %s |" % (
            item["task_id"], item["name"] or "—",
            item["bytes"] if item["bytes"] is not None else "—",
            item["sha256"] or "—", item["status"]))
    lines.append("")
    lines.append("> mismatch 表示磁盘上的字节与记录不一致；missing 表示记录在案但文件不在预期位置。")
    return "\n".join(lines) + "\n"


def version_line(task: dict) -> str:
    """The version the task ran under; never back-filled with the current one."""
    block = (task.get("runtime") or {}).get("version") or {}
    if block.get("state") == "recorded" and block.get("version"):
        return "运行版本：%s / %s (%s)（任务记录）" % (
            block.get("version"), block.get("build_id") or "—",
            block.get("channel") or "—")
    if block.get("state") == "not_run":
        return "运行版本：未运行"
    return "运行版本：未记录（历史任务未写入版本，不按当前安装版本回填）"


def artifact_line(task: dict) -> str:
    """One line that keeps registered / present / verified apart."""
    registered = int(task.get("artifact_count") or 0)
    present = int(task.get("artifact_present_count") or 0)
    verified = task.get("artifact_verified_count")
    checked = "校验未计算" if verified is None else "校验通过 %d" % int(verified)
    text = "产物 登记 %d · 存在 %d · %s 个" % (registered, present, checked)
    extra = []
    if int(task.get("artifact_missing_count") or 0):
        extra.append("缺失 %d" % int(task.get("artifact_missing_count") or 0))
    if int(task.get("artifact_mismatch_count") or 0):
        extra.append("哈希不一致 %d" % int(task.get("artifact_mismatch_count") or 0))
    if extra:
        text += "（%s，不计入可信产物）" % "，".join(extra)
    supplementary = int(task.get("artifact_supplementary_count") or 0)
    if supplementary:
        text += "（另有 %d 个工程附加记录，未在 N02 登记，不计入登记数）" % supplementary
    return text


def concise(config, collection: dict) -> str:
    counts = collection.get("counts") or {}
    runtime = collection.get("runtime") or {}
    version = runtime.get("version") or runtime.get("baseline_id") or "—"
    baseline = runtime.get("baseline_id") or ""
    lines = ["# 任务中心 · 精简报告", "",
             "生成时间：%s" % collection.get("generated_at"),
             "运行版本：%s / %s (%s)" % (version,
                                      runtime.get("build_id") or "—",
                                      runtime.get("channel") or "—")]
    if baseline and baseline != version:
        lines.append("基线标识：%s（baseline 不是产品版本）" % baseline)
    lines += ["口径：只聚合 N02 账本与 N04 工程结果；网页不审批、不执行。", "",
              "## 一、状态计数", "",
              "| 状态 | 数量 |", "| --- | ---: |"]
    for key, label in (collection.get("group_labels") or {}).items():
        lines.append("| %s | %d |" % (label, counts.get(key, 0)))
    lines.append("| **合计** | **%d** |" % collection.get("total", 0))
    pending = [t for t in collection["tasks"] if t["state_group"] in ("pending", "remote_draft")]
    running = [t for t in collection["tasks"] if t["state_group"] == "running"]
    failed = [t for t in collection["tasks"] if t["state_group"] in ("failed", "uncertain")]
    done = [t for t in collection["tasks"] if t["state_group"] == "done"]

    lines += ["", "## 二、需要本地动作", ""]
    if pending:
        for task in pending:
            if task["origin"] == "draft":
                lines.append("- `%s` 草稿未登记 → 先 `task-scan`，再本地批准" % task["task_id"])
            else:
                lines.append("- `%s` 待审批 → `%s`" % (
                    task["task_id"], (task.get("approval") or {}).get("command")
                    or "agenthub-admin.cmd task-approve %s" % task["task_id"]))
    else:
        lines.append("- 无待审批项。")
    if failed:
        lines += ["", "## 三、失败与不确定", ""]
        for task in failed:
            failure = task.get("failure") or {}
            lines.append("- `%s` %s：%s" % (task["task_id"], task["state"],
                                          failure.get("code") or "未给出原因"))
            if failure.get("suggestion"):
                lines.append("  - 建议：%s" % failure["suggestion"])
    if running:
        lines += ["", "## 四、运行中", ""]
        for task in running:
            dag = task.get("dag") or {}
            note = "（疑似孤儿 RUNNING，需本地 task-reconcile）" if task.get("running_orphan") else ""
            lines.append("- `%s` %d/%d 步，%s%s" % (task["task_id"], dag.get("done", 0),
                                                  dag.get("total", 0),
                                                  task["template"], note))
    lines += ["", "## 五、已完成", ""]
    if done:
        for task in done[:12]:
            lines.append("- `%s` %s，%s" % (task["task_id"],
                                            task["template_title"] or task["template"],
                                            artifact_line(task)))
    else:
        lines.append("- 暂无。")
    summary = collection.get("artifact_summary") or {}
    lines += ["", "产物统计：登记 %d · 存在 %d · 校验通过 %d"
              % (summary.get("registered") or 0, summary.get("present") or 0,
                 summary.get("verified") or 0)]
    if summary.get("missing") or summary.get("mismatch"):
        lines.append("缺失 %d · 哈希不一致 %d（不计入可信产物）"
                     % (summary.get("missing") or 0, summary.get("mismatch") or 0))
    lines += ["", "## 六、边界", "",
              "- 审批、执行、修复、取消都只能由本地 `agenthub-admin.cmd` 在真实控制台完成。",
              "- 本报告不复制账本、不新增任务数据库；所有数字来自只读读取。",
              "- 模型调用：本阶段全部为 Local 确定性 + 虚拟假 Worker，`model_launches=0`。"]
    return "\n".join(lines) + "\n"


def full(config, collection: dict) -> str:
    runtime = collection.get("runtime") or {}
    lines = ["# 任务中心 · 完整报告", "",
             "生成时间：%s" % collection.get("generated_at"),
             "运行版本：%s / %s (%s)" % (runtime.get("version") or "—",
                                      runtime.get("build_id") or "—",
                                      runtime.get("channel") or "—"),
             "任务总数：%d" % collection.get("total", 0), ""]
    sources = collection.get("sources") or []
    lines += ["## 来源", "", "| 来源 | 状态 | 账本打开方式 | 计数 |", "| --- | --- | --- | --- |"]
    for item in sources:
        lines.append("| %s | %s | %s | %s |" % (item.get("label"), item.get("state"),
                                              item.get("open_mode") or "—",
                                              json.dumps(item.get("counts") or {},
                                                         ensure_ascii=False, sort_keys=True)))
    lines += ["", "## 任务明细", ""]
    for task in collection.get("tasks") or []:
        lines += ["### %s · %s" % (task["task_id"], task["state_label"]), "",
                  "- 来源：%s（%s）" % (task["source_label"], task["source"]),
                  "- 工程：`%s`　模板：`%s`（%s）　模式：`%s`"
                  % (task["project_id"], task["template"],
                     task.get("template_title") or "—", task["mode"]),
                  "- 优先级：%s　依赖：%s　Worker 偏好：`%s`"
                  % (task.get("priority"), ", ".join(task.get("depends_on") or []) or "无",
                     task.get("worker_pref")),
                  "- 目标：%s" % (task.get("goal") or "—")]
        runtime = task.get("runtime") or {}
        clients = ", ".join("%s·%s" % (c.get("client"), c.get("model") or "?")
                           for c in runtime.get("clients") or []) or "local"
        lines += ["- 客户端/模型：%s　模型调用：%s"
                  % (clients, runtime.get("model_calls")
                     if runtime.get("model_calls") is not None else "0"),
                  "- 工作区：`%s`" % (runtime.get("workspace") or "—"),
                  "- 预算：%s" % json.dumps(runtime.get("budget") or {},
                                           ensure_ascii=False, sort_keys=True),
                  "- %s" % version_line(task)]
        approval = task.get("approval") or {}
        lines += ["- 审批：%s，摘要 `%s`，到期 %s"
                  % (approval.get("state"), _short(approval.get("digest")),
                     approval.get("expires_at") or "—"),
                  "- 本地审批命令：`%s`" % (approval.get("command") or "—")]
        dag = task.get("dag") or {}
        lines += ["", "DAG 进度：%d/%d（%.1f%%），来源：%s"
                  % (dag.get("done", 0), dag.get("total", 0),
                     dag.get("percent", 0.0), dag.get("source")), "",
                  "| 步骤 | 角色 | Agent | 状态 | 原因 |", "| --- | --- | --- | --- | --- |"]
        for step in dag.get("steps") or []:
            lines.append("| %s %s | %s | %s | %s | %s |" % (
                step.get("step_id"), (step.get("title") or "")[:28],
                step.get("role") or "—", step.get("agent") or "—",
                step.get("status"), step.get("reason_code") or "—"))
        failure = task.get("failure")
        if failure:
            lines += ["", "失败：`%s` %s" % (failure.get("code"), failure.get("summary") or ""),
                      "- 建议：%s" % (failure.get("suggestion") or "—"),
                      "- 修复命令（本地 TTY）：`%s`" % (failure.get("repair_command") or "—")]
        lines += ["", artifact_line(task) + "：", "",
                  "| 产物 | 步骤 | 字节 | SHA-256 | 复核 |", "| --- | --- | ---: | --- | --- |"]
        for artifact in task.get("artifacts") or []:
            lines.append("| %s | %s | %s | `%s` | %s |" % (
                artifact.get("name"), artifact.get("step_id") or "—",
                artifact.get("bytes") if artifact.get("bytes") is not None else "—",
                artifact.get("sha256") or "—", artifact.get("status") or "—"))
        if not task.get("artifacts"):
            lines.append("| — | — | — | — | — |")
        lines.append("")
    lines += ["## 边界与禁止", "",
              "- 页面只读聚合；审批/执行/修复/取消/预算全部留在本地 CLI。",
              "- 不启动在线 Worker、不创建 VM、不 push、不新增生产任务数据库。",
              "- 虚拟 Worker 的产物是确定性载荷，不代表真实模型质量。"]
    return "\n".join(lines) + "\n"


def metrics(collection: dict) -> dict:
    summary = collection.get("artifact_summary") or {}
    return {"tasks": int(collection.get("total") or 0),
            "artifacts": {"registered": int(summary.get("registered") or 0),
                          "present": int(summary.get("present") or 0),
                          "verified": (None if summary.get("verified") is None
                                       else int(summary.get("verified") or 0)),
                          "missing": int(summary.get("missing") or 0),
                          "mismatch": int(summary.get("mismatch") or 0),
                          "verified_computed": bool(summary.get("verified_computed"))},
            "rule": "registered/present/verified 三者分开；只有 verified 计为可信产物"}


def render(config, collection: dict, scope: str = "concise") -> dict:
    if scope == "concise":
        text = concise(config, collection)
        return {"scope": scope, "format": "md", "text": text,
                "metrics": metrics(collection)}
    if scope == "full":
        return {"scope": scope, "format": "md", "text": full(config, collection),
                "metrics": metrics(collection)}
    if scope in ("index", "sha256"):
        index = hash_index(config, collection)
        return {"scope": "index", "format": "json", "index": index,
                "text": index_markdown(index)}
    raise ValueError("未知报告：%r（只用 concise/full/index）" % scope)


def write(config, collection: dict, scope: str = "concise") -> dict:
    paths.ensure_dir(config.reports_dir)
    stamp = _ts()
    rendered = render(config, collection, scope)
    if rendered["format"] == "md":
        target = Path(config.reports_dir) / ("%s-%s.md" % (scope, stamp))
        _write_text(target, rendered["text"])
        return {"scope": scope, "path": paths.as_posix(target), "text": rendered["text"],
                "bytes": target.stat().st_size, "sha256": sha256_file(target)}
    index = rendered["index"]
    md_target = Path(config.reports_dir) / ("index-%s.md" % stamp)
    json_target = Path(config.reports_dir) / ("index-%s.json" % stamp)
    _write_text(md_target, rendered["text"])
    _write_text(json_target,
                json.dumps(index, ensure_ascii=False, indent=2) + "\n")
    return {"scope": "index", "md": paths.as_posix(md_target), "text": rendered["text"],
            "json": paths.as_posix(json_target),
            "counts": index["counts"],
            "sha256": {"md": sha256_file(md_target), "json": sha256_file(json_target)}}
