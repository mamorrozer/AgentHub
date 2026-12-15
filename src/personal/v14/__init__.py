"""AgentHub V1.4 · 智能工作台增量层。

本包只做 V1.3 之上的"产品化"增量，不替换任何既有底座：

  * 任务状态唯一来源仍然是项目 `.agenthub_personal/state.json`（personal.core）。
  * 调度仍然只有 personal/core.dispatch 一处；本包不新建调度器、不缓存任务状态。
  * 执行仍然经过 Host Launch Broker（personal/workers/bridge.py）。
  * 本包新增的是：自然语言入口、计划草稿、执行模式约束、项目记忆、
    会话与恢复、外部工程导入、首页聚合、项目级工具调用。

并行集成契约（TASK40 / TASK41 / TASK42）：

  * planner  → personal.v14.planner   （上游目录由 AGENTHUB_PLANNER_DIR 指定）
  * memory   → personal.v14.memory    （上游目录由 AGENTHUB_MEMORY_DIR 指定）
  * adaptive → personal.v14.adaptive  （上游目录由 AGENTHUB_ADAPTIVE_DIR 指定）

上游成果只要按 `INTEGRATION_CONTRACT_V14.md` 暴露入口函数，就会被自动接管；
未回传时使用本包内的本地确定性实现，并在所有视图里显式标注
`UPSTREAM_PENDING`，不会把"还没回传"写成"已完成"。
"""

from __future__ import annotations

import os
from pathlib import Path

VERSION = "1.4"
SCHEMA_PREFIX = "agenthub.v14"

_APP_ROOT = Path(__file__).resolve().parents[3]
_BUNDLED_UPSTREAM = _APP_ROOT / "src" / "upstream"
# The distribution bundles TASK40/41/42 under its own ``upstream/`` directory.
# There is no lab/developer path fallback: a missing bundle simply means the
# local deterministic implementation is used and marked UPSTREAM_PENDING.
DEFAULT_UPSTREAM_ROOT = (
    os.environ.get("AGENTHUB_UPSTREAM_ROOT", "").strip()
    or str(_BUNDLED_UPSTREAM)
)

__all__ = ["VERSION", "SCHEMA_PREFIX", "DEFAULT_UPSTREAM_ROOT"]
