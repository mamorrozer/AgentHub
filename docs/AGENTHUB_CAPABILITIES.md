# AgentHub 能力总览

> **One Leader. Many Agents. Shared Governance.** —— 本文是 AgentHub 面向 GitHub 首页的能力口径：哪些能力已经有本机证据，哪些代码已就绪但真实链路尚未验收，哪些只是适配器，哪些仍在路线图上。包身份（`version` / `channel` / `build_id`）以 `VERSION.json` 为准，历史版本记录保留在 [变更记录](CHANGELOG.md)。

判断原则只有一条：**没有可复现的本机证据，就不写「已完成」。** 真实、合成、未运行三态分开标注，`NOT_RUN` 不会被包装成 `PASS`。已知限制见 [KNOWN_LIMITATIONS](docs/KNOWN_LIMITATIONS.md)。

## R17 目标双层架构与展示口径

> **重要说明：** 以下双层架构图与核心能力总表为 R17 目标架构与阶段性能力总览，不代表 R17 已完成全部真实验收。未验证功能仍以本文件四档阶段与「明确不宣称」章节为准。

```mermaid
flowchart TB
    L["Leader · Codex / AGY / Claude / Other"]
    C["Agent Task Contract · 统一任务契约"]
    subgraph P["双层执行模式 · Target architecture"]
        direction LR
        F["Lightweight Dispatch<br/>低风险 · 快速派单 · 结构化返回"]
        G["Governed Execution<br/>写入 · 并行 · 长任务 · 高风险"]
    end
    S["Shared Control Plane<br/>资源发现 · 权限 · 预算 · 调度 · 任务账本<br/>工作区 · 验证 · 审计 · 恢复"]
    T["Transport Adapters · CLI / MCP / ACP / HTTP-SSE"]
    W["Local · WB CN / INTL · Doubao · AGY · Codex · Claude"]
    E["Evidence · Git commit / Tests / Usage / Artifacts"]
    L --> C
    C --> F & G
    F & G --> S
    S --> T --> W --> E
    E --> L
    classDef leader fill:#312e81,stroke:#818cf8,color:#fff
    classDef fast fill:#064e3b,stroke:#34d399,color:#fff
    classDef governed fill:#78350f,stroke:#fbbf24,color:#fff
    classDef core fill:#172554,stroke:#60a5fa,color:#fff
    classDef neutral fill:#334155,stroke:#94a3b8,color:#fff
    class L,C leader
    class F fast
    class G governed
    class S core
    class T,W,E neutral
```

两种模式共享权限、预算与审计；轻量不等于绕过权限。原生子 Agent 可以共存，但未经 AgentHub 的操作不自动纳入其治理与用量统计。Agent Runtime、Model Service 与 Channel 分开管理。

**目标闭环**：用户目标 → Leader 拆解 → 资源与权限预检 → 派单执行 → Local 验证 → 证据回收 → Leader 验收。

### R17 核心能力总表

| 能力 | 用户价值 | 当前阶段（R17 验收后更新） |
| --- | --- | --- |
| 主控无关 | Codex、AGY、Claude 可替换 | 接入基础已实现；互换场景待验 |
| 轻量调用 | CLI、MCP、ACP、HTTP 快速派单 | 部分实现；统一入口待验 |
| 完整治理 | 权限、预算、租约、工作区边界 | 基础已实现；生产隔离待验 |
| Local-first | 测试、编译、校验不发起模型请求 | 已实测 |
| 低成本资源池 | 国内/国际 WB、豆包协同 | 接入与验收中 |
| 智能路由 | 任务能力、额度、成本匹配 | 已实现，策略与真实调用待完善 |
| 实时额度 | 观测供应商额度和熔断姿态 | AGY 已实测；其他渠道待验 |
| 并行协作 | 独立 Worktree、分工、候选合入 | 代码已实现，真实多模型闭环待验 |
| 异步执行 | 持久化任务、状态查询、回收 | 部分实现；跨会话恢复待验 |
| 任务记忆 | 历史、会话、上下文复用 | 基础已实现 |
| 独立验收 | Git Diff、测试、哈希、审查 | 已有验证证据 |
| 异常恢复 | 取消、对账、避免不确定任务重放 | 部分实现；统一生命周期待验 |
| 自主交付 | 单目标到多 Agent 工程交付 | 最终验收目标 |

### 资源策略

