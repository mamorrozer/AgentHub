# -*- coding: utf-8 -*-
"""The copy-paste prompt for a brand-new conversation.

The prompt is self-contained: it never says "see the previous chat".  Context is
bounded on purpose — each input gets a locating excerpt, not the whole file,
and the reader is told to open the original path for acceptance.
"""
from __future__ import annotations

import json

from . import SCHEMA_PROMPT, SCHEMA_RESULT, util

DEFAULT_BUDGET = 7000  # characters, engineering threshold (not tokens)
REQUIRED_MARKERS = (
    "## 1. 你的唯一任务",
    "## 4. 基线",
    "## 7. 文件所有权",
    "## 9. 验收",
    "## 10. 交付格式",
    "## 12. 回报前自检",
    "不要创建第二套调度器",
    "UNKNOWN",
)


def _result_skeleton(pack: dict) -> str:
    skeleton = {
        "schema": SCHEMA_RESULT,
        "task_id": pack["task_id"],
        "pack_digest": pack["pack_digest"],
        "status": "COMPLETED | PARTIAL | BLOCKED | NOT_RUN",
        "executor": {"name": "<客户端/模型>", "session": "<会话标识>",
                     "started_at": "<ISO8601>", "finished_at": "<ISO8601>"},
        "baseline": {"digest": pack["baseline"]["digest"]},
        "inputs": {"digest": pack["input_digest"]},
        "changed_files": [{"path": "<项目相对路径>", "sha256": "<实际哈希>"}],
        "artifacts": [{"path": "<项目相对路径>", "sha256": "<实际哈希>",
                       "bytes": 0}],
        "tests": {"command": "<实际命令>", "exit_code": 0, "ran": 0,
                  "passed": 0, "failed": 0, "log": "<日志相对路径>"},
        "claims": {"summary": "<一句话结论>",
                   "known_limitations": ["<限制>"]},
        "review": {"reviewer": "<独立审查者>", "independent": True,
                   "verdict": "ALLOW | BLOCK",
                   "target_digest": "<delivery digest>",
                   "findings": []},
        "delivery": {"root": "<结果落盘根目录>", "notes": ""},
    }
    return json.dumps(skeleton, ensure_ascii=False, indent=2)


