# AgentHub v0.2.0-preview 验收报告（简短）

状态：本地个人预览候选，尚未公开发布。

- 基线：GitHub `v0.1.0-preview` commit `bba2163`
- 集成树：`<AGENTHUB_LAB>\v020_integration\tree`
- 最终候选：`<AGENTHUB_RELEASE_ROOT>`
- Python：官方 3.12.10；Node.js 22 / Playwright `playwright-core` 1.64.0（Browser 可选）

## 1. 本轮发布前收尾

- 构建规则：`scripts/build_release.py` 排除 `.venv`、`data`、`projects`、`workers`、`panel/state`、`scripts/state`、`workspace/{evidence,runtime,V14词频统计}`、`tools/local_bridge/var`、`tools/l03/{evidence,var}`、Browser profiles/downloads/logs/evidence/uploads，以及 `.agenthub_personal`、SQLite、预算覆盖、审计日志和索引。
- 发行 K07 配置在构建时重置为 `projects: []` / `revision=v0.2.0-preview-clean`，不携带运行期绝对路径。
- 默认在线 Worker 禁用，在线预算为 0，文件读取授权为空。
- 版本统一为 `v0.2.0-preview`；八页控制台移除无效的 Panel 预算“拒绝”按钮，待审批项改为“查看 CLI 命令”；`ready_manual`/`ready_mcp` 明确显示为“已捆绑·待手动/实验性”。
- Browser 依赖：`playwright-core` 1.64.0 随包并保留 `LICENSE`/`NOTICE`；`install-browser.cmd` 一键安装 Chromium。
- M03 四项修复已在最终候选核对：K01 嵌套产物父目录、L01 project-relative inputs、Codex `codex-deep` 别名、K03 `permission_mode/output_format` 注入；相关文件与集成树 SHA-256 一致。

## 2. 最终 ZIP 冒烟

（待最终 ZIP 解压后填写）

## 3. 已知边界

- 在线 Worker 和真实 Windows VM 未验收，保持实验性/默认关闭。
- L02/L03 使用合成 Guest / 合成网页，不是生产浏览器或真实 VM。
- 未追求所有历史测试和 F05 全绿；F05 历史 `BLOCKED` 记录保持不变。
- 项目许可证尚未选定，公开发布前须完成权属审核。
