# -*- coding: utf-8 -*-
"""AE03 手工协作台（agenthub_collab_ui）。

这是 v0.4.2 里“多个 AI 对话协作”的界面适配层，不是第二套系统：

* 任务声明仍然写在 AA04/AC05 的批次清单（``manifest.json``）里；
* 执行回执仍然写在 AA04 的 ``batches/<批次>/receipts.jsonl`` 里；
* 所有权、依赖、基线漂移检查直接调用 AC05 的 ``aa04_manual_collab``，
  这里一行检测逻辑都不重写；
* 本模块只增加“人怎么用”的那一层：六态映射、三层证据分栏、人工标注
  （复审/关闭）和一份给新对话复制的提示词。

它不做的事（与 AC05 的边界一致，且更严格）：

* 不创建第二套任务账本、审批系统、项目注册表；
* 不自动派发、不自动合并、不调用任何外部模型、不打开外部聊天窗口；
* 不把提示词字符数说成 Token 节省——Token 一律 ``UNKNOWN``；
* 导入回执不等于产品验收。
"""
from __future__ import annotations

import sys

# Reused modules live in the release tree; never leave .pyc behind there.
sys.dont_write_bytecode = True

__version__ = "0.1.0-ae03"
__tool_id__ = "AE03-COLLAB-UI"

SCHEMA = "agenthub.collab_ui/1"
SCHEMA_BOARD = "agenthub.collab_ui.board/1"
SCHEMA_TASK = "agenthub.collab_ui.task/1"
SCHEMA_CHECK = "agenthub.collab_ui.check/1"
SCHEMA_NEXT = "agenthub.collab_ui.next/1"
SCHEMA_EVIDENCE = "agenthub.collab_ui.evidence/1"

# 六个用户可见状态。顺序就是界面顺序。
STATE_ORDER = ("not_started", "in_progress", "waiting_dependency",
               "returned", "pending_acceptance", "closed")

STATE_LABEL = {
    "not_started": "未开始",
    "in_progress": "进行中",
    "waiting_dependency": "等待依赖",
    "returned": "已回传",
    "pending_acceptance": "待验收",
    "closed": "已关闭",
}

STATE_HINT = {
    "not_started": "还没有发出去：可以复制提示词交给一个新的 AI 对话。",
    "in_progress": "已经发出或回来过一版但还没通过检查；需要继续跟进。",
    "waiting_dependency": "前置任务还没成功回传，现在发出去会返工。",
    "returned": "结果已导入并通过检查，但只有执行者自述和本机重算的证据。",
    "pending_acceptance": "已导入结果，并挂上了一份独立复审；等人决定是否接受。",
    "closed": "已被人工关闭（附原因）；关闭只是本地标注，不是审批记录。",
}

MODE_LABEL = {"dispatch": "手工派发", "backfill": "历史回填"}

FACT_LABEL = {
    "EXECUTOR_CLAIM": "执行者自述",
    "RAW_EVIDENCE": "本机重算的原始证据",
    "INDEPENDENT_REVIEW": "独立复审",
}

__all__ = ["__version__", "__tool_id__", "SCHEMA", "SCHEMA_BOARD", "SCHEMA_TASK",
           "SCHEMA_CHECK", "SCHEMA_NEXT", "SCHEMA_EVIDENCE", "STATE_ORDER",
           "STATE_LABEL", "STATE_HINT", "MODE_LABEL", "FACT_LABEL"]