| 资源 | 优先任务 | 约束 |
| --- | --- | --- |
| Local | 测试、Git、构建、扫描、校验 | 0 模型请求仅指 AgentHub 本地路径 |
| WB CN · 混元 4 Flash / DeepSeek Flash | 文档、日志、补测试、局部修复 | 优先接入；真实模型 ID、额度、资格待核实 |
| WB INTL / 豆包 | 补充低成本独立任务 | 按各自授权与实际可用性启用 |
| AGY Neon | 日常开发、集成、分析 | 默认轻量选型；保留 Carbon 显式选择 |
| AGY / Claude 高能力档 | 复杂设计、独立审查 | 按实际能力、额度、风险选择 |
| Codex 高能力 Extra 档 | 架构、安全、并发疑难问题 | 精确模型与 effort 以本机能力为准 |

### 最终发布前核对

- [ ] R17 集成、版本、全量回归、GitHub Actions、独立安装验收。
- [ ] 两种执行模式共用任务/结果契约；未知用量为 UNKNOWN。
- [ ] 经授权的低成本 Worker 真实派单、结果回收、本地验证。
- [ ] 并行隔离、预算争抢、取消、超时、恢复、不确定状态不重放。
- [ ] 根据对应 build 的 REAL / SYNTHETIC / NOT_RUN 更新能力总表。
- [ ] 首页展示图明确为目标架构，不以图片宣称未验收功能完成。

## 三个设计取向

| 取向 | 在产品里的落点 | 可核对的位置 |
| --- | --- | --- |
| **Local-first** | 数据根是唯一权威，缺失即拒绝启动而不回落任何历史目录；控制台只监听 `127.0.0.1`；程序根只读，运行期写入只发生在数据根与 `.venv`；安装默认离线，用包内 `wheels/` 装固定依赖；审批在本机交互式终端逐字确认，网页与管道输入都不能替代。 | `agenthub_data_root.py`、`config/`、`install.cmd`、`wizard.cmd` |
| **Cost-aware** | 先跑 0-Token 检查再谈模型调用；派单工具默认 `dry_run`；按角色与风险三级路由，只有审查/高风险才落到高成本池；额度只做只读观测并给出建议姿态，真正阻断的是熔断而不是「悄悄降级」；日预算与租约让同一份额度不被重复预留。 | `agenthub_workers/agy_quota.py`、`model_routing.py`、`personal/quota.py`、`trust_policy.py` |
| **Evidence-driven** | 任务账本是唯一登记权威，每次尝试写历史表；产物按 SHA-256 校验，缺文件、哈希错误、冲突、部分提交都会回滚或 quarantine；跨模型审查报告落盘并可只读回读；交付文档按 `REAL` / `SYNTHETIC` / `NOT_RUN` 分栏陈述。 | `src/n02/`、`agenthub_task_center/`、`scripts/build_release.py`、`docs/TEST_EVIDENCE.md` |

## 四个阶段

| 阶段 | 含义 | 判定门槛 |
| --- | --- | --- |
| **已验证** | 有本机可复现的真实证据或真实只读观测。 | 有测试/验收记录，或真实命令输出；合成夹具不算真实链路。 |
| **已实现待验证** | 代码与门控都在，真实外部链路尚未跑通。 | 允许写「可用、默认关闭」，不允许写「已跑通」。 |
| **适配器阶段** | 适配器、协议或宿主代码已就绪，但依赖未部署、资格未确认或缺少 READY 证明，默认 fail-closed。 | 显式报出阻断原因码，不靠删闸门放行。 |
| **规划阶段** | 只有路线图条目，没有可执行实现。 | 不得出现在安装指引或首页功能列表里当作现有能力。 |

## 能力矩阵

### 本机运行面

| 能力 | 阶段 | 证据 / 边界 |
| --- | --- | --- |
| 离线安装与 `.venv` 重建 | 已验证 | 使用包内 `wheels/` 安装固定依赖，无需联网；安装、清理、重装均实测通过。 |
| 数据根唯一权威与 fail-closed | 已验证 | 无 `config/data_root.json` 且无 `AGENTHUB_DATA_DIR` 时所有入口拒绝启动（`[REFUSED]`，exit 5），不回退作者目录或 `%LOCALAPPDATA%`。 |
| 启动 / 停止 / 状态 / 诊断 | 已验证 | `start.cmd` / `stop.cmd` / `doctor.cmd` / `runtime-doctor` 实测；`stop` 需 pid、创建时间、命令行、数据根与实例令牌全部吻合。 |
| 数据根版本阶梯迁移 | 已验证 | `tools/af05_migration` 21/21；`inspect` → `apply` 自动快照，`rollback` 逐字节回滚。 |
| 备份与恢复 | 已验证 | 快照创建/校验/回滚字节级一致；真实恢复会撤销旧授权纪元并返回 `AUTHORIZATION_EPOCH_ROLLED_BACK`。 |
| 程序根只读契约 | 已验证 | 探针产物落到数据根，显式写入程序根被拒（`PROGRAM_ROOT_WRITE`）。 |
| 8 视图本机控制台 | 已验证 | 八项一级导航与后端一一对应；网页端 `POST /api/v040/*` 一律 410，审批只能在本地任务面完成。 |

