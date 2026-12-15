# R17-E06 国内模型与 Agent Runtime 资源调查

- 项目：`D:\AgentHub`
- 独立 worktree：`D:\AgentHub\dev\r17-e06-domestic-discovery`
- 分支：`r17/e06-domestic-discovery`
- 基线：`c2edd6de5f4a09859710035ccd803cec22b6710c`
- 调查时间：2026-12-15（Asia/Shanghai）
- 结论口径：`PASS / FAIL / BLOCKED / UNVERIFIED / UNKNOWN`；没有真实请求证据的能力一律不写成已验证。

## 0. 结论（先读）

1. **可以进入 E02 建模的 Model-only 资源有 3 个**：DeepSeek 官方 API、腾讯混元 TokenHub、火山方舟豆包 Seed API。三者都有官方文档、真实 `model_id`、上下文/输出限制和价格证据；三者的 API Key 与余额都未验证，不能自动调度。
2. **本机可验收的 Agent Runtime 有 2 个**：WorkBuddy CN（CodeBuddy Code，内置 2.185.0 / npm 2.188.0）与豆包 CLI 2.38.2。两者都支持 headless 与 ACP；但登录、文件编辑/Shell 权限、额度查询和真实请求均未完成验收。
3. **DeepSeek 还有一个未配置的宿主通道**：Claude Code 2.1.140 已安装，但没有观察到 DeepSeek 的 Anthropic 端点配置；只有配置并跑通一次只读请求后才能算候选。
4. **本机发现 6 个本地 HTTP 模型目录/网关接口，全部标记 `DO_NOT_INTEGRATE`**：8788 / 8789 / 8790 / 8791 / 8792 以及 3000 管理网关。它们分别属于非官方桌面令牌代理、浏览器会话转发、第三方免费额度代理或带 Bearer 的管理网关，越过凭据/计费边界，不能接入 E02。
5. **本机没有独立的混元 CLI、Ollama、LM Studio、通义、Trae、灵码、Comate、MarsCode、CodeArts 等客户端**。混元只能走 TokenHub API，或通过 WorkBuddy CN 的内置模型间接使用。
6. **E02 可直接消费的描述符**在 `config/r17_e06_domestic_resources.json`：8 个资源、41 个模型、11 条 `catalog_services`、6 条本地 HTTP 观察。`catalog_services` 全部 `availability=UNKNOWN`、`execution.verified=false`、`auto_executable=false`，导入后不会自动启用任何适配器。

**当前总状态：`BLOCKED`（存在未支持但可达的本地通道），`integration_ready=false`，`safe_to_enable=false`。**

## 1. 范围、方法与边界

### 1.1 本轮做了什么

- 阅读官方文档：DeepSeek 模型/价格/模型列表/JSON/工具调用；WorkBuddy / CodeBuddy Code 的 headless、环境变量、ACP、发布说明；WorkBuddy CN 定价与积分；豆包 CLI 命令参考、安装/登录、模型目录；混元 Hy API 指南、TokenHub Chat Completions 与结构化输出；火山方舟模型列表、Seed 2.1、批量推理、`arkcli usage`。
- 只读 CLI 探针：`--version`、`--help`、`doubao auth status`、`doubao model list --json`、`codebuddy -v`、`claude --version`。**没有执行 `-p` / `--print` / 任何生成请求。**
- 只读 HTTP 探针：对本地端点执行 `GET /v1/models`，不发送 `Authorization`，不发送请求体，不写任何配置。
- 只读安装记录：文件版本、版本目录、可执行文件 SHA-256、npm 包版本、模型目录文件。
- 没有读取账号凭据、Cookie、令牌缓存、浏览器配置或账号数据库；没有修改任何客户端安装；没有尝试绕过计费或账号限制。

### 1.2 明确没有做的事

- 没有发送真实模型请求，所以任何 `auth=VERIFIED`、`usage`、`file_edit=PASS` 都不存在。
- 没有把本地代理接入 AgentHub，也没有把代理的令牌/请求头逻辑复制进代码。
- 没有把发现结果合并进默认 `config/model_resources.json`；E02 需要显式导入并完成验收后才可启用。
- 没有启动 `codebuddy --serve`、`doubao --service-start` 或任何常驻服务。

## 2. 国内资源能力矩阵

### 2.1 Model-only 模型服务

以下 3 个资源都只提供 HTTP 模型通道（OpenAI / Anthropic / Responses），不提供 MCP、ACP 或 CLI Agent Runtime。

