# AGENTS.md — 交给下一个 AI 的工作规则

## Production Host development branch (2026-12-10)

Base `acdcb0f509cfce6b50aec0bc6283d245e3a46917`; branch
`codex/agenthub-v05-production-host`. See `docs/PRODUCTION_HOST_TEST_REPORT.md`,
`docs/PRODUCTION_HOST_ARCHITECTURE.md` and `docs/PRODUCTION_HOST_DEPLOYMENT.md`.
This is an independent source delivery, not an R1 installer update. Keep Gemini
Provider Adapters, preview real-mode gates, main and every frozen ZIP unchanged.
Production remains BLOCKED: no authenticated dispatch, live isolation canary
qualification or verified independent deployment. Do not infer READY from CNG,
Job, token measurements or passing tests. No automatic account/ACL/registry/
firewall/auth/service configuration. Native tests use only synthetic data and
our randomly named disposable CNG keys; never enumerate user keys.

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

你接手的是 `<repo-root>`，一个已整合完成、可独立维护的单机工程平台。**先读完本文件，再读 `HANDOVER.md`、`PRODUCT_REQUIREMENTS.md`、`RESULT.json`，然后才动手。**

## 1. 三条硬约束

1. **只读区**：`<lab-root>\v041_unified_candidate_C3\`、`v042_unified_candidate\`、任何 `*_FROZEN.json` 指向的冻结候选、`<lab-root>\post_release\` 下的历史证据、用户正式安装目录——一律只读，不写入、不覆盖、不“顺手修”。
2. **权限边界**：默认离线；本轮用户已授权必要工程修复、实际模型验证及指定功能分支 push。仍必须满足真实 TTY、供应商资格、配额与宿主执行授权；不读取/复制凭据，不迁移真实用户数据，不改用户认证/系统设置，不发布正式 Release。
3. **真实与模拟必须分开写**：任何结论都要标注 `REAL` / `SYNTHETIC` / `NOT_RUN`。禁止把 NOT_RUN 写成 PASS，禁止把合成夹具结果说成真实链路结果。

## 2. 目录心智模型

```
<repo-root>
├─ src/                     全部核心 Python 包（personal / engine / app / l01 / n02 / n04* / agenthub_* / workspace / modules / upstream）
├─ adapters/                外部客户端适配器（adapters/antigravity / adapters/client_integration）
├─ config/                  策略配置、MCP 模板（templates/）、面板模板（panel/）、夹具（fixtures/）、N04 资产（n04/）
├─ docs/                    文档、模块地图（MODULE_MAP.md）、领导层契约（leader/）、许可证（licenses/）、历史归档（archive/）
├─ scripts/                 构建、门禁、验收脚本与次级启动器（scripts/bin/*.cmd；发行包自动生成根目录兼容 shim）
├─ tools/                   af05_migration（迁移）、browser（K06）、l03、local_bridge（K07）、g02_benchmark
├─ ui/                      统一 8 视图控制台与 ui/devops/
├─ tests/                   产品回归（unittest + 浏览器回归）
├─ wheels/                  离线固定 wheel（cryptography / cffi / pycparser）
├─ agenthub_data_root.py    数据根唯一权威（版本/路径/双声明冲突一律拒绝）
└─ sitecustomize.py         自动注入 src/ 与 adapters/*/src 到 sys.path（保留跨版本遮蔽检测）
```

## 3. 动手前的最小检查

```powershell
cd <repo-root>
git status --short          # 工作区必须干净或你清楚每个改动
.\.venv\Scripts\python.exe -m agenthub_onboarding doctor --json   # 环境是否 PASS
```

`doctor` 报 `DATA_ROOT_VERSION_CONFLICT` 不是 bug：说明数据根属于另一个版本，先走迁移（第 5 节），不要改 doctor 去放行。

## 4. 测试命令（照抄，别自创）

```powershell
$py = "<repo-root>\.venv\Scripts\python.exe"
$env:PYTHONPATH = "<repo-root>"
$env:AGENTHUB_DATA_DIR = "<lab-root>\_r3work\fullroot3"   # 必须是独立空根

# 全量：Python 3.12 全量（数量以当前原始输出为准）
& $py -m unittest discover -s tests -t .

# 关键子集（应全绿）
& $py -m unittest tests.test_ae04_execution_history tests.test_c3_fixes tests.test_af01r3_consistency tests.test_af01r3_console_kind

