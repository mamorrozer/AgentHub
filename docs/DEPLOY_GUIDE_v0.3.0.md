# AgentHub v0.3.0-dev 部署指南

本指南对应交付物：`AgentHub_v0.3.0-dev.zip`、`SHA256SUMS`、`VERSION.json`、`RESULT.json`。所有结论来自本机实测，命令均可直接粘贴到 PowerShell。

---

## 1. 交付物与校验

| 文件 | 用途 |
| --- | --- |
| `AgentHub_v0.3.0-dev.zip` | 完整程序根，解压即用 |
| `SHA256SUMS` | 包内每个文件的 SHA-256（相对路径） |
| `VERSION.json` | 唯一产品版本事实源：版本、构建号、组件摘要、源码摘要 |
| `RESULT.json` | 本轮部署验收结果（检查项、证据路径、时间） |

解压后先校验：

```powershell
$ROOT = '<AGENTHUB_ROOT>'
Set-Location $ROOT
Get-FileHash .\AgentHub_v0.3.0-dev.zip -Algorithm SHA256   # 与随包 .sha256 比对
```

包内校验（可选，逐文件）：

```powershell
$bad = 0
Get-Content .\SHA256SUMS | ForEach-Object {
  if ($_ -match '^([0-9a-f]{64})  (.+)$') {
    $h = (Get-FileHash -LiteralPath (Join-Path $ROOT $matches[2]) -Algorithm SHA256).Hash.ToLower()
    if ($h -ne $matches[1]) { $bad++; Write-Host "MISMATCH $($matches[2])" }
  }
}
"mismatch=$bad"
```

---

## 2. 目录模型

```
<程序根>  <AGENTHUB_ROOT>     只读：代码、UI、模板、随包播放器
<数据根>  <DATA_ROOT>      唯一可写：项目、任务、工作流、日志、证据（必须显式指定）
```

- 数据根由 `AGENTHUB_DATA_DIR`（绝对路径）或 `config/data_root.json` 唯一声明；未声明时拒绝启动，不默认到历史安装目录。
- 程序根不写入 `data/`、`projects/`、`*.db`、日志或证据。升级＝替换程序根；备份＝备份数据根。
- `VERSION.json` 的 `data_root_policy` 与本条一致：`external-by-default`。

---

## 3. 安装

```powershell
Set-Location $ROOT
.\install.cmd            # 建 .venv + 记录溯源 + 离线体检
.\install-browser.cmd    # 可选：Node.js 22 + 随包 playwright-core 1.64.0
```

安装判定要点：

