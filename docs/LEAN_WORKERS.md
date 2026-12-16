# R17 默认低成本执行

在 D:\AgentHub 工作区直接告诉主 Agent 目标即可。默认让本地程序和国内工作模型承担可分发的任务。主 Agent 负责界定范围、澄清真正影响交付的决策、核对差异及最终验收。该默认值作用于读取本工作区 AGENTS.md 的会话。其他目录和客户端需要另行接入。

## 本机统一入口

在项目根目录运行。前两条会向本地代理提交真实模型请求。用户无需手写任务。

    D:\AgentHub\AH.cmd --goal "写一个 C11 sign.c，定义 int signum(int x)，覆盖 INT_MIN，文件内不要 main"
    D:\AgentHub\AH.cmd scripts\lean-demo.json --limit 7
    D:\AgentHub\AH.cmd --resume run-编号
    D:\AgentHub\AH.cmd check .venv\Scripts\python.exe -m unittest -v tests.test_lean

--input 和 --output 可重复，路径相对项目根目录。未指定输出时由工作模型建议路径或提出一个关键问题。修改已有文件需要显式附上原文。候选文件保留在 %USERPROFILE%\.agenthub-lean\run-编号\candidate，不能视为已合并。原日志、本地请求、结果和预算记录保存在同一个运行目录。命令摘要的 log 字段指向完整日志。原来的 AH.cmd ah_* 调用保持可用。

## 日常任务

主 Agent 可参照 scripts/lean-demo.json，给出 goal、outputs、inputs（路径到文本）、check（可信 argv）、可选 tasks（路径到要求）、complex（复杂路径列表）、depends_on（如 {"a.c":["a.h"]}）、review（默认 true）。最多 4 个输出，依赖分批，同批并发 2。工作模型接收最小必要文件，命令在临时副本执行，无 OS 沙箱，不运行不可信指令。必要时将失败摘要反馈一次，换路由返工。检查命令的输出可能包含敏感内容，选取可外发的材料。CHECK_EXIT_ZERO 仅表示检查成功退出，CANDIDATE 未执行检查，仍应检查断言覆盖。QUESTION 交给主 Agent 澄清。BLOCKED 先读原因，不重复开单。

复用 agenthub_workers.BudgetLedger 和进程锁，每单默认最多 8 次本地尝试，可下调。启动前扣减，未知结果不退。--resume 复用原任务、账本、成功步骤和已完成的检查。结果不明的请求或命令停止重放。调用期间直接关闭主进程可能需要核实最后一步。没有后台守护进程。受管分支与日常分支的预算存储、授权和恢复记录仍然独立。直接调用不能用于绕开要求受管的任务。计数不等于上游费用或 token。

## 路由与技能

简单任务优先国内混元，复杂依赖优先国内 DeepSeek，复核排除已成功实施的同一路由。可在用户目录 .agenthub-lean/policy.json 设置 {"cheap_hours_hk":[12,13,20,21]}，只作偏好示例，未核实优惠时段。按最近 24 小时同角色最多 32 次协议成功率重排。协议成功不代表工程质量。429 冷却整个通道 900 秒，超时 90 秒，模型缺失 86400 秒，认证失败 1800 秒。国内并发最多 2，其余通道各 1，进程异常后名额 180 秒失效。OpenCode 处于末位，未证明可用。可用同目录 quota.json 提供 {"intl":{"observed_at":时间戳,"expires_at":时间戳,"remaining":剩余请求数}}，时间为 Unix 秒。已配置的快照过期拒绝调用，没有快照只用本地记录；未自动连接上游余额。反代可能切换上游，不承诺免费或模型身份。

按已安装版本的内容标记和任务选择 grill-me、grill-with-docs、diagnose、tdd、verification-before-completion、codebase-design、karpathy-guidelines。每次最多两条人工提炼的指导，不执行第三方脚本，不加载整份文档。attempts.json 中 skills 记录选择，无法单凭记录证明质量提升。

## 受管任务

要求受管时设置 managed=true，或超过 4 个明确输出时自动转原 MCP。主 Agent 提供 project、goal、inputs 文件名映射、outputs、verify_cmd 字符串，原 MCP 从项目读取文件，不接收内联内容。必须将依赖和验收要求写进 goal。先 dry-run，未允许高价模型或受管预检失败则停止。显式授权可通过 --agy-model gemini-4-hydrogen-low 指定模型。原受管路径使用其自身的租约与预算，--limit 仅适用于日常任务；日常路径的 AGY 最多一次。原 MCP 客户端自动等待，恢复只查询原 run_id。没有授权时绝不降级到非受管调用。

## 2026-12-16 本机结果

- 71 项回归通过。真实任务 run-9z9w0xke 用时 8.70 秒，5 次尝试含 1 次国际 429，双文件 GCC 测试通过 408 次断言。run-kl_gj2q7 仅给目标，9.84 秒、3 次尝试，另用固定 GCC 测试通过 5 次断言。受管预检 run-xqt4agd8 返回 QUICKSTART_REQUIRED 等阻断，模型请求为 0。
- 相同 30 项 unittest -v，通过 o200k_base 计数，原始日志 645，原 MCP 1600 字符截断配置的返回体 635，摘要 71。MCP 自报 1.500 秒，摘要命令自报 1.671 秒，计时口径略有不同。单样本只能说明回传文本变短，不能据此推算总账单或速度提升。文件见用户目录 .agenthub-lean 下的 measure.py、mcp-baseline.json、compact.json、regression-71.json。
