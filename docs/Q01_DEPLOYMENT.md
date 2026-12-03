# AgentHub v0.3.0-dev 部署指南

本文件说明 Q01 的最终安装树如何落地、如何验证、如何回滚。所有命令都在 PowerShell 中执行。

## 1. 交付物

| 文件 | 用途 |
| --- | --- |
| `AgentHub_v0.3.0-dev.zip` | 干净发行包，已排除实验备份、虚拟环境、私人状态、密钥、证据与运行数据 |
| `SHA256SUMS` | 包内每个文件的 SHA-256 |
| `VERSION.json` | 包身份：版本、渠道、build_id、源码摘要、组件清单 |
| `RESULT.json` | 本轮合并、验证与限制的结构化结果 |
| `START_HERE.md` | 安装后的唯一入口，PowerShell 可直接粘贴 |

## 2. 安装位置

- 程序根：`<AGENTHUB_ROOT>`
- 数据根：**必须显式指定**，例如 `<DATA_ROOT>\v0.4.0-preview`；安装器的建议路径只是提示，不会自动生效
- 程序根只读运行；任务账本、工作流状态、日志和导出都在数据根。

```powershell
Expand-Archive -LiteralPath .\AgentHub_v0.3.0-dev.zip -DestinationPath <AGENTHUB_RELEASE_ROOT> -Force
Set-Location <AGENTHUB_ROOT>
.\install.cmd
.\start.cmd
```

## 3. 版本与身份

```powershell
Get-Content .\VERSION.json -Raw | ConvertFrom-Json |
  Select-Object version, channel, build_id, source_digest, source_file_count
.\runtime_doctor.cmd
```

- `version` 必须是 `0.3.0-dev`。
- `source_digest` 必须与包内源码一致；`VERSION.json` 自身不参与摘要。
- Controller MCP 的 `serverInfo.version=1.4.2` 是客户端兼容标签，不是包版本；
  `serverInfo.productVersion` 与 `buildId` 才是 v0.3.0 身份。

## 4. 打包排除项

- `.venv`、`.n01_backup`、`_merge_backup*`、`__pycache__`、`*.pyc`、`*.log`
- `data`、`projects`、`workers`、`runs`、`evidence`、`panel/state`、`scripts/state`
- 私人状态、密钥、SQLite 账本、会话索引和预算覆盖文件
- `tools/browser` 的 profiles、downloads、uploads、var 等运行目录

`VERSION.json` 的 `source_file_count` 只统计冻结源码，不统计上述运行数据。

## 5. 冒烟范围

本轮只做必要冒烟，不重跑全量历史验收：

1. 解压后启动，`/start.html` 与八页控制台可访问。
2. 任务桥：N02 计划 → 本地审批 → 本地任务。
3. Local：确定性 Worker 返回，不发模型请求。
4. 工作流：N04 初始化、状态与结果导出。
5. MCP：`initialize`、`tools/list`、`runtime doctor` 版本一致。
6. 控制台：未认证请求返回 401，带会话令牌后 `/api/l05/bootstrap` 返回 200。
7. 退出后数据仍在外部数据根。

## 6. 回滚

```powershell
Set-Location <AGENTHUB_RELEASE_ROOT>
Rename-Item AgentHub_v0.3.0-dev AgentHub_v0.3.0-dev.broken
Expand-Archive -LiteralPath .\AgentHub_v0.3.0-dev.zip -DestinationPath .
```

外部数据根不被 ZIP 覆盖；如需回到旧账本，恢复 `%LOCALAPPDATA%\AgentHub\v0.3.0-dev` 的备份即可。

## 7. 已知边界

- 在线 Worker 默认关闭，配额为 0；没有在本轮发起真实模型请求。
- GitHub `6ed13bf` 的 UI 改动无法在本地取得 diff；本轮保留集成树中更新的 `ui/app.js`，
  只移植 P03 的 `start.html`、`start.js` 与 UX API，不覆盖 N 系列功能。
- 豆包 CLI 已解析到真实入口，但登录态未验证；`shim` 仍为 BROKEN，属预期事实。
