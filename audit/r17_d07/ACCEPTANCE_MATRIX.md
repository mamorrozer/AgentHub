# R17-D07 验收矩阵

冻结目标：`r17/final-core` @ `dfc1551`（detached worktree `D:\AgentHub\dev\r17-d07-final`）
最新复跑：`50638ee`（`D:\AgentHub\dev\r17-d07-latest`，结果与 dfc1551 一致）
对照目标：`723eb9e`（验收开始时的候选）
等级：REAL_LOCAL / SYNTHETIC / BLOCKED / NOT_RUN

## A. 系统级 MCP 用例（D07）

| ID | 验证点 | 结果 | 等级 | 关键证据 |
|---|---|---|---|---|
| P01 | stdio 握手、9 工具、ping、serverInfo | PASS | REAL_LOCAL | `evidence/P01.json` |
| P02 | 非法 JSON / 未知方法 / 未知工具 错误码 | PASS | REAL_LOCAL | `evidence/P02.json` |
| P03 | 未声明数据根 fail-closed | PASS | REAL_LOCAL | `evidence/P03.json` |
| P04 | 本地检查 0 token；危险命令/`-c`/逃逸 | PASS | REAL_LOCAL | `evidence/P04.json` |
| R01 | 主机信任/租约/预算/供应商发现 | PASS | REAL_LOCAL | `evidence/R01.json` |
| R02 | 产品形状项目策略下 `ah_status` | FAIL → D07-F01 | REAL_LOCAL | `evidence/R02.json` |
| R03 | 本地优先不启动 Worker | PASS | REAL_LOCAL | `evidence/R03.json` |
| R04 | fastpath 路由（format/fix/test） | PASS | REAL_LOCAL | `evidence/R04.json` |
| R05 | A02 绑定精确/缺失/歧义/碳 | PASS | SYNTHETIC | `evidence/R05.json` |
| D01 | 派发成功 + 产物哈希 + 模型匹配 + 单次启动 | BLOCKED | SYNTHETIC | `evidence/D01.json`（`RESOURCE_NOT_READY`） |
| D02 | 有回执无产物 | PASS | SYNTHETIC | `evidence/D02.json` |
| D03 | 上报模型不符 | BLOCKED | SYNTHETIC | `evidence/D03.json` |
| D04 | 超时终止、有界、无伪造产物 | BLOCKED | SYNTHETIC | `evidence/D04.json` |
| D05 | 有产物无回执 | PASS | SYNTHETIC | `evidence/D05.json` |
| D06 | 碳路由/越权项目/全局禁用客户端 | PASS | SYNTHETIC | `evidence/D06.json` |
| X01 | 跨进程授权/额度连续性 | BLOCKED | SYNTHETIC | `evidence/X01.json` |
| B01 | 并行预算竞争（超额拒绝） | BLOCKED | SYNTHETIC | `evidence/B01.json` |
| B02 | 并行隔离工作树 + 集成 + 回归 + 候选分支 | BLOCKED | SYNTHETIC | `evidence/B02.json` |
| G01 | UNCERTAIN 禁止重放 | PASS | SYNTHETIC | `evidence/G01.json` |

`723eb9e` 对照：D01、X01、B01、B02 为 PASS（合成 provider 未被资源绑定拦截），说明派发/并行/跨进程机制本身可用，`dfc1551` 的 BLOCKED 来自更严格的真实资源绑定。

## B. B07 F1–F10

| 项 | 结果 | 等级 | 证据 |
|---|---|---|---|
| F1 隔离后 PENDING 步 | 已修复 | REAL_LOCAL | `b07/repro_b03_quarantine_pending.txt`；`b07/test_b03_audit.txt` |
| F2 吊销失败仍宣称成功 | 已修复 | SYNTHETIC | `b07/test_a10_audit.txt` |
| F3 启动拒绝留 RESERVED | 已修复 | REAL_LOCAL | `b07/repro_b03_start_blocked_stuck.txt` |
| F4 零 token 与退款口径 | 已修复 | REAL_LOCAL | `b07/repro_b01_b03_refund_divergence.txt` |
| F5 Canary B 前置伪造 | 已修复 | SYNTHETIC | `b07/test_a10_audit.txt` |
| F6 `max_turns=1` 语义 | 已修复（记录口径） | SYNTHETIC | `b07/test_a10_audit.txt` |
| F7 一次性授权持久性 | 已修复 | SYNTHETIC | `b07/test_a10_audit.txt` |
| F8 双 None epoch | 已修复 | REAL_LOCAL | `b07/repro_b01_epoch_none.txt` |
| F9 task_id 清洗碰撞 | 已修复 | REAL_LOCAL | `b07/repro_l01_history_collision.txt` |
| F10 Broker 数据根隐式回退 | 已修复（静态） | REAL_LOCAL | `agenthub_workers/broker_port.py:124-141` |