| 资源 | 真实 `model_id` | 上下文 / 最大输出 | 工具 / 结构化 | 异步 | 认证（本轮） | 计费 / 额度 | 结论 |
|---|---|---|---|---|---|---|---|
| DeepSeek 官方 API | `deepseek-flash` | 1,048,576 / 393,216 | Tool Calls；JSON Output | 未发现 Batch API（UNKNOWN） | API Key：UNVERIFIED | PAYG；高峰 2/8 元每百万 tokens；空闲 1/4；`GET /user/balance` | `MODEL_ONLY_READY` |
| DeepSeek 官方 API | `deepseek-v4-pro` | 1,048,576 / 393,216 | Tool Calls；JSON Output | UNKNOWN | API Key：UNVERIFIED | PAYG；高峰 9/27；空闲 4.5/13.5 | `MODEL_ONLY_READY` |
| 混元 TokenHub | `hy4-flash` | 1,048,576 / 65,536 | Tool Calls；`json_schema` | 未发现 Batch API（UNKNOWN） | API Key：UNVERIFIED | PAYG；0.5/2；缓存命中 0.02；控制台查额度 | `MODEL_ONLY_READY` |
| 混元 TokenHub | `hy4` | 1,048,576 / 65,536 | Tool Calls；`json_schema`；视觉 | UNKNOWN | API Key：UNVERIFIED | PAYG；6/18；缓存命中 0.3 | `MODEL_ONLY_READY` |
| 混元 TokenHub | `hy4-preview` | 1,048,576 / 65,536 | Tool Calls；`json_schema`；纯文本 | UNKNOWN | API Key：UNVERIFIED | 价格 UNKNOWN | `MODEL_ONLY_READY` |
| 混元 TokenHub | `hy3` | 262,144 / 131,072 | Tool Calls；`json_schema`；纯文本 | UNKNOWN | API Key：UNVERIFIED | 价格 UNKNOWN | `MODEL_ONLY_READY` |
| 火山方舟 | `doubao-seed-2-1-pro-260915` | 1,048,576 / 262,144 | Tool Calls；`json_schema`；文本/图/视频；GUI | Batch 支持 | API Key：UNVERIFIED | PAYG；6/30；Batch 3/15；`arkcli usage` | `MODEL_ONLY_READY` |
| 火山方舟 | `doubao-seed-2-1-lite-260915` | 1,048,576 / 262,144 | Tool Calls；`json_schema`；多模态 | Batch 支持 | API Key：UNVERIFIED | 价格 UNKNOWN | `MODEL_ONLY_READY` |
| 火山方舟 | `doubao-seed-2-1-turbo-260628` | 262,144 / 262,144 | Tool Calls；`json_schema`；多模态 | Batch 支持 | API Key：UNVERIFIED | PAYG；3/15 | `MODEL_ONLY_READY` |
| 火山方舟 | `doubao-seed-evolving` | UNKNOWN（文档冲突 256K/1024K） | Tool Calls；`json_schema`；多模态 | **不支持 Batch** | API Key：UNVERIFIED | PAYG；6/30 | `MODEL_ONLY_READY` |
| 火山方舟 | `doubao-seed-2-0-lite-260428` | 262,144 / 131,072 | Tool Calls；`json_schema`；多模态 | Batch 支持 | API Key：UNVERIFIED | 0.6–1.8 / 3.6–10.8 | `MODEL_ONLY_READY` |

补充：

- DeepSeek 中文价格页把 `deepseek-flash` 标为 **DeepSeek-V4.1-Flash-1214**；英文页仍有 `1017` 的旧版本号，属于官方文档本地化漂移。以中文页和 `/models` 的 `context_window=1048576`、`max_output_tokens=393216` 为准，版本号本身仍应在上线前复核。
- 混元 `hy4` 与 `hy4-flash` 都支持视觉；`hy4-preview` 的公开系统卡写的是纯文本输入，故标为纯文本。
- 火山方舟 `doubao-seed-evolving` 的上下文在“模型列表”和“Seed 2.1”两页存在 256K/1024K 冲突，按规则保留 `UNKNOWN`，不猜。

### 2.2 Agent Runtime

