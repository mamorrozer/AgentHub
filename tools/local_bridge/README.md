# AgentHub Local Bridge V2

一个**独立、默认拒绝、按工程授权、只读**的 Windows 本地 MCP 文件桥。面向 Node.js 20.11+，零运行时依赖。

V2 在 LB01 基线（`<bundle>\tools\local_bridge`）之上重做了授权模型、路径复核、索引/增量变更、敏感过滤、审计和客户端兼容测试。它仍然**不是 OS 沙箱**，也不提供写、删除、Shell 或远程隧道能力。

## 30 秒最短使用

```powershell
cd <bundle>\tools\local_bridge
node tools\init-demo.mjs          # 生成 config\demo.json，只授权合成示例目录
node tools\policy-lint.mjs config\demo.json
node tools\demo.mjs               # 启动 STDIO 子进程，完成读取、索引、变更、撤销演示
```

真实 MCP 客户端使用 STDIO。下面是**模板**，占位符需要渲染后才能用：

```json
{
  "mcpServers": {
    "agenthub-local-bridge-v2": {
      "command": "<NODE_EXE>",
      "args": ["<AGENTHUB_ROOT>/tools/local_bridge/src/server.mjs", "stdio"],
      "env": { "AH_LB_CONFIG": "<AGENTHUB_ROOT>/tools/local_bridge/config/demo.json" }
    }
  }
}
```

