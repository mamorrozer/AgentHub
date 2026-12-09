# AgentHub v0.4.2-preview 最终工程验收（final8）

## final8 最终交付核验

源码合成回归 PASS：492项，487通过、5项既有skip，0失败/错误；所有专项通过。独立安装、doctor、启停、备份恢复、隔离与持久性检查通过。**完整候选验收仍为 PARTIAL**：用户表示已审批，但本次对应账本为 RECEIVED、0审批、0执行；等待窗口结束后运行器已回滚并撤销纪元，不能证实final8完整执行/结果/历史/导出闭环。保留原始证据，不补写或迁移审批，不再要求用户输入命令。

final7曾有真实TTY成功审批和一次合成Worker成功执行，独立回读通过；它不替代final8。真实Gemini/Codex Worker仍BLOCKED：缺可信生产宿主、独立身份/OS隔离和生产KeyProvider证据；不得仅删安全闸启用。许可证UNRESOLVED_PENDING_OWNER_DECISION，publishable=false。附加断连测试被策略拒绝，保持NOT_RUN，不绕过。

final8 ZIP保持冻结，SHA-256为 `ec4304526607e2de5fa675b88cfaaead2bef4eca1d9f73e6b0a0fa2d12178c73`。本节是冻结后文档核验，不重建或替换ZIP；后文合成快照为对应测试阶段记录。当前完整结果见 CODEX_ACCEPTANCE_RESULTS.json（根目录文档使用docs/前缀）。原始验收位于runtime/accept-real-tty-final8/acceptance.json，后续核验位于runtime/final8-closeout/。

合成自动化结果：**PASS**。真实 Worker E2E：**BLOCKED**。真实 TTY 审批及完整人工闭环：**NOT_RUN**，以独立候选安装的 `acceptance.json` 后续回读为准。许可证未决，publishable=false。

环境：Windows 11、CPython 3.12.10、Node 24；离线 wheels 和本地 Playwright 缓存。输入快照：`sha256:ae89717bba10da13893406b8997a3cabe5cce876a761a90634a10807c5f890cb`。原始日志：`runtime/acceptance-python312-final8-20261209/`；日志哈希在 [CODEX_ACCEPTANCE_RESULTS.json](CODEX_ACCEPTANCE_RESULTS.json)。这些测试属于隔离合成项目。

| Suite | Run | Pass | Skip | Outcome / exit |
| --- | ---: | ---: | ---: | --- |
| doctor | - | - | - | PASS / 0 |
| focused | 50 | 50 | 0 | PASS / 0 |
| key_subset | 38 | 38 | 0 | PASS / 0 |
| full_unit | 492 | 487 | 5 | PASS / 0 |
| antigravity | 19 | 19 | 0 | PASS / 0 |
| af05_recovery | 22 | 22 | 0 | PASS / 0 |
| af05_integration | 10 | 10 | 0 | PASS / 0 |
| af05_bypass | 10 | 10 | 0 | PASS / 0 |
| ui_time | 2 | 2 | 0 | PASS / 0 |
| browser_probe_contract | 4 | 4 | 0 | PASS / 0 |
| panel_browser | 4 | 4 | 0 | PASS / 0 |
| local_bridge | 45 | 45 | 0 | PASS / 0 |
| unified_tools | 15 | 15 | 0 | PASS / 0 |
| browser_adapter | 23 | 23 | 0 | PASS / 0 |

final7曾完成真实Windows TTY审批及一次成功合成Worker执行，独立回读结果/导出/11产物/拒绝重放均PASS；原harness因旧事件名误断言而FAIL，原始证据保留。final8修正为账本当前RESULT_PUBLISHED契约并新增8项回归；新包仍须新审批。

修复范围：审批/执行纪元与状态原子门、数据根隔离、S03路径授权、写回预备份与失败恢复、AF05恢复摘要和OS锁、Browser MCP错误/退出/并发启动、精确64位文件身份、Worker预算生命周期与跨项目结算、Codex参数/环境/stderr/终态、agy pin fail-closed、安装参数与离线依赖失败闭合、F-05/F-06和发行清单。

F-05：两个 config.json 夹具保持源码保护；SHA256SUMS.txt/MANIFEST.json 仅按根相对路径排除。F-06：.github是repo-only，不打包且不计源码摘要；发行离线结构不要求CI文件。Vendor在发行包和测试快照中只复制115个已校验文件，清单数量一致。

真实模型能力缺口见 [GEMINI_CODEX_PROVIDER_READINESS.md](GEMINI_CODEX_PROVIDER_READINESS.md)。Codex仍显式选择，模型verified=false、在线额度0；没有伪造或绕过真实审批。S05真实图形窗口未验收，额外HTTP断连测试曾被自动审批审查拒绝（blocked by policy），未重试或绕过；已有生命周期/恢复回归不依赖该项。

写回验证覆盖进程异常路径，未证明断电持久性；未证明OS独立身份/隔离或消除所有TOCTOU。不得把合成测试说成真实Worker E2E。

历史 final3：456 run / 451 pass / 5 skip，focused50/50；原始final1/2/3与本轮红绿日志全部保留。final3是本轮输入基线，当前结果以final8为准。final4全量曾因旧HTTP客户端缺session出现1个setup error；原失败日志保留，其app内单个测试随后被替换用于诊断，不作为最终输入快照。final5源码回归通过，但独立安装测试隔离失败，ZIP已拒收；final8重新构建并验证。原文档已逐字备份到 `runtime/final-closure-20261209/original-documents/`。

复现：`<python312> -B -X utf8 scripts/run_acceptance_tests.py --work runtime/<new-run>`。构建与验收命令详见 HANDOVER.md；所有输出须选新目录，禁止覆盖原始证据。Git commit和目标功能分支push须在要求的验证后完成；不修改main、不force push、不发布Release。
