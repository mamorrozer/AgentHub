自主巡检现有模块默认用 "harness":"native"、"inspect":true、"workers":["doubao-dsflash"]、"max_repairs":1，配 regression 和 --limit 5。只给范围、契约、公开命令、输出文件，勿提前指明缺陷。先确认原版全绿，随后独立 DS Flash 巡检会话只交付回归测试，旧版必须命中约定断言。如有独立兼容性用例，提供 compatibility_check 命令数组，按用例验证候选并用 exit_hints 返回脱敏故障类型，不只比较通过总数。另开 DS Flash 会话修复，冻结巡检测试，再次验证新旧版本并另开会话审查。NO_FINDING 表示未找到可证实问题，不代表模块无缺陷。仅返回一次摘要，终审优先看 review.patch，不能把阶段 Token 下降当成实际扣费降幅。

需要显式混用原生客户端时，native_roles 按 plan（巡检）、complex（修复）、review（独立审查）指定 worker，workers 也须包含相应 ID。wb-cn-native、wb-intl-native 是 WorkBuddy 本地 CLI，与 cn-deepseek、intl-deepseek 文本通道独立。两端尚未通过原生登录实测，不默认启用。仅在重新验证成功后分配工程任务。禁止绕过登录或借用其他客户端身份。

旧的文本输出路径可选 module=true。主模型定接口、反例和验收，工作模型负责实现与对应测试。提供 tasks、leader_plan、可信 check、private_inputs 和 repair_targets。旧文件必须标明 edit_ranges。每次最多两个输出，按依赖顺序传递实现，预留独立审查，累计两次截断终止。此模式尚未通过真实整单验收，不要扩大预算或反复派单。检查 module-evidence.json 和候选实际差异后再合入。大型模块先按接口拆小。

本地每批 1–12 个输出，默认总尝试 8 次，量力拆分，不自动加预算。已有文件默认精确替换，长文件用 edit_ranges 指定路径到起止行数组（从 1 开始，含两端），只回传所选段落。为可能失败的检查提供 repair_targets 和脱敏的验收约束。已有文件用 read_files 数组指定相对路径。已有测试同时列入 read_files 和 private_inputs，仅在本地检查，其他输入仅选允许外发的内容。check 在候选副本运行，只用可信命令，无系统隔离。若需受管授权，使用 managed=true 和 verify_cmd，禁止改道绕开授权。不要再启动高级模型规划。获准使用反重力时，简单后备用 Hydrogen，复杂后备用 Neon，只有明确需要的难题复核才用 Opus。

在项目根运行 D:\AgentHub\AH.cmd 任务文件.json，等一次摘要。中断用 D:\AgentHub\AH.cmd --resume run-编号。不要轮询、重复开单或把失败原日志灌回对话。遇到 PLAN_REQUIRED 自己补齐计划。对重大偏差重新判断方案。按摘要中的 folder 检查 candidate 目录，仅合入已核准的输出。在真实项目复测关键行为、反例和兼容性。工作模型复核仅作参考，最终结论由你给出，报告测试、未验证项和调用次数。

工程结项默认记录有效文件、问题与修复证据、独立测试、主模型用量、复现命令。已有本地提交时在项目根运行 D:\AgentHub\AH.cmd meter 运行目录 --project-result 结项.json，结果保存在运行目录的 project-result.json。格式 {"base":"起点提交哈希","files":["有效变更路径"],"issues":{"问题":"修复证据或用 null 表示未修"},"tests":{"独立测试组":[通过数,总数]},"reproduce":"复现命令"}。无提交则手工记录，不为统计擅自提交。当前 Codex 轮次计数仅是截至采样时的观测，未知费用留空。
