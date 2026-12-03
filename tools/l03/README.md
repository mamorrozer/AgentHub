# L03 — Browser 与 Local Bridge 统一工具接入

状态：**完成（可复现）**。L03 测试 14/14、K06 基线 17/17、K07 基线 43/43、端到端演示 22/22，全部为本地合成资源，未调用在线模型。

## 这是什么

一个 **Node stdio MCP 网关**，作为 AgentHub Leader 的唯一工具入口，把两套既有实现代理进来：

- 浏览器：`<bundle>\tools\browser`（K06），21 个工具，Playwright 内核未重写。
- 只读文件：`<bundle>\tools\local_bridge`（K07），15 个工具，文件桥未重写。
- 网关自身：3 个元工具，`tools_capabilities` / `tools_health` / `tools_fetch_raw`。

网关不新增调度器、不监听 HTTP、不接公网或隧道。Leader 仍然使用原来的 Controller 创建和分派任务，只是把“浏览器能力”和“文件读取能力”换成同一个 MCP 入口。

## 能力档案
| 档案 | 上游工具 | 网关工具总数 | 说明 |
| --- | --- | --- | --- |
| `browser` | 21 | 39 | 完整交互浏览器，含 `browser_display` |
| `headless` | 20 | 38 | 隐藏 `browser_display`，强制 headless |
| `file_read` | 15 | 3 + 15 = 18（单独启用时） | 只读文件桥 |

档案由 `AH_L03_CAPABILITIES` 或 `--config` 选择，例如 `browser,file_read`。档案是“可选注册”，不是新的调度层。

## 目录

```text
mcp\server.mjs            统一 MCP stdio 入口
src\gateway.mjs           能力过滤、代理、输出塑形、审计
src\upstream.mjs          子进程 JSON-RPC stdio 客户端
src\capabilities.mjs      档案到工具名的映射
src\shaping.mjs           截断与 raw store
config\                   默认配置、headed 配置、合成 policy
fixtures\site\            本地合成站点（HTTP + WebSocket）
fixtures\project\         合成只读工程
tests\                    14 个自动化测试
tools\demo.mjs            真实 Controller + 合成站点 + 合成工程端到端演示
evidence\                 演示报告、截图、下载、浏览器轨迹
docs\                     集成、权限、安全边界、最短指南、浏览器补丁说明
var\                      测试与探针日志
```

## 复现

```powershell
cd <AGENTHUB_LAB>\next_integration\L03_tools

# L03 测试
node --test tests\*.test.mjs

# 端到端演示（默认真实 Controller + deterministic local worker，0 在线模型）
node tools\demo.mjs
```

演示会新建 `evidence\demo-<timestamp>`：复制合成工程、写临时 policy、启动合成站点、通过网关操作浏览器和文件、用真实 Controller 执行两个本地步骤，最后撤销授权并验证读取被拒绝。

## 已覆盖的关键点

- 21 个浏览器工具；独立临时 profile；任务生命周期、暂停、停止、截图证据、下载。
- 网络策略：重定向、子资源、弹窗、WebSocket、内网地址、回环地址；默认拒绝，显式放行才通过。
- 自动下载：即使站点用恶意 `Content-Disposition` 文件名，也只能落在授权的下载根内。
- 副屏：真实双屏移动判定为 `real_dual_verified`；单屏模拟判定为 `single_screen_simulated`，两者不会混淆。
- 文件权限：每次调用都由 K07 PolicyStore 重新裁决；撤销后 `read_file` 实际返回 `E_PROJECT`，不只是从列表隐藏。
- 文件安全：目录穿越、Windows reparse/junction、硬链接均有拒绝路径；TOCTOU 残余风险在 `docs\SECURITY_BOUNDARIES.md` 中如实记录。
- 输出精简：长文本默认截断并返回 `rawId`，需要原文时用 `tools_fetch_raw` 分页取回；截图只在显式要求时内联。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| `docs\QUICKSTART.md` | Leader 接入的最短配置与典型调用 |
| `docs\INTEGRATION.md` | 架构、工具清单、启动顺序、输出塑形 |
| `docs\PERMISSION_BINDING.md` | K07 PolicyStore、撤销实测、路径防线、TOCTOU |
| `docs\SECURITY_BOUNDARIES.md` | 已实现控制、残余风险、未实施方案 |
| `docs\BROWSER_PATCH.md` | K06 补丁文件、原因、哈希、测试 |
| `docs\EVIDENCE.md` | 证据目录与复现命令 |
| `REPORT_L03.md` | 完整交付报告 |

## 最短接入

见 `docs\QUICKSTART.md`。核心只有一段 MCP 配置：

```json
{
  "mcpServers": {
    "agenthub-tools": {
      "command": "node",
      "args": [
        "<AGENTHUB_LAB>\\next_integration\\L03_tools\\mcp\\server.mjs",
        "--config",
        "<AGENTHUB_LAB>\\next_integration\\L03_tools\\config\\l03.config.json"
      ]
    }
  }
}
```

## 证据

- 最新端到端报告：`evidence\demo-202612021325067\report.md`，同目录 `report.json`。
- 测试日志：`evidence\baselines\L03_tests_14_final.log`（14/14）；K06 `K06_final_17.log`（17/17）；K07 `K07_final_43.log`（43/43）；补丁前基线 `K06_before_17.log`、`K07_before_43.log`。
- 浏览器策略探针：`evidence\baselines\K06_proxy_probe.log`。
- 文件清单：`SHA256SUMS.txt`（L03 自身）；K06 的变更与哈希见 `docs\BROWSER_PATCH.md`。

## 已知边界

- 这是应用层策略，不是操作系统级沙箱；K07 的 `osIsolation` 仍为 `false`。
- 浏览器策略代理不等于完整网络沙箱；DNS rebinding、已放行站点内部的 TLS 子资源等残余风险见安全文档。
- `PATH_SECURITY` 尚未通过，因此默认配置只注册合成工程，不开放任意真实工程读取。
- Controller 的 `agenthub_dispatch_batch` 在当前 Personal 发布上可能返回一个非致命的 `TASK45_EXTENSION_ERROR`（扩展钩子的相对导入错误），但本地 worker 实际完成，演示以 `get_status` 的 `all_completed` 作为最终判据，并保留原始错误作为证据。未修改 Controller 源码。
