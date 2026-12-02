# 四种工作方式与路由规则

所有方式共用同一套真实 Controller MCP 工具，不新增调度器，不修改 CST 专线。

| 模式 | `controller_mode` | 规划策略 | 执行默认 | 并行 DAG | 修复上限 | 超时 |
|---|---|---|---|---|---|---|
| `daily_dev` 日常开发 | `balanced` | 有计划直接派发；无计划仅复杂时规划 | 确定性→Local；实现/修复→Codex | ≥2独立模块或高风险时启用 | 2 | 180s |
| `complex_eng` 复杂工程 | `deep` | 架构/高风险用高级 Gemini，普通步骤直派 | Codex 叶子 + Local 验证 + 独立审查 | 启用（`max_parallel=3`） | 2 | 300s |
| `quota_saver` 节约额度 | `fast` | 禁止自动调高阶规划；确定性 0 模型 | Local 优先；单步 Codex | 关闭（单 Worker 直通） | 1 | 120s |
| `timed_contest` 限时比赛 | `fast` | 直接用明确清单或单次快拆；不动 CST 专线 | Local 确定性 + Codex 快改 | 仅浅层2路独立子任务（`depth<=2`） | 1 | 90s |

## 决策树（5 条铁律）

1. **用户已给明确步骤/计划** → 直接 `agenthub_create_task(specs=...)`，0 次规划模型调用。
2. **纯确定性操作**（测试、构建、验证、静态分析、摘要、格式化）→ `agent: "local"`，0 次模型调用。
3. **单模块普通实现/修复** → 1 个 `codex` step，不建多步 DAG。
4. **多模块独立并行 / 深依赖 / 高风险** → 建 1 份 DAG，一次 `agenthub_create_task` + 一次 `agenthub_dispatch_batch(wait=true)`。
5. **同任务续做** → 先查 `agenthub_sessions`，可恢复则 `agenthub_resume`，不新建 Session。