| Runtime | 版本 / 证据 | 可选模型 | 文件 / Shell | MCP / ACP / HTTP | 登录（本轮） | 额度 | 结论 |
|---|---|---|---|---|---|---|---|
| WorkBuddy CN / CodeBuddy Code（内置） | 2.185.0；SHA-256 `408F5F2D…BD797`；桌面文件版本 5.12.3，版本目录 5.13.1 | `auto`, `glm-5v-turbo`, `glm-5.1`, `glm-5.0-turbo`, `glm-5.0`, `glm-4.7`, `kimi-k2.5`, `minimax-m2.7`, `deepseek-v3-2-volc` | 有工具，headless 下需 `-y` 才能执行需授权操作；本轮未验证 | MCP：`--mcp-config`；ACP：`--acp` stdio；HTTP：`--serve` REST/ACP over SSE | UNKNOWN（无 auth status 命令） | 订阅积分；体验版 500/月；99/199/999 元档；与腾讯文档/ima/网盘共享 | `RUNTIME_CANDIDATE` |
| WorkBuddy CN / CodeBuddy Code（npm 官方） | 2.188.0；`@tencent-ai/codebuddy-code` | `fast-model`, `balanced-model`, `primary-model`, `deep-model` | 同上 | 同上 | UNKNOWN | 同上 | `RUNTIME_CANDIDATE` |
| 豆包 CLI | 2.38.2；SHA-256 `BD4CEBC2…01AB4`；19 个模型 | `person-deepseek-v4-1-flash-261017`（默认）、`seed-2-2-preview`、`seed-lite-7b`、`person-glm-5-4`、`person-qwen4-max`、Kimi K3.1/K3、GLM 5.3、DeepSeek V4 Pro、Qwen 3.8、MiniMax M4、Step 5、MiMo V2.6、`4`（Doubao 2.1 Turbo）、`9`（Auto） | 文件/Shell：UNKNOWN（B08 未跑真实 `-p`） | ACP：`acp serve` / `--acp` stdio；无 MCP；`--service-start` 后台服务 | **LOGGED_IN_LOCAL_STATUS**（`auth status`；未跑 `--verify`） | 账单来源与余额 UNKNOWN | `RUNTIME_CANDIDATE` |
| Claude Code + DeepSeek | Claude Code 2.1.140 | `deepseek-flash`, `deepseek-v4-pro` | 宿主支持文件/Shell；本轮未配置 | MCP 客户端；无 ACP | 未配置 | PAYG（DeepSeek） | `NOT_CONFIGURED` |
| WorkBuddy CN 桌面端 | 5.12.3 | 由客户端决定 | GUI 内可编辑文件/执行；不可无人值守 | GUI | UNKNOWN | 共享积分；只能在个人中心查看 | `MANUAL_HANDOFF` |

关键发现：

- **WorkBuddy 安装布局不一致**：`codebuddy-wb` shim 指向非版本化的 `resources/app.asar.unpacked/cli/...`，实际文件在 `versions/5.13.1/resources/...`；该 shim 在本机不可用。可靠入口是官方 npm `2.188.0` 或版本化目录中的内置 `2.185.0`。本轮不修改客户端安装。
- **WorkBuddy 模型标识漂移**：2.185.0 的 `--help` 列出具体模型 ID；2.188.0 只列出四个别名。E02 不能把 2.185.0 的列表直接当成 2.188.0 的可用 ID，必须解析 `models.json` 或产品配置。
- **豆包 CLI 的默认模型是 `person-deepseek-v4-1-flash-261017`**，说明它本身就是多模型 Agent Runtime，不是“只能调用豆包模型”的客户端。
- **豆包登录状态可本地确认但未做在线验证**：`doubao auth status` 返回已登录；官方安装指南要求用 `doubao auth status --verify` 做在线校验。本轮为避免会话恢复/网络副作用，未执行 `--verify`，因此 `auth.state` 仍为 `UNVERIFIED`。
- **WorkBuddy headless 的 `-y` 是硬约束**：官方 headless 文档明确说，非交互模式下执行文件读写、命令执行、网络请求等需要 `-y`，否则会被阻断；仅 `-y` 时 HIGH/CRITICAL 仍可能要求确认。E06 不把 `-y` 作为可用方案，文件编辑必须另找非绕过式的权限策略（ACP 逐次审批或显式工具白名单），并通过验收。

### 2.3 本地 HTTP 模型接口（全部不接入）

| 端点 | 模型数 | 观察到的模型样例 | 性质 | 结论 |
|---|---:|---|---|---|
| `127.0.0.1:8788/v1/models` | 31 | `deepseek-v4.1-flash`, `hy4flash`, `glm-5.3`, `kimi-k3.1-pro`, `minimax-m3.1-flash`, `step-5` | 非官方 `wb-proxy`；README 记录其从桌面端读取令牌并改写上游身份头 | `DO_NOT_INTEGRATE` |
| `127.0.0.1:8789/v1/models` | 2 | `doubao-web`, `doubao-web-deepthink` | 豆包 Web 浏览器/桌面会话转发 | `DO_NOT_INTEGRATE` |
| `127.0.0.1:8790/v1/models` | 6 | `deepseek-v4.1-flash`, `deepseek-v4-pro`, `hy4flash`, `glm-5.3-flash` | 非官方 WorkBuddy shim | `DO_NOT_INTEGRATE` |
| `127.0.0.1:8791/v1/models` | 1 | `deepseek-v4.1-flash-ms` | ModelScope 第三方免费额度代理 | `DO_NOT_INTEGRATE` |
| `127.0.0.1:8792/v1/models` | 5 | `doubao-web`, `person-deepseek-v4-1-flash-261017`, `person-glm-5-4` | CDP/浏览器会话 relay v6 | `DO_NOT_INTEGRATE` |
| `127.0.0.1:3000/v1/models` | 0（HTTP 401） | — | 需要 Bearer 的管理网关，不是模型目录 | `DO_NOT_INTEGRATE` |

不接入的理由不是“模型不够好”，而是**通道不合法/不可控**：

