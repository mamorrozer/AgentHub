# 权限管理（V2）

本文件说明**谁可以读什么、如何授权、如何撤销、配置坏了会怎样**。V2 的默认状态是“没有授权任何工程”。

## 1. 默认拒绝

- 启动时找不到 `config/projects.json`：工程数 0，所有文件工具返回 `E_PROJECT` 或 `E_POLICY`。
- 配置文件存在但 JSON 损坏：`failClosed=true`，`list_projects` / `get_server_info` 可诊断，文件工具全部 `E_POLICY`。
- 配置里某个工程根无效：该工程进入 `projectErrors`，不加载；其他工程不受影响。
- 配置/审计/索引/注册表路径落在任一授权根内：整份策略 `failClosed=true`，工程清空，防止把配置或审计当作项目文件读。

MCP 客户端**没有**授权工具。授权只能由本机管理员编辑配置文件完成。

## 2. 每个工程独立配置

schema：`ah-lb.config/2`。最小单工程示例：

```json
{
  "schema": "ah-lb.config/2",
  "revision": "manual-2026-12-02",
  "projects": [
    {
      "id": "notes",
      "displayName": "个人笔记（只读）",
      "readOnly": true,
      "roots": [
        { "alias": "notes", "path": "D:\\Projects\\Notes" }
      ],
      "limits": {
        "maxFileBytes": 1000000,
        "maxReadLines": 1500,
        "maxSearchResults": 100,
        "maxDepth": 8,
        "maxResponseBytes": 500000,
        "maxConcurrent": 4,
        "maxSearchMs": 3000,
        "maxScanFiles": 2000,
        "auditMaxBytes": 1000000
      },
      "filters": {
        "contentGuard": "deny",
        "denyNames": [".env.local"],
        "denyExtensions": [".pem", ".key"]
      },
      "index": {
        "enabled": true,
        "maxFiles": 2000,
        "maxTotalBytes": 33554432,
        "maxFileBytes": 4194304,
        "maxMs": 10000
      }
    }
  ],
  "defaults": {
    "limits": {},
    "filters": { "contentGuard": "deny" }
  },
  "agentHub": { "enabled": false }
}
```

### 字段约束

