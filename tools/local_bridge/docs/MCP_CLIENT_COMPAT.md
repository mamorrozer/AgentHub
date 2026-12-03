# MCP 客户端兼容性

## 1. 支持矩阵

| 协议版本 | 模式 | 入口 | STDIO | 本机 HTTP | 自动化验证 |
|---|---|---|---|---|---|
| `2026-07-28` | 现代 | `server/discover` + `_meta` | 支持 | 支持 | `mcp-probe` 通过 |
| `2025-11-25` | 旧版 | `initialize` | 支持 | 支持 | 测试/探针通过 |
| `2025-06-18` | 旧版 | `initialize` | 支持 | 支持 | 探针通过（CRLF 行） |
| `2025-03-26` | 旧版 | `initialize` | 支持 | 支持 | 测试覆盖 |
| `2024-11-05` | 旧版 | `initialize` | 支持 | 支持 | 探针通过 |

规则：

- `initialize` 回显客户端请求的版本，只要在支持列表内；不在列表返回 `-32022`。
- 现代请求缺少 `_meta`（`progressToken` / `clientInfo` / `protocolVersion` 三件套）返回 `-32602`。
- 未初始化直接调用工具返回 `-32002`。
- 未知工具返回 `-32601`。
- 现代请求必须带 `mcp-protocol-version`、`mcp-method`、`mcp-name` 头和 `Accept: application/json, text/event-stream`；旧版 `initialize` 允许不带版本头，以兼容旧客户端。

## 2. 自动化探针

```powershell
node tools\mcp-probe.mjs
```

最近一次结果：8 个 profile 全部通过：

1. STDIO legacy `2024-11-05`：initialize、tools/list、read_file；
2. STDIO legacy `2025-06-18` + CRLF 行；
3. STDIO modern `2026-07-28`：discover、tools/list、read_file；
4. 初始化 gate：未 initialize 调 tools/list 得 `-32002`；
5. HTTP 无 Bearer 得 401；
6. HTTP modern discovery 得 200；
7. HTTP legacy initialize（无版本头）得 200 + session id；
8. HTTP legacy tools/list 得 15 个工具。

探针使用临时配置和 `fixtures/demo-project`，不读真实项目。

## 3. 客户端配置模板

`clients/` 目录：

| 文件 | 目标 | 形态 |
|---|---|---|
| `claude-desktop.json` | Claude Desktop | `mcpServers` + stdio |
| `cursor.json` | Cursor | `mcpServers` + stdio |
| `vscode.json` | VS Code | `servers` + `type: stdio` |
| `generic-stdio.json` | 通用 | `mcpServers` + 环境变量完整示例 |
| `http.json` | 通用 | `type: http` + Bearer（占位符需替换） |

模板使用 `config/demo.json`，只授权合成示例。真实使用时把 `AH_LB_CONFIG` 改成 `config/projects.json`，并先跑 `policy-lint`。

Claude Desktop 的 Windows 配置通常在：

```
%APPDATA%\Claude\claude_desktop_config.json
```

Cursor 项目配置通常在：

```
<project>\.cursor\mcp.json
```

VS Code 项目配置通常在：

```
<project>\.vscode\mcp.json
```

这些是客户端约定，不是本桥强制的路径；以客户端当前版本为准。

## 4. 实测边界

**已验证**：协议握手、工具列表、STDIO 行分隔、HTTP Bearer/Host/Origin、旧版无版本头 initialize、CRLF、现代 `_meta`、撤销、错误码。

**未验证**：

- Claude Desktop、Cursor、VS Code、Codex 的 GUI 实际启动与工具调用；
- 各客户端对 `2026-07-28` 现代头部的实际行为；
- OAuth、远程 HTTPS、隧道；
- ChatGPT 网页（见 `docs/CHATGPT_CONNECTION.md`）。

协议级通过不等于 GUI 级通过。交付报告中按“协议 profile 通过、GUI 未启动”表述。

## 5. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 客户端显示 0 工具 | 启动参数不是 `stdio`，或 `AH_LB_CONFIG` 指错 | 用绝对路径；先手动跑 `node src/server.mjs stdio` 看 stderr |
| `-32002` | 未 initialize 就调用 | 让客户端完成握手；旧客户端升级 |
| `-32602` | 现代请求缺 `_meta` | 客户端按 `2026-07-28` 规范补三件套，或退回旧版 initialize |
| `-32022` | 版本不在支持列表 | 使用五个支持版本之一 |
| HTTP 401 | token 缺失/不足 32 字符 | 设置 `AH_LB_HTTP_TOKEN` |
| HTTP 403 | Host/Origin 非 loopback | 只允许 `127.0.0.1` / `localhost` |
| 工具全部 `E_PROJECT` | 没有工程授权 | 写 `config/projects.json` 并 lint |
| `E_INDEX_STALE` | 授权变更后旧索引 | 重新 `index_project` |
