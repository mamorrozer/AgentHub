# AgentHub 项目注册表接入

V2 以**只读适配器**的方式接入 AgentHub 面板项目注册表，不改 AgentHub、不改注册表、不派发任务、不执行工程代码。

## 1. 注册表位置与 schema

真实路径：

```
<AGENTHUB_RELEASE_ROOT>\panel\state\projects.json
```

schema：`agenthub.panel.projects/1`

```json
{
  "schema": "agenthub.panel.projects/1",
  "projects": [
    {
      "path": "projects/V14读书笔记统计",
      "display_name": "V14读书笔记统计",
      "goal": "……",
      "template_id": null,
      "created_at": "2026-12-01T11:17:44.584628+00:00",
      "registered": true
    }
  ]
}
```

| 字段 | 用途 |
|---|---|
| `path` | 相对 `releaseRoot` 的工程路径；不允许绝对路径、盘符、UNC、`..` |
| `display_name` | 展示名；空则退回相对路径 |
| `goal` | 只读展示，最多 500 字符 |
| `registered` | `false` 默认跳过；缺失按已注册处理 |
| `template_id` / `created_at` | V2 不消费，原样忽略 |

注意：`<AGENTHUB_ROOT>\BASELINE_REGISTRY.json` 的 schema 是 `agenthub.gateway.baseline-registry/1`，那是网关候选基线，**不是**项目注册表，不能混用。

## 2. 映射规则

1. 校验注册表路径和 `releaseRoot` 都是绝对 Windows 路径。
2. 读取 JSON，校验 schema。
3. `realpath(releaseRoot)` 得到真实根。
4. 对每个条目：
   - `registered === false` 且未开启 `includeUnregistered`：跳过，原因 `unregistered`。
   - 规范化相对路径；拒绝绝对路径、UNC、ADS、`..`、空路径。
   - `path.resolve(releaseRoot, rel)` 必须仍在 releaseRoot 内。
   - 用 canonical 小写路径去重；重复条目跳过，原因 `duplicate`。
   - `lstat` 必须是已存在普通目录，不能是符号链接/junction。
   - `realpath` 后仍必须在 releaseRoot 内。
   - 生成稳定 id：`<idPrefix>-<sha256(realPath 小写) 前 8 位>`，例如 `ah-1a2b3c4d`。
5. 超过 200 个工程直接报错，要求先收窄范围。

单条目失败只进入 `skipped`，不会让整份注册表失效；注册表本身不可读/JSON 损坏/schema 不对，则 `agentHub.enabled=true` 时整份策略 fail-closed。

## 3. 配置

```json
{
  "schema": "ah-lb.config/2",
  "projects": [],
  "agentHub": {
    "enabled": true,
    "registry": "D:\\AgentHub\\release\\AgentHub_V1.4_Personal\\panel\\state\\projects.json",
    "releaseRoot": "D:\\AgentHub\\release\\AgentHub_V1.4_Personal",
    "includeUnregistered": false,
    "idPrefix": "ah"
  }
}
```

每个映射工程默认：

- 一个根，alias 固定为 `project`；
- `readOnly: true`；
- 继承 `defaults.limits` / `defaults.filters`，可被 `agentHub.limits` / `agentHub.filters` 收紧；
- 索引默认开启，但受工程限制；
- 不额外授予写、删、执行能力。

## 4. 即时撤销

`PolicyStore` 的 revision 由**配置字节 + 注册表字节哈希**共同决定。以下变化会在下一次工具调用生效：

- 注册表新增/删除/改路径；
- `registered` 从 true 改为 false；
- 注册表文件被替换或清空；
- 配置里关闭 `agentHub.enabled`；
- 配置删除或改为 `projects: []`。

变化后旧 revision 失效：

- 进行中的调用返回 `E_REVOKED`，已读内容丢弃；
- 索引返回 `E_INDEX_STALE`，需要重新 `index_project`；
- `list_projects` 展示新映射和 `agentHub` 统计（总数、映射数、跳过数）。

## 5. 接入接口

模块：`src/agenthub-registry.mjs`

```js
import { loadAgentHubProjects } from './src/agenthub-registry.mjs';

const info = await loadAgentHubProjects({
  registryPath: 'D:\\AgentHub\\release\\AgentHub_V1.4_Personal\\panel\\state\\projects.json',
  releaseRoot: 'D:\\AgentHub\\release\\AgentHub_V1.4_Personal',
  includeUnregistered: false,
  idPrefix: 'ah'
});
// info.projects: [{ id, displayName, rootPath, source, registryRel, registered, goal }]
// info.skipped: [{ reason, message? }]
// info.revision: 注册表内容哈希
```

`src/policy.mjs` 已经把这个结果并入统一 `PolicyStore`；MCP 工具看到的是普通只读工程，不需要知道来源。

### 与 AgentHub 主线的合并边界

- 只新增 `src/agenthub-registry.mjs` 和配置字段，不修改 AgentHub 现有文件。
- 未来 AgentHub Dispatcher 需要工程清单时，可调用本模块或直接读取 `list_projects` 的 JSON；**不要**让本桥派发任务。
- 若主线也要接注册表，建议只复用 `normalizeRel`、canonical 去重和 `id` 生成规则，避免两套 id 漂移。
- 注册表、releaseRoot、配置、审计、索引任一落在授权根内，整份策略 fail-closed。

## 6. 预览命令

```powershell
node tools\agenthub-projects.mjs `
  --registry "<AGENTHUB_RELEASE_ROOT>\panel\state\projects.json" `
  --release-root "<AGENTHUB_RELEASE_ROOT>"
```

输出映射工程、跳过原因、revision 和总数；只读，不写注册表。

## 7. 已验证与未验证

已验证：

- 合成注册表：正常映射、`registered:false` 跳过、重复路径去重、绝对路径/`..` 拒绝、schema 错误、releaseRoot 外逃逸、符号链接目录拒绝；
- 配置变化和注册表变化触发 revision 变化；
- 注册表映射工程可被 `read_file` 读取，撤销后 `E_PROJECT`；
- 真实注册表只读预览（2026-12-02）：`totalEntries=11`、`mapped=4`、`skipped=7`（7 条均为工程目录不存在，`ENOENT`）；未写入注册表，未把真实路径写入证据文件。

未验证：

- AgentHub 主面板 UI 的联动、任务派发、审批流；
- 注册表并发写入时的原子性（读取方只保证 JSON 能解析；写入方不在本桥控制范围）；
- 真实注册表映射工程的实际文件读取（只做了预览，未授权读取真实项目内容）。