### 项目、任务与授权

| 能力 | 阶段 | 证据 / 边界 |
| --- | --- | --- |
| 项目接入与只读投影 | 已验证 | Preview 主流程在真实 Edge 中完成新建、导航、选择；`project_id` 在 Panel / MCP / CLI 间一致。 |
| 任务草稿与校验 | 已验证 | 校验后写入草稿箱，投递结果与报告落盘，首页区分待审批/待执行/运行中。 |
| 任务账本为唯一登记权威 | 已验证 | 历史表记录每次尝试；结果文档多出的文件进 `supplementary`，不改写登记口径。 |
| 本机 TTY 逐字审批 | 已验证 | 审批绑定任务内容、身份与有效期，管道与测试模式不能替代；历史候选曾有真实 TTY 成功审批，但**不结转**——每个候选只由本次真实终端记录决定，否则保持 `NOT_RUN`。 |
| 纪元强制与 10 类旁路拒绝 | 已验证 | 缺 `epoch_token` 返回 `AUTHORIZATION_EPOCH_REQUIRED`，篡改与回滚分别拒绝，提交前二次比对。 |

### 执行角色

| 能力 | 阶段 | 证据 / 边界 |
| --- | --- | --- |
| Local 确定性执行 | 已验证 | 需求、测试、审查三类固定模板，以当前 Windows 用户身份运行，不调用模型；真实产物哈希已校验。Local 不提供任意代码生成，能力检查会拒绝不支持的步骤。 |
| Worker（Antigravity `agy.exe` / Codex CLI） | 适配器阶段 | 适配器、Pin 校验与派单门控已就绪，默认关闭、在线预算为 0；目录条目仍为 `execution.verified=false`、`auto_executable=false`，AgentHub 侧端到端真实模型执行 `NOT_RUN`。 |
| Advisor（高成本复核池） | 适配器阶段 | 仅在角色/风险路由到审查档或显式指定时调用；真实 Advisor 调用同样未验收。 |
| Production Host 低权限执行 | 适配器阶段 | Broker、签名 launch/outcome fact、canary 资格框架已实现，但宿主服务未部署（`PRODUCTION_HOST_BROKER_ABSENT`），`REAL_LOW_PRIVILEGE` 保持 fail-closed `BLOCKED`。 |
| 并行派单与合入回归 | 已实现待验证 | `ah_parallel_dispatch` 在干净 HEAD 上并发 2–4 个输出互斥任务，只合入有 SHA-256 证据的声明文件，在全新检出上跑回归，通过才建本地候选分支；默认 `dry_run`，真实模型链路待验收。 |
| 异步多阶段工作流 | 已实现待验证 | 实现 → 本地验证 → 独立审查 → 可选返工，立即返回 `run_id`；返工 3 轮触发 `REWORK_CIRCUIT_BREAKER` 交回人工。 |
| 跨模型独立审查 | 已实现待验证 | `ah_review_git_diff` 自动推导 diff 与依赖，`dry_run` 只返回上下文；真实审查模型调用未验收。 |
| 浏览器工作空间与 Browser MCP | 已实现待验证 | 合成网页、`LocalBridge` 与真实 Chromium 路径已跑通；真实站点与 VM 隔离未验收。 |
| 桌面工作空间（S08） | 适配器阶段 | `SIMULATED_GUEST` 合成访客占位真实桌面适配器，不宣称可控真实桌面。 |
| 开发协作快照（S09） | 已验证 | 只读快照，读真实工程，但不承担实时调度。 |

### 客户端接入

