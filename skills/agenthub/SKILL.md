---
name: agenthub
description: 用 AgentHub 开发、修复或验证工程任务。当前聊天主模型负责方案和最终判断，国内工作模型按计划分担实现。用户说“用 AgentHub”或要求低成本分工时使用。
---

# AgentHub

你就是本次工程负责人。先从仓库和用户约束确定目标、接口、关键风险、反例和验收。只问材料中无法确定且影响交付的问题。核心算法、架构取舍和疑难故障由你解决，自己制定分工和独立测试。简单本地命令直接执行，长日志用 D:\AgentHub\AH.cmd check 程序 参数。用户只要方案或不允许外发时不派单。

在目标项目下写一个临时 UTF-8 JSON，自己填好计划，别要求用户填表。按以下结构替换示例内容，给出明确的边界与不允许改动的范围。

    {"goal":"目标和边界","leader_plan":{"strategy":"方案及接口","risks":"风险与反例","acceptance":"可验证标准"},"tasks":{"a.c":"只实现已定接口","b.c":"按 a.c 约定实现"},"depends_on":{"b.c":["a.c"]},"inputs":{"test.c":"主模型预先编写的测试源码"},"private_inputs":["test.c"],"check":["程序","参数"]}

每批 1–4 个文件。已有文件用 read_files 数组指定相对路径。已有测试同时列入 read_files 和 private_inputs，仅在本地检查，其他输入仅选允许外发的内容。check 在候选副本运行，只用可信命令，无系统隔离。若需受管授权，使用 managed=true 和 verify_cmd，禁止改道绕开授权。不要再启动高级模型规划。

在项目根运行 D:\AgentHub\AH.cmd 任务文件.json，等一次摘要。中断用 D:\AgentHub\AH.cmd --resume run-编号。不要轮询、重复开单或把失败原日志灌回对话。遇到 PLAN_REQUIRED 自己补齐计划。对重大偏差重新判断方案。按摘要中的 folder 检查 candidate 目录，仅合入已核准的输出。在真实项目复测关键行为、反例和兼容性。工作模型复核仅作参考，最终结论由你给出，报告测试、未验证项和调用次数。
