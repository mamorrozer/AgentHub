# 5 分钟上手 AgentHub v0.4.2-preview

全程离线、只用本机 Local：不需要账号、不需要 API Key、不产生模型费用。

## 0. 前提

- Windows 10/11，官方 Python 3.12（`python -V` 显示 `3.12.x`）。
- 发行包 `AgentHub_v0.4.2-preview-candidate.zip`。
- 准备两个**不同的绝对路径**：程序目录（如 `<AGENTHUB_ROOT>`）与数据目录（如 `<DATA_ROOT>`）。

## 1. 安装（约 40 秒）

```powershell
Expand-Archive .\AgentHub_v0.4.2-preview-candidate.zip -DestinationPath <AGENTHUB_ROOT>
cd <AGENTHUB_ROOT>\AgentHub_v0.4.2-preview-candidate
.\install.cmd
```

看到 `[DONE] AgentHub installed at …` 即成功。

## 2. 明确数据根（必须）

```powershell
.\wizard.cmd --client local --mode offline --data-root <DATA_ROOT>\v0.4.2-preview
```

- 数据根必须是绝对路径、且与程序目录不同。
- 不传真会进入交互模式；直接回车会采用安装器提示的建议路径，但仍然会明确写入 `config\data_root.json`。
- 没有数据根时所有入口都会 `[REFUSED]` 并退出 5，不会偷偷用历史目录。

核对：

```powershell
.\agenthub.cmd where
```

“数据根”必须是你刚设置的路径。

## 3. 启动

```powershell
.\start.cmd
```

打开 <http://127.0.0.1:8765/>，看到八个一级导航：首页 / 项目 / 任务 / AI / 工作空间 / 软件测试 / 开发协作 / 设置。端口冲突时先设 `$env:AGENTHUB_PANEL_PORT = 8781` 再启动。

## 4. 浏览器能力（可选）

```powershell
.\install-browser.cmd
```

需要 Node.js 20+（推荐 22 LTS）。`playwright-core` 1.64.0 随包，无需 `npm install`。不装浏览器也能用控制台与 Local 任务。

## 5. 第一个 Local 任务

1. 项目页 → “导入项目”，选择本地代码目录；导入后项目 id 在 MCP / CLI / Panel 三处一致。
2. 任务页 → 新建草稿 → 保存。
3. 本地任务面执行审批（网页不提供批准按钮，`POST /api/v040/*` 返回 410）。
4. 审批后由 N02 本地执行器运行，任务页回读步骤状态、`RESULT.md` 与 artifacts 的 SHA-256。

Local 不是任意代码生成器；不支持的步骤会被能力检查拒绝。

## 6. 停止与排障

```powershell
.\stop.cmd
.\agenthub-admin.cmd status
.\agenthub-admin.cmd runtime-doctor
```

`stop.cmd` 只停本安装实例：pid、进程创建时间、命令行、数据根、实例令牌必须全部吻合；端口上属于别人的监听进程只会被报告，不会被杀。

英文摘要：extract on Windows with official CPython 3.12 → `install.cmd` → `wizard.cmd --data-root <abs>` → `start.cmd` → open `http://127.0.0.1:8765/`. Browser MCP additionally needs Node.js 20+ and `install-browser.cmd`; `playwright-core` 1.64.0 is bundled. See [START_HERE.md](START_HERE.md) and [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).
