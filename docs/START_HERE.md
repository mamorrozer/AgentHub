# AgentHub v0.6.1-preview · 预览候选（MIT）

基于 v0.4.x–v0.6.0 集成演进，当前版本采用 MIT 协议，提供 9 工具 MCP 矩阵、成本感知自动路由、worktree 并行派单，以及只读的 `agy_quota` 余量采集。

额度姿态目前只是**建议**：Gemini 池剩余低于 30% / 20% 时，输出里只多出 `quota_mode` = `THIN_HUB` / `RECOVERY` 与 `thin_hub_recommended=true`，不会自动降级模型、裁剪上下文或暂停派单。真正阻断的只有 `ADVISOR_QUOTA_CIRCUIT_OPEN`（`antigravity-cli` 通道、Claude 池 < 30%，需 `force_override` 才放行）和 `REWORK_CIRCUIT_BREAKER`（异步工作流返工达 3 轮后交回人工）。

包的身份以 `VERSION.json` 的 `version` / `channel` / `build_id` 为准；`MANIFEST.json` 记录同样的身份与文件清单，不另设第二处事实来源。历史版本条目见 `CHANGELOG.md`，本候选不改写，也不宣称已正式发布或通过生产级认证。

## 1. 环境

- Windows 10/11，官方 CPython **3.12**（本候选在 3.12.10 上验收）。
- 无需管理员权限。程序根只读；运行期写入只发生在数据根与程序根内的 `.venv`。

## 2. 安装

```powershell
$ROOT = '<AGENTHUB_ROOT>\AgentHub_v0.6.1-preview-candidate'
Set-Location $ROOT
.\install.cmd
```

`install.cmd` 重建干净 `.venv`，用包内 `wheels\` 离线安装 `requirements.lock`（`cryptography` / `cffi` / `pycparser`）。只有包内 wheel 与本机平台不匹配时才需要联网补装。

## 3. 指定数据根（必须显式）

数据根选择是 **fail-closed**（自 v0.4.0 沿用）：没有 `config/data_root.json` 且没有 `AGENTHUB_DATA_DIR` 时，`start.cmd` / `agenthub.cmd` / `agenthub-admin.cmd` 一律拒绝启动（`[REFUSED]`，exit 5），不会回退到任何历史目录、作者目录或 `%LOCALAPPDATA%`。

```powershell
.\wizard.cmd --client local --mode offline --data-root '<DATA_ROOT>\v0.6.1-preview'
```

向导把选择写进 `config\data_root.json`（含产品、版本、build_id），并在数据根建立 `config/n02.json` 等运行配置。`install.cmd` 结束时会提示一个建议路径，那只是提示，不会被自动采用。

根目录 `wizard.cmd` 的公开参数：`--yes`（非交互接受终端上显示的值）、`--port <端口>`（记录控制台端口给 `start.cmd`）、`--dry-run`（只显示将要写入的内容，不写任何文件）、`--allow-data-root-change`（换到新的空数据根，旧数据不迁移）、`--force`（`config.json` 已存在且确需重写时）。`scripts\wizard.cmd` 是内部兼容入口（`agenthub_install.cli`，参数为 `--force-data-root` / `--keep-data-root`），两套参数不要混用；对外步骤一律用根目录命令。

数据根必须与程序根分开；数据根缺失、版本身份冲突、路径不一致时，所有入口都拒绝而不是猜测。

## 4. 启动

```powershell
.\start.cmd            # 默认 8765；可用 AGENTHUB_PANEL_PORT 改端口
.\stop.cmd             # 只停本实例（pid + 创建时间 + 命令行 + 数据根 + 实例令牌全部吻合）
```

打开 <http://127.0.0.1:8765/>。八个一级导航与实际后端一一对应：

1. 首页 · `/api/v040/model`
2. 项目 · S03 `/api/l05/projects*` + 身份解析
3. 任务 · S02 `/api/l05/tasks*`（只读回读 + 草稿）
4. AI 管理 · S04 路由与 N05 成本
5. 工作空间 · S05 浏览器 / S08 桌面
6. 软件测试 · S07
7. 开发协作 · S09 只读快照
8. 设置 · 身份 / 诊断 / 界面 / 安全

## 5. 浏览器能力（可选）

```powershell
.\install-browser.cmd
```

`playwright-core` 1.64.0 已按清单随包（`tools/browser/node_modules`，见 `NODE_MODULES_MANIFEST.json` / `NODE_MODULES_SHA256.txt`），不需要 `npm install`；不要混入第二份 vendor 副本。未安装 Chromium 时工作空间页明确显示不可用与安装方法，不伪造在线。

## 6. 事实核对

```powershell
.\agenthub-admin.cmd status
.\agenthub-admin.cmd runtime-doctor
.\agenthub.cmd where
```

设置页显示真实 build ID（以 `VERSION.json` 为准）、程序根与当前数据根。MCP、CLI、Panel 读同一个 `project_id`：S03 导入时把 S03 的 id 直接写进身份注册表，不再二次生成。

MCP 客户端接入根目录 `agenthub-mcp.cmd`（Worker MCP）后有 9 个 `ah_*` 工具：`ah_status`、`ah_authorize_check`、`ah_run_local_check`、`ah_review_git_diff`、`ah_read_review_report`、`ah_dispatch_task`、`ah_parallel_dispatch`、`ah_workflow_run`、`ah_task_status`。它不是 `src/personal/controller/mcp_server.py`（Controller MCP，`agenthub_*` 项目/任务/状态工具，接入见 `docs/MCP_GUIDE.md`）。各自作用与模型调用次数见同目录 `README.md` 的「MCP 工具（9 个）」一节。

## 7. 本地真实路径（无网页旁路）

- 导入/切换工程：项目页 → S03 `import_preview` / `import_apply`；身份注册表采用同一个 `project_id`。
- 任务与审批：任务页只回读与起草；网页端 `POST /api/v040/*` 一律 410，审批必须在本地任务面完成。
- 本地执行：审批后的任务由 N02 本地执行器运行，产物写回数据根，任务页回读 `RESULT.md` 与 artifacts。
- 在线 Worker、真实 VM、GitHub push 在本候选全部关闭；预算为 0。Local 使用当前 Windows 用户权限，不提供 OS 沙箱；Worker 与 Advisor 的真实模型执行未验收。

## 8. 已知边界

- 项目采用 **MIT 许可证**，`LICENSE` 随仓库提供；第三方组件的许可与归属见 `THIRD_PARTY_NOTICES.md`。本候选是预览版，不宣称已正式发布或通过生产级认证。
- 内部验收与交付报告（如 `docs/PRODUCTION_HOST_LIFECYCLE_TEST_REPORT.md`、`docs/host_lifecycle_evidence/RESULT.json`）**不随包**：它们留在源码树作为历史证据，构建时由 `scripts/release_guard.py` 的拒绝清单排除。包内也不含编辑器备份、编译产物与作者机客户端发现快照。
- S08 桌面为 `SIMULATED_GUEST` 合成访客；S09 开发页是只读快照，不是实时调度。

## 9. 校验

```powershell
Get-FileHash .\AgentHub_v0.6.1-preview-candidate.zip -Algorithm SHA256
```

将结果与同名 `.sha256` 文件中的摘要逐字比对；发行身份（`version` / `channel` / `build_id`）以包内 `VERSION.json` 为准。