| 字段 | 约束 |
|---|---|
| `id` | `^[a-z0-9][a-z0-9_-]{1,31}$`，全局唯一 |
| `roots` | 1–8 个；字符串或 `{alias,path}`；alias 小写、工程内唯一 |
| 根路径 | 绝对路径、已存在、普通目录；不能是 junction/符号链接、盘符根、用户主目录、`C:\`、系统目录 |
| 根嵌套 | 同一工程的多根不能互相包含或相同 |
| `readOnly` | 只能为 `true`；缺省也按只读处理 |
| `limits` | 只能覆盖已知键，整数且在硬上限内 |
| `index.enabled` | 布尔；其他索引字段有独立上限 |
| 配置位置 | 必须在所有授权根之外 |

`roots` 的路径在加载时做 `realpath` 和逐组件检查；授权的是**真实目录**，不是别名。

## 3. 授权步骤

1. 复制 `config/projects.example.json` 为 `config/projects.json`（该文件默认被 `.gitignore` 忽略）。
2. 编辑 `projects[]`，只填写确实要暴露给 MCP 客户端的目录。
3. 运行校验：

   ```powershell
   node tools\policy-lint.mjs config\projects.json
   ```

4. 启动/重启客户端，使其重新拉起 `src/server.mjs`。
5. 在客户端调用 `list_projects`，确认 `id`、`roots`、`limits` 和 `failClosed`。

### 最小权限建议

- 一个工程只给一个最具体的工作目录，不给整个 `D:\` 或用户主目录。
- 用 `denyNames` / `denyExtensions` 补充项目特有的秘密文件名。
- 对只需要列目录的工程，关闭索引，减小 `maxDepth` 和 `maxScanFiles`。
- 不把 `.git`、`.ssh`、浏览器配置、凭据目录放进授权根。

## 4. 撤销与即时生效

撤销方式（任选其一）：

- 从 `projects[]` 删除该工程；
- 把 `projects` 改为 `[]`；
- 删除 `config/projects.json`（回到 0 工程）；
- 删除或移动授权根（下一次调用 `E_ROOT`）；
- 修改 `AH_LB_CONFIG` 指向空配置并重启客户端。

生效机制：

- 每次工具调用重新读取配置和可选注册表，计算 `policyRevision`（配置字节 + 注册表 hash，24 位 hex）。
- 调用开始时绑定 revision；返回前 `assertCurrent(revision)`。如果读取过程中配置被改，已读内容被丢弃，返回 `E_REVOKED`。
- 索引记录 `policyRevision`；授权变化后 `list_changes` / `search_index` 返回 `E_INDEX_STALE`，必须重新 `index_project`。
- 审计的 `rev` 字段记录当次 revision，可用于对账。

注意：已经返回给客户端的内容无法“收回”。撤销保证的是**后续调用**和**进行中的调用结果**不再放行。

## 5. 状态目录与审计

| 状态 | 默认位置 | 说明 |
|---|---|---|
| 配置 | `config/projects.json` | 不在授权根内 |
| 审计 | `var/audit.jsonl` | JSONL；轮转文件 `audit-*.jsonl` |
| 索引 | `var/index/<projectId>.json` | 只存路径、大小、mtime、SHA-256 |
| 证据 | `evidence/` | 测试日志、工具列表、环境、矩阵 |

环境变量：

- `AH_LB_CONFIG`（兼容 `AH_LB_POLICY`）
- `AH_LB_AUDIT`
- `AH_LB_INDEX_DIR`
- `AH_LB_HTTP_TOKEN`（HTTP 模式必填，至少 32 字符）
- `AH_LB_PORT`（默认 8767）
- `AH_LB_REPARSE_PROBE`（`fsutil` 时启用额外 reparse 探针）
- `AH_LB_AUDIT_MAX`（审计单文件轮转阈值）

审计字段是**最小化**的：时间、revision、传输、请求短哈希、客户端短哈希、工具、工程、决策、状态、目标哈希（工程 + 相对路径）、查询短哈希、错误码、字节数、SHA-256、耗时。它不记录正文、原始路径、原始请求 id 或 Bearer token。

## 6. 限制与硬上限

默认值与硬上限（部分）：

| 限制 | 默认 | 硬上限 |
|---|---:|---:|
| `maxFileBytes` | 2 MB | 8 MB |
| `maxReadLines` | 2000 | 5000 |
| `maxSearchResults` | 200 | 500 |
| `maxDepth` | 12 | 32 |
| `maxResponseBytes` | 1 MB | 4 MB |
| `maxConcurrent` | 8 | 32 |
| `maxSearchMs` | 5000 | 30000 |
| `maxScanFiles` | 5000 | 20000 |
| `auditMaxBytes` | 1 MB | 16 MB |

工程配置只能在该硬上限内收紧，不能突破。读取按字节和行数截断，并在响应中标记 `truncated`。

## 7. AgentHub 注册表授权

`agentHub.enabled=true` 时，V2 会只读解析 AgentHub 面板项目注册表，把已注册工程作为独立只读工程加入。注册表本身的改动也会改变 revision，从而即时撤销旧授权。

```json
"agentHub": {
  "enabled": true,
  "registry": "D:\\AgentHub\\release\\AgentHub_V1.4_Personal\\panel\\state\\projects.json",
  "releaseRoot": "D:\\AgentHub\\release\\AgentHub_V1.4_Personal",
  "includeUnregistered": false,
  "idPrefix": "ah"
}
```

注册表路径、releaseRoot、配置、审计、索引都必须在授权根之外；否则 fail-closed。详见 `docs/AGENTHUB_INTEGRATION.md`。

## 8. 故障排查

| 现象 | 检查 |
|---|---|
| 全部 `E_PROJECT` | 配置是否存在、`projects` 是否为空、客户端是否指向正确 `AH_LB_CONFIG` |
| `E_POLICY_CONFIG` | JSON 是否合法、schema 是否为 `ah-lb.config/2` |
| `E_POLICY_STATE` | 配置/审计/索引/注册表是否被放进了授权根 |
| `E_ROOT` | 根是否存在、是否 junction/符号链接、是否盘符根/用户主目录/系统目录 |
| `E_REPARSE_ESCAPE` | 根内是否有链接指向根外 |
| `E_REVOKED` | 读取期间配置被改；重试并确认新授权 |
| `E_INDEX_STALE` | 重新 `index_project` |
| HTTP 401 | `AH_LB_HTTP_TOKEN` 缺失或不是至少 32 字符 |
| HTTP 403 | Host/Origin 不是 loopback |
