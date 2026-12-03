# L03 最短使用指南

## 1. 注册 MCP

在 Leader 的 MCP 配置里增加（不要替换原有 Controller 配置）：

```json
{
  "mcpServers": {
    "agenthub-tools": {
      "command": "node",
      "args": [
        "<dev-root>\\lab\\next_integration\\L03_tools\\mcp\\server.mjs",
        "--config",
        "<dev-root>\\lab\\next_integration\\L03_tools\\config\\l03.config.json"
      ]
    }
  }
}
```

- `l03.config.json`：默认 `headless + file_read`，适合无人值守。
- `l03.config.headed.json`：`browser + file_read`，用于需要副屏或可视窗口的任务。

也可以不改配置文件，直接用环境变量覆盖：

```text
AH_L03_CAPABILITIES=browser,file_read
AH_L03_BROWSER_HEADLESS=false
```

## 2. 先看能力

调用 `tools_capabilities`，返回：

- 当前档案、工具数量、工具名；
- 上游是否健康；
- 文件桥当前 policy 的 revision 和项目数（实时读取，不缓存）。

如果只需要确认环境，调用 `tools_health`。它比 `tools_capabilities` 更轻。

## 3. 典型调用

浏览器：

```json
{"name":"browser_open","arguments":{"taskId":"leader-1","url":"http://127.0.0.1:PORT/","headless":true}}
```

文件：

```json
{"name":"read_file","arguments":{"project":"synthetic","path":"README.md"}}
{"name":"index_project","arguments":{"project":"synthetic"}}
{"name":"search_index","arguments":{"project":"synthetic","query":"calc"}}
```

长文本默认被截断，返回里有 `_gateway.rawId` 和 `_gateway.truncated`。需要原文时：

```json
{"name":"tools_fetch_raw","arguments":{"rawId":"r-...","offset":0,"limit":4000}}
```

截图默认不内联；需要时传 `inline: true`，或从工具结果的 `path` 读取证据文件。

## 4. 副屏

- 真实双屏：`browser_display` 传 `{ "taskId": "...", "action": "move", "x": ..., "y": ..., "width": ..., "height": ... }`，结果 `displayMode` 应为 `real_dual_verified`。
- 单屏模拟：设置 `AGENTHUB_BROWSER_MONITORS_OVERRIDE` 注入一台显示器，结果应为 `single_screen_simulated`。模拟结果不能当作真实双屏验收。
- 单屏真实环境移动副屏会得到 `single_screen_unavailable`，不会假装成功。

## 5. 权限撤销

文件工具没有网关侧授权缓存。撤销方式只有一种：改 K07 policy 文件。下一次 `read_file` 会重新读取 policy：

- 项目被移除 → `E_PROJECT`；
- 路径越界 → `E_PATH` / `E_ROOT`；
- reparse/junction → `E_REPARSE`；
- 硬链接 → `E_HARDLINK`。

工具列表可能仍然显示 `read_file`（工具是静态注册的），但调用会被真实拒绝。验收要看调用结果，不要看面板或工具列表。

## 6. 停止

网关是 stdio 子进程，Leader 关闭会话即可。浏览器任务由 K06 自己管理生命周期；需要显式停止时调用 `browser_stop`，需要暂停时调用 `browser_pause`。