- 必须使用官方 CPython 3.12（`install.cmd` 会 `raise SystemExit` 拦下 3.13/3.8）。
- 默认离线安装依赖：`install.cmd` 用包内 `wheels\` 执行 `pip install --no-index` 装 `requirements.lock`（`cryptography`/`cffi`/`pycparser`），这三者是引擎签名与本地任务执行的必需依赖，不是可选项。
- `--with-deps` 只用于包内 wheels 与目标平台不匹配时改走包索引。
- 不写注册表、不改 PATH、不改 npm 全局配置。

---

## 4. 启动与验收顺序（冒烟）

```powershell
.\start.cmd
Start-Sleep 2
.\agenthub-admin.cmd status
.\agenthub-admin.cmd runtime-doctor
.\.venv\Scripts\python.exe -B -X utf8 .\scripts\v030_smoke.py --base http://127.0.0.1:8765
```

`v030_smoke.py` 覆盖：八页视图、`v030_runtime/clients/tasks/workflows/cost` 只读接口、bootstrap 状态令牌。它**不产生任何模型请求**。

---

## 5. 验收矩阵（本轮实测）

| 面 | 验证方式 | 结果 |
| --- | --- | --- |
| 启动 | `start.cmd` → L05 监听、`/start.html` 200、`/` 200 | PASS |
| 任务桥（N02） | 草稿→审批→执行→结果→导出；拒绝路径（无 TTY、未审批、路径逃逸、未知项目）；UNCERTAIN 不重放 | PASS |
| Local 执行 | Local 确定性步骤真实子进程 + 真实产物哈希 | PASS |
| 工作流（N04/N04.1） | 批次清单 → 草稿 → 运行 → 结果 → 状态 | PASS |
| MCP | Controller `initialize` 握手 + `tools/list`（18 工具）+ 项目级模板 | PASS |
| 控制台 | 八页 API 全部 200，审批端点固定 410 | PASS |
| 结果导出 | `task-export` 逐文件复核 SHA-256 | PASS |
| 版本一致性 | `VERSION.json` 摘要 vs 冻结源码；握手无 `SOURCE_MODIFIED` | PASS |
| N05 身份链 | `codex` ↔ `codex-deep` 在 authorization / quota / cost / budget_policy / L01 归一到同一桶 | PASS |
| 使用层（P03） | `/start.html`、`/api/l05/ux/*`、使用层 doctor | PASS |

数字与逐项明细以包内 `RESULT.json` 为准。

---

## 6. 任务桥操作手册

```powershell
.\agenthub-admin.cmd task-scan
.\agenthub-admin.cmd task-status <ID>
.\agenthub-admin.cmd task-approve <ID>    # 真实交互式控制台；非 TTY 会被拒
.\agenthub-admin.cmd task-run <ID>
.\agenthub-admin.cmd task-result <ID>
.\agenthub-admin.cmd task-export <ID>
```

不可绕过的事实：

- 未 `APPROVED` 执行 → `APPROVAL_REQUIRED`。
- `EXECUTING` 中再次 `task-run` → `EXECUTION_IN_PROGRESS_NO_REPLAY`。
- 崩溃 → `UNCERTAIN`，只能 `task-reconcile`，无自动重试。
- 草稿路径逃逸 / 未知项目 → 直接拒收，不落库。

---

## 7. 工程工作流

```powershell
.\agenthub-admin.cmd workflow templates
.\agenthub-admin.cmd workflow draft --manifest "$env:AGENTHUB_DATA_DIR\engineering\batches\v030_smoke.json"
.\agenthub-admin.cmd workflow run --batch B_V030
.\agenthub-admin.cmd workflow status --batch B_V030
```

`--root` 默认取 `AGENTHUB_ENGINEERING_ROOT`，否则 `<数据根>\engineering`，不再回落到程序根。

---

## 8. MCP 接入（项目级，不碰全局）

```powershell
.\.venv\Scripts\python.exe -B -X utf8 .\scripts\gen_project_mcp.py --project-dir D:\work\myproject --dry-run
.\.venv\Scripts\python.exe -B -X utf8 .\scripts\gen_project_mcp.py --project-dir D:\work\myproject --write
```

生成结果只写 `<项目>\.mcp.json`，包含 `AGENTHUB_APP_ROOT` 与外部 `AGENTHUB_DATA_DIR`。占位符模板见 `config_templates\project.mcp.v0.3.0.json`。拒绝写入：`%USERPROFILE%\.claude.json`、`~\.claude`、任何全局 codex/doubao 配置。

握手自检（不加载模型）：

```powershell
.\mcp_ping.cmd
```

`serverInfo.version` 是 MCP 协议兼容标签（`1.4.2`，leader 契约要求 `[1.4.2, 2.0.0)`）；产品版本在 `initialize` 的 `productVersion` 字段，值等于 `VERSION.json` 的 `version`（`0.3.0-dev`）。

---

## 9. 版本与身份口径

| 事实 | 值 |
| --- | --- |
| 产品版本（唯一） | `0.3.0-dev`（`VERSION.json`） |
| 构建号 | 见 `VERSION.json.build_id` |
| 源码摘要 | `VERSION.json.source_digest`（对冻结源码确定性哈希，排除运行数据） |
| 运行身份 | `agenthub_runtime.handshake.hello()` → `OK` |
| 组件摘要 | `VERSION.json.components[*].digest`，含 `controller/panel/gateway/l01–l05/engine/runtime/n02/n03/n04/n04b/n05/ux` |

`runtime-doctor` 出现 `COMPONENT_SOURCE_MODIFIED`/`SOURCE_MODIFIED` 说明源码被改动但未重建清单——开发时才允许；交付包必须为 `OK`。

---

## 10. 排障

| 症状 | 处置 |
| --- | --- |
| 握手 `WARN: SOURCE_MODIFIED` | 交付包异常；重新解压，勿手改源码 |
| `start.cmd` 端口占用 | `$env:AGENTHUB_PANEL_PORT=8781` |
| 页面 200 但空白 | 查 `<数据根>\l05_ctl\l05.log` |
| `task-approve` 提示需要 TTY | 在真实控制台窗口执行，不要经 IDE/管道 |
| MCP 工具空 | `runtime-doctor` → 检查 `.mcp.json` 的 `PYTHONPATH` 与 `AGENTHUB_DATA_DIR` |
| 想重置 | `.\uninstall.cmd` + 删除数据根 |

---

## 11. 未承诺范围

在线 Worker（Codex/Doubao/WorkBuddy/DeepSeek）默认关闭且未在线验收；真实 Windows VM 未验收；L02/L03 为合成 Guest/网页；Token-Saver 为实验开关。