渲染命令（在程序根执行，输出写到 `<数据根>\rendered\clients\`）：

```powershell
.\.venv\Scripts\python.exe scripts\render_client_configs.py --target clients --write
```

`<NODE_EXE>` 由渲染器用 `where node` 的结果填入；服务只向 stdout 写 JSON-RPC，诊断写 stderr。
`config\demo.json` 由 `node tools\init-demo.mjs` 按本机路径生成，不随包分发。

## 授权模型

默认没有 `config/projects.json` 时，授权工程数为 0，任何真实文件都不可读。授权只来自本地配置文件，MCP 客户端不能通过工具修改授权。

每个工程独立配置：

- 一个或多个根目录（绝对路径、已存在、普通目录、不是 junction/符号链接）。
- 根别名（多根工程用 `alias` 或 `root` 参数选根）。
- 独立的大小、行数、搜索、深度、响应、并发限制。
- 独立的敏感名称/扩展名/内容规则。
- 独立的索引开关与索引预算。

示例见 `config/projects.example.json`；完整说明见 `docs/PERMISSIONS.md`。

## 工具目录（15 个，全部只读）

| 工具 | 作用 |
|---|---|
| `list_projects` | 列出按工程授权、有效限制、配置错误和 AgentHub 注册表映射 |
| `get_server_info` | 版本、协议、策略 revision、只读状态、安全边界 |
| `list_directory` | 列目录，跳过敏感/链接/硬链接 |
| `directory_tree` | 有深度和条目上限的目录树 |
| `read_file` | 按行读取，支持 UTF-8/BOM/UTF-16 BOM/GB18030 |
| `read_multiple_files` | 最多 20 个文件，逐文件大小和内容过滤 |
| `search_files` | 文件名子串搜索，有深度/条目/时间上限 |
| `search_content` | 文本内容搜索，跳过敏感内容文件 |
| `get_file_info` | 大小、时间、类型、硬链接数 |
| `get_file_hash` | 稳定读取并计算 SHA-256 |
| `index_project` | 建立路径、大小、mtime、SHA-256 索引（只写服务状态目录） |
| `list_changes` | 与索引比较，输出新增、修改、删除、受限路径 |
| `search_index` | 只搜索索引中的路径，不读正文 |
| `verify_indexed_file` | 重算一个已索引文件的 SHA-256 |
| `get_audit_summary` | 只返回聚合计数，不含路径、查询、正文或 token |

没有注册写文件、删除、Shell、Python、派发任务、审批或改策略工具。未知工具名返回 JSON-RPC `-32601`。

## 传输

- **STDIO**：默认，适合本地 MCP 客户端。
- **HTTP**：仅 `127.0.0.1`，默认 `8767`，必须设置至少 32 字符随机 `AH_LB_HTTP_TOKEN`。校验 Bearer、Host、Origin、方法、协议头、请求头和请求体大小。

```powershell
$env:AH_LB_HTTP_TOKEN = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
node .\src\server.mjs http
```

没有服务、计划任务、开机启动、防火墙规则、隧道或公网监听。

## 安全边界

**已实现的应用层检查**：路径穿越、UNC/设备路径、ADS、保留设备名、尾点/尾空格、根外路径、前缀兄弟目录、junction/符号链接、硬链接、realpath 别名、敏感名称、高置信度密钥内容、文件身份变化、策略变更后丢弃结果。

**明确不宣称**：

- 不是 OS 级隔离，不宣称抵御同时拥有授权目录写权限的本地恶意进程。
- Windows 路径竞态（TOCTOU）无法用 Node 便携 API 完全关闭；只能在打开前后核验身份并在返回前复核策略 revision。
- 非符号链接类 Reparse Point（如部分云占位符、mount point）不保证被 `lstat` 识别；可用 `AH_LB_REPARSE_PROBE=fsutil` 增加探测，但仍不是原子防护。
- 敏感内容过滤只覆盖高置信度模式，不是 DLP，不保证发现所有秘密。
- 二进制、PDF、DOCX、XLSX、图片不解析。
- HTTP 是本地 Bearer，不是 OAuth；ChatGPT 不能直接连接本机服务。

详见 `docs/WINDOWS_PATH_SECURITY.md` 和 `docs/PERMISSIONS.md`。

## 测试

```powershell
npm test
node tools\mcp-probe.mjs
node tools\capture-evidence.mjs
node scripts\build-manifest.mjs
node scripts\verify-manifest.mjs
```

测试全部使用临时目录和合成文件，包括 junction、硬链接、无效配置、撤销中的读取、索引漂移和负向路径。最近一次：**43 项通过，0 失败，0 跳过**；8 个 MCP 客户端协议 profile 全部通过。原始日志在 `evidence/RAW_TEST_LOG.txt`，矩阵在 `evidence/TEST_RESULTS.json`。

## AgentHub 接入

`src/agenthub-registry.mjs` 只读解析 AgentHub 面板项目注册表（`agenthub.panel.projects/1`），把非 `registered:false` 的工程映射为独立只读工程（默认跳过未注册）。注册表变化会在下一次调用生效并即时撤销。它不修改 AgentHub、Dispatcher、SQLite 或任何项目文件。

```powershell
node tools\agenthub-projects.mjs --registry <AgentHub>\panel\state\projects.json --release-root <AgentHub release>
```

详见 `docs/AGENTHUB_INTEGRATION.md`。

## ChatGPT 连接现状

截至 2026-12-02 查到的 OpenAI 官方文档：ChatGPT 网页版通过 Plugins 添加自定义 MCP，连接方式为公开 HTTPS endpoint 或 Secure MCP Tunnel；完整自定义 MCP 面向 Business/Enterprise/Edu；Pro 可连接 read/fetch；**Plus 未在当前自定义 MCP 帮助页列出**。本机 STDIO/127.0.0.1 不能直接被 ChatGPT 连接，本轮没有创建隧道、公开端点、修改账号或宣称 Plus 网页接入能力。

详见 `docs/CHATGPT_CONNECTION.md`。

## 目录

```
src/            MCP 协议、策略、路径、过滤、索引、审计、注册表适配
config/         示例配置；真实 config/projects.json 默认不存在
docs/           权限、路径安全、客户端、ChatGPT、写操作设计
tools/          demo、lint、探针、注册表预览、证据采集
tests/          43 项合成与负向测试
fixtures/       完全合成的示例工程
evidence/       测试日志、工具列表、环境、矩阵
scripts/        SHA-256 清单生成与校验
clients/        MCP 客户端配置模板
```

## 已知限制

- 应用层 gate，不是 OS sandbox；见上。
- 索引是服务状态，写入 `var/index`；真实项目文件不会被修改。
- 索引 fast 模式依赖 size/mtime；要发现保留 mtime 的内容变化，使用 `list_changes` 的 `deep: true`。
- 审计默认记录哈希化目标，不记录原始路径、查询、正文或 token；审计文件在 `var/audit.jsonl`，轮转保留历史文件。
- 没有真实 GUI MCP 客户端启动测试；协议级兼容已验证，UI 级未验证。
- 本轮没有任何写、删除、执行、隧道或账号操作。
