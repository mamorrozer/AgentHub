# AgentHub v0.4.0-preview · PREVIEW 最终发行集成

这是 AgentHub v0.4.0-preview 的唯一最终发行候选 **PREVIEW-R1**（build `v040-20261204-PREVIEW-R1`）。产品基线是 v0.4.0-preview PREVIEW 展开树，包含 X04 文件防护、统一数据根身份解析与离线默认配置。

## 1. 环境

- Windows 10/11，官方 CPython **3.12**（本候选在 3.12.10 上验收）。
- 无需管理员权限。程序根只读；运行期写入只发生在数据根与程序根内的 `.venv`。

## 2. 安装

```powershell
$ROOT = '<AGENTHUB_ROOT>\AgentHub_v0.4.0-preview'
Set-Location $ROOT
.\install.cmd
```

`install.cmd` 重建干净 `.venv`，用包内 `wheels\` 离线安装 `requirements.lock`（`cryptography` / `cffi` / `pycparser`）。只有包内 wheel 与本机平台不匹配时才需要联网补装。

## 3. 指定数据根（必须显式）

v0.4.0 是 **fail-closed**：没有 `config/data_root.json` 且没有 `AGENTHUB_DATA_DIR` 时，`start.cmd` / `agenthub.cmd` / `agenthub-admin.cmd` 一律拒绝启动（`[REFUSED]`，exit 5），不会回退到任何历史目录、作者目录或 `%LOCALAPPDATA%`。

```powershell
.\wizard.cmd --client local --mode offline --data-root '<DATA_ROOT>\v0.4.0-preview'
```

向导把选择写进 `config\data_root.json`（含产品、版本、build_id），并在数据根建立 `config/n02.json` 等运行配置。`install.cmd` 结束时会提示一个建议路径，那只是提示，不会被自动采用。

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

设置页显示真实 build ID（本候选 `v040-20261204-PREVIEW-R1`）、程序根与当前数据根。MCP、CLI、Panel 读同一个 `project_id`：S03 导入时把 S03 的 id 直接写进身份注册表，不再二次生成。

## 7. 本地真实路径（无网页旁路）

- 导入/切换工程：项目页 → S03 `import_preview` / `import_apply`；身份注册表采用同一个 `project_id`。
- 任务与审批：任务页只回读与起草；网页端 `POST /api/v040/*` 一律 410，审批必须在本地任务面完成。
- 本地执行：审批后的任务由 N02 本地执行器运行，产物写回数据根，任务页回读 `RESULT.md` 与 artifacts。
- 在线 Worker、真实 VM、GitHub push 在本候选全部关闭；预算为 0。

## 8. 已知边界

- 项目许可证未由所有者确定，本候选不附 LICENSE，也不宣称可公开发行。
- 包内保留 5 份内部任务报告（`REPORT_v0.2.0-preview.md` 等）；公开发行前需所有者决定是否移除。
- S08 桌面为 `SIMULATED_GUEST` 合成访客；S09 开发页是只读快照，不是实时调度。

## 9. 校验

```powershell
Get-FileHash .\AgentHub_v0.4.0-preview.zip -Algorithm SHA256
```

以交付目录的 `SHA256SUMS`、`CANDIDATE.json`、`FROZEN.json` 为准。