- 8788/8790 依赖从桌面客户端提取账号令牌，并改写上游渠道头；这越过凭据边界，也可能绕过客户端渠道限制。
- 8789/8792 是浏览器/桌面会话自动化，账号会话、页面结构和条款都可能变化。
- 8791 是第三方免费额度代理，额度归属、限流和条款不在 AgentHub 控制内。
- 3000 是管理网关，未授权时只返回 401；即使拿到令牌，也不是受支持的模型目录。

## 3. 各通道接入方案

### 3.1 DeepSeek 官方 API（Model-only，优先）

- Base URL：`https://api.deepseek.com`（OpenAI 兼容）；`https://api.deepseek.com/anthropic`（Anthropic 兼容）。
- 模型：`deepseek-flash`（默认候选）、`deepseek-v4-pro`（复杂审查）。
- 认证：`DEEPSEEK_API_KEY` 只从 secret store 注入，不能进 argv、日志、测试夹具。
- 只读核验：`GET /models`；余额：`GET /user/balance`。
- 能力：Tool Calls、JSON Output、Responses API、Anthropic API；`deepseek-flash` 支持图像理解；最大输出 384K。
- 计费：PAYG，高峰/空闲两档；缓存命中显著便宜；余额查询官方支持。
- 接入建议：E02 先做 **text-only 的只读审查/摘要/结构化抽取**；不要把它包装成“可编辑文件的 Agent”。真实请求一次，记录 usage 与 request id，不自动重试。
- 未决：JSON Schema 严格模式、Batch/异步、账号级并发限制。

### 3.2 腾讯混元 TokenHub（Model-only）

- Base URL：`https://tokenhub.tencentmaas.com/v1`。
- 模型：`hy4-flash`（高频、低成本）、`hy4`（复杂任务、视觉）、`hy4-preview`、`hy3`。
- 协议：OpenAI Chat Completions、OpenAI Responses、Anthropic Messages；`response_format` 支持 `json_schema`。
- 只读核验：`GET /v1/models` 需要 Bearer API Key；本轮未执行。
- 计费：PAYG；`hy4-flash` 0.5/2 元每百万 tokens，缓存命中 0.02；`hy4` 6/18；额度在控制台查看，未发现机器可读余额接口。
- 接入建议：适合高频办公文档、截图/表格/图表抽取、Agent 规划；没有发现 Batch API，批量任务只能顺序调用。
- 未决：`hy4-preview`/`hy3` 价格、Batch/异步、账号限流。

### 3.3 火山方舟豆包 Seed（Model-only）

- Base URL：`https://ark.cn-beijing.volces.com/api/v3`。
- 模型：`doubao-seed-2-1-pro-260915`、`doubao-seed-2-1-lite-260915`、`doubao-seed-2-1-turbo-260628`、`doubao-seed-evolving`、`doubao-seed-2-0-lite-260428`。
- 能力：文本/图/视频理解、Tool Calls、`json_schema`、Batch；`doubao-seed-evolving` 不支持 Batch。
- 计费：Pro 6/30，Turbo 3/15，Lite/Mini 有区间价；Batch 为 list price 的 50%。
- 额度：官方 `arkcli usage balance` / `usage plan` 可查；本机未安装 `arkcli`，所以“支持”是文档事实，不是本机已验证。
- 接入建议：Pro 用于复杂 Coding/Agent/长链路；Lite/Turbo 用于规模化结构化抽取；Batch 用于离线任务，必须单独验收。
- 未决：`arkcli` 安装与账号授权、Batch 端点细节、`doubao-seed-evolving` 上下文冲突。

### 3.4 WorkBuddy CN / CodeBuddy Code（Agent Runtime）

**入口选择**

1. 优先用官方 npm 包 `@tencent-ai/codebuddy-code` 2.188.0 的 `bin/codebuddy`（Node 直接执行）。
2. 或者用 WorkBuddy 安装目录 `versions/<version>/resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs` 2.185.0。
3. 不要依赖 `codebuddy-wb` 的旧 shim；它在本机指向不存在的非版本化路径。
4. 不要修改客户端安装目录、更新器或 `models.json`。

**Headless**

命令形态（本轮未执行）：

```text
codebuddy -p "<task>" --output-format json --model <model-id>
```

- 不加 `-y` / `--dangerously-skip-permissions`；先跑纯文本、只读任务，确认工具是否被阻断。
- 如果需要只读工具，先尝试 `--tools Read,Grep,Glob` + 默认权限；若仍被阻断，改用 ACP 逐次审批，而不是开 `-y`。
- 文件编辑/Shell 在本轮是 `UNVERIFIED_REQUIRES_PERMISSION`；在非绕过策略下跑通之前，E02 不得声明支持。
- `--json-schema` 可用于结构化输出；这是 CLI 真实暴露的参数，不是推测。

**ACP / HTTP**

