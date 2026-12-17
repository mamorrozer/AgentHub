# AgentHub 主模型规划与验收

安装后，在程序目录的 PowerShell 中先运行 `& .\scripts\bin\AH.cmd submit --help`。帮助页只在本机显示，不会派单。切到目标工程后用启动器绝对路径执行命令，工作目录应保持在目标工程。受管任务仍须配置已授权的 MCP 客户端。使用线上模型前请核对数据范围和额度。

以下命令假设 AH.cmd 已在 PATH 上，未加入时用启动器完整路径。可用 python scripts/install_agenthub_skill.py --launcher "<启动器完整路径>" 把本机入口写入已安装的技能。

在本地工作区直接说目标。其他本机项目的 Codex 或 Antigravity 对话可说“用 AgentHub 给这个项目补齐输入校验和测试”。Codex 可显式指定 $agenthub。统一技能源在 scripts/agenthub/SKILL.md，本机副本分别在 ~/.agents/skills/agenthub 和 ~/.gemini/config/skills/agenthub。旧会话若未刷新，打开新对话。仅本机安装，不适用于云端会话。

## 多客户端入口和共享调度

同一台 Windows 机器上的客户端都可从当前项目执行 AH.cmd，用户只需在支持 Skill 的本地对话中说“用 AgentHub 做……”。谁接到目标，谁规划并签收候选。客户端能否自动选中技能取决于自身设置，纯云端聊天无法直接运行本机命令。工作模型不应递归调用本技能。

scripts/install_agenthub_skill.py 把技能与管理说明同步到本机已有技能目录。支持的客户端目录包括 .agents、Gemini、Antigravity、Claude、OpenCode、WorkBuddy、DSH 和 Cursor。配置变更不用重新同步，详见 [工作模型命令](../scripts/skills/agenthub/workers.md)。每次准备派发时读取共享清单，正在执行的请求不会撤销。对单个任务可用 workers 数组限制可用模型，例如 ["intl-deepseek","intl-flash"]。不在清单的 ID 不会被调用。密钥只通过命名的用户环境变量传入，调用自定义地址会发送相关任务材料；多个自定义 ID 的额度分别计数。请勿将同一额度池重复注册。

默认 free_first 的简单任务首选 intl-flash，复杂任务和审查首选 intl-deepseek，另一款国际模型次之。同角色最近 24 小时至多 32 条记录中，排除拒绝和中断后满 5 次、有效成功率不超过三分之一的默认通道降低优先级，已知验收失败计为未成功。历史平滑成功率用于同级排序，不单独发探测请求。明确的优先级和指定 Worker 保留。国际版单模型 429 只冷却该模型，同时保留通道共享并发、额度快照和认证冷却。旧版本已经写入的通道冷却在到期后自然失效。明确的内容拒绝停止转派。代理可将上游状态转换为普通文本，无法识别所有任意表述。模型实际计费仍由上游决定。

WSL 的 ~/.local/bin/agenthub 指向 scripts/agenthub-wsl。agenthub check 在 Linux 原生目录工作，agenthub workers list 和 stats 读取 Windows 同一配置。派单 JSON 与工作项目必须在 Windows 挂载盘，check 字段使用 Windows 命令。Linux 原生命令另用 agenthub check 执行。长日志自动保留原文和 SHA256，check --read 日志路径 500 10 从第 500 行读 10 行。单次最多 100 行、4096 字符。短输出保留，长输出去重并提取首尾及诊断。此功能在本地独立实现，未绑定特定 Bash 插件。

## 分工

当前对话负责理解需求、探索项目、提出方案、冻结接口和验收，处理关键风险以及终审。工作模型承担范围清晰的实现。不要让用户写任务文件。主 Agent 按 scripts/leader-ring.json 的例子生成临时 UTF-8 JSON，目标项目根目录下用以下入口。第一条会提交实际工作模型请求。

    AH.cmd scripts/leader-ring.json --limit 5
    AH.cmd --resume run-编号
    AH.cmd check .venv\Scripts\python.exe -m unittest -v tests.test_lean

