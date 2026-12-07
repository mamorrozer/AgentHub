# AGENTS.md — 交给下一个 AI 的工作规则

你接手的是 `<repo-root>`，一个已整合完成、可独立维护的单机工程平台。**先读完本文件，再读 `HANDOVER.md`、`PRODUCT_REQUIREMENTS.md`、`RESULT.json`，然后才动手。**

## 1. 三条硬约束

1. **只读区**：`<lab-root>\v041_unified_candidate_C3\`、`v042_unified_candidate\`、任何 `*_FROZEN.json` 指向的冻结候选、`<lab-root>\post_release\` 下的历史证据、用户正式安装目录——一律只读，不写入、不覆盖、不“顺手修”。
2. **不得真实外发**：不启用真实在线发送、不读取真实凭据、不调用真实供应商 API、不执行 GitHub 发布、不迁移真实用户数据、不改系统配置。
3. **真实与模拟必须分开写**：任何结论都要标注 `REAL` / `SYNTHETIC` / `NOT_RUN`。禁止把 NOT_RUN 写成 PASS，禁止把合成夹具结果说成真实链路结果。

## 2. 目录心智模型

```
<repo-root>
├─ agenthub_onboarding/     安装、向导、doctor、诊断、状态、升级入口（用户接触面）
├─ agenthub_data_root.py    数据根唯一权威（版本/路径/双声明冲突一律拒绝）
├─ personal/                授权、额度、运行时、控制器、MCP server
├─ src/n02/                 任务账本、纪元门、存储（唯一写者）
├─ agenthub_task_center/    任务中心 + 统一查询（账本为登记权威）
├─ agenthub_projects/       项目登记、只读投影、K07 桥元数据
├─ agenthub_project_identity/ 身份解析与四视图一致性
├─ agenthub_n03/            MCP 客户端集成
├─ agenthub_collab_ui/      协作 UI
├─ panel/  app/             面板与控制台
├─ engine/                  执行引擎、适配器、监督
├─ tools/                   af05_migration(迁移)、browser(K06)、local_bridge(K07)
├─ scripts/                 build_release / build_version_manifest / portability_scan / consistency_report
├─ tests/                   产品回归（unittest）
└─ docs/                    说明、报告、限制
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

# 全量（约 2 分钟；362 项，已知 5F/0E 全为环境依赖，见 docs/DEFECT_CLOSURE_MATRIX.md）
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
