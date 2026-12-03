# 架构与信任边界

## 1. 组件

```
MCP 客户端（Claude/Cursor/VS Code/自研）
        │  STDIO 或 127.0.0.1 HTTP + Bearer
        ▼
src/server.mjs        传输：行分隔 JSON、HTTP 头/Origin/Host/大小校验
        ▼
src/mcp.mjs           15 个只读工具、协议 dispatch、审计包装、撤销复核
        ├── src/policy.mjs         配置加载、工程授权、revision、fail-closed
        │      └── src/agenthub-registry.mjs   只读注册表适配
        ├── src/safe-path.mjs      根校验、路径规范化、链接/硬链接/reparse、稳定读取
        ├── src/filters.mjs        名称/扩展/路径/内容敏感规则
        ├── src/indexer.mjs        索引、增量、索引搜索、哈希复核
        └── src/audit.mjs          JSONL 最小化审计、轮转、聚合
```

零第三方依赖，Node 标准库。

## 2. 一次读取的数据流

1. 客户端发 `tools/call`。
2. 传输层校验来源（HTTP 时校验 Bearer/Host/Origin/头/体大小）。
3. `mcp.mjs` 取 `PolicyStore.snapshot()`，得到本次 revision 和工程。
4. 解析 `project`、`root`、`path`；`safe-path` 做词法、逐组件、realpath、身份检查。
5. `filters` 检查名称/路径；读取后再做内容守卫。
6. `readStable` 打开文件、比对 `fstat`、按字节上限读取、再次比对。
7. 返回前 `assertCurrent(revision)`；配置或注册表变了就丢弃结果，返回 `E_REVOKED`。
8. 审计写一条记录：目标用工程 + 相对路径哈希，不写原文；正文不写。

## 3. 状态边界

| 路径 | 谁写 | 内容 |
|---|---|---|
| `config/projects.json` | 本机管理员 | 授权配置；默认不存在 |
| `var/audit.jsonl` | 服务 | 最小化审计；轮转保留 |
| `var/index/<id>.json` | 服务 | 路径/大小/mtime/SHA-256，不存正文 |
| `var/proposals/` | 未来写服务 | **本轮不存在** |
| `evidence/` | 验收脚本 | 测试日志、工具列表、环境、矩阵 |

配置、审计、索引、注册表路径必须在所有授权根之外；否则整份策略 fail-closed。

## 4. 信任边界

信任：

- 本机管理员编辑的配置文件；
- 本机操作系统和 Node 运行时；
- 客户端传输的完整性（STDIO 本地管道 / loopback HTTP）。

不信任：

- MCP 客户端传来的路径、工程名、查询、文件内容；
- 授权目录中的任何文件内容（按不可信数据处理，可能含提示注入）；
- 授权目录中的链接、junction、硬链接、reparse point；
- 远程网络（本桥不暴露公网）。

明确不提供：

- OS 级隔离；
- 写/删/执行；
- 公网、隧道、OAuth；
- 任务派发；
- 账号或注册表修改。

## 5. 只读保证

- 工具目录只有读、列、搜、索引、哈希、审计聚合。
- 唯一写盘是服务状态目录（审计、索引），且路径被检查为授权根之外。
- 没有 Shell、子进程执行（唯一外部进程是可选 `fsutil reparsepoint query`，只读）。
- 不修改真实项目文件、AgentHub 面板、SQLite、注册表、ACL 或全局 AI 配置。

## 6. 部署形态

- 单进程，按客户端拉起；无服务安装、无开机启动、无计划任务。
- STDIO 默认；HTTP 需显式启动并设置 token。
- 端口仅 `127.0.0.1`，无公网绑定。
- 日志写 stderr；stdout 只放 JSON-RPC。

## 7. 扩展点

- 新只读工具：在 `mcp.mjs` 注册，复用 `resolveTarget` + `readStable` + 审计包装；必须补负向测试。
- 新过滤规则：在 `filters.mjs` 增加高置信度模式，避免把普通文本误判为秘密。
- AgentHub 主线接入：复用 `agenthub-registry.mjs` 的路径规范化和 id 生成；不要复制一套。
- 写能力：独立工作区、独立审批链路，见 `docs/WRITE_DESIGN.md`；不混入本只读服务。