裸 --goal 现在返回 PLAN_REQUIRED，零模型调用。只有明确指定 --worker-plan 才使用旧的工作模型规划。日常调用提供 goal、leader_plan（strategy、risks、acceptance 字符串）与 tasks（输出路径到任务要求的映射）。可省略 outputs。depends_on 定义依赖，同批并发两项，每单最多十二个输出。read_files 读取项目相对路径，inputs 直接附上文件文本。独立测试用 private_inputs 列出对应输入路径，从工作模型输入和检查反馈中排除，测试文件仍保存在本地。不要把私有内容写进 goal、任务说明或输出。check 是可信 argv，临时副本不是系统沙箱。代码在当前用户权限下运行。

默认不再重复调用工作模型审查。review=true 要求额外独立工作模型复核，不能取代主模型判断。CHECK_EXIT_ZERO 只表明检查成功退出，CANDIDATE 没有运行检查。final_review=REQUIRED 提醒主模型审查并在项目中验证，程序不自动盖章。检查 candidate 中对应输出，只合入经核准的差异。脚本不会自动合入。重启用原编号恢复，未知结果不自动重放。运行目录为 ~/.agenthub-lean/run-编号。

## 预算和边界

日常执行复用 BudgetLedger、进程锁与步骤缓存。--limit 默认为 8，本地启动前扣减，不等于上游费用。本地上限可明确设置到 24，原受管上限不变。日常与受管分支仍使用不同的预算、授权和恢复记录。不得用日常路径绕过受管要求。受管路径不能保证私有输入隔离，私有检查必须单独在本地执行。

## 修改已有项目

先读取原文件及接口，再由主模型确定改动范围。read_files 提供现有文件的相对路径，默认使用逐行精确匹配的 SEARCH/REPLACE 块。匹配必须唯一，多个块不能重叠。工作模型只返回纯文本标记段。edit_ranges 可把指定输出限定到原文件连续行，例如 {"main.c":[31,48]}，从 1 开始，含两端。范围外文本在本地拼回。单个普通输入上限 24 KB，指定范围的输入和隐藏测试可达 2 MB。跨文件依赖仍会附上上游产物，完整请求超过 24,000 字符时拆小。WB 最多请求 4,096 个输出 token，解析层另设 12,288 字节防护，二者不是换算关系。截断停止当前步骤，缩小范围后重新提交，勿盲目重复原请求。

check_timeout 默认 90 秒，上限 600。已确认超时记 TIMEOUT，启动失败记 START_FAILED。异常退出遗留 started 缺乏执行结论时仍停止重放。隐藏测试只反馈错误类型、目标路径和行号。优先按编译器错误定位修改，无法定位时用主模型指定的 repair_targets。多文件且两者均缺失时交回主模型。max_repairs 默认 1，可明确设 0–3，不会增加总调用上限。

## 计量与调度

    AH.cmd stats
    AH.cmd meter %USERPROFILE%\.agenthub-lean\run-编号
    AH.cmd meter %USERPROFILE%\.agenthub-lean\run-编号 --usage usage.json --codex-window 12

stats 按模型和角色分开统计最近 24 小时的调用次数、协议有效次数、参与检查的输出及其中检查通过的输出。共用测试只能表明组合结果，不能证明每个模型独立成功。启用此版本前的任务无工程计数。计量详见 lean_meter.py 顶部格式。计费不全保留 null。摘要按本机 o200k_base 词表计算，计量器不可用时保留未知。可选 --codex-window 仅读取当前 Codex 线程的用量事件，按请求落盘前、执行期间和摘要落盘后三个时间窗列出累计输入、缓存输入和输出，不将时间窗冒充精确规划和验收账单。若中途发生其他工作，会混入相同时间窗。主模型各阶段准确值需用 --usage 提供。

本机 policy.json 设置 preference=free_first，国际免费名优先，国内积分后备。可切换 cn_first 或 history。代理可能内部切换或计费。agy_fallback=auto 时 WB 不可用后简单任务尝试 Hydrogen Low、复杂任务尝试 Neon Medium，每单合计至多启动一次 AGY，OpenCode 最末。禁止外发到 AGY 的项目应使用允许的本地路径，不提交给已启用跨供应商后备的任务。只有明确选择 --agy-model claude-opus-5-5-low 且 review=true 时才请求一次 Opus 复核。DeepSeek 优惠小时以本机已核实的权益为准，默认空。

