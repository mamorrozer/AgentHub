# AgentHub Leader 启动说明（精简版）

Codex 用户参见 `CODEX.md`；Leader 可以是 Codex 或其他兼容 MCP 的客户端。

## 1. 前置接入（仅写项目级配置，不动全局 MCP）

在 AgentHub 发行根目录执行（把 `<项目路径>` 换成你的工程目录）：

```powershell
& '<发行根>\.venv\Scripts\python.exe' -B -X utf8 -c `
  "from personal.controller import task45_tools; task45_tools.write_project_mcp_config(r'<项目路径>')"
```

该命令只在 `<项目路径>\.agents\mcp_config.json` 写入项目级配置，不改 `~/.gemini` 全局配置。

## 2. 启动步骤（30 秒清单）

1. 选择工作方式：`daily_dev`（日常开发）、`complex_eng`（复杂工程）、`quota_saver`（节约额度）或 `timed_contest`（限时比赛通用策略）。
2. 复制 `leader/SKILL.md` 与 `leader/AGENTS.md` 到项目或 Leader 技能目录。
3. 打开 Leader 会话，发送简短目标（示例见 `prompts/EXAMPLE_PROMPTS.md`）。
4. 若已有会话，先让 Leader 查 `agenthub_sessions` 并 `agenthub_resume`，不要重开新 Session。

## 3. 安全红线

- 不修改 CST 专线与全局 `~/.gemini` 配置。
- `UNCERTAIN` 必须人工核实后调用 `agenthub_reconcile`，禁止自动重放。
- 未返回用量的客户端如实记为 `UNKNOWN`。