# AF05：必须在 tools\af05_migration 下、清空 PYTHONPATH（否则根 tests 包遮蔽）
cd tools\af05_migration
$env:PYTHONPATH=""
& $py tests\recovery_tests.py
& $py tests\product_integration.py --product <repo-root>
& $py tests\bypass_tests.py --product <repo-root>
```

AE03 协作 UI 套件在原包目录运行，并设 `AE03_TREE=<repo-root>`。

## 5. 升级 / 迁移

```powershell
& $py -c "import sys; sys.path[:0]=[r'<repo-root>', r'<repo-root>\tools\af05_migration']; from ahmig import upgrade; print(upgrade({'mode':'inspect','data_root':r'<数据根>','app_root':r'<repo-root>'}))"
```

- 先 `inspect`，再 `apply`；`apply` 会自动快照，`rollback` 逐字节回滚。
- 迁移不会把旧审批翻译成新授权：旧审批只作历史证据（`LEGACY_APPROVALS_NOT_VALID_FOR_EXECUTION`）。
- 迁移后 `data_root.meta.json` 写入当前程序的真实 `version`/`build_id`，`migration_target` 保留阶梯标签（`v0.4.2`）。

## 6. 打包发布

```powershell
& $py scripts\build_version_manifest.py --channel preview --build-id "<build>" --version 0.4.2-preview
& $py scripts\portability_scan.py --mode tree --strict     # 期望：仅 .venv（不随包）
& $py scripts\build_release.py --source <repo-root> --stage <stage> --zip <zip> `
    --version 0.4.2-preview-candidate --build-id "<build>" --channel preview --edition candidate
```

- `--edition candidate` 要求 `--version` 含 `candidate`，否则 REFUSE。
- `.venv` 永不随包；首次安装用随包 `wheels/` 离线装（已实测）。
- 打包前必须清掉运行时产物：`.af04_state/`、`.af04_backup/`、`config/data_root.json`、`first_run.receipt.json`。这些已在 `.gitignore` 中，但物理存在仍会被 hygiene 门禁拦。
- 任何新增文档/脚本里**不许出现本机绝对路径**，用 `<install-root>` 或环境变量占位。

## 7. 改代码时容易踩的坑

1. **账本口径**：任务计数以 `src/n02` 账本为登记权威；结果文档里多出来的文件进 `supplementary`（`NOT_IN_N02_LEDGER`），不要改回“文档声明即登记”。
2. **纪元校验**：`TaskStore.begin_execution` 的校验条件是“根不是 UNMANAGED 就必须校验”，不要改成“只有传了 token 才校验”。
3. **审批**：不要放宽 `_console_kind()`；`AGENTHUB_APPROVAL_TEST` 不再是独立开关。
4. **数据根版本比较**：按 major.minor.patch 核心号比较（`v0.4.2` 与 `0.4.2-preview` 同属 0.4.2），build 漂移仅在版本字符串完全相同时才强校验。
5. **不要重命名/移动用户文件**；不要跨目录“顺手整理”。

## 8. 交付物清单（缺一不可）

`HANDOVER.md`、`PRODUCT_REQUIREMENTS.md`、`AGENTS.md`、`RESULT.json`，以及 `docs/V042_INTEGRATION_REPORT.md`、`docs/DEFECT_CLOSURE_MATRIX.md`、`docs/TEST_EVIDENCE.md`。改完代码后同步更新它们，尤其是 `RESULT.json` 的 `tests` 与 `known_issues`。

## 9. 提交规范

小步提交，消息写清“做了什么 + 为什么”。提交前跑第 4 节关键子集。不要在提交里夹带 `.venv`、运行时数据根、`release/` 产物。

## 10. Worktree-local reproducible acceptance

Use Python **3.12.10** for this restricted worktree. From <repo-root>, the reproducible command is:

```powershell
& "<python312>" -B -X utf8 scripts/run_acceptance_tests.py --work runtime/<new-run>
```

Historical final3: 456 run / 451 pass / 5 skips. Current results are recorded in docs/CODEX_ACCEPTANCE_RESULTS.json. The runner uses separate disposable program/data roots, repository-local wheels and the existing local Playwright cache. Browser/MCP suite PASS is limited to this synthetic environment. Candidate installation with the complete project approval → run → status → result → export flow, real providers and real TTY approval remain **NOT_RUN**. Preserve historical logs. Current commit/push status belongs to the final delivery report; historical metadata permission errors are not current evidence.
