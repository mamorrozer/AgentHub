# K07 — AgentHub Local Bridge V2 交付报告

- 日期：2026-12-02
- 工作区：`<bundle>\tools\local_bridge`
- 基线：`<bundle>\tools\local_bridge`（LB01，v0.1.0，未修改）
- 版本：`agenthub-local-bridge-v2@0.2.0`
- 状态：只读功能、授权、撤销、索引、审计、协议兼容、AgentHub 注册表适配已实现并通过自动化测试；`PATH_SECURITY` 仍为 **BLOCKED**（应用层加固，不是 OS 隔离）。

## 1. 实际完成的功能

1. **默认拒绝的只读 MCP 服务**：无 `config/projects.json` 时 0 工程；配置损坏或状态路径落入授权根时 fail-closed。
2. **按工程独立授权**：每工程 1–8 个根、独立 alias、独立 limits/filters/index；根必须是已存在普通目录，拒绝 junction/符号链接/盘符根/用户主目录/系统目录/相互嵌套。
3. **即时撤销**：每次调用重读配置（及可选注册表），绑定 revision；返回前复核，中途变化丢弃结果（`E_REVOKED`）；索引随授权变化失效（`E_INDEX_STALE`）。
4. **Windows 路径复核**：UNC/设备/ADS/`..`/尾点尾空格/保留设备名；逐组件 `lstat`；realpath 根内与词法一致；硬链接拒绝；文件句柄前后身份比对；目录遍历前后 inode 比对；可选 `fsutil` reparse 探针。
5. **敏感过滤**：名称/扩展/路径复合规则 + 高置信度内容模式（私钥、AKIA/ASIA、GitHub/Slack token、`sk-`、`AIza`、JWT、Azure AccountKey 等），默认 deny，可 warn/off；索引前也扫描内容。
6. **目录索引与增量变更**：`index_project` 只存 path/size/mtime/SHA-256；`list_changes` fast/deep，输出 added/modified/removed/restricted；`verify_indexed_file` 复核哈希；索引原子写入 `var/index`。
7. **SHA-256**：`get_file_hash` 与索引均使用稳定读取，返回字节数与哈希。
8. **最小化审计**：JSONL，字段为时间、revision、传输、请求/客户端短哈希、工具、工程、决策、状态、目标哈希（工程 + 相对路径）、查询短哈希、错误、字节数、SHA-256、耗时；不记正文、原始路径、原始请求 id、Bearer token；轮转保留证据；`get_audit_summary` 只聚合。
9. **MCP 客户端兼容**：现代 `2026-07-28`（`server/discover` + `_meta`）与旧版 `2025-11-25`、`2025-06-18`、`2025-03-26`、`2024-11-05`；STDIO 行分隔、CRLF、初始化 gate、未知工具/方法错误码；HTTP 仅 `127.0.0.1:8767`，Bearer ≥32 字符，校验 Host/Origin/头/体。
10. **AgentHub 项目注册表接入**：只读解析 `agenthub.panel.projects/1`，相对 `releaseRoot`、canonical 去重、稳定 id、`registered:false` 跳过、路径逃逸拒绝；注册表变化即时撤销；不修改注册表/面板/数据库。
11. **交付材料**：README、权限说明、Windows 路径安全复核、AgentHub 接入、客户端兼容、ChatGPT 官方连接调查、未来写操作设计、架构说明、5 个客户端模板、证据脚本、SHA-256 清单。
12. **严格只读**：15 个工具，无写/删/执行/派发/策略管理；未知工具 `-32601`；没有公网、隧道、OAuth、账号修改。

## 2. 修改文件

基线 `<bundle>\tools\local_bridge` **未修改**；其他开发者工作区（`<bundle>\tools\local_bridgeLab\LB02-A/B/C`、`<bundle>\tools\local_bridgeRelease`）**未修改**；AgentHub 注册表、SQLite、ACL、全局 AI 配置**未修改**。

V2 工程目录实际新建 53 个文件（含本地运行产物 `config/demo.json`；不含 `var/`）；`SHA256SUMS.txt` 收录 52 个可交付/源码文件，排除了运行态 `config/demo.json`、测试原生日志和自引用清单。主要如下：

