# AgentHub 验收记录

## Windows 0.6.1 候选

| 范围 | 结果与证据 |
| --- | --- |
| RC3 | [安装包自动验收](https://github.com/mamorrozer/AgentHub/actions/runs/50042540810)覆盖离线安装及虚拟 Worker 回归。同一 ZIP 已通过本人终端审批、单次执行、导出及恢复。包内 MCP 自检路径有误，使用独立补丁验证 Controller 30 项，Worker 19 项。 |
| RC2 | [自动检查通过](https://github.com/mamorrozer/AgentHub/actions/runs/50037074286)。随后本人审批通过，执行阶段因旧模块路径失败，未发行。修复见 [PR #5](https://github.com/mamorrozer/AgentHub/pull/5)。 |
| 恢复与成本 | [恢复矩阵](https://github.com/mamorrozer/AgentHub/blob/main/docs/evidence/r21-recovery/README.md)区分模拟故障和真实任务。[R22 对照](https://github.com/mamorrozer/AgentHub/blob/main/docs/evidence/r22-closeout/README.md)未证明稳定节省。 |

[公开下载](https://github.com/mamorrozer/AgentHub/releases)以已发布的附件为准。以下旧版记录只适用于各自的构建。

## 历史记录 · v0.4.2


For the separate v0.5 production Host source branch, use
[PRODUCTION_HOST_TEST_REPORT.md](PRODUCTION_HOST_TEST_REPORT.md) and
`PRODUCTION_HOST_RESULTS.json`. Historical synthetic PASS below does not prove
independent identity, production Host facts or file/network isolation.

## final8 最终交付核验

源码合成回归 PASS：492项，487通过、5项既有skip，0失败/错误；所有专项通过。独立安装、doctor、启停、备份恢复、隔离与持久性检查通过。**完整候选验收仍为 PARTIAL**：用户表示已审批，但本次对应账本为 RECEIVED、0审批、0执行；等待窗口结束后运行器已回滚并撤销纪元，不能证实final8完整执行/结果/历史/导出闭环。保留原始证据，不补写或迁移审批，不再要求用户输入命令。

final7曾有真实TTY成功审批和一次合成Worker成功执行，独立回读通过；它不替代final8。真实Gemini/Codex Worker仍BLOCKED：缺可信生产宿主、独立身份/OS隔离和生产KeyProvider证据；不得仅删安全闸启用。许可证UNRESOLVED_PENDING_OWNER_DECISION，publishable=false。附加断连测试被策略拒绝，保持NOT_RUN，不绕过。

final8 ZIP保持冻结，SHA-256为 `ec4304526607e2de5fa675b88cfaaead2bef4eca1d9f73e6b0a0fa2d12178c73`。本节是冻结后文档核验，不重建或替换ZIP；后文合成快照为对应测试阶段记录。当前完整结果见 CODEX_ACCEPTANCE_RESULTS.json（根目录文档使用docs/前缀）。原始验收位于runtime/accept-real-tty-final8/acceptance.json，后续核验位于runtime/final8-closeout/。

当前合成结果、日志SHA-256、数量与退出码统一见 CODEX_ACCEPTANCE_RESULTS.json，不手工复制另一套数字。

复现（CPython 3.12，离线wheels，本地Playwright缓存）：

```powershell
& "<python312>" -B -X utf8 scripts/run_acceptance_tests.py --work runtime/<new-run>
& "<python312>" -B -X utf8 tests/offline/run_offline.py --fast
& "<python312>" -B -X utf8 scripts/release_guard.py --source . --mode tree
```

完整runner包含Python全量、Antigravity、AF05恢复/集成/旁路负例、Browser Panel、Unified Tools、Browser Adapter/MCP、Local Bridge。5项既有skip仍按skip报告。新增安全回归保存红→绿证据，不使用expectedFailure制造PASS。

独立安装使用新ZIP、外部合成数据根和新工作目录：

```powershell
& "<python312>" -B -X utf8 scripts/verify_candidate.py <candidate.zip>
& "<python312>" -B -X utf8 scripts/accept_candidate.py <candidate.zip> --work runtime/<new-install-run> --full-tests --approval-window 1800 --browser-exe <browser.exe>
```

真实TTY操作仅由用户执行；禁止管道输入确认短语。CI仅能显式使用 --ci-non-interactive，输出PARTIAL_NO_TTY，不能称为完整PASS。安装验收通过前不得复用被拒收ZIP。正式license guard须在未决许可证下以非零退出，不能把该负向控制称为正式发布通过。

原始证据分类：SYNTHETIC（隔离项目及模拟Worker）、REAL（真实已安装进程/浏览器观察）、NOT_RUN/BLOCKED（缺人工或宿主能力）。安装浏览器REAL不等于真实模型执行。

额外本地HTTP断连测试曾被自动审批审查拒绝（blocked by policy），未重试或绕过；该额外项NOT_RUN。


当前结果由 [CODEX_ACCEPTANCE_RESULTS.json](archive/CODEX_ACCEPTANCE_RESULTS.json) 与 [CODEX_ACCEPTANCE_AND_TEST_REPORT.md](archive/CODEX_ACCEPTANCE_AND_TEST_REPORT.md) 统一定义。源代码合成回归通过不代表独立安装、真实TTY或模型Worker通过。final3为历史基线；final4是客户端适配失败历史；final5源码回归通过但安装后测试隔离失败，候选已拒收。final7完整合成与安装自动化已通过；真实TTY执行及独立后续回读成功，但原harness事件名误断言导致FAIL。final8修复该验收器契约，独立安装和新审批以新报告为准，旧审批不迁移。

原文档逐字备份位于 `runtime/final-closure-20261209/original-documents/`；所有原始运行、失败日志和ZIP保留，历史数量不再作为当前结果。