- `codebuddy --acp`：stdio + ndJsonStream；`--acp-transport streamable-http` 可走 HTTP。
- `codebuddy --serve`：HTTP server（Web UI、REST、ACP over SSE）；默认 `--auth password`。
- **绝不使用 `--auth none`**：帮助文本明确说它允许任何本地进程执行命令、读写文件。
- 只绑定 `127.0.0.1`；测试后停止服务；不持久化密码。

**模型 ID**

- 2.185.0 帮助列出 9 个具体 ID；2.188.0 只列 4 个别名。
- `CODEBUDDY_MODEL` 的文档要求 ID 必须存在于 `models.json`；E02 应先解析该文件/产品配置，再固定模型。
- 中国版环境变量：`CODEBUDDY_INTERNET_ENVIRONMENT=internal`；只有在官方要求时设置，不写进仓库。

**额度**

- 订阅积分，体验版 500/月，标准版 99、高级版 199、旗舰版 999 元/月；积分与腾讯文档、ima、腾讯网盘共享。
- CLI 没有额度查询命令；只能在个人中心看余额和消耗明细。E02 必须把“余额未知”当作阻断，而不是 0 或无限。

### 3.5 豆包 CLI（Agent Runtime）

**Headless**

命令形态（本轮未执行）：

```text
doubao -p "<task>" --output-format json --model <model-id> --effort high --permission-mode ask_always
```

- 不使用 `always_allow`、`-y`、`--dangerously-bypass-approvals-and-sandbox`。
- 先跑纯文本、只读任务；文件/Shell 仍为 `UNKNOWN`，B08 只做了静态和合成测试，没有真实 `-p` 运行。
- `--output-format json` 的结果信封可用于 usage/结果解析；`--json-schema` 不在 CLI 帮助中，结构化输出只有 JSON 信封，不是 schema 约束。
- `--resume <session-id>` 可续会话；不要在不了解会话归属时复用。

**ACP**

- `doubao acp serve` / `doubao --acp`：ACP v1 JSON-RPC over stdio。
- 默认“逐次审批有副作用的工具”；这是比 `-p` 更合适的审批桥。
- ACP 的权限模式包括 `default / auto / plan / bypass_permissions`；**绝不使用 `bypass_permissions` 或 `-y`**。
- 需要先 `doubao login`；登录/退出后重启 ACP 连接。
- 注意证据等级：ACP 由本机 `--help` / `acp serve --help` 暴露，公开帮助中心的命令参考没有列出 ACP；接入前必须按 CLI 版本锁定，不能把它当成长期稳定契约。

**模型与额度**

- `doubao model list --json` 是只读目录接口，已确认 19 个模型；默认 `person-deepseek-v4-1-flash-261017`。
- 模型目录不提供上下文窗口；`context_window` 必须保持 UNKNOWN，除非后续从官方文档或响应中核实。
- 额度/账单来源未知；`--service-start` 是后台服务任务，不是额度查询，也不应在无人值守时启用。

### 3.6 Claude Code + DeepSeek（未配置，仅方案）

- Claude Code 2.1.140 已安装，但本机没有用户级 `ANTHROPIC_BASE_URL`，也没有观察到 DeepSeek 配置。
- 方案：`ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic` + DeepSeek key；用一次只读 `claude -p` 验证返回的模型版本。
- 在这之前，E02 只能把它标为 `NOT_CONFIGURED`，不能因为 `claude.exe` 存在就当成可用 Runtime。

### 3.7 本地 HTTP（禁止接入）

- 不把 8788/8789/8790/8791/8792/3000 写入任何适配器、环境变量或默认端点。
- 不复制代理的令牌提取、请求头改写、浏览器会话复用逻辑。
- 如果未来要重新评估，至少需要：官方书面支持的接口、明确的账号授权、无令牌提取、无渠道头改写、可审计的计费、owner 的显式书面批准。当前不满足任何一条。

## 4. 官方资料与版本证据

