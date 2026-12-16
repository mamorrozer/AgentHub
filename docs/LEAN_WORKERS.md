# AgentHub 主模型规划与验收

在 D:\AgentHub 直接说目标。其他本机项目的 Codex 或 Antigravity 对话可说“用 AgentHub 给这个项目补齐输入校验和测试”。Codex 可显式指定 $agenthub。统一技能源在 skills/agenthub/SKILL.md，本机副本分别在 ~/.agents/skills/agenthub 和 ~/.gemini/config/skills/agenthub。旧会话若未刷新，打开新对话。仅本机安装，不适用于云端会话。

## 分工

当前对话负责理解需求、探索项目、提出方案、冻结接口和验收，处理关键风险以及终审。工作模型承担范围清晰的实现。不要让用户写任务文件。主 Agent 按 scripts/leader-ring.json 的例子生成临时 UTF-8 JSON，目标项目根目录下用以下入口。第一条会提交实际工作模型请求。

    D:\AgentHub\AH.cmd scripts/leader-ring.json --limit 5
    D:\AgentHub\AH.cmd --resume run-编号
    D:\AgentHub\AH.cmd check .venv\Scripts\python.exe -m unittest -v tests.test_lean

裸 --goal 现在返回 PLAN_REQUIRED，零模型调用。只有明确指定 --worker-plan 才使用旧的工作模型规划。日常调用提供 goal、leader_plan（strategy、risks、acceptance 字符串）与 tasks（输出路径到任务要求的映射）。可省略 outputs。depends_on 定义依赖，同批并发两项，每单最多四个输出。read_files 读取项目相对路径，inputs 直接附上文件文本。独立测试用 private_inputs 列出对应输入路径，从工作模型输入和检查反馈中排除，测试文件仍保存在本地。不要把私有内容写进 goal、任务说明或输出。check 是可信 argv，临时副本不是系统沙箱。代码在当前用户权限下运行。

默认不再重复调用工作模型审查。review=true 要求额外独立工作模型复核，不能取代主模型判断。CHECK_EXIT_ZERO 只表明检查成功退出，CANDIDATE 没有运行检查。final_review=REQUIRED 提醒主模型审查并在项目中验证，程序不自动盖章。检查 candidate 中对应输出，只合入经核准的差异。脚本不会自动合入。重启用原编号恢复，未知结果不自动重放。运行目录为 ~/.agenthub-lean/run-编号。

## 预算和边界

日常执行复用 BudgetLedger、进程锁与步骤缓存。--limit 默认为 8，本地启动前扣减，不等于上游费用。日常与受管分支仍使用不同的预算、授权和恢复记录。不得用日常路径绕过受管要求。受管路径不能保证私有输入隔离，私有检查必须单独在本地执行。

## 主模型方案实测

scripts/leader-ring.json 由主模型侧预先指定头文件 ABI、两组实现和独立测试。run-qx3irahd 耗时 3.89 秒，3 次本地调用，0 次工作模型规划。三文件通过 GCC C11 及 10,000 次确定性操作对照，共 40,031 次断言。终审另以 -O2 复测通过。首次运行 run-n29i2ifm 在实现通过后因额外复核 429 和超时阻断，修改默认复核策略后从断点回收，原始失败保存在 initial-blocked.json。76 项关联测试通过。没有测量整个任务的主模型用量。Codex app-server 确认发现技能。AGY Hydrogen Low 请求返回地区不支持，客户端端到端状态未确认。

## 路由与技能

简单任务优先国内混元，复杂依赖优先国内 DeepSeek，复核排除已成功实施的同一路由。可在用户目录 .agenthub-lean/policy.json 设置 {"cheap_hours_hk":[12,13,20,21]}，只作偏好示例，未核实优惠时段。按最近 24 小时同角色最多 32 次协议成功率重排。协议成功不代表工程质量。429 冷却整个通道 900 秒，超时 90 秒，模型缺失 86400 秒，认证失败 1800 秒。国内并发最多 2，其余通道各 1，进程异常后名额 180 秒失效。OpenCode 处于末位，未证明可用。可用同目录 quota.json 提供 {"intl":{"observed_at":时间戳,"expires_at":时间戳,"remaining":剩余请求数}}，时间为 Unix 秒。已配置的快照过期拒绝调用，没有快照只用本地记录；未自动连接上游余额。反代可能切换上游，不承诺免费或模型身份。

按已安装版本的内容标记和任务选择 grill-me、grill-with-docs、diagnose、tdd、verification-before-completion、codebase-design、karpathy-guidelines。每次最多两条人工提炼的指导，不执行第三方脚本，不加载整份文档。attempts.json 中 skills 记录选择，无法单凭记录证明质量提升。

## 受管任务

要求受管时设置 managed=true，或超过 4 个明确输出时自动转原 MCP。主 Agent 提供 project、goal、inputs 文件名映射、outputs、verify_cmd 字符串，原 MCP 从项目读取文件，不接收内联内容。必须将依赖和验收要求写进 goal。先 dry-run，未允许高价模型或受管预检失败则停止。显式授权可通过 --agy-model gemini-4-hydrogen-low 指定模型。原受管路径使用其自身的租约与预算，--limit 仅适用于日常任务；日常路径的 AGY 最多一次。原 MCP 客户端自动等待，恢复只查询原 run_id。没有授权时绝不降级到非受管调用。

## 历史基线（旧版工作模型规划）

- 71 项回归通过。真实任务 run-9z9w0xke 用时 8.70 秒，5 次尝试含 1 次国际 429，双文件 GCC 测试通过 408 次断言。run-kl_gj2q7 仅给目标，9.84 秒、3 次尝试，另用固定 GCC 测试通过 5 次断言。受管预检 run-xqt4agd8 返回 QUICKSTART_REQUIRED 等阻断，模型请求为 0。
- 相同 30 项 unittest -v，通过 o200k_base 计数，原始日志 645，原 MCP 1600 字符截断配置的返回体 635，摘要 71。MCP 自报 1.500 秒，摘要命令自报 1.671 秒，计时口径略有不同。单样本只能说明回传文本变短，不能据此推算总账单或速度提升。文件见用户目录 .agenthub-lean 下的 measure.py、mcp-baseline.json、compact.json、regression-71.json。
