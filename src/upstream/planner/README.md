# AgentHub 智能项目规划器（V1.4 并行开发）

## 概述

`agenthub_planner` 为 AgentHub 提供“自然语言目标 + 工程目录 → 智能分析 → 可执行 DAG”的端到端规划能力，复用原生 `agy.exe` CLI、现有 8 方法 Worker 契约（`AntigravityCliWorkerAdapter` + `Task27HostBrokerBridge`）、现有模型路由（`personal/routing.py`）和唯一调度器（`personal/core.py`）。

## 目录结构

- `agenthub_planner/`
  - `baseline.py` — 只读桥接 `<dev-root>\lab\agenthub_v1_personal`
  - `schema.py` — 规划 JSON Schema、项目索引 Schema、增量差异 Schema 与安全策略常量
  - `scanner.py` — 工程目录树、README、依赖、构建配置、Python AST / C 符号与 `.agenthub_personal/state.json` 扫描
  - `analyzer.py` — 自然语言需求分析（目标/约束/验收/缺失信息/复杂度）与五套工作流匹配评分
  - `validator.py` — JSON Schema 检查、依赖环检测（返回精确环路径）、路径安全检查、并行产物冲突检测、预算/模型策略检查与自动修正（`repair_plan`）
  - `ai_planner.py` — 原生 `agy.exe` AI Planner（复用 8 方法 Worker 生命周期）+ 工程感知自适应规划回退
  - `incremental.py` — 增量重规划：保留未受影响的 `COMPLETED` 步骤与产物，仅重算受影响及下游步骤
  - `dag_bridge.py` — 将规划转换为 `personal.core.build_steps` 规格并驱动 `personal.core.dispatch`
  - `panel_api.py` — 面板接入 HTTP API（`127.0.0.1` 回环绑定）
  - `cli.py` — 命令行入口（`scan` / `plan` / `replan` / `validate` / `approve` / `execute` / `serve`）
- `tests/` — `unittest` 单元与集成测试
- `scripts/run_scenarios.py` — 三场景端到端验证与真实 DAG 执行脚本

## 快速使用

```powershell
$py = "<dev-root>\lab\agenthub_v1_personal\.venv\Scripts\python.exe"

# 1. 运行测试
& $py -m unittest discover -s <dev-root>_parallel\planner\tests -v

# 2. 生成规划（先审阅模式）
$env:PYTHONPATH = "<dev-root>_parallel\planner"
& $py -m agenthub_planner.cli plan --project <项目目录> --goal "<自然语言目标>" --mode review_first

# 3. 批准并执行
& $py -m agenthub_planner.cli approve --project <项目目录> --execute

# 4. 启动独立面板 API 服务
& $py -m agenthub_planner.cli serve --port 8775
```