## 真实项目验收记录

- 在 scripts/lean-existing 下执行 AH.cmd task.json --limit 5 可复测已有三文件接口扩展，会实际请求模型。run-59mnytdn 耗时 5.02 秒，三次国内请求，回报 933 输入和 493 输出，独立 GCC -O2 复测覆盖旧用例和新增覆盖写入行为。
- AgentHub 自身 lean_check.py 与测试文件的多套件汇总修复，前两次完整上下文截断，两次精确范围尝试未通过全部独立检查，另有一次范围参数无效且未发请求。主模型接手修正并运行独立检查。工作模型不能独立完成此案例。

## 主模型方案实测

scripts/leader-ring.json 由主模型侧预先指定头文件 ABI、两组实现和独立测试。run-qx3irahd 耗时 3.89 秒，3 次本地调用，0 次工作模型规划。三文件通过 GCC C11 及 10,000 次确定性操作对照，共 40,031 次断言。终审另以 -O2 复测通过。首次运行 run-n29i2ifm 在实现通过后因额外复核 429 和超时阻断，修改默认复核策略后从断点回收，原始失败保存在 initial-blocked.json。76 项关联测试通过。没有测量整个任务的主模型用量。Codex app-server 确认发现技能。早期 AGY 预检因地区受阻，最新 CLI 已确认 Hydrogen Low、Opus Low 和 /agenthub 技能可用。

## 路由与技能

默认 free_first 优先健康的国际免费通道，复核排除已成功实施的同一路由。可在用户目录 .agenthub-lean/policy.json 设置 {"cheap_hours_hk":[12,13,20,21]}，只作偏好示例，未核实优惠时段。按最近 24 小时同角色最多 32 次协议成功率重排。协议成功不代表工程质量。429 冷却 900 秒（国际版按模型，其他按通道），超时 90 秒，模型缺失 86400 秒，认证失败 1800 秒。国内并发最多 2，其余通道各 1，进程异常后名额 180 秒失效。OpenCode 处于末位，未证明可用。可用同目录 quota.json 提供 {"intl":{"observed_at":时间戳,"expires_at":时间戳,"remaining":剩余请求数}}，时间为 Unix 秒。已配置的快照过期拒绝调用，没有快照只用本地记录；未自动连接上游余额。反代可能切换上游，不承诺免费或模型身份。

按已安装版本的内容标记和任务选择 grill-me、grill-with-docs、diagnose、tdd、verification-before-completion、codebase-design、karpathy-guidelines。每次最多两条人工提炼的指导，不执行第三方脚本，不加载整份文档。attempts.json 中 skills 记录选择，无法单凭记录证明质量提升。

## 受管任务

要求受管时设置 managed=true，文件数量不再自动切换到受管流程。主 Agent 提供 project、goal、inputs 文件名映射、outputs、verify_cmd 字符串，原 MCP 从项目读取文件，不接收内联内容。必须将依赖和验收要求写进 goal。先 dry-run，未允许高价模型或受管预检失败则停止。显式授权可通过 --agy-model gemini-4-hydrogen-low 指定模型。原受管路径使用其自身的租约与预算，--limit 仅适用于日常任务；日常路径的 AGY 最多一次。原 MCP 客户端自动等待，恢复只查询原 run_id。没有授权时绝不降级到非受管调用。

## 历史基线（旧版工作模型规划）

- 71 项回归通过。真实任务 run-9z9w0xke 用时 8.70 秒，5 次尝试含 1 次国际 429，双文件 GCC 测试通过 408 次断言。run-kl_gj2q7 仅给目标，9.84 秒、3 次尝试，另用固定 GCC 测试通过 5 次断言。受管预检 run-xqt4agd8 返回 QUICKSTART_REQUIRED 等阻断，模型请求为 0。
- 相同 30 项 unittest -v，通过 o200k_base 计数，原始日志 645，原 MCP 1600 字符截断配置的返回体 635，摘要 71。MCP 自报 1.500 秒，摘要命令自报 1.671 秒，计时口径略有不同。单样本只能说明回传文本变短，不能据此推算总账单或速度提升。文件见用户目录 .agenthub-lean 下的 measure.py、mcp-baseline.json、compact.json、regression-71.json。