```
src/             server.mjs mcp.mjs policy.mjs safe-path.mjs filters.mjs
                 indexer.mjs audit.mjs agenthub-registry.mjs util.mjs
tools/           demo.mjs mcp-probe.mjs capture-evidence.mjs init-demo.mjs
                 policy-lint.mjs agenthub-projects.mjs stdio-session.mjs
tests/           8 个 *.test.mjs + helpers.mjs + stdio-client.mjs（43 项）
scripts/         build-manifest.mjs verify-manifest.mjs
docs/            PERMISSIONS.md WINDOWS_PATH_SECURITY.md AGENTHUB_INTEGRATION.md
                 MCP_CLIENT_COMPAT.md CHATGPT_CONNECTION.md WRITE_DESIGN.md ARCHITECTURE.md
clients/         claude-desktop.json cursor.json vscode.json generic-stdio.json http.json
config/          projects.example.json（demo.json 为本地运行产物，已 gitignore）
fixtures/        demo-project 合成工程（5 个文件）
evidence/        RAW_TEST_LOG.txt TEST_RESULTS.json MCP_TOOL_LIST.json ENVIRONMENT.json
根目录           README.md SECURITY.md package.json .gitignore
```

完整逐文件清单与哈希见 `SHA256SUMS.txt`。

## 3. 可运行程序与最短使用方法

```powershell
cd <bundle>\tools\local_bridge
node tools\init-demo.mjs
node tools\policy-lint.mjs config\demo.json
node tools\demo.mjs
```

真实客户端用 STDIO：

```json
{
  "mcpServers": {
    "agenthub-local-bridge-v2": {
      "command": "C:\\Program Files\\nodejs\\node.exe",
      "args": ["D:\\AI\\AgentHubLocalBridge_V2\\src\\server.mjs", "stdio"],
      "env": { "AH_LB_CONFIG": "D:\\AI\\AgentHubLocalBridge_V2\\config\\projects.json" }
    }
  }
}
```

HTTP（可选，仅本机）：

```powershell
$env:AH_LB_HTTP_TOKEN = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
node .\src\server.mjs http
# http://127.0.0.1:8767/mcp, Authorization: Bearer <token>
```

授权真实工程：复制 `config/projects.example.json` 为 `config/projects.json`，按 `docs/PERMISSIONS.md` 填写根与限制，再跑 `node tools\policy-lint.mjs config\projects.json`。MCP 工具不能授权。

## 4. 测试命令和实际结果

```powershell
cd <bundle>\tools\local_bridge
npm test
node tools\mcp-probe.mjs
node tools\demo.mjs
node tools\capture-evidence.mjs
node tools\policy-lint.mjs config\demo.json
node tools\agenthub-projects.mjs --registry "<AGENTHUB_RELEASE_ROOT>\panel\state\projects.json" --release-root "<AGENTHUB_RELEASE_ROOT>"
```

实际结果（2026-12-02）：

| 命令 | 结果 |
|---|---|
| `npm test` | **43 pass / 0 fail / 0 skipped**，43 tests，约 2.1s |
| `node tools/mcp-probe.mjs` | **ok:true**，8/8 profile 通过，5 个协议版本 |
| `node tools/demo.mjs` | **ok:true**；15 工具；读中文成功；索引 4 文件/3 目录/817 字节；变更 0/0/0；撤销后 `E_PROJECT` |
| `node tools/capture-evidence.mjs` | 43 pass；生成 RAW_TEST_LOG、TEST_RESULTS、MCP_TOOL_LIST、ENVIRONMENT |
| `policy-lint config/demo.json` | `projectCount=1`、`failClosed=false`、0 projectErrors |
| 真实注册表只读预览 | `totalEntries=11`、`mapped=4`、`skipped=7`（均为目录不存在 `ENOENT`），未写注册表 |

测试覆盖分组：

