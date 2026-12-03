# AgentHub v0.2.0-preview 验收报告（简短）

状态：本地个人预览候选，尚未公开发布；本任务未 push GitHub。

- 基线：GitHub `v0.1.0-preview` commit `bba2163`
- 集成树：`D:\AgentHub\lab\v020_integration\tree`
- 最终候选：`D:\AgentHub\release\AgentHub_v0.2.0-preview`
- Python：官方 CPython 3.12.10
- Node.js：22；Playwright `playwright-core` 1.64.0；Chromium `chromium-1248`

## 1. 发布前收尾

- 构建规则：`scripts/build_release.py` 排除 `.venv`、`data`、`projects`、`workers`、`panel/state`、`scripts/state`、`workspace/{evidence,runtime,V14词频统计}`、`tools/local_bridge/var`、`tools/l03/{evidence,var}`、Browser profiles/downloads/logs/evidence/uploads，以及 `.agenthub_personal`、SQLite、预算覆盖、审计日志和索引。
- 发行 K07 配置在构建时重置为 `projects: []` / `revision=v0.2.0-preview-clean`，不携带运行期绝对路径。
- 默认在线 Worker 禁用；在线预算为 0；首次启动只生成合成示例，不自动授予 K07 文件读取。
- 版本统一为 `v0.2.0-preview`；中英文 README、CHANGELOG、START_HERE、Known Limitations、Release Notes 同步。
- 八页控制台移除无效的 Panel 预算“拒绝”按钮；待审批项只提供“查看 CLI 命令”；`ready_manual` / `ready_mcp` 显示为“已捆绑·待手动 / 已捆绑·实验性”。
- Browser 依赖：`playwright-core` 1.64.0 随包，保留 `LICENSE` / `NOTICE` 到 `licenses/`；`install-browser.cmd` 一键安装 Chromium。
- `tools/browser/demo` 固定使用允许列表内的 8877 端口，修复动态端口被 DNS/回环防护拒绝的问题。

### M03 四项修复核对

以下文件与集成树 SHA-256 一致，四项修复均已进入最终候选：

1. `k01/delivery.py`：发布嵌套产物前创建父目录。
2. `l01/bridge.py`：project-relative `inputs` 解析为项目绝对路径。
3. `l01/acceptance_verify.py`：Codex `codex-deep` 经 registry canonical 归一。
4. `l01/adapters.py`：K03 `permission_mode` / `output_format` 注入 task。
5. `config/quota_policy.json`：补充 M03 实际模型目录（配置修正）。

## 2. 从最终 ZIP 的冒烟

以下在最终 ZIP 解压目录执行，未新增真实模型请求、未创建 VM：

- `install.cmd` 退出 0；`.venv` 为官方 CPython 3.12.10。
- `start.cmd` 启动 `127.0.0.1:8768`（隔离冒烟端口），健康检查 200，版本 `0.2.0-preview`。
- 八页 API `home/ai/tasks/workspace/cost/files/history/settings` 全部返回 `ok=true`。
- Local：通过 L05 HTTP action 创建三步 Local DAG，`STEP-01..03` 全部 `COMPLETED` / `reason_code=OK`。
- Controller MCP：`mcp_ping.cmd` PASS；`serverInfo.version=1.4.2`，协议 `2025-06-18`，18 个工具，`agenthub_list_projects` 成功。
- Browser MCP：`tools/browser/demo/run_demo.mjs` 14/14 步通过；打开合成站点、DOM/AX、表单、下载/上传、标签页、暂停/恢复、证据清单。
- 审批关闭：`POST /api/l05/settings/grant`、`/api/l05/budget/approve`、`/api/l05/budget/reject` 均返回 `410`。
- 默认值：在线预算 0、在线 Worker `enabled=false`；首次启动后 K07 `projects` 仍为空。
- `install-browser.cmd` 退出 0；Chromium 路径为当前用户 Playwright 缓存。

## 3. 可移植性与包内容

- 构建 staging 的 portability scan：runtime findings = 0；剩余命中仅为历史文档/合成 fixture。
- ZIP 不包含 `.venv`、运行数据、SQLite、预算覆盖、审计日志、索引或证据。
- `MANIFEST.json` 记录文件清单、大小、SHA-256、Python/Node/Playwright 版本和排除规则。
- `SHA256SUMS` 覆盖包内文件；`AgentHub_v0.2.0-preview.zip.sha256` 覆盖 ZIP 整体。

## 4. 已知边界

- 在线 Worker 与真实 Windows VM 未验收，保持实验性或默认关闭。
- L02/L03 使用合成 Guest / 合成网页，不是生产浏览器或真实 VM。
- F05 历史 `BLOCKED` 记录保持不变；未追求所有历史测试和 F05 全绿。
- `doctor.cmd` 的 `cryptography` 等可选包缺失只影响引擎签名；八页与 Local 不依赖。
- 项目许可证尚未选定；公开发布前须完成权属审核。
