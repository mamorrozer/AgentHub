# AgentHub v0.5 核心产品交付与交接

## Separate production Host source checkpoint

The branch `codex/agenthub-v05-production-host` starts at v0.5 R1 commit
`acdcb0f509cfce6b50aec0bc6283d245e3a46917`. New CNG key, Grant/replay,
Windows token/AppContainer preparation and SCM entrypoint code is documented in
`docs/PRODUCTION_HOST_ARCHITECTURE.md`. Current verification and all missing
production acceptance criteria are in `docs/PRODUCTION_HOST_TEST_REPORT.md`.
Production is still BLOCKED; R1 and all historical evidence below are unchanged.

## v0.5 core usability branch

Current delivery checkpoint: `docs/V05_DELIVERY_STATUS.md`. Packaged source-freeze results and post-freeze delivery documentation are kept distinct.

This branch starts at `67f6fe11315812b96a676fc81032583ec70ae683`. Current v0.5 instructions and acceptance boundaries are in `docs/V05_DELIVERY_GUIDE.md`, `docs/V05_INSTALL_USAGE.md`, and `docs/V05_TASK_LIFECYCLE.md`. The v0.4.2/final8 records below are historical evidence, not v0.5 results. Preserve the original final8 checkout, ZIP and raw evidence. Production Provider integration belongs to Gemini; this core branch does not claim verified real Provider execution. License remains unresolved and publishable=false.

Approval observation timeout must checkpoint and stop, never restore the live root. Resume the same frozen ZIP/session after verifying identity and epochs. Recovery tests use a disposable copy; real restore still revokes old authorization. Real Windows TTY approval remains a user action.


## final8 最终交付核验

源码合成回归 PASS：492项，487通过、5项既有skip，0失败/错误；所有专项通过。独立安装、doctor、启停、备份恢复、隔离与持久性检查通过。**完整候选验收仍为 PARTIAL**：用户表示已审批，但本次对应账本为 RECEIVED、0审批、0执行；等待窗口结束后运行器已回滚并撤销纪元，不能证实final8完整执行/结果/历史/导出闭环。保留原始证据，不补写或迁移审批，不再要求用户输入命令。

final7曾有真实TTY成功审批和一次合成Worker成功执行，独立回读通过；它不替代final8。真实Gemini/Codex Worker仍BLOCKED：缺可信生产宿主、独立身份/OS隔离和生产KeyProvider证据；不得仅删安全闸启用。许可证UNRESOLVED_PENDING_OWNER_DECISION，publishable=false。附加断连测试被策略拒绝，保持NOT_RUN，不绕过。

final8 ZIP保持冻结，SHA-256为 `ec4304526607e2de5fa675b88cfaaead2bef4eca1d9f73e6b0a0fa2d12178c73`。本节是冻结后文档核验，不重建或替换ZIP；后文合成快照为对应测试阶段记录。当前完整结果见 CODEX_ACCEPTANCE_RESULTS.json（根目录文档使用docs/前缀）。原始验收位于runtime/accept-real-tty-final8/acceptance.json，后续核验位于runtime/final8-closeout/。

## 当前工程收口状态

final8 自动化：**PASS / SYNTHETIC**。单一摘要见 `docs/CODEX_ACCEPTANCE_RESULTS.json`（docs内使用同目录）；完整报告见 `docs/CODEX_ACCEPTANCE_AND_TEST_REPORT.md`。真实TTY/模型执行不计入合成PASS；候选安装原始结果以 runtime 独立验收目录为准。

## 历史实现与操作说明

## 历史供应商观察（不是本轮真实执行验证）

`config/model_resources.json` 共 5 个目录条目：Gemini `gemini-4-hydrogen-medium`、`gemini-4-neon-medium`、`gemini-4-neon-high`、`gemini-4-carbon-medium`；Codex `gpt-6.1-sol`。这些是目录声明：Auth=UNVERIFIED，quota/price=UNKNOWN，execution.verified=false，auto_executable=false，availability=UNKNOWN。默认 model router 禁用；Codex 保持 explicit-only，项目配置 enabled=false、subscription_status=unknown。

此前仅一次独立 Gemini CLI smoke 使用 `gemini-4-hydrogen-low`；Codex CLI 0.172.0 已安装，login status 曾观察为 Logged in。这些观察不证明 AgentHub Worker E2E。较后的 Antigravity CLI 请求返回账户资格错误，禁止重试或绕过。

