# AgentHub v0.3.0-dev 能力矩阵

> 下表包含 J05 历史证据与本轮最小验收；历史 F05 `BLOCKED` 未改写。完整业务回归未在清理后全部重跑。

| 能力 | 状态 | 默认行为 | 最终证据 / 边界 |
|---|---|---|---|
| Panel、项目管理 | Preview 主流程通过 | 本机 `127.0.0.1` | 从 ZIP 安装目录真实 Edge 操作：新建项目、导航、项目选择通过。 |
| Local 确定性任务 | 可用 | 离线、无模型请求 | ZIP 中通过 stdio MCP 创建 `requirements` 任务，dispatch 1/1、产物 verified；Panel UI 同一路径通过。Local 不提供任意模型式代码生成。 |
| Controller MCP / CLI | 可用 | stdio/本机 | 工具列表以 `personal/controller/TOOL_MATRIX.json` 为准；`serverInfo.version=1.4.2`（Controller 兼容版本），MCP `2025-06-18`；产品版本经 `productVersion` 显示为 `0.3.0-dev`。 |
| 产物完整性 | 核心回归通过 | staging 后校验提交 | Local、通用 Worker、Antigravity 故障测试包含缺文件、哈希错误、冲突、部分提交、回滚和 quarantine；未模拟 OS 级断电/磁盘损坏。 |
| Python 支持 | 已验证系列 | CPython 3.12/3.13 | 安装策略只接受这两个官方系列；最终 ZIP 在 3.12.10 中文空格目录真实安装。 |
| Token-Saver | 实验性 | Codex handoff 默认关闭 | 79 项回归通过；在线 Worker 默认关闭、预算 0，需真实项目授权与有效审批。 |
| 在线 Codex / Antigravity | 实验性，默认禁用 | `allow_codex_worker=false`，在线预算 0 | 没有最新版真实 Worker 验收；J01 的历史 Leader 证据不等同于 Worker 通过。 |
| `vendor/task27_src` 外部 Worker | 禁用 | 源码不进入候选 | 权属未确认而排除；相关依赖能力不宣称可用。 |
| 个人候选 | 按最小标准可用 | 本地可安装/运行 | 复用独立安装和 Local 证据；F05 14 类仍 BLOCKED，不视为通过。 |
| 公开发行 | 未就绪 | 不公开分发 | 许可与第三方权属未确认；不 push、不建 Release。 |
