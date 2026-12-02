# Leader 简短示例提示词（即拿即用）

> 约定：用户只给简短目标；Leader 自动按 `leader/SKILL.md` 与 `workflows/modes.json` 选用最少工具与最少上下文完成。

## 1. 日常开发（`daily_dev`）

- **单模块简单修复（单 Worker 直通，不建复杂 DAG）**：
  > 用 `daily_dev` 模式修一下 `<project>` 里的 `<bug简述>`：Codex 改代码，Local 跑现有单测验收，只汇报结果和校验产物。
- **小功能开发（实现 + 验收）**：
  > 作为 Leader 接管 `<project>`，目标：`<一句话功能>`。按 `daily_dev` 执行：Codex 实现，Local 跑测试，只返回简短状态和产物引用。

## 2. 复杂工程（`complex_eng`）

- **多模块并行 / 高风险改造（启用并行 DAG）**：
  > 用 `complex_eng` 模式推进 `<project>`：目标 `<多模块改造目标>`。先确认能力与记忆，必要时由你一次性规划完整 DAG，普通模块并发交给 Codex，测试/构建交给 Local，关键接口与安全边界再复核。

## 3. 节约额度（`quota_saver`）

- **纯确定性任务（0 模型调用）**：
  > 用 `quota_saver` 模式在 `<project>` 只用 Local 运行全量测试与静态盘点，不调用任何在线模型，返回通过数量与产物 SHA-256。
- **用户已给明确计划（0 规划调用）**：
  > 按 `quota_saver` 直接执行下面步骤，不再重新规划：
  > 1) `STEP-01`（`codex`）：修改 `src/a.py`；产物 `src/a.py`
  > 2) `STEP-02`（`local`，依赖 `STEP-01`）：运行 `python -m unittest -v`；产物 `results/test.json`

## 4. 限时比赛（`timed_contest`，通用 Leader 策略，不改 CST 专线）

- **限时抢分（确定性优先 + 浅层快跑 + 不新建无意义会话）**：
  > 按 `timed_contest` 通用策略接手 `<project>`：目标 `<一句话任务>`。先查 `agenthub_sessions` 复用已有会话；确定性步骤直走 Local，单处代码修改用单步 Codex 并设短超时；只取 `brief` 状态与摘要，不修改任何专线配置。

## 5. 断点续做 / 不确定状态对账

- **继续未完成任务**：
  > 定位 `<project>`，先查 `agenthub_sessions` 与 `agenthub_get_status(brief=true)`。若可安全恢复则直接 `agenthub_resume`；若存在 `UNCERTAIN`，只读取该步 `summary` 证据与产物哈希并等我确认后再 `agenthub_reconcile`。