回归合计：B01 2/2、B03 3/3、A10 6/6 通过。

## C. A12 跨层用例

| ID | 结果 | 备注 |
|---|---|---|
| A12-001 | PASS | 流程/契约 |
| A12-002 | PASS | 预算与幂等 |
| A12-003 | PASS | WorkBuddy 手工交接（需外部沙箱补丁） |
| A12-004 | PASS | 未知权限 fail-closed |
| A12-005 | PASS | 准入侧伪造 VERIFIED |
| A12-005B | PASS | 结果侧伪造 REAL_VERIFIED（`ccebd62` 修复） |
| A12-006 | PASS | 重复派单拒绝 |
| A12-007 | PASS | 预算并发 |
| A12-008 | PASS | 故障场景 |
| A12-009 | PASS | UNCERTAIN 不自动重放 |
| A12-010 | PASS | 证据对账 |
| A12-010B | PASS | UNKNOWN credits 不为 0 |
| A12-011 | PASS | 未知用量不记 0 |
| A12-012 | PASS | B01 共享入口派发 |
| A12-013 | PENDING | 通用异步模型任务 API 未暴露 |
| A12-014 | PENDING | Worker MCP 已接路由；Controller 侧对等未端到端证明 |
| A12-015 | PASS | Executor 绑定失败 |
| A12-016 | PENDING | `plan_store` 导入失败，supervisor 投影未执行 |

汇总：
- `dfc1551` + 测试侧两处补丁：15 PASS / 0 FAIL / 3 PENDING（`a12-run3.txt`）
- `50638ee` 原样：14 PASS / 1 ERROR / 3 PENDING；ERROR 为 A12-012 `DATA_ROOT_INSIDE_APP`（D07-F03）

## D. 发行包与运行时

| 检查 | 结果 | 等级 | 证据 |
|---|---|---|---|
| 冻结源码构建（`dfc1551`） | REFUSE（MACHINE_PATH + VENDOR_MISSING） | REAL_LOCAL | `release/build-refusal-pristine.txt` |
| 最新源码构建（`50638ee`，已装 vendor） | **通过**：1740 文件，`93aa5c16…428c0e52` | REAL_LOCAL | `D:\AgentHub\evidence\r17-d07-50638ee\` + 构建输出 |
| 去违规文档后构建 | 通过（1738 文件） | REAL_LOCAL | `release/` |
| `install.cmd` 安装 | 通过 | REAL_LOCAL | `release/install-output.txt` |
| Doctor（无数据根） | WARN(install) / FAIL(doctor) → D07-F06 | REAL_LOCAL | `release/doctor-installed.txt` |
| Doctor（显式数据根） | PASS | REAL_LOCAL | 同上 |
| Worker MCP（安装包） | 9 工具、协议 2025-06-18 | REAL_LOCAL | `release/worker-mcp.json` |
| Controller MCP（安装包） | 27 工具、列举项目 OK | REAL_LOCAL | `release/controller-mcp-ping.txt` |
| CLI | `--help`/`status` 正常 | REAL_LOCAL | `release/cli-status.txt` |
| Leader Skill | 存在，工具白名单与实现一致 | REAL_LOCAL | `leader/skills/agenthub-orchestration/SKILL.md` |

## E. 未执行 / 阻断

| 项 | 原因 |
|---|---|
| 真实 provider 端到端（模型匹配、请求数、费用） | 未获 owner 授权，不执行真实调用 |
| N02 人工审批→执行→导出 | 非 TTY 按设计拒绝，不能自动化；不伪造 TTY |
| Controller MCP 21+ 工具行为语义 | 仅握手与项目列举 |
| A12-013/014/016 | 产品能力未暴露或测试导入失败 |