已提供的固定版本证据：agy.exe 1.5.21；Authenticode Valid；签名者 Google LLC；SHA256 `937CB9AE141B4FF2E0488BBDFE348E5347288F5A16FFF3241B162B6D23A4C74E4`。两个顶层 config pin block 均已更新；嵌套历史真实请求中的 1.5.20 保持为历史证据。此句属于历史文档编辑记录；本轮工程修复已更新 pin 校验和 Worker 实现，仍未执行真实模型任务。

## 1. 交付概述

本工程（`<repo-root>`）已完成从局部集成原型到可安装、可运行、可维护个人 AI 工程协作平台的最终产品收口：

- **基线冻结标签**：`v0.4.2-pre-closure-freeze`（`0cd37cc`）
- **当前构建**：`0.4.2-preview` / `v042-20261207-DIGEST-FIX`（AD02 定向修复）
- **候选发行包**：`<release-dir>\AgentHub_v0.4.2-preview-candidate.zip`

## 2. 安装与日常使用（Windows 10/11 + Python 3.12）

1. 解压候选包到任意可写目录（程序目录运行期只读）。
2. 初始化环境：`install.cmd`（离线使用包内 `wheels/` 创建 `.venv`）。
3. 绑定外部数据根：`wizard.cmd --client local --mode offline --data-root <外部数据目录> --yes --force`。
4. 环境体检：`doctor.cmd --json`（确认 `"environment": "PASS"`）。
5. 启动控制台：`start.cmd`（或 `start.cmd --port 8781 --no-browser`），浏览器访问统一控制台主页及 `/projects`、`/task_center.html`、`/testing.html`、`/devops.html`、`/integration.html`。
6. 停止服务：`stop.cmd`。

详见：[INSTALL_AND_USAGE_zh.md](docs/INSTALL_AND_USAGE_zh.md)、[INSTALL_AND_USAGE_en.md](docs/INSTALL_AND_USAGE_en.md)、[TUTORIAL.md](docs/TUTORIAL.md)、[KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)。

## 3. 核心收口成果

- **首启与一致性**：首次启动自动通过 S03 注册 `v030-demo`，四视图一致性检查 `ok=true`。
- **程序根只读**：S05、S06、S07、S09 与 L05 探针全部指向外部数据根，实测全流程 1530 个程序文件 0 变更。
- **安全投影与回写**：`_n02_views` 排除 `.env`/`.git`/`node_modules`/symlink 并使用 `.view_manifest.json` 增量缓存；S03 授权贯穿 S02/S06/N02/回写；`agenthub_integration/writeback.py` 提供计划、冲突检测、备份与回滚。
- **测试隔离与门禁**：`run_tests.cmd` 强制隔离在 `%TEMP%` 临时数据根与 `%TEMP%\agenthub_test_logs`，全套件退出码 `0`。

## 4. 验收与缺陷闭环

- 独立验收报告：[FINAL_ACCEPTANCE_REPORT_v0.4.2.md](docs/FINAL_ACCEPTANCE_REPORT_v0.4.2.md)
- 缺陷闭环矩阵：[DEFECT_CLOSURE_MATRIX.md](docs/DEFECT_CLOSURE_MATRIX.md)
- 测试与 E2E 证据：[TEST_EVIDENCE.md](docs/TEST_EVIDENCE.md)
- 发布说明：[RELEASE_NOTES_v0.4.2-preview.md](RELEASE_NOTES_v0.4.2-preview.md)

## 5. 待业主决策事项

- **正式许可证**：`LICENSE` / `NOTICE` 仍保持 `UNRESOLVED_PENDING_OWNER_DECISION`；确认正式开源协议并补齐后方可使用 `--edition official` 公开发布。


## 本轮候选复现

先运行 scripts/run_acceptance_tests.py（--work必须新目录），再用 scripts/build_release.py --edition candidate --version 0.4.2-preview-candidate --build-id codex-final8-20261209 --channel preview --stage runtime/<new-stage> --zip runtime/<existing-output-dir>/<new-name>.zip。然后 verify_candidate.py 校验同一ZIP，accept_candidate.py --full-tests --ci-non-interactive 验证自动化安装子集；该模式只能输出PARTIAL_NO_TTY。完整人工闭环在另一个新目录对同一ZIP运行 --approval-window 1800，由用户在真实Windows TTY批准新任务。实际独立安装及Git交付状态见最终交付报告和原始acceptance.json。禁止覆盖任何旧ZIP或证据目录。