def render(pack: dict, budget: int = DEFAULT_BUDGET) -> dict:
    excerpts = [dict(item) for item in pack["inputs"]]
    limit = budget
    text = _render(pack, excerpts)
    # shrink excerpts before dropping any required section
    while len(text) > limit and any(len(e["excerpt"]) > 120 for e in excerpts):
        for item in excerpts:
            if len(item["excerpt"]) > 120:
                item["excerpt"] = item["excerpt"][:max(120, len(item["excerpt"]) // 2)]
        text = _render(pack, excerpts)
    if len(text) > limit:
        for item in excerpts:
            item["excerpt"] = ""
        text = _render(pack, excerpts)
    out = {
        "schema": SCHEMA_PROMPT,
        "task_id": pack["task_id"],
        "pack_digest": pack["pack_digest"],
        "text": text,
        "chars": len(text),
        "tokens": "UNKNOWN",
        "token_note": "只有字符数；没有 tokenizer 回执，不估算模型计费。",
        "budget_chars": limit,
        "within_budget": len(text) <= limit,
        "excerpts": [{"path": e["path"], "chars": len(e["excerpt"]),
                      "truncated": e["excerpt_truncated"]} for e in excerpts],
        "prompt_digest": util.sha256_text(text),
        "created_at": util.now_iso(),
    }
    return out


def _render(pack: dict, excerpts: list[dict]) -> str:
    base = pack["baseline"]
    owned = pack["ownership"]["owned"]
    ro = pack["ownership"]["read_only"]
    level = pack["verification"]["level"]
    deps = pack["dependencies"]
    lines = []
    add = lines.append

    add("# 独立开发任务 · %s" % pack["title"])
    add("")
    add("> 这是一份**自包含**任务包。你不需要旧对话、历史摘要或别人的记忆；")
    add("> 只按本文件的路径打开原文，按验收条件交付。")
    add("")
    add("## 1. 你的唯一任务")
    add("")
    add("- 任务 ID：`%s`（来源 `%s`，批次 `%s`）"
        % (pack["task_id"], pack["identity"].get("source_task_id") or "-",
           pack["batch_id"]))
    add("- 模板：`%s` · 风险：`%s` · 验证等级：`%s`"
        % (pack["template"], pack["risk"], level))
    add("- 目标：%s" % pack["goal"])
    add("- 你是**执行者**，不是集成者。完成后只回传证据，不合并、不发布、不批准。")
    add("")
    add("## 2. 硬边界（违反即判 BLOCKED）")
    add("")
    add("- 只写第 7 节列出的 owned 路径；其余文件一律只读。")
    add("- 不修改 `release/` 正式树、不修改他人工作区、不删除他人文件。")
    add("- 不要创建第二套调度器、任务状态权威、审批账本或项目注册表。")
    add("- 不调用真实模型账号、不上传数据、不读取凭据/`.env`/Cookie。")
    add("- 不把自测通过当成验收通过；验收由独立复核完成。")
    add("")
    add("## 3. 输入与现状（只读）")
    add("")
    add("| 根 | 路径 | 角色 | sha256（前 16） |")
    add("| --- | --- | --- | --- |")
    for item in pack["inputs"]:
        add("| %s | `%s` | %s | `%s` |" % (item["root"], item["path"],
                                          item["role"], item["sha256"][:16]))
    add("")
    add("输入摘要（全部输入按 (root:path, sha256) 规范化哈希）：`%s`。"
        % pack["input_digest"])
    add("")
    add("下面的节选只用于**定位**，不是原文，也不构成验收依据；需要细节时按路径打开：")
    add("")
    for item in excerpts:
        add("### `%s`（共 %d 行）" % (item["path"], item.get("total_lines", 0)))
        add("")
        if item["excerpt"]:
            add("```text")
            add(item["excerpt"].replace("```", "'''"))
            add("```")
            if item.get("excerpt_truncated"):
                add("")
                add("（节选在前 %d 行/%d 字符处截断）"
                    % (item.get("excerpt_lines", 0), len(item["excerpt"])))
        else:
            add("（按预算省略正文；请直接打开原文）")
        add("")

    add("## 4. 基线")
    add("")
    add("- 基线根：`%s`（%s）" % (base["root"], base["root_kind"]))
    add("- 基线路径：%s" % ", ".join("`%s`" % p for p in base["paths"]))
    add("- 基线摘要：`%s`" % base["digest"])
    add("- 文件数：%d；字节数：%d" % (base["file_count"], base["bytes"]))
    add("")
    add("开工前先重算基线并比对；不一致就停在 `BLOCKED`，不要“边做边猜”。")
    add("")
    add("## 5. 你要交付什么（内容层面）")
    add("")
    for idx, item in enumerate(pack["acceptance"], 1):
        add("%d. %s" % (idx, item))
    add("")
    add("## 6. 依赖状态（仅供你判断，不是批准）")
    add("")
    if deps["local"]:
        add("- 本地依赖：%s" % ", ".join("`%s`" % d for d in deps["local"]))
    else:
        add("- 本地依赖：无")
    for row in deps["snapshot"]:
        if row["kind"] == "external":
            add("- 外部依赖 `%s`：`%s`%s"
                % (row["ref"], row["state"],
                   " — " + row["note"] if row.get("note") else ""))
    add("")
    add("## 7. 文件所有权")
    add("")
    add("**可写（只有这些）**")
    add("")
    for pattern in owned:
        add("- `%s`" % pattern)
    add("")
    add("**只读基线（可以读，不能写）**")
    add("")
    for pattern in ro:
        add("- `%s`" % pattern)
    add("")
    add("**禁止**")
    add("")
    for pattern in pack["ownership"]["forbidden"]:
        add("- `%s`" % pattern)
    add("")
    add("新增文件也必须落在 owned 路径内；不要用“临时文件”绕过所有权。")
    add("")
    add("## 8. 约束")
    add("")
    for item in pack["constraints"]:
        add("- %s" % item)
    add("")
    add("## 9. 验收")
    add("")
    add("必须给出可复跑的本地命令与真实退出码；不能只写“已通过”。")
    add("")
    add("| 验收项 | 证据要求 |")
    add("| --- | --- |")
    for item in pack["acceptance"]:
        add("| %s | 命令 + 退出码 + 日志路径 + sha256 |" % item)
    add("")
    add("## 10. 交付格式")
    add("")
    add("**必须交付的文件**")
    add("")
    for item in pack["delivery"]:
        add("- `%s`" % item)
    add("")
    add("在结果根目录写 `RESULT.json`、`REPORT.md` 和证据文件。`RESULT.json` 最小结构：")
    add("")
    add("```json")
    add(_result_skeleton(pack))
    add("```")
    add("")
    add("- `status` 只用 `COMPLETED / PARTIAL / BLOCKED / NOT_RUN`。")
    add("- `artifacts` 的 sha256 必须写**实际重算值**；工具会重算，不信任声明。")
    add("- `review` 只能由**未参与实现**的审查者填写；`target_digest` 绑定交付摘要。")
    add("- 如需交补丁，放 `artifacts` 并在 `REPORT.md` 写基线摘要。")
    add("")
    add("## 11. 回传方式（给操作者）")
    add("")
    add("1. 只复制 `RESULT.json` 全文 + `REPORT.md` 摘要 + 产物清单（路径、sha256、字节数）。")
    add("2. 不要粘贴整段对话、整份日志或完整源码。")
    add("3. 回到 AgentHub 执行：`aa04 import --file <RESULT.json>`。")
    add("")
    add("## 12. 回报前自检")
    add("")
    add("- [ ] 基线摘要与第 4 节一致；输入摘要与第 3 节一致。")
    add("- [ ] 所有改动都在 owned 路径内，未写 release/ 或凭据。")
    add("- [ ] `artifacts` 每项都有真实 sha256，文件确实存在。")
    add("- [ ] 测试命令可复跑，退出码与日志一致。")
    add("- [ ] 已写 `known_limitations`；没有把推测写成事实。")
    add("- [ ] 没有声称“已合并/已发布/已批准”。")
    add("")
    add("## 13. 失败与不确定")
    add("")
    add("- 无法开始：`status=BLOCKED`，写清缺哪个输入/基线/权限。")
    add("- 做了一半：`status=PARTIAL`，列已完成项与未完成项。")
    add("- 结果不确定：保留证据并标 `PARTIAL`，不要重放或猜测。")
    add("- 任何情况下都不要伪造哈希、日志或审查结论。")
    add("")
    add("---")
    add("本任务包字符数预算 %d；Token 未观测 = **UNKNOWN**。包摘要 `%s`。"
        % (DEFAULT_BUDGET, pack["pack_digest"][:16]))
    add("")
    return "\n".join(lines)


def verify(prompt: dict) -> dict:
    text = prompt["text"]
    checks = [{"id": "marker:%s" % marker, "ok": marker in text}
              for marker in REQUIRED_MARKERS]
    checks.append({"id": "budget", "ok": prompt["within_budget"],
                   "detail": "%d/%d chars" % (prompt["chars"], prompt["budget_chars"])})
    return {"schema": "aa04.prompt-check/1", "task_id": prompt["task_id"],
            "checks": checks, "ok": all(c["ok"] for c in checks),
            "failed": [c["id"] for c in checks if not c["ok"]],
            "chars": prompt["chars"], "tokens": prompt["tokens"]}
