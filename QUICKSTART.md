# 快速开始 / Quick start

本指南适用于 AgentHub v0.2.0-preview 个人本地预览。Windows 上安装官方 CPython 3.12；本次独立安装实测为 3.12.10。

1. 将 ZIP 解压到新的目录，在该目录运行：

   ```bat
   install.cmd
   doctor.cmd
   start.cmd
   ```

2. Browser MCP 另需 Node.js 22 和 Chromium；运行一键入口：

   ```bat
   install-browser.cmd
   ```

   `playwright-core` 1.64.0 已随包，不需要 `npm install`。不安装浏览器也可使用八页控制台和 Local 任务。

3. 打开 `http://127.0.0.1:8765`，创建或选择项目。首次启动会建立合成示例。
4. 在控制台或 MCP 中创建支持的 Local 确定性任务并执行，查看步骤状态、产物预览和 SHA-256 校验。Local 并非任意代码生成器；不支持的步骤会被能力检查拒绝。
5. 使用 `stop.cmd` 停止，使用 `start.cmd` 重启。运行数据保存在 `data\`，不应打包或公开。

默认安装不联网；在线 Worker 默认关闭、在线预算为 0、文件读取授权为空。`doctor.cmd` 可报告可选 Python 依赖缺失；外部客户端的安装或登录状态不代表在线执行已验证。

English: extract on Windows with official CPython 3.12, run `install.cmd` and `start.cmd`, then open the local address. Browser MCP additionally needs Node.js 22 and `install-browser.cmd`. See [README.en.md](README.en.md) and [known limitations](docs/KNOWN_LIMITATIONS.md).