| 资料 | 关键事实 | 观察日期 |
|---|---|---|
| [DeepSeek 模型 & 价格（中文）](https://api-docs.deepseek.com/zh-cn/quick_start/pricing) | `deepseek-flash` = V4.1-Flash-1214；1M 上下文/384K 输出；高峰 2/8，空闲 1/4；`deepseek-v4-pro` 9/27 | 2026-12-15 |
| [DeepSeek 获取模型列表](https://api-docs.deepseek.com/zh-cn/api/list-models) | `deepseek-flash` 的 `context_window=1048576`、`max_output_tokens=393216`、输入模态 text/image | 2026-12-15 |
| [DeepSeek JSON Output](https://api-docs.deepseek.com/zh-cn/guides/json_mode) / [Tool Calls](https://api-docs.deepseek.com/zh-cn/guides/tool_calls) | 支持 JSON Output 与 Tool Calls | 2026-12-15 |
| [WorkBuddy Headless](https://www.workbuddy.ai/docs/cli/headless) | `-p`、`--output-format json/stream-json`、`--resume`；非交互工具操作需要 `-y` | 2026-12-15 |
| [WorkBuddy 环境变量](https://www.workbuddy.ai/docs/cli/env-vars) | 中国版 `CODEBUDDY_INTERNET_ENVIRONMENT=internal`；`CODEBUDDY_MODEL` 的 ID 必须存在于 `models.json` | 2026-12-15 |
| [WorkBuddy CodeBuddy Code 文档](https://www.workbuddy.ai/docs/cli/README) | 安装 `@tencent-ai/codebuddy-code`；MCP、ACP、headless | 2026-12-15 |
| [WorkBuddy v2.191.1 发布说明](https://www.workbuddy.ai/docs/cli/release-notes/v2.191.1) | 文档最新版本 2.191.1；本机 2.188.0，存在版本漂移 | 2026-12-15 |
| [WorkBuddy CN 定价](https://www.workbuddy.cn/pricing) | 体验版 500 积分/月；标准 99、高级 199、旗舰 999 元/月 | 2026-12-15 |
| [WorkBuddy 积分说明](https://www.workbuddy.cn/docs/workbuddy/Buddy-One/Credits) | 积分与腾讯文档、ima、腾讯网盘共享；个人中心查看余额 | 2026-12-15 |
| [豆包 CLI 命令参考](https://www.doubao.com/work/docs/zh-cn/articles/376493082444-cli-commands) | `-p`、`--model`、`--effort`、`--permission-mode`、`--service-start`、`--resume` | 2026-12-15 |
| [豆包 CLI 安装/登录指南](https://www.doubao.com/work/docs/zh-cn/articles/247733152152-install-cli-agent) | `auth status --verify` 是官方登录验证方式 | 2026-12-15 |
| [混元 Hy API 指南](https://intl.cloud.tencent.com/zh/document/product/1300/80695) | `hy4-flash` 1M/960K/64K；`hy4` 视觉；`hy3` 256K | 2026-12-15 |
| [TokenHub 混元调用指南](https://cloud.tencent.com/document/product/1823/132252) | OpenAI 兼容；`response_format json_schema`；工具调用 | 2026-12-15 |
| [火山方舟模型列表](https://docs.volcengine.com/docs/ark/model-list?lang=zh) | Seed 2.1 Pro/Lite 1M 上下文；Turbo 256K；结构化输出 | 2026-12-15 |
| [火山方舟 Seed 2.1](https://www.volcengine.com/docs/82379/2549861?lang=zh) | 文本/图/视频；Batch；`doubao-seed-evolving` 不支持 Batch | 2026-12-15 |
| [火山方舟模型广场](https://ai.volcengine.com/model) | Pro 6/30、Turbo 3/15、Lite/Mini 区间价 | 2026-12-15 |
| [火山方舟用量与诊断](https://ark.volcengine.com/region:cn-beijing/docs/usage-and-diagnostics) | `arkcli usage balance` / `usage plan` | 2026-12-15 |

本机版本证据：

- Node `v22.23.2`；Python `3.13.16`。
- WorkBuddy 桌面文件版本 `5.12.3`，安装版本目录 `5.13.1`；内置 CLI `2.185.0`，SHA-256 `408F5F2DCDB20DBA3EB5DEC7FEC0E095103DCF7D869EE27BE708B4DB9A7BD797`。
- 官方 npm `@tencent-ai/codebuddy-code` `2.188.0`。
- 豆包 CLI `2.38.2`，SHA-256 `BD4CEBC2F79EF92D3844D21702D82E9267915FB30E220972B754540908C01AB4`；`model list --json` 返回 19 个模型。
- Claude Code `2.1.140`。
- `arkcli`、`hunyuan`、`ollama`、`lms`、`qwen`、`trae`、`lingma`、`comate`、`marscode`、`codearts` 均为 `NOT_FOUND`。

## 5. 推荐任务类型

| 资源 | 推荐 | 不推荐 | 理由 |
|---|---|---|---|
| DeepSeek `deepseek-flash` | 长文档/仓库只读审查、日志归因、测试失败摘要、JSON 抽取、双语注释 | 文件编辑、Shell、无人值守重试 | 1M 上下文 + 低价 + JSON/工具；但它是 Model-only |
| DeepSeek `deepseek-v4-pro` | 架构审查、复杂补丁审查、长上下文对比 | 高频批量便宜任务 | 更贵（9/27），用于高价值推理 |
| 混元 `hy4-flash` | 高频办公文档、截图/表格抽取、PPT/表格修复建议 | 需要 Batch 折扣的离线任务 | 0.5/2 极低成本 + 1M + 视觉；无 Batch 证据 |
| 混元 `hy4` | 复杂 Agent 规划、长文档、视觉理解 | 极高频低成本场景 | 6/18，能力更强 |
| 豆包 Seed 2.1 Pro | 复杂 Coding、长链路 Agent、GUI/视频理解、结构化抽取 | 无 | 1M + 工具 + Batch；按量计费 |
| 豆包 Seed 2.1 Lite/Turbo | 规模化生产、成本敏感的结构化任务 | 最难的长链路任务 | 成本更低，能力略低 |
| WorkBuddy CN | 本地代码解释/审查、日志分析、JSON Schema 抽取、视觉（GLM-5V） | 未验收的文件编辑/Shell；无人值守高额度任务 | 有真实文件工具 + ACP；但权限和额度未验收 |
| 豆包 CLI | 只读仓库分析、文本生成、模型横评、会话续接、ACP 审批实验 | 未验收的文件编辑/Shell；`always_allow`；无人值守 `--service-start` | 19 个模型 + 已登录；但真实请求和额度未验证 |
| Claude Code + DeepSeek | 配置后的只读审查/A-B 对比 | 当前直接使用 | 端点未配置 |
| WorkBuddy 桌面端 | 人工登录、积分查看、订阅购买、产物目检 | GUI 自动化、无人值守 | 人工交接资源 |

## 6. 真实验收前置条件

### 6.1 通用门禁

1. **凭据**：owner 通过 secret store 注入；不读取、不复制、不写日志；argv 中不出现 key。
2. **预算**：单次任务设置 CNY 上限；`max_launches=1`；`retry=FORBIDDEN`；超时上限 75–120 秒（按资源）。
3. **固定版本**：记录 executable 绝对路径（仅本地，不进仓库）、版本、SHA-256；禁止自动更新。
4. **隔离**：独立临时工作目录；不写用户主目录；不读 `.env`/auth/token 文件；不访问无关网络。
5. **权限**：禁止 `-y`、`always_allow`、`bypass_permissions`、`--dangerously-bypass-approvals-and-sandbox`、`--auth none`。
6. **证据**：保存 request id、usage、退出码、耗时、artifact 哈希；失败不重试，保留失败原因。
7. **额度**：余额未知时视为阻断；不允许“先跑再说”。
8. **人工步骤**：登录、订阅、额度充值只能由人完成；Agent 不代签、不代付。

### 6.2 分资源前置条件

| 资源 | 必须先在真实验收中通过 |
|---|---|
| DeepSeek API | `GET /models` 返回 `deepseek-flash`；`GET /user/balance` 成功；一次 `max_tokens<=256` 的 chat；usage/request id 落盘；JSON Schema 严格模式单测 |
| 混元 TokenHub | `GET /v1/models` 返回 `hy4-flash`；一次 `response_format=json_schema` 请求；控制台余额前后记录；确认免费包有效期 |
| 火山方舟 | 一次 Pro 文本请求；一次 Lite/Turbo 请求；Batch 单独建一个小任务；`arkcli usage balance` 可用（需先安装/授权） |
| WorkBuddy headless | 人工确认登录；`codebuddy -v` 哈希固定；一次**不加 `-y`** 的纯文本 `-p`；记录是否被工具权限阻断；如阻断，改用 ACP 逐次审批并验证；文件编辑另做隔离目录测试 |
| WorkBuddy HTTP serve | `--auth password` 启动；未认证请求被拒；只绑定 loopback；一次只读 ACP prompt；测试后停止 |
| 豆包 CLI | `doubao auth status --verify` 通过；一次 `ask_always` 的纯文本 `-p`；一次 ACP initialize + 只读 prompt + 审批；文件编辑在临时目录单独验证；记录 usage/额度 |
| Claude Code + DeepSeek | 配置 `ANTHROPIC_BASE_URL` + key；一次只读 `claude -p` 确认返回 DeepSeek 模型；记录 token 用量 |
| WorkBuddy 桌面端 | 人工登录；人工记录积分；人工目检产物；不做 GUI 自动化 |
| 本地 HTTP | 当前无验收路径；保持 `DO_NOT_INTEGRATE` |

## 7. 供 E02 使用的资源描述符

文件：`config/r17_e06_domestic_resources.json`

**E02 可直接读取的派生文件**：`config/r17_e02_domestic_resource_descriptors.json`（43 条，schema `agenthub.r17.e02.domestic-resource-descriptor/1`，由 `--export-e02` 生成并通过一致性测试）。如果 E02 需要重新生成，使用第 7.1 节命令。

- Schema：`agenthub.r17.e06.domestic-resources/1`
- 内容：8 个资源、41 个模型、11 条 `catalog_services`、6 条 `local_http_observations`
- 所有 `UNKNOWN` 字段都显式列出，不用空值或猜测填充。
- 不包含绝对路径、账号 ID、令牌、Cookie、密码。

### 7.1 两个派生视图

```text
python -m agenthub_ext.domestic_resources --validate
python -m agenthub_ext.domestic_resources --summary
python -m agenthub_ext.domestic_resources --export-e02
python -m agenthub_ext.domestic_resources --catalog
```

- `--export-e02`：schema `agenthub.r17.e02.domestic-resource-descriptor/1`，按“资源 × 模型”展开为 43 条；`DO_NOT_INTEGRATE` 通道被排除；每条包含 `resource_class / channel_kind / transports / model_id / capabilities / auth / quota / cost / readiness / eligible_for_e02 / requires_manual_step / acceptance_preconditions / unknowns`。
- `--catalog`：schema `agenthub.r17.e02.domestic-catalog-candidates/1`，11 条经过现有 `agenthub_model_router.catalog.normalize` 的条目；全部强制 `availability=UNKNOWN`、`execution.verified=false`、`auto_executable=false`、`scope=DISCOVERY_ONLY`。

### 7.2 E02 接入规则

1. 只从 `resources[]` 或 `--export-e02` 读取，不要从文档表格反向解析。
2. `catalog_services` 可合并到 E02 的**候选**目录，但不得合并到默认 `config/model_resources.json`；合并后仍保持 `UNKNOWN`，直到真实验收。
3. 任何 `readiness=NOT_CONFIGURED / UNVERIFIED_CHANNEL` 的资源不得自动选择。
4. 任何 `auth.state != VERIFIED` 或 `quota.remaining=UNKNOWN` 的资源不得自动调度。
5. 任何 `capabilities.file_edit` 不是 `true` 的资源不得声明支持文件编辑。
6. `local_http_observations` 只用于 doctor 告警，不生成适配器。

## 8. 未决项（必须保持 UNKNOWN）

**DeepSeek**：API Key、余额、JSON Schema 严格模式、Batch/异步、账号级并发限制、英文/中文版本号漂移的最终版本。

**混元**：API Key、余额、`hy4-preview`/`hy3` 价格、Batch/异步、账号限流、免费体验包有效期。

**火山方舟**：API Key、余额、`arkcli` 安装与授权、Batch 端点细节、`doubao-seed-evolving` 上下文冲突、`doubao-seed-2-1-lite-260915` 价格。

**WorkBuddy CN**：登录状态、剩余积分、2.188.0 的模型 ID 映射、非 `-y` 的文件编辑路径、`--serve` 的认证行为、每任务积分成本。

**豆包 CLI**：真实 `-p`/ACP 行为、文件编辑/Shell、账单来源、剩余额度、各模型上下文窗口、ACP 方法集。

**Claude Code**：DeepSeek 端点配置与认证。

**本地 HTTP**：账号归属、令牌来源、条款依据；当前一律不接入。

## 9. 只读复现命令

以下命令可用于复核，不会发送生成请求：

```powershell
# WorkBuddy / CodeBuddy
node <versioned-workbuddy-cli> -v
node <versioned-workbuddy-cli> --help
codebuddy -v
codebuddy --help

# 豆包
doubao --version
doubao auth status
doubao model list --json
doubao acp serve --help

# 本地模型目录（无 Authorization、无请求体）
Invoke-RestMethod http://127.0.0.1:8788/v1/models
Invoke-RestMethod http://127.0.0.1:8790/v1/models

# 哈希
Get-FileHash <executable> -Algorithm SHA256

# 本仓库校验
python -m agenthub_ext.domestic_resources --validate
python -m agenthub_ext.domestic_discovery --json --models
```

禁止把上面的 `--help`/`model list` 替换成 `-p` 或任何生成请求；真实请求必须走第 6 节的验收门禁。

### 9.1 本轮测试结果

- E06 定向测试：`24/24 PASS`（`test_r17_e06_domestic_resources.py` + `test_r17_e06_domestic_discovery.py`）。
- 受影响的既有测试：`test_v051_client_discovery.py` 5/5、`test_r17_resource_binding.py` 10/10、`test_model_resources_and_pin_safety.py` 9/9，全部 PASS。
- 完整套件：1201 项运行，18 failures / 77 errors，均为当前沙箱的既有环境问题（例如缺少 `cryptography` provider、Windows sandbox 路径测量差异），与 E06 新增文件无调用关系；E06 新增测试全部通过。该结果不能当作“全库回归通过”，E02 合并前仍需在目标环境重跑。

## 10. 交接清单（给 E02）

- [x] 3 个 Model-only 服务的真实 `model_id`、上下文/输出、价格、额度查询方式、官方资料。
- [x] 2 个 Agent Runtime 的版本、入口、模型、通道（CLI/ACP/HTTP）、权限风险。
- [x] 6 个本地 HTTP 接口的观察与禁止接入理由。
- [x] 43 条 E02 资源描述符 + 11 条 inactive catalog 候选。
- [x] 24 条合成测试覆盖：schema/凭据边界/导出/目录规范化/HTTP 无 Authorization/ACP 帮助解析/登录信息脱敏/doctor fail-closed。
- [ ] 真实 API Key / 登录 / 额度 / 文件编辑 / Batch：需要在 E02 或后续验收轮完成，本轮不代跑。
- [ ] 不 push；本轮只做独立本地提交。