- security 9：默认拒绝、路径穿越、UNC/设备/ADS/保留名、敏感名称/内容、junction/符号链接/硬链接、撤销、配置在根内、限制。
- protocol 6：现代/旧版协商、初始化 gate、未知方法/通知、不支持版本。
- index 6：元数据/SHA-256、增量（含同 mtime deep）、漂移、revision、maxFiles、关闭/根内状态。
- agenthub 5：映射/跳过/去重、注册表变化撤销、未注册 opt-in、根内注册表、预览只读。
- audit 3：最小化字段、轮转聚合、审计写失败不改变读取结果。
- functional 5：多根、BOM/GB18030/二进制、搜索、read_multiple/dir、大小写与状态路径。
- compat 6：4 个协议 profile + 未初始化 + 未知方法。
- reparse-race 3：身份漂移、fsutil junction、根是 junction。

原始日志：`evidence/RAW_TEST_LOG.txt`；矩阵：`evidence/TEST_RESULTS.json`；工具列表：`evidence/MCP_TOOL_LIST.json`；环境：`evidence/ENVIRONMENT.json`。

**测试不足**：GUI MCP 客户端未启动；OS 隔离未跑；真实项目未授权读取；ChatGPT 账号未实测。

## 5. 源码 SHA-256

关键文件（完整列表见 `SHA256SUMS.txt`，生成后可用 `node scripts\verify-manifest.mjs` 复核）：

| SHA-256 | 文件 |
|---|---|
| `67af0bf5d73129ca4d4f9455d1f28526dfdc4f432c901b5c46a6987c6db470a5` | `src/server.mjs` |
| `ed52bb8d644c6da0bd5630bf6d6898ec00a6b60dec707452935ecab560c90af1` | `src/mcp.mjs` |
| `89fcda20d5f08ab177ad458edf8014445b200f67540d59062878d0c05fdb6f37` | `src/policy.mjs` |
| `f11d9a3e0570fda61297a035c9069fe6a3235f7922e34078da725b47e0134718` | `src/safe-path.mjs` |
| `886ad7ddae7d5131b62e5002c7e4d13223d9eb0017a5e3a1704ff5ff0349ba56` | `src/indexer.mjs` |
| `689fc92c488489e5333098a458791dc5cd3c965c9a43e116e3c63b99850bafbb` | `src/audit.mjs` |
| `8eeb593fd6a493a2bf1613a9a5ef1a4f3da31270fe95907440e77fba835fc4ad` | `src/filters.mjs` |
| `c9cb770218e4dcb68e5b1ee61366873bc3d75b684073097ebaa4a9b2a3cae9d4` | `src/agenthub-registry.mjs` |
| `9ef0df4d9477c5e5d3c2ced79ed07d10732b685aa9c38d475bd41f91706ce6c5` | `src/util.mjs` |
| `45a1a833b35dc5b77bf0a9089a38f5ad1831b4c4d1b0acc218ed5f5170a0ad26` | `tools/demo.mjs` |
| `cd0a80729f0c3c67b185133c073178c15390ab50922798ba7b3cb4cfd5213afb` | `tools/mcp-probe.mjs` |
| `cdc7450274d0ce7f9032d44fc7807caf7052a188584c693b0baa997061629f6f` | `tools/capture-evidence.mjs` |
| `dee14b79993dab45148d29d3860e3e87ed4caebe9d820b2a09efe4502bd3b9ae` | `README.md` |
| `a3b5ddd9391676e15e76619b6b09dcc24b2fda7931778bc86d8024020f0b4000` | `docs/PERMISSIONS.md` |
| `af53d16bf38b1f99e2ae5f0237298c89bee26c6ff3d5e0e74b01db2ca0f5dd0f` | `docs/WINDOWS_PATH_SECURITY.md` |
| `6d9219fec1f332f6ff3324b94d62eafe82fa835426f46c8946f915f741847db9` | `docs/AGENTHUB_INTEGRATION.md` |
| `05b2162e064900d716e96e079d772480ce0c072a191579dfdce60022bda2552e` | `docs/CHATGPT_CONNECTION.md` |
| `60d19d0c05b387d0888d9839034d2dbf8cc01307b654f6313daa3e04f30b0fce` | `docs/WRITE_DESIGN.md` |

## 6. 合并接口

本 V2 是**独立工作区**，没有修改共享文件，不需要在首发分支上打补丁。

