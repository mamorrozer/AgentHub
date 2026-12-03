# -*- coding: utf-8 -*-
"""Delivery documents: RESULT.json, REPORT.md, a short brief and a task book.

Three audiences, three documents:

* ``RESULT.json`` — machine-readable, small, hashes recomputed from disk;
* ``DELIVERY_BRIEF.md`` — the short version a user or another AI reads first;
* ``TASK_BOOK.md`` — a complete, self-contained development task book that a
  brand-new conversation can execute without this chat's context.
"""
from __future__ import annotations

from pathlib import Path

from agenthub_devops import compat, lifecycle, patches, preflight, schema, util

SCHEMA_RESULT = "s09.result/1"


def _assignment_counts(root, draft: dict) -> dict:
    counts = {}
    for task in draft["tasks"]:
        entry = compat.get_entry(root, task["assignment_key"]) or {}
        status = entry.get("status") or "DRAFT"
        counts[status] = counts.get(status, 0) + 1
    return counts


def _tests_summary(plan: dict) -> dict:
    return plan.get("tests") or {}


def _evidence(root: Path) -> list:
    rows = [
        ("demo", "evidence/demo_result.json", "steps"),
        ("unit_tests", "evidence/unit_tests.json", "ran"),
        ("patch_selfcheck", "evidence/patch_selfcheck.json", "files"),
    ]
    out = []
    roots = [root, root.parent]
    for name, rel, counter in rows:
        doc, base_used = {}, root
        for base in roots:
            candidate = base / rel
            if candidate.is_file():
                doc = util.read_json(candidate, {})
                base_used = base
                break
        count = doc.get(counter) if doc else None
        if isinstance(count, list):
            count = len(count)
        out.append({"name": name, "path": rel, "present": bool(doc),
                    "ok": doc.get("ok") if doc else None, "count": count,
                    "at": (doc.get("checked_at") or doc.get("finished_at") or "")
                    if doc else "",
                    "root": str(base_used)})
    return out


