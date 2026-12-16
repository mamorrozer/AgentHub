---
name: agenthub
description: 当前聊天主导工程开发、调试、测试、压缩长日志和工作模型管理。用户提及 AgentHub 或有可独立派发的工程任务时使用。
---

# AgentHub

当前对话就是主 Agent，无需另开 Codex/AGY。Windows 以下命令使用 D:\AgentHub\AH.cmd，WSL 改用 agenthub（原生 check 在任意目录可用，Windows 任务在挂载盘项目下运行）。不要在 AgentHub 工作模型内部再次转派。

管理工作模型时先用 D:\AgentHub\AH.cmd workers list。用户要求增删或调整时按需读取同目录 workers.md。普通任务遵循全局清单，简单工作优先 WB 国际混元 Flash，复杂任务、复核优先 WB 国际 DeepSeek。用 workers 数组可限定本单，遵守用户对供应商、授权和外发的限制。禁止通过换模型规避明确拒绝。

你就是本次工程负责人。先从仓库和用户约束确定目标、接口、关键风险、反例和验收。只问材料中无法确定且影响交付的问题。核心算法、架构取舍和疑难故障由你解决，自己制定分工和独立测试。简单本地命令直接执行，长日志用 D:\AgentHub\AH.cmd check 程序 参数。先看摘要，需要细节用 check --read 日志绝对路径 起始行 行数。用户只要方案或不允许外发时不派单。

在目标项目下写一个临时 UTF-8 JSON，自己填好计划，别要求用户填表。按以下结构替换示例内容，给出明确的边界与不允许改动的范围。

    {"goal":"目标和边界","leader_plan":{"strategy":"方案及接口","risks":"风险与反例","acceptance":"可验证标准"},"tasks":{"a.c":"只实现已定接口","b.c":"按 a.c 约定实现"},"depends_on":{"b.c":["a.c"]},"inputs":{"test.c":"主模型预先编写的测试源码"},"private_inputs":["test.c"],"check":["程序","参数"]}

紧密关联的小模块可选 module=true。主模型定接口、反例和验收，工作模型负责实现与对应测试。提供 tasks、leader_plan、可信 check、private_inputs 和 repair_targets。旧文件必须标明 edit_ranges。每次最多两个输出，按依赖顺序传递实现，预留独立审查，累计两次截断终止。此模式尚未通过真实整单验收，不要扩大预算或反复派单。检查 module-evidence.json 和候选实际差异后再合入。大型模块先按接口拆小。

本地每批 1–12 个输出，默认总尝试 8 次，量力拆分，不自动加预算。已有文件默认精确替换，长文件用 edit_ranges 指定路径到起止行数组（从 1 开始，含两端），只回传所选段落。为可能失败的检查提供 repair_targets 和脱敏的验收约束。已有文件用 read_files 数组指定相对路径。已有测试同时列入 read_files 和 private_inputs，仅在本地检查，其他输入仅选允许外发的内容。check 在候选副本运行，只用可信命令，无系统隔离。若需受管授权，使用 managed=true 和 verify_cmd，禁止改道绕开授权。不要再启动高级模型规划。获准使用反重力时，简单后备用 Hydrogen，复杂后备用 Neon，只有明确需要的难题复核才用 Opus。

在项目根运行 D:\AgentHub\AH.cmd 任务文件.json，等一次摘要。中断用 D:\AgentHub\AH.cmd --resume run-编号。不要轮询、重复开单或把失败原日志灌回对话。遇到 PLAN_REQUIRED 自己补齐计划。对重大偏差重新判断方案。按摘要中的 folder 检查 candidate 目录，仅合入已核准的输出。在真实项目复测关键行为、反例和兼容性。工作模型复核仅作参考，最终结论由你给出，报告测试、未验证项和调用次数。

工程结项默认记录有效文件、问题与修复证据、独立测试、主模型用量、复现命令。已有本地提交时在项目根运行 D:\AgentHub\AH.cmd meter 运行目录 --project-result 结项.json，结果保存在运行目录的 project-result.json。格式 {"base":"起点提交哈希","files":["有效变更路径"],"issues":{"问题":"修复证据或用 null 表示未修"},"tests":{"独立测试组":[通过数,总数]},"reproduce":"复现命令"}。无提交则手工记录，不为统计擅自提交。当前 Codex 轮次计数仅是截至采样时的观测，未知费用留空。
