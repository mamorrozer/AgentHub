# AgentHub 0.4.2 产品需求与验收基线

本文件是 `<repo-root>` 的需求真值（PRD）。任何后续 AI 修改产品前先读本文件，再读 `HANDOVER.md` 与 `AGENTS.md`。

## 1. 产品定位

面向个人开发者的本地工程平台：多 AI 客户端协作、任务智能分配、自主工程执行、持续运行、上下文管理、任务追溯、客户端接入、可信授权、专业插件扩展。全部能力在单机、离线优先、fail-closed 的前提下工作。

## 2. 必须满足的能力（P0）

| # | 能力 | 需求口径 | 实现位置 | 状态 |
|---|---|---|---|---|
| R1 | 多 AI 协作 | 同一项目内多个客户端（codex / local / 供应商适配器）可被登记、授权、调度；外部 Worker 无业主策略时拒绝 | `personal/`, `agenthub_workers/`, `engine/adapters/` | 已实现，L3/L4 真实链路 NOT_RUN |
| R2 | 智能任务分配 | 任务按角色/能力/额度分配；额度跨进程只预留一次；不确定状态保留预留 | `personal/quota.py`, `engine/` | 已实现，跨进程用例受“未安装 codex”环境限制（见缺陷矩阵） |
| R3 | 自主工程开发 | 规划→执行→复核→修复循环，产出可追溯的 plan/execution 记录 | `engine/`, `src/n02/` | 已实现（合成项目实测） |
| R4 | 持续执行 | 领导者租约、单写者、重启后状态存活 | `engine/leader*`, `src/n02/store.py` | 已实现 |
| R5 | 上下文管理 | 项目上下文、会话索引、只读投影 | `agenthub_projects/`, `agenthub_task_center/` | 已实现 |
| R6 | 任务追溯 | 任务账本为唯一登记权威，历史表记录每次尝试，结果文档声明分登记/补充两类 | `src/n02/`, `agenthub_task_center/unified_query.py` | 已实现（11/13 口径） |
| R7 | 客户端接入 | MCP 客户端配置生成与连通性校验 | `agenthub_n03/`, `personal/controller/mcp_server.py` | 已实现（合成 MCP server 实测） |
| R8 | 可信授权 | 数据根唯一权威 + 纪元标记强制 + 变更检测 + TTY 审批 | `agenthub_data_root.py`, `src/n02/epoch_gate.py`, `personal/authorization.py`, `app/l05/l05_approval.py` | 已实现，人工 TTY 审批 NOT_RUN |
| R9 | 插件扩展 | 插件 SDK/清单/沙箱边界 | `agenthub_ext/`, `agenthub_n03/` | 已实现 |
| R10 | 操作界面 | 面板 + 控制台 + CLI 三入口，同一账本 | `panel/`, `agenthub_onboarding/`, `personal/controller/` | 已实现 |
| R11 | 安装 | 离线 wheels 安装、检查点续跑、venv 来源证明 | `agenthub_onboarding/install_flow.py` | 已实测（5.5s 依赖步） |
| R12 | 启动/停止/状态 | `start.cmd` / `stop.cmd` / `status.cmd` / `doctor.cmd` / `diagnose.cmd` | 根目录 cmd + `agenthub_onboarding/` | 已实测 |
| R13 | 升级 | 数据根版本阶梯迁移（v0.3→v0.4.2），快照+回滚+幂等 | `tools/af05_migration/ahmig` | 已实测 21/21 |
| R14 | 备份恢复 | 快照创建/校验/回滚，字节级一致 | `ahmig/backup.py` | 已实测 |
| R15 | 故障诊断 | doctor 分级检查 + 诊断包 | `agenthub_onboarding/doctor.py`, `diagnostics.py` | 已实测 PASS |

## 3. 安全与合规约束（不可协商）

1. **数据根唯一权威**：不允许隐式 `<app_root>/data`、不允许静默回落、不允许两个入口指向不同根。
2. **纪元强制**：受管数据根上任何执行必须携带当前 `epoch_token`；缺失即 `AUTHORIZATION_EPOCH_REQUIRED`，篡改/回滚分别拒绝；提交前二次比对，不一致回滚。
3. **审批不可绕过**：`AGENTHUB_APPROVAL_TEST=1` 单独不生效，必须同时满足 `DATA_ROOT_MODE=test` 且 `TEST_DATA_ROOT` 已设，否则要求真实 TTY。
4. **能力声明必须诚实**：真实 / 合成 / 未运行三态必须显式标注，禁止把 NOT_RUN 写成 PASS。
5. **不修改历史**：冻结候选、历史证据、正式用户数据只读。

## 4. 验收标准

| 编号 | 标准 | 判定方式 |
|---|---|---|
| A1 | 打包树零机器绝对路径（`--mode package --strict`） | `scripts/portability_scan.py` |
| A2 | 包内 MANIFEST/SHA256SUMS 与文件逐一致 | `verify_release.py` |
| A3 | 安装→向导→登记项目→导入→刷新全链路可跑 | 实测记录（HANDOVER 第 6 节） |
| A4 | 四视图（catalog/panel/K07/N02）根与 id 一致 | `scripts/consistency_report.py` 返回 `ok=True` |
| A5 | 旧版本数据根可升级且字节级快照可回滚 | AF05 21 项 |
| A6 | 纪元旁路 10 类负例全部拒绝 | `tools/af05_migration/tests/bypass_tests.py` |
| A7 | doctor 在迁移后的真实根上 PASS | `doctor --json` |
| A8 | 全量回归失败项全部可归因（环境/基线，不得新增） | 缺陷矩阵 |

## 5. 明确不在本期范围（NOT_RUN / 需用户授权）

- 真实在线发送（飞书/GitHub 写操作）、真实供应商 API 请求。
- 真实 L3/L4 执行链与人工 TTY 审批（需人在场批准）。
- 正式用户数据迁移、系统配置变更、读取真实凭据。
- 公开发布（LICENSE 未定，`LICENSE UNRESOLVED`）。
- Codex 客户端调用（本阶段指定 DeepSeek，且本机未安装 codex CLI）。

## 6. 版本与渠道

- 产品版本：`0.4.2-preview`；候选包版本：`0.4.2-preview-candidate`。
- 渠道：`preview`。`dev`/`preview` 可通过 `AGENTHUB_DATA_ROOT_ALLOW_DRIFT=1` 容忍 build 漂移；`stable` 不允许。