- **AgentHub 注册表适配**：`src/agenthub-registry.mjs` 的 `loadAgentHubProjects({ registryPath, releaseRoot, includeUnregistered, idPrefix })`，只读返回 `{ projects, skipped, revision, ... }`。
- **统一策略**：`src/policy.mjs` 的 `PolicyStore` 已把手工工程与注册表工程合并；消费方只需读 `list_projects` 或 `PolicyStore.snapshot()`。
- **配置接入**：在 `config/projects.json` 增加 `agentHub` 块（见 `docs/AGENTHUB_INTEGRATION.md`）。
- **客户端接入**：`clients/generic-stdio.json` 或 `clients/http.json`；`src/server.mjs` 是可执行入口。
- **预算/任务系统**：本桥**不接入** SQLite 预算、Token-Saver、Panel 或 Dispatcher，也不派发任务；不会覆盖首发修复。未来若主线需要，复用注册表模块即可，不要复制 id 规则。
- **写能力**：独立工作区、独立审批链路；本轮不注册、不启用，见 `docs/WRITE_DESIGN.md`。

## 7. 尚未验证的能力

- **PATH_SECURITY=BLOCKED**：Node 无 handle-relative API，TOCTOU 无法彻底消除；拥有授权目录写权限的本地进程仍可能竞态。
- **OS 隔离**：未使用受限账号、AppContainer、Windows Sandbox、ACL 沙箱或内核过滤驱动。
- **非 symlink reparse**：mount point、云占位符等仅靠 realpath / 可选 fsutil 探针，存在盲区。
- **敏感内容**：高置信度模式，不是 DLP；不解析 PDF/DOCX/XLSX/图片/二进制。
- **GUI 客户端**：Claude Desktop、Cursor、VS Code、Codex 未实际启动；只做了协议级 profile。
- **ChatGPT**：官方文档确认本地不能直连、需 Secure MCP Tunnel；Plus 未在当前自定义 MCP 帮助页列出，**未验证**；未创建隧道、未改账号、未宣称 Plus 网页接入。
- **真实项目读取**：只做了真实注册表预览；未授权读取真实工程内容。
- **写/删/执行**：未实现、未启用。
- **公网/远程**：无隧道、无公网监听、无 OAuth、无防火墙改动。
- **AgentHub 主面板联动**：未做 UI、审批流、任务派发集成。

## 8. 真实模型调用与成本

- 本轮**没有调用任何付费模型 API 或在线 Worker**：没有 DeepSeek、Codex、Gemini、Antigravity 的实际请求；Gemini/Antigravity 新增预算为 0。
- 测试、demo、探针、证据采集全部由本机 Node.js 运行；无外部 API key、无付费 token。
- 仅只读抓取了 OpenAI 官方帮助页和开发者文档用于连接方式调查；未创建隧道、未登录/修改账号。
- **外部模型/Worker 成本：0**（不含当前对话平台自身的用量）。
- 未 push GitHub、未创建 Release、未操作真实赛事环境、未复制账号凭据。

## 9. 结论

K07 的可交付部分是“**可运行的只读本地 MCP 文件桥 + 每工程授权 + 即时撤销 + 路径/敏感过滤 + 索引/哈希 + 最小审计 + AgentHub 注册表适配 + 客户端协议兼容 + 完整文档与证据**”。

不可交付、也不应宣称的是“OS 级安全隔离”“彻底防住 Windows 路径竞态”“ChatGPT Plus 已可直接接入”“已支持写操作”。这些均明确标记为 BLOCKED / UNVERIFIED / NOT_REGISTERED。

## 10. 证据与复核

```powershell
cd <bundle>\tools\local_bridge
node scripts\build-manifest.mjs
node scripts\verify-manifest.mjs
```

- `SHA256SUMS.txt`：逐文件 SHA-256。
- `evidence/SOURCE_MANIFEST.json`：机器可读清单（构建后生成）。
- `evidence/RAW_TEST_LOG.txt`：43 项原始 TAP 输出。
- `evidence/TEST_RESULTS.json`：测试计数、探针 profile、能力矩阵。
- `evidence/MCP_TOOL_LIST.json`：15 个工具及 schema。
- `evidence/ENVIRONMENT.json`：Node/OS/主机名哈希/无隧道说明。