def collect(root, draft: dict, *, title: str = "S09 — AgentHub 自举开发与多 AI 工程协作",
            task_id: str = "S09") -> dict:
    root = Path(root).resolve()
    conflict_doc = util.read_json(
        root / "checks" / ("%s.conflicts.json" % draft["goal_id"]), {})
    pointer = util.read_json(root / "merge" / "current.json", {})
    plan = util.read_json(root / "merge" / ("%s.json" % pointer.get("plan_id")), {}) \
        if pointer.get("plan_id") else {}
    build_info = util.read_json(root / draft["release"]["dir"] / "BUILD_INFO.json", {})
    pre = util.read_json(root / "preflight" / "preflight_report.json", {})
    registry = patches.load_registry(root)
    freeze = lifecycle.load_freeze(root)
    writer = lifecycle.load_writer(root, draft["release"]["dir"])

    patch_rows = []
    for patch_id, entry in sorted(registry.get("patches", {}).items()):
        test = entry.get("test") or {}
        patch_rows.append({
            "patch_id": patch_id, "task_id": entry.get("task_id"),
            "status": entry.get("status"),
            "diff_sha256": entry.get("diff_sha256"),
            "diff_path": entry.get("diff_path"),
            "files": [row.get("path") for row in entry.get("files") or []],
            "test": test.get("status"),
            "test_ran": test.get("ran"), "test_failed": test.get("failed"),
        })

    releases = []
    release_dir = root / draft["release"]["dir"]
    if (release_dir / "SHA256SUMS").is_file():
        for line in (release_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            if "  " in line:
                digest, rel = line.split("  ", 1)
                releases.append({"path": rel, "sha256": digest})

    blockers = []
    if conflict_doc.get("errors"):
        blockers.append("%d 个冲突错误（详见 checks/%s.conflicts.md）"
                        % (conflict_doc["errors"], draft["goal_id"]))
    if plan and plan.get("status") != "READY":
        blockers.append("合并计划状态 %s" % plan.get("status"))
    if not build_info:
        blockers.append("发行目录尚未由集成者写入")

    ready = plan.get("status") == "READY" and bool(build_info)
    if ready and conflict_doc.get("errors"):
        status = "COMPLETED_WITH_EXCLUSIONS"
    elif ready:
        status = "COMPLETED"
    else:
        status = "PARTIAL"

    result = {
        "schema": SCHEMA_RESULT,
        "task_id": task_id,
        "title": title,
        "status": status,
        "goal_id": draft["goal_id"],
        "baseline": {
            "source": draft["source"], "digest": draft["baseline_digest"],
            "file_count": draft["baseline_file_count"],
            "isolation_default": draft["isolation"]["default_mode"],
        },
        "counts": {
            "modules": len(draft["tasks"]),
            "assignments": _assignment_counts(root, draft),
            "patches": len(patch_rows),
            "conflicts": len(conflict_doc.get("conflicts") or []),
            "conflict_errors": conflict_doc.get("errors", 0),
            "release_files": len(releases),
        },
        "tasks": [{
            "task_id": task["task_id"], "module_id": task["module_id"],
            "owner": task["owner"], "isolation": task["isolation"],
            "owned_files": task["owned_files"],
            "depends_on": task["depends_on"],
            "verification_level": task["verification_level"],
            "workspace": task["workspace"],
        } for task in draft["tasks"]],
        "patches": patch_rows,
        "conflicts": {"ok": conflict_doc.get("ok"),
                      "errors": conflict_doc.get("errors", 0),
                      "warnings": conflict_doc.get("warnings", 0),
                      "kinds": sorted({row["kind"] for row in
                                       conflict_doc.get("conflicts") or []})},
        "merge_plan": {
            "plan_id": plan.get("plan_id"), "status": plan.get("status"),
            "order": plan.get("order"), "gates": plan.get("gates"),
            "tests": plan.get("tests"),
            "excluded": [{"task_id": row["task_id"], "status": row["status"],
                          "reason": row["reason"]}
                         for row in plan.get("excluded") or []],
        },
        "release": {
            "dir": draft["release"]["dir"],
            "digest": build_info.get("release_digest"),
            "integrator": build_info.get("integrator"),
            "writer_claim": build_info.get("writer_claim"),
            "single_writer": build_info.get("single_writer"),
            "files": releases,
            "gate_executor": build_info.get("gate_executor"),
        },
        "preflight": {"ok": pre.get("ok"), "targets": len(pre.get("targets") or []),
                      "report": "preflight/preflight_report.json"},
        "evidence": _evidence(root),
        "frozen_stages": sorted(freeze.get("stages") or {}),
        "release_writer": writer.get("writer") or "",
        "blockers": blockers,
        "known_limitations": LIMITATIONS,
        "delivery_paths": {
            "root": str(root),
            "result": str(root / "RESULT.json"),
            "report": str(root / "REPORT.md"),
            "brief": str(root / "DELIVERY_BRIEF.md"),
            "task_book": str(root / "TASK_BOOK.md"),
            "merge_plan": str(root / "merge" / "MERGE_PLAN.md"),
            "conflicts": str(root / "checks" / ("%s.conflicts.md" % draft["goal_id"])),
            "release": str(root / draft["release"]["dir"]),
        },
        "created_at": util.now(),
    }
    return result


LIMITATIONS = [
    "本轮所有开发任务由虚拟开发者驱动，补丁内容是确定性合成载荷，不代表真实模型质量。",
    "演示只在合成工程 demo/synthetic_project 内运行，没有修改 N04 工作区或真实 S02–S08 目录。",
    "未调用真实在线 Worker、未 push GitHub、未修改正式安装目录、未创建 VM。",
    "S09 v1 只支持新增文件与原地修改；基线文件删除会被拒绝并需要人工拆分任务。",
    "git worktree 模式依赖本机 git；S09 只在本机镜像仓库建 worktree，不碰用户仓库。",
    "接口检查基于 Python AST，只覆盖顶层符号；非 Python 模块不参与接口校验。",
    "集成门优先走 L04 Orchestrator，运行时缺失时退化为直接子进程并在结果中标注。",
    "单写入者规则由 S09 的写入路径强制执行，不能防止绕过 S09 直接写盘。",
]


def finalize(root, draft: dict, *, out_dir=None, title: str = "", task_id: str = "") -> dict:
    root = Path(root).resolve()
    out = Path(out_dir).resolve() if out_dir else root
    result = collect(root, draft, title=title or "S09 — AgentHub 自举开发与多 AI 工程协作",
                     task_id=task_id or "S09")
    util.write_json(out / "RESULT.json", result)
    brief = render_brief(result, draft)
    util.write_text(out / "DELIVERY_BRIEF.md", brief)
    util.write_text(out / "REPORT.md", render_report(result, draft))
    util.write_text(out / "TASK_BOOK.md", render_task_book(result, draft, root, out))
    util.write_text(out / "START_HERE.md", render_start_here(result, draft, out))
    sums = []
    for name in ("RESULT.json", "REPORT.md", "DELIVERY_BRIEF.md", "TASK_BOOK.md",
                 "START_HERE.md"):
        path = out / name
        sums.append("%s  %s" % (util.sha256_file(path), name))
    util.write_text(out / "SHA256SUMS.txt", "\n".join(sums) + "\n")
    return {"result": str(out / "RESULT.json"), "report": str(out / "REPORT.md"),
            "brief": str(out / "DELIVERY_BRIEF.md"), "task_book": str(out / "TASK_BOOK.md"),
            "start_here": str(out / "START_HERE.md"),
            "sums": str(out / "SHA256SUMS.txt"), "status": result["status"]}


def render_start_here(result: dict, draft: dict, out_dir=None) -> str:
    counts = result["counts"]
    plan = result["merge_plan"]
    tests = plan.get("tests") or {}
    work_root = Path(out_dir).resolve() if out_dir else Path(result["delivery_paths"]["root"])
    lines = [
        "# START HERE — S09 自举开发与多 AI 工程协作", "",
        "一句话结论：**%s**。%d 个模块、%d 个候选补丁、%d 个冲突（错误 %d），"
        "合并计划 `%s`，合成工程 %s/%s 测试通过。" % (
            result["status"], counts["modules"], counts["patches"],
            counts["conflicts"], counts["conflict_errors"], plan.get("plan_id"),
            tests.get("passed"), tests.get("ran")), "",
        "## 先读这三份", "",
        "1. `DELIVERY_BRIEF.md` — 3 分钟看完的精简交付简报。",
        "2. `REPORT.md` — 完整证据：模块、补丁、冲突、门控、发行清单。",
        "3. `TASK_BOOK.md` — 新对话可直接开工的完整任务书。", "",
        "## 想直接验一遍", "",
        "```powershell",
        "$py = \"<AGENTHUB_LAB>\\v020_integration\\tree\\.venv\\Scripts\\python.exe\"",
        "Set-Location \"%s\"" % work_root,
        "& $py scripts\\demo_parallel.py            # 全流程合成演示（约 30 秒）",
        "& $py -m unittest tests.test_agenthub_devops -v",
        "& $py -m agenthub_devops.cli --root demo ui-export --goal G_S09_DEMO",
        "& $py tools\\patch_check.py --root demo --all",
        "```", "",
        "## 边界（本轮实际遵守）", "",
        "- 未修改真实 S02–S08 工作区，未改正式安装/候选发行目录。",
        "- 未调用真实在线 Worker，未 push GitHub，未创建 VM，未删除历史数据。",
        "- 复用 N04 assignment ledger 与 L04 Orchestrator，没有新建调度器或状态账本。", "",
        "## 目录速览", "",
        "- `agenthub_devops/` 集成模块；`agenthub_devops_ui/` 只读静态 UI。",
        "- `demo/` 合成工程与全部生成态；`evidence/` 演示与单测证据。",
        "- `patches/agenthub_devops.patch` 候选发行树的增量补丁（仅新增文件）。",
        "- 发行目录 `%s`，写入者 `%s`，快照 `%s`。" % (
            result["release"]["dir"], result["release"]["integrator"] or "—",
            util.short(result["release"]["digest"], 16)), ""]
    return "\n".join(lines)


def render_brief(result: dict, draft: dict) -> str:
    counts = result["counts"]
    plan = result["merge_plan"]
    gates = plan.get("gates") or {}
    tests = plan.get("tests") or {}
    lines = [
        "# 交付简报 — %s" % result["task_id"], "",
        "- 状态: **%s**；基线 `%s`（%d 文件）" % (
            result["status"], util.short(result["baseline"]["digest"], 16),
            result["baseline"]["file_count"]),
        "- 模块 %d；补丁 %d；冲突 %d（错误 %d）；发行文件 %d" % (
            counts["modules"], counts["patches"], counts["conflicts"],
            counts["conflict_errors"], counts["release_files"]),
        "- 合并计划 `%s`：%s；合成测试 %s/%s 通过（失败 %s）" % (
            plan.get("plan_id"), plan.get("status"), tests.get("passed"),
            tests.get("ran"), tests.get("failed")),
        "",
        "## 门控",
        "",
        "| 门 | 结果 |", "| --- | --- |",
    ]
    for key, value in gates.items():
        lines.append("| %s | %s |" % (key, "通过" if value else "未通过"))
    lines += ["", "## 补丁", "", "| 补丁 | 任务 | 状态 | 测试 | diff sha256 |",
              "| --- | --- | --- | --- | --- |"]
    for row in result["patches"]:
        lines.append("| `%s` | %s | %s | %s | `%s` |" % (
            row["patch_id"], row["task_id"], row["status"],
            row["test"] or "—", util.short(row["diff_sha256"], 16)))
    lines += ["", "## 被排除", ""]
    if not plan.get("excluded"):
        lines.append("- 无")
    for row in plan.get("excluded") or []:
        lines.append("- `%s`：%s（%s）" % (row["task_id"], row["status"], row["reason"]))
    lines += ["", "## 证据", ""]
    for row in result.get("evidence") or []:
        lines.append("- %s `%s`：%s%s" % (
            row["name"], row["path"],
            {True: "通过", False: "未通过", None: "缺失"}.get(row["ok"]),
            "" if row["count"] is None else "（%s=%s）" % (
                "ran" if row["name"] == "unit_tests" else
                "steps" if row["name"] == "demo" else "files", row["count"])))
    lines += ["", "## 产物", "",
              "- RESULT: `RESULT.json`",
              "- 简报: `DELIVERY_BRIEF.md`",
              "- 完整报告: `REPORT.md`",
              "- 任务书: `TASK_BOOK.md`",
              "- 发行目录: `%s`（快照摘要 `%s`，写入者 `%s`）" % (
                  result["release"]["dir"],
                  util.short(result["release"]["digest"], 16),
                  result["release"]["integrator"]),
              "- 冲突报告: `%s`" % result["delivery_paths"]["conflicts"],
              "", "## 下一步", "",
              "- 冲突补丁需要重排或重做后再生成新的合并计划。",
              "- 正式集成前把 `agenthub_devops/` 与 UI 作为增量补丁应用到候选发行树，并重跑一次 preflight。",
              ""]
    return "\n".join(lines)


def render_report(result: dict, draft: dict) -> str:
    counts = result["counts"]
    lines = [
        "# S09 报告 — AgentHub 自举开发与多 AI 工程协作", "",
        "生成时间: %s" % result["created_at"], "",
        "## 结论", "",
        "- 状态: **%s**" % result["status"],
        "- 冻结基线: `%s`（%d 文件，隔离默认 `%s`）" % (
            result["baseline"]["digest"], result["baseline"]["file_count"],
            result["baseline"]["isolation_default"]),
        "- 模块 %d 个，补丁 %d 个，冲突 %d（错误 %d）" % (
            counts["modules"], counts["patches"], counts["conflicts"],
            counts["conflict_errors"]),
        "- 合并计划 `%s` 状态 %s；合成测试 %s/%s 通过" % (
            result["merge_plan"].get("plan_id"), result["merge_plan"].get("status"),
            (result["merge_plan"].get("tests") or {}).get("passed"),
            (result["merge_plan"].get("tests") or {}).get("ran")),
        "- 发行目录 `%s` 由 `%s` 单一写入，快照摘要 `%s`" % (
            result["release"]["dir"], result["release"]["integrator"],
            util.short(result["release"]["digest"], 16)),
        "",
        "## 模块任务", "",
        "| 任务 | 模块 | 负责人 | 隔离 | 依赖 | 拥有文件 | 等级 | 工作区 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for task in result["tasks"]:
        lines.append("| %s | %s | %s | %s | %s | %s | %s | `%s` |" % (
            task["task_id"], task["module_id"], task["owner"], task["isolation"],
            ", ".join(task["depends_on"]) or "—",
            ", ".join("`%s`" % item for item in task["owned_files"]),
            task["verification_level"], task["workspace"]))
    lines += ["", "## 补丁登记", "",
              "| 补丁 | 任务 | 状态 | 文件 | 测试 | 执行/失败 | 摘要 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in result["patches"]:
        lines.append("| `%s` | %s | %s | %s | %s | %s/%s | `%s` |" % (
            row["patch_id"], row["task_id"], row["status"],
            ", ".join(row["files"]), row["test"] or "—",
            row["test_ran"] or "—", row["test_failed"] or "—",
            util.short(row["diff_sha256"], 16)))
    lines += ["", "## 冲突与门控", "",
              "- 冲突类型: %s" % (", ".join(result["conflicts"]["kinds"]) or "无"),
              "- 冲突报告: `%s`" % result["delivery_paths"]["conflicts"], ""]
    gates = result["merge_plan"].get("gates") or {}
    lines += ["| 门 | 结果 |", "| --- | --- |"]
    for key, value in gates.items():
        lines.append("| %s | %s |" % (key, "通过" if value else "未通过"))
    lines += ["", "## 发行目录", "",
              "- 目录: `%s`" % result["release"]["dir"],
              "- 快照摘要: `%s`" % result["release"]["digest"],
              "- 集成者: `%s`；写入声明: `%s`" % (
                  result["release"]["integrator"], result["release"]["writer_claim"]),
              "- 门执行器: `%s`" % result["release"]["gate_executor"],
              "",
              "| 文件 | SHA256 |", "| --- | --- |"]
    for row in result["release"]["files"]:
        lines.append("| `%s` | `%s` |" % (row["path"], util.short(row["sha256"], 24)))
    lines += ["", "## 发行前排除检查", "",
              "- 结果: **%s**，目标 %d 个" % (
                  "通过" if result["preflight"]["ok"] else "未通过",
                  result["preflight"]["targets"]),
              "- 报告: `%s`" % result["preflight"]["report"], "",
              "## 证据", "",
              "| 证据 | 路径 | 存在 | 结论 | 数量 |",
              "| --- | --- | --- | --- | --- |"]
    for row in result.get("evidence") or []:
        lines.append("| %s | `%s` | %s | %s | %s |" % (
            row["name"], row["path"], "是" if row["present"] else "否",
            {True: "通过", False: "未通过", None: "—"}.get(row["ok"]),
            row["count"] if row["count"] is not None else "—"))
    lines += ["", "## 冻结与取消", "",
              "- 冻结阶段: %s" % (", ".join(result["frozen_stages"]) or "无"),
              "- 发行写入者: %s" % (result["release_writer"] or "未声明"), "",
              "## 已知限制", ""]
    lines += ["- %s" % item for item in result["known_limitations"]]
    lines += ["", "## 交付路径", ""]
    for key, value in result["delivery_paths"].items():
        lines.append("- %s: `%s`" % (key, value))
    lines.append("")
    return "\n".join(lines)


def render_task_book(result: dict, draft: dict, root, work_root=None) -> str:
    status = result["counts"]["assignments"]
    work_root = Path(work_root).resolve() if work_root else Path(root)
    lines = [
        "# 开发任务书 — AgentHub 自举开发（S09）", "",
        "> 本文件可被一个**新的对话**独立使用，不依赖产生它的聊天上下文。复制本文件即可开工。",
        "",
        "## 1. 背景", "",
        "AgentHub 已有 N02 远程任务桥、N04 四类工程工作流、N04.1 接线、N05 成本控制和",
        "ChatGPT/RDC Local 闭环。此前多个 AI 同时写正式发行目录，出现过候选 ZIP、版本",
        "和浏览器依赖不一致。S09 的目标是让 AgentHub 自己管理并行开发任务和增量交付：",
        "拆分、隔离、登记补丁、查冲突、单一集成、单一写入者、可审计交付。", "",
        "## 2. 本轮要做的事", "",
        "1. 复用 N04 工作流，提供可操作的多 AI 工程开发管理能力（不新建调度器、",
        "   不新增生产任务状态账本、不 push GitHub）。",
        "2. 把一个开发目标拆成多个独立模块任务草稿，含依赖、接口、文件所有权。",
        "3. 为每个开发者分配独立工作区，支持 `copy` 与 `worktree` 两种隔离。",
        "4. 登记候选补丁、校验哈希、干跑合并、跑合成测试。",
        "5. 检测文件冲突、基线冲突、接口不一致，生成唯一集成者的合并计划。",
        "6. 已完成任务不重复派发；只给失败任务生成修复草稿。",
        "7. 支持任务取消、阶段冻结、发行目录单一写入者规则。",
        "8. 生成精简交付简报与完整任务书；发行前做源码/依赖/运行数据/凭据排除检查。", "",
        "## 3. 硬边界（违反即停止）", "",
        "- 不修改或合并真实 S02–S08 工作区；它们可能仍在开发。",
        "- 不修改正式安装目录（`<AGENTHUB_LAB>\\v030_deployment\\R01_frozen_deployment\\release_candidate\\AgentHub_v0.3.0-dev` 为只读参考）。",
        "- 不调用真实在线 Worker（真实模型流程只用假 Worker 验证）。",
        "- 不 push GitHub、不创建 VM、不删除历史数据。",
        "- Local 测试只在合成项目里跑。", "",
        "## 4. 这一轮的实际参数", "",
        "- 目标 ID: `%s`" % result["goal_id"],
        "- 基线: `%s`，摘要 `%s`，%d 个文件" % (
            result["baseline"]["source"], result["baseline"]["digest"],
            result["baseline"]["file_count"]),
        "- 隔离默认: `%s`；测试命令: `%s`" % (
            result["baseline"]["isolation_default"], " ".join(draft["test"]["command"])),
        "- 发行目录: `%s`；集成者: `%s`" % (
            result["release"]["dir"], draft["release"]["integrator"]),
        "- 任务状态分布: %s" % ", ".join("%s=%d" % (key, value)
                                         for key, value in sorted(status.items())), "",
        "## 5. 模块任务表", "",
        "| 任务 | 模块 | 目标 | 负责人 | 拥有文件 | 依赖 | 提供接口 | 依赖接口 | 等级 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for task in draft["tasks"]:
        lines.append("| `%s` | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            task["task_id"], task["module_id"], task["goal"], task["owner"],
            ", ".join("`%s`" % item for item in task["owned_files"]),
            ", ".join(task["depends_on"]) or "—",
            ", ".join("`%s`" % item for item in task["interfaces"]["provides"]) or "—",
            ", ".join("`%s`" % item for item in task["interfaces"]["consumes"]) or "—",
            task["verification_level"]))
    lines += ["", "## 6. 操作流程（每个开发者）", "",
              "```powershell",
              "$py = \"<AGENTHUB_LAB>\\v020_integration\\tree\\.venv\\Scripts\\python.exe\"",
              "Set-Location \"%s\"" % work_root,
              "$proj = \"%s\"" % root,
              "& $py -m agenthub_devops.cli --root $proj split --goal %s"
              % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj prepare --goal %s"
              % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj dev-start --goal %s --task T_M01"
              % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj patch-create --goal %s "
              "--task T_M01 --patch-id P_M01_v1" % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj verify-patch --goal %s "
              "--patch P_M01_v1 --run-tests" % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj check --goal %s"
              % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj merge-plan --goal %s"
              % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj merge-commit --goal %s "
              "--integrator integrator-01" % result["goal_id"],
              "& $py -m agenthub_devops.cli --root $proj preflight --dirs release",
              "& $py -m agenthub_devops.cli --root $proj finalize --goal %s"
              % result["goal_id"],
              "```", "",
              "## 7. 验收清单", "",
              "- 拆分: 每个模块只有一个工作区，所有任务共享同一 `baseline_digest`。",
              "- 隔离: 至少各有一个 `copy` 与 `worktree` 工作区，工作区互不可见。",
              "- 补丁: 每个候选补丁都有 `diff_sha256`、逐文件 before/after 哈希。",
              "- 冲突: 文件重叠、基线漂移、接口重复提供都能被检出并有稳定 kind。",
              "- 合并: 干跑真实应用补丁，逐文件哈希与登记值一致。",
              "- 测试: 合成工程测试全绿；失败补丁被排除并生成修复草稿。",
              "- 单一集成: 只有一份合并计划、一个集成者、一个发行写入者。",
              "- 幂等: 第二次 prepare 返回 `REUSED_WORKSPACE`（工作区已存在时不重建）；已完成任务不再派发。",
              "- 冻结/取消: 冻结期写操作被拒绝；取消任务保留工作区与证据。",
              "- 发行: 发行目录含 `BUILD_INFO.json` 与 `SHA256SUMS`；preflight 通过。", "",
              "## 8. 证据与产物", ""]
    for key, value in result["delivery_paths"].items():
        lines.append("- %s: `%s`" % (key, value))
    lines += ["", "## 9. 已知限制", ""]
    lines += ["- %s" % item for item in result["known_limitations"]]
    lines += ["", "## 10. 交付物清单", "",
              "- `agenthub_devops/`：集成模块（拆分/隔离/补丁/冲突/合并/生命周期/报告/UI）",
              "- `agenthub_devops_ui/`：独立静态 UI（只读快照，无写接口）",
              "- `tools/patch_check.py`：可独立运行的补丁检查工具",
              "- `templates/`：开发目标模板、模块任务模板、任务书模板",
              "- `patches/agenthub_devops.patch`：应用到候选发行树的增量补丁",
              "- `evidence/`：单元测试、演示、补丁自检证据",
              "- `RESULT.json`、`REPORT.md`、`DELIVERY_BRIEF.md`、`TASK_BOOK.md`", ""]
    return "\n".join(lines)
