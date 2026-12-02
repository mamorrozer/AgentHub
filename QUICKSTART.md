# 快速开始 / Quick start

本指南适用于个人本地预览。Windows 上安装官方 CPython 3.12 或 3.13；本次独立安装实测为 3.12.10。

1. 将 ZIP 解压到新的目录，在该目录运行：

   ```bat
   install.cmd
   wizard.cmd --client local --mode offline
   doctor.cmd
   start.cmd
   ```

2. 打开 `http://127.0.0.1:8765`，创建或选择项目。首次启动会建立合成示例。
3. 在 Panel 或 MCP 中创建支持的 Local 确定性任务并执行，查看步骤状态、产物预览和 SHA-256 校验。已实测的是 `requirements` 任务；Local 并非任意代码生成器。若计划包含不支持的 `implement` 步骤，能力检查可能返回 `CAPABILITY_MISSING`。
4. 使用 `stop.cmd` 停止，使用 `start.cmd` 重启。运行数据保存在配置的运行目录中，不应打包或公开。

默认安装不联网；`doctor.cmd` 可报告可选依赖缺失。在线 Worker 默认关闭且在线预算为 0。外部客户端的安装或登录状态不代表在线执行已验证。

English: extract on Windows with official CPython 3.12 or 3.13, run the four commands above, then open the local address. Create a project and run a supported Local deterministic task. Stop with `stop.cmd`. See [README.en.md](README.en.md) and [known limitations](docs/KNOWN_LIMITATIONS.md).