| 能力 | 阶段 | 证据 / 边界 |
| --- | --- | --- |
| Worker MCP 的 0-Token 工具（`ah_status` / `ah_authorize_check` / `ah_run_local_check` / `ah_read_review_report` / `ah_task_status`） | 已验证 | stdio 注册、门控与只读路径实测：本地检查只跑允许清单命令，报告读取带穿越拦截。 |
| Worker MCP 的模型工具（`ah_dispatch_task` / `ah_parallel_dispatch` / `ah_workflow_run` / `ah_review_git_diff`） | 已实现待验证 | 门控、`dry_run` 预检与拒绝路径可用；真实模型链路 `NOT_RUN`，见「执行角色」。 |
| Controller MCP · 21 个 `agenthub_*` 工具 | 已验证 | 在合成 MCP server 上实测；工具清单以 `personal/controller/TOOL_MATRIX.json` 为准。 |
| 客户端配置生成与连通性校验 | 已验证 | `agenthub_n03 mcp generate` 生成配置，连通性在合成环境实测。 |
| Browser MCP（L03） | 已实现待验证 | Node.js 22 + 随包 `playwright-core` 1.64.0；合成网页与真实 Chromium 路径已跑通，默认 DNS/回环防护。真实站点与 VM 隔离未验收。 |

### 成本与额度

| 能力 | 阶段 | 证据 / 边界 |
| --- | --- | --- |
| 额度只读观测 | 已验证 | `agy.exe usage --json` 经隔离采集与 60 秒本地缓存进入 `ah_status.live_quota`；这是真实观测，但只作建议。 |
| 三级成本路由与日预算 | 已验证 | 路由与预算门控经合成回归覆盖，超限直接拦截；按路由落到真实模型的执行属适配器阶段。 |
| 额度姿态建议 | 已验证 | 池余低于 30% / 20% 只输出 `quota_mode` = `THIN_HUB` / `RECOVERY` 与 `thin_hub_recommended=true`，不自动降级模型、不裁剪上下文、不暂停派单。 |
| 真实阻断熔断 | 已验证 | 触发路径经回归覆盖；`ADVISOR_QUOTA_CIRCUIT_OPEN`（Claude 池低于 30%，需显式 `force_override`）与 `REWORK_CIRCUIT_BREAKER` 才会真正阻断，真实高成本调用未验收。 |

### 证据与审计

| 能力 | 阶段 | 证据 / 边界 |
| --- | --- | --- |
| 产物完整性校验 | 已验证 | 缺文件、哈希错误、冲突、部分提交、回滚与 quarantine 均有故障测试；未模拟 OS 级断电或磁盘损坏。 |
| 审查报告只读回读 | 已验证 | 路径穿越拦截、截断与严重度过滤。 |
| 三态交付口径 | 已验证 | 交付文档区分 `REAL` / `SYNTHETIC` / `NOT_RUN`，冻结候选与历史证据不改写。 |

## 组件如何协作

实线是有本机证据的路径，虚线是需要额外资格、部署或真实模型调用的路径。

```mermaid
flowchart LR
    subgraph LOCAL["本机 · Local-first"]
        UI["浏览器工作台 · 8 视图"]
        TTY["交互式终端 · 逐字审批"]
        GW["Loopback 网关 · 127.0.0.1"]
        CAT["项目目录与只读投影"]
        LED["任务账本 · 草稿 · 历史"]
        EV["产物 · 日志 · 审查报告"]
    end
    subgraph CLIENT["客户端接入面"]
        WMCP["Worker MCP · 0-Token 工具"]
        WMCPM["Worker MCP · 模型工具"]
        CMCP["Controller MCP · 21 个工具"]
        BMCP["Browser MCP · Node 侧工具"]
    end
    subgraph EXEC["执行面"]
        LOC["Local 执行 · 确定性模板"]
        WK["Worker · agy.exe / Codex CLI"]
        ADV["Advisor · 高成本复核池"]
    end
    subgraph HOST["生产宿主 · 未部署"]
        BROKER["Host Broker · 独立 SID / AppContainer"]
    end

    UI --> GW
    GW --> CAT
    GW --> LED
    TTY --> LED
    WMCP --> LED
    WMCP --> LOC
    WMCPM --> LED
    WMCPM -. 派单 .-> WK
    CMCP --> CAT
    LED --> LOC
    WK -. 复核 / 返工 .-> ADV
    BMCP --> EV
    LOC --> EV
    LED --> EV
    WK -. 需 READY 证明 .-> BROKER
    BROKER -. 低权限执行 .-> EV

    classDef verified fill:#e6f4ea,stroke:#137333,color:#0b3d17
    classDef pending fill:#e8f0fe,stroke:#1a73e8,color:#10305c
    classDef adapter fill:#fff4e5,stroke:#b06000,color:#4d2b00
    class UI,TTY,GW,CAT,LED,EV,CMCP,LOC,WMCP verified
    class WMCPM,BMCP pending
    class WK,ADV,BROKER adapter
```

读图顺序：绿色是本机已验证的部分；蓝色是代码在、真实链路待验收；橙色是适配器阶段，默认 fail-closed；规划阶段还没有组件进入运行路径，因此图上不出现。

