# 开发任务书模板 — 可被新对话独立执行

> 用法：复制本文件到 `TASK_BOOK.md`，把所有 `{{...}}` 换成真实值。
> 目标是让一个**没有任何上文**的新对话，只读这份文件就能开工。

## 0. 一句话任务

{{在 {{PROJECT_ROOT}} 内，用一个目标 JSON 驱动多 AI 并行开发：拆分模块、隔离工作区、登记补丁、查冲突、单一集成、单一写入者发行。}}

## 1. 背景与现状

- 工程: `{{PROJECT_ROOT}}`
- 冻结基线: `{{BASELINE_SOURCE}}`，摘要 `{{BASELINE_DIGEST}}`，`{{BASELINE_FILES}}` 个文件
- 已有能力: {{N04 工作流 / assignment ledger / L04 Orchestrator / ...}}
- 这次要补的缺口: {{并行工作区互相覆盖、补丁无哈希、发行目录多写入者}}

## 2. 硬边界（Do Not）

- 不修改 {{FORBIDDEN_PATHS}}（只读参考）。
- 不调用真实在线 Worker；真实模型流程只用假 Worker 验证。
- 不 push GitHub、不创建 VM、不删除历史数据。
- 不重建调度器、不新增生产任务状态账本；复用 {{REUSED_MODULES}}。
- 测试只在合成工程内跑。

## 3. 交付物

| 交付 | 路径 | 验收 |
| --- | --- | --- |
| 集成模块 | `agenthub_devops/` | 可 import，CLI 全命令可跑 |
| 独立 UI | `agenthub_devops_ui/` | 静态页 + 只读 `/api/snapshot` |
| 补丁检查工具 | `tools/patch_check.py` | 独立可跑，exit code 表达结论 |
| 模板 | `templates/` | 目标 JSON / 模块任务 / 任务书 |
| 增量补丁 | `patches/agenthub_devops.patch` | `git apply --check` 干净 |
| 证据 | `evidence/` | 演示、单测、补丁自检三份 |
| 文档 | `RESULT.json`、`REPORT.md`、`START_HERE.md`、`TASK_BOOK.md` | 哈希一致 |

## 4. 执行顺序

1. 写目标 JSON（`goals/{{GOAL_ID}}.json`），跑 `split`。
2. `prepare` 建工作区，确认每个工作区基线摘要一致。
3. 各开发者在自己工作区改文件，`patch-create` 登记补丁。
4. `verify-patch --run-tests`；失败任务用 `repair-draft` 生成修复草稿。
5. `check` 查冲突；`merge-plan --dry-run` 生成唯一合并计划。
6. 集成者 `merge-commit`，第二次写入应被 `WriterConflict` 拒绝。
7. `preflight` 做凭据/运行数据/源码排除检查。
8. `finalize` 生成 RESULT / REPORT / START_HERE / TASK_BOOK / SHA256SUMS。

## 5. 验收清单

- [ ] 所有任务同一 `baseline_digest`，工作区互不可见。
- [ ] 至少一个 `copy` 与一个 `worktree` 工作区。
- [ ] 每个补丁有 `diff_sha256` 与逐文件 before/after 哈希。
- [ ] 冲突 kind 稳定：`FILE_OVERLAP`、`BASELINE_DRIFT`、`STALE_BASE`、`INTERFACE_DUPLICATE_PROVIDER`、`TEST_FAILED` 等。
- [ ] dry-run 真实应用补丁并逐文件比对哈希。
- [ ] 二次 `prepare` 不新建工作区；已完成任务不重复派发。
- [ ] 冻结后写操作被拒；取消任务保留工作区。
- [ ] 单一集成者、单一发行写入者；`BUILD_INFO.json` 含写入声明。
- [ ] `preflight` 0 findings。
- [ ] 单测与合成演示全绿。

## 6. 证据

- `evidence/demo_result.json` — 端到端断言
- `evidence/unit_tests.json` — 单元测试
- `evidence/patch_selfcheck.json` — 增量补丁自检

## 7. 已知限制

{{从 REPORT.md 的 known_limitations 原样抄入}}
