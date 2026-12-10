# AgentHub v0.4.2 集成收口报告

Separate v0.5 production Host source work is recorded in
[PRODUCTION_HOST_TEST_REPORT.md](PRODUCTION_HOST_TEST_REPORT.md). Its production
status is BLOCKED. This v0.4.2 report remains historical and is not a sandbox or
real-provider acceptance claim for that branch.

## final8 最终交付核验

源码合成回归 PASS：492项，487通过、5项既有skip，0失败/错误；所有专项通过。独立安装、doctor、启停、备份恢复、隔离与持久性检查通过。**完整候选验收仍为 PARTIAL**：用户表示已审批，但本次对应账本为 RECEIVED、0审批、0执行；等待窗口结束后运行器已回滚并撤销纪元，不能证实final8完整执行/结果/历史/导出闭环。保留原始证据，不补写或迁移审批，不再要求用户输入命令。

final7曾有真实TTY成功审批和一次合成Worker成功执行，独立回读通过；它不替代final8。真实Gemini/Codex Worker仍BLOCKED：缺可信生产宿主、独立身份/OS隔离和生产KeyProvider证据；不得仅删安全闸启用。许可证UNRESOLVED_PENDING_OWNER_DECISION，publishable=false。附加断连测试被策略拒绝，保持NOT_RUN，不绕过。

final8 ZIP保持冻结，SHA-256为 `ec4304526607e2de5fa675b88cfaaead2bef4eca1d9f73e6b0a0fa2d12178c73`。本节是冻结后文档核验，不重建或替换ZIP；后文合成快照为对应测试阶段记录。当前完整结果见 CODEX_ACCEPTANCE_RESULTS.json（根目录文档使用docs/前缀）。原始验收位于runtime/accept-real-tty-final8/acceptance.json，后续核验位于runtime/final8-closeout/。

本轮实现了核心审批、数据根、备份/写回、Browser MCP、Worker/模型路由和打包工具的工程修复；最终交付资格取决于当前验收和独立安装结果。

| 链路 | 实际验证边界 |
| --- | --- |
| 项目→草稿→账本 | 自动化合成项目 |
| 授权→人工审批 | 非TTY拒绝已测；真实人工审批待验 |
| Worker执行→状态/结果/历史→导出 | 合成回归已测；候选安装完整闭环以acceptance.json为准 |
| 结果写回/恢复 | 授权边界、摘要、备份及失败恢复自动化回归 |
| Browser/Local Bridge/L03 | 隔离本地浏览器与精确文件身份回归；S05真实图形窗口NOT_RUN |
| Gemini/Codex | 适配器/路由/预算合成回归；真实Worker BLOCKED，详见GEMINI_CODEX_PROVIDER_READINESS.md |
| 候选包 | 固定依赖，构建后SHA-256/清单逐项校验，独立安装复验 |
| 正式发行 | 许可证未决，publishable=false；未创建Release |

Codex保持显式选择，所有模型execution.verified=false；没有用配置开关把同用户测试broker冒充受信任生产宿主。只有实际验证的能力才能升级为verified。

Git交付只允许目标功能分支，推送前重新检查远端祖先关系；不force push、不修改main。


当前结果由 [CODEX_ACCEPTANCE_RESULTS.json](CODEX_ACCEPTANCE_RESULTS.json) 与 [CODEX_ACCEPTANCE_AND_TEST_REPORT.md](CODEX_ACCEPTANCE_AND_TEST_REPORT.md) 统一定义。源代码合成回归通过不代表独立安装、真实TTY或模型Worker通过。final3为历史基线；final4是客户端适配失败历史；final5源码回归通过但安装后测试隔离失败，候选已拒收。final7完整合成与安装自动化已通过；真实TTY执行及独立后续回读成功，但原harness事件名误断言导致FAIL。final8修复该验收器契约，独立安装和新审批以新报告为准，旧审批不迁移。

原文档逐字备份位于 `runtime/final-closure-20261209/original-documents/`；所有原始运行、失败日志和ZIP保留，历史数量不再作为当前结果。
