# Claude Code + DeepSeek 作为 AgentHub Leader

J01 实测证明 Claude Code（MCP 客户端）可使用 DeepSeek Anthropic 兼容端点担任 Leader；AgentHub 仍只负责控制器、项目授权与 Local Worker。DeepSeek/Claude 不会因此成为 AgentHub Worker。

## 安装与项目级连接

1. 解压 AgentHub，运行 `install.cmd`、`wizard.cmd`，首次使用选择 `local / offline`。
2. 在项目目录创建项目级 MCP 配置。推荐通过本包 `tools/leader_connect/generate_project_config.py` 生成配置；或复制 `config_templates/` 后替换所有占位符。
3. Claude Code 启动时使用该项目配置（例如 `claude --mcp-config <项目配置文件>`）。连接后先调用 `agenthub_read_project` 与 `agenthub_get_status`，确认服务端版本、项目路径和可用工具。
4. 只有项目级配置完整且明确授权在线 Worker 时，才提交在线步骤。默认配置为 Local/offline；本地验证不调用模型。

## DeepSeek 环境变量

把 DeepSeek API Key 存在用户自己的终端环境变量中，不写入项目配置或 AgentHub 文件。Claude Code 的 DeepSeek 兼容配置按 DeepSeek 当前官方客户端说明设置。AgentHub 不读取或保存该密钥。

## MCP 服务器

服务器程序：`<AGENTHUB_ROOT>/personal/controller/mcp_server.py`；协议版本维持 MCP `2025-06-18`；工具由 Controller 实际 `tools/list` 返回。配置必须绑定当前项目，不能复制 J01 的开发机路径或用全局配置指向旧 Gateway。

## Worker 边界

本 Preview 已验证 Local 确定性执行。Codex、Antigravity 等在线 Worker 默认关闭且未完成最新真实在线验收；Token-Saver 保持实验性状态。AI Leader 发出的模型请求与 AgentHub 在线 Worker 请求是两种独立调用。