## 成本门控：每个工具花几次模型调用

| 工具 | 作用 | 模型调用 |
| --- | --- | --- |
| `ah_status` | Host Trust、供应商钉扎、租约、工程就绪与 `live_quota` 姿态 | 0 |
| `ah_authorize_check` | 只读核验工程 / provider / model 是否满足全部门控与预算 | 0 |
| `ah_run_local_check` | 在允许清单内跑本地构建/测试，返回退出码与精简失败摘要 | 0 |
| `ah_review_git_diff` | 自动推导 diff 并做跨模型审查，`dry_run` 只返回上下文 | 0（`dry_run`/拦截）或 1 |
| `ah_read_review_report` | 只读读取工程内审查报告 | 0 |
| `ah_dispatch_task` | 有界编码 / 补测 / 定向修复，可先 `dry_run` | 0（`dry_run`）或 1 |
| `ah_parallel_dispatch` | 2–4 个输出互斥任务并行、合入并回归 | 0（默认）或每任务 1 |
| `ah_workflow_run` | 异步多阶段工作流，立即返回 `run_id` | 1 次以上 |
| `ah_task_status` | 只读轮询工作流进度与最终报告路径 | 0 |

建议顺序：`ah_status` → `ah_authorize_check` → `ah_run_local_check` 取 0 成本基线 → 再决定是否调用需要模型的工具。工具与客户端接入细节见 [MCP 工具指南](docs/MCP_GUIDE.md) 与 [客户端接入指南](docs/AGENT_INTEGRATION_GUIDE.md)。

## 明确不宣称

以下能力目前**没有完成**，因此不出现在首页功能列表里：

- 任何客户端的自动派单（包括豆包等对话式客户端）：不存在「写个目标就自动派给 Worker」的通路，派单必须由已登记的 MCP 客户端显式调用并通过门控。
- 异步回调：工作流只提供 `run_id` 与只读轮询，没有回调推送。
- 跨会话无人值守：审批绑定具体任务、身份与有效期，无人值守绕过不可用。
- Worker / Advisor 的真实模型端到端执行、真实 Windows VM 与真实浏览器隔离。
- 生产宿主部署、OS 级隔离与生产级认证，以及正式公开发行。
- Local 的任意代码生成，以及额度姿态的自动降级。
- 每个候选的审批与执行结论：只由该候选对应的本次真实终端记录决定，历史记录不结转。

## Roadmap

顺序按「先补齐证据、再扩大执行面」排列。每一项在进入下一阶段前，都必须先有可复现的证据，而不是先改文档口径。

| 阶段 | 主题 | 内容 | 进入条件 |
| --- | --- | --- | --- |
| 当前 · 0.6.1-preview | 能力口径统一 | 19 个 Worker MCP 工具、成本感知路由、worktree 并行派单、真实额度观测与两条熔断 | 本文件与首页表述一致，且不越过已验证边界 |
| 下一步 · 候选轮 | 真实模型链路 | 在授权预算与真实 TTY 下跑通 Worker 派单 → 回归 → 候选分支的完整链路，并把结果写进交付报告 | 用户逐项批准预算并在真实终端确认；失败与截断路径同时留证 |
| 之后 · 候选轮 | 宿主与隔离 | 部署 Production Host（独立 SID / AppContainer / 签名 launch fact），跑通 canary 资格；Windows VM 与真实浏览器隔离 | `PRODUCTION_HOST_BROKER_ABSENT` 消除，`REAL_LOW_PRIVILEGE` 由 `BLOCKED` 转为实测 PASS |
| 再评估 | 多客户端编排 | 自动派单、异步回调、跨会话协作等编排能力 | 先有客户端侧的回调通道与权限模型，再谈无人值守 |
| 长期 | 公开发行 | 生产级认证与稳定版发布节奏 | 上述证据齐备，且权属与许可条件全部确认 |

路线图是方向而不是承诺：任何一项在证据到位前都会留在「规划阶段」，也不会被提前写进安装指引。

## 如何自己核对

```powershell
.\agenthub-admin.cmd status
.\agenthub-admin.cmd runtime-doctor
.\agenthub.cmd where
```

MCP 侧先接`scripts/bin/agenthub-mcp.cmd`（Worker MCP），再按需接 `personal/controller/mcp_server.py`（Controller MCP）；两者不要混用，参数与工具前缀都不同。安装步骤见 [快速开始](START_HERE.md)，验收证据索引见 [TEST_EVIDENCE](TEST_EVIDENCE.md)。