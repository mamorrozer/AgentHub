# AgentHub v0.4.2-preview 最终产品收口独立验收报告

- **工程目录**：`<repo-root>`
- **基线冻结标签**：`v0.4.2-pre-closure-freeze`（`0cd37cc`）
- **构建标识**：`v042-20261206-FINAL-CLOSURE`
- **候选发行包**：`<release-dir>\AgentHub_v0.4.2-preview-candidate.zip`
- **验收时间**：2026-12-06

---

> **后续状态（2026-12-07）**：本报告记录的是 `v042-20261206-FINAL-CLOSURE` 的验收结论。
> 报告中的 NO-GO 阻断项已由 AD02 修复（build `v042-20261207-DIGEST-FIX`），
> 详见 `docs/DEFECT_CLOSURE_MATRIX.md` 第 3 节与 `docs/TEST_EVIDENCE.md` 第 5 节。
> 本报告正文保持原样，不做追溯修改。

## 1. 验收结论摘要

| 维度 | 结论 | 说明 |
|---|---|---|
| 干净安装端到端验收（A1–A10） | **10/10 PASS** | 全部在独立沙箱解包后的真实 `install.cmd → wizard.cmd → doctor.cmd → start.cmd → HTTP/CLI → stop.cmd` 链路实测通过 |
| 自动化回归测试（`run_tests.cmd`） | **EXIT 0** | `personal` 369 项通过（5 项因未配置 `AGENTHUB_CODEX_EXE` 保持 fail-closed 跳过）、`antigravity` 19/19、AF05 `recovery` 21/21、`integ` PASS、`bypass` 10/10 |
| 程序根只读与数据根隔离 | **PASS** | 完整工作流后程序根 1530 个受保护文件 **0 变更**；`run_tests.cmd` 运行后生产数据根 **0 变更** |
| 发行守卫（`release_guard --mode package`） | **PASS（candidate）** | `ok: true`、`blocking_total: 0`、`SHA256SUMS` 1529 项 0 失配 |
| 正式公开发行（`--edition official`） | **BLOCKED（待业主授权）** | 仓库未附带 `LICENSE` / `NOTICE`（`LICENSE_STATUS = UNRESOLVED_PENDING_OWNER_DECISION`） |

---

## 2. 核心产品验收准则（A1–A10）实测证据

证据文件：`<reviews-sandbox>\v042_closure_e2e_evidence.json`（沙箱端口 `8812`）。

| 编号 | 验收项 | 实测结果 | 关键量化证据 |
|---|---|---|---|
| **A1** | 首次安装自动注册演示项目且主控制台直连真实接口 | **PASS** | `GET /api/s03/projects` 返回 `count=1`（`v030-demo`）；`GET /api/v040/model` 返回 `projects=1`；`consistency_report.py --json` 返回 `ok=true`；`GET /` 无 `未接入 T01` 占位符，主导航直连 `/projects`、`/task_center.html`、`/testing.html`、`/devops.html`、`/integration.html` |
| **A2** | 项目导入、密钥/VCS/依赖排除与安全投影 | **PASS** | 挂载 `sample_proj`（`prj_c267ec1446ea31b0`）并同步 `_n02_views`；`README.md`、`src/app.py` 正常投影；`.env`、`.git`、`node_modules` 均已排除 |
| **A3** | 任务中心草稿生成、协议校验与写入 | **PASS** | `drafts.compose` + `drafts.write` 生成 `N02-TC-20261206-084527-FIX0`，`compose_ok=true`、`check_ok=true` |
| **A4** | 成果回写计划、终端审批门禁、应用与回滚 | **PASS** | 非交互管道调用 `apply_writeback` 按预期拒绝（`piped_refused=true`）；受控终端下 `apply_writeback`（`wb-20261206T084528Z-afa48294`）写入源目录后 `rollback_writeback` 完整恢复原内容 |
| **A5** | S06 上下文管理真实索引与数据根隔离 | **PASS** | `GET /api/l06/context/overview?project=prj_c267ec1446ea31b0` 返回 `sources=5`、`claims=9`；store 位于 `<data>\context`；程序根无 `.context_store` |
| **A6** | S07 交互测试与 S09 DevOps 闭环 | **PASS** | `POST /api/l05/testing/run` 返回 `200 ok=true` 且 `/api/l05/testing/coverage` 轮询 `200`；S09 `init → split → ui.export` 写入 `<data>\devops\snapshot.json`，`/api/v040/model` 返回 `devops.available=true` |
| **A7** | 测试隔离与零数据根污染 | **PASS** | 在设置 `AGENTHUB_DATA_DIR=<sandbox_data>` 条件下运行 `run_tests.cmd` 退出码 `0`；日志写入 `%TEMP%\agenthub_test_logs`；`<sandbox_data>` 前后字节哈希 100% 未变 |
| **A8** | 程序根只读与运行后体检 | **PASS** | 全流程结束后比对程序根 1530 个文件：`+0 / -0 / ~0` 变更；`doctor.cmd --json` 返回 `environment: "PASS"` |
| **A9** | 200 文件项目投影缓存与 GET 零写盘 | **PASS** | 200 文件项目接入后连续两次 `GET /api/v040/model`：`get1_ms=3220.96 ms`，`get2_ms=264.79 ms`（< 500ms），`_n02_views` 零磁盘写入 |
| **A10** | 优雅停止与 AF05 升级/刷新/回滚 | **PASS** | `stop.cmd` 退出码 `0`，端口 `8812` 关闭；`ahmig.cli apply` 返回 `ALREADY_CURRENT`，`refresh` 返回 `ok=true`；`recovery_tests.py --only R10` 升级/回滚通过 |

---

## 3. 已知限制与未完成事项

1. **正式开源许可证待业主决策（阻塞正式版 `--edition official`）**：仓库按约束未伪造 `LICENSE` 与 `NOTICE`（`LICENSE_STATUS = UNRESOLVED_PENDING_OWNER_DECISION`），因此当前仅可构建 `--edition candidate` 内部候选交付包。
2. **外部 Codex CLI 依赖用例（5 项跳过）**：`test_rc11_budget`（3 项）、`test_v141_durability`（1 项）、`test_v141_entrypoints`（1 项）在未配置 `AGENTHUB_CODEX_EXE` 时保持 fail-closed 跳过（不放宽安全门禁）。
3. **未接入真实外部付费服务**：在线模型供应商真实调用、真实人工现场 TTY 审批流程、K06/K07 真实浏览器端到端会话联调未在本离线收口环境执行（`NOT_RUN`）。
