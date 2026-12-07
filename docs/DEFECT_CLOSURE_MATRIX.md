# AgentHub v0.4.2 缺陷闭环矩阵

> 覆盖独立审查报告 `<reviews-dir>\DEFECTS.md` 中的全部 18 项缺陷（`AH-001` – `AH-018`），以及 AF01R3 基线修复（`D1` – `D8`）。

## 1. 审查缺陷闭环状态（AH-001 – AH-018）

| 编号 | 严重度 | 缺陷摘要 | 主要修改文件 | 验证依据 | 当前状态 |
|---|---|---|---|---|---|
| **AH-001** | P0 | 干净首启项目为空，S03 未注册演示项目 | `scripts/v040_bootstrap.py`、`agenthub_projects/service.py`、`scripts/consistency_report.py`、`agenthub_integration/model.py` | `test_closure_onboarding_readonly`、E2E **A1** | **FIXED_VERIFIED** |
| **AH-002** | P0 | 统一控制台为合成仪表盘，真实工作流不可达 | `ui/index.html`、`ui/core.js`、`ui/app.js`、`ui/views.js` | `test_closure_context_testing_devops_security`、E2E **A1** | **FIXED_VERIFIED** |
| **AH-003** | P0 | 程序根只读契约被 S05/S06/S07/S09 及 L05 探针破坏 | `agenthub_context/{config,store}.py`、`testing_studio/agenthub_testing/{util,cli,ui_api,adapters}.py`、`agenthub_devops/{cli,ui}.py`、`modules/s05_browser_workspace/.../config.py`、`app/l05/{l05_probe,l05_views}.py`、**AD02：`agenthub_runtime/version.py`** | `test_closure_onboarding_readonly`、E2E **A8**（1530 文件 0 变更）、**AD02：`tests/test_ad02_digest_exclusions.py`** | **FIXED_VERIFIED（AD02 二次修复：安装/启动写入的运行期状态不再计入源码摘要）** |
| **AH-004** | P0 | 许可证/发行资格未闭合 | `THIRD_PARTY_NOTICES.md`、`RELEASE_NOTES_v0.4.2-preview.md`、`VERSION.json`（保留无 `LICENSE`/`NOTICE` 现状） | `release_guard --mode package`（`candidate` 0 阻塞） | **CANDIDATE_OK / OFFICIAL_BLOCKED_PENDING_OWNER_DECISION** |
| **AH-005** | P1 | 任务投影复制整棵树（含 `.env`/`.git`/依赖），且无写回 | `agenthub_integration/project_bridge.py`、`agenthub_integration/writeback.py`、`n041_bridge/guard.py` | `test_closure_projection_grants_writeback`、E2E **A2 / A4** | **FIXED_VERIFIED** |
| **AH-006** | P1 | S06 上下文把项目 ID 当文件系统路径，0 sources | `agenthub_ux/panel_api.py`、`agenthub_context/sources.py` | `test_closure_context_testing_devops_security`、E2E **A5**（`sources=5, claims=9`） | **FIXED_VERIFIED** |
| **AH-007** | P1 | 任务中心对导入项目无法生成可写草稿 | `agenthub_task_center/drafts.py`、`agenthub_integration/project_bridge.py` | `test_closure_projection_grants_writeback`、E2E **A3**（`check_ok=true`） | **FIXED_VERIFIED** |
| **AH-008** | P1 | 官方测试红，且新集成模块无测试 | `run_tests.cmd`、`tests/test_closure_*.py`、`antigravity/tests/test_adapter_lifecycle.py`、`tests/test_v14_panel.py`、**AD03：`personal/controller/mcp_server.py`** | `run_tests.cmd`（5 个子套件全绿退出 0；personal **380** 项 OK / 5 skip） | **FIXED_VERIFIED（AD03 修复 MCP stdio 编码后安装态 0 失败）** |
| **AH-009** | P1 | 官方测试污染数据根/控制台项目列表 | `run_tests.cmd`、`agenthub_project_identity/{resolver,registry}.py`、`app/l05/l05_core.py`、`tests/test_p03_usability.py`、`tests/test_personal_workbench.py`、`agenthub_runtime/bindings.py` | E2E **A7**（`data_dir` 前后 0 变更） | **FIXED_VERIFIED** |
| **AH-010** | P1 | S07/S09 只读或根错位，控制台无法闭环 | `testing_studio/agenthub_testing/ui_api.py`、`agenthub_integration/panel_modules.py`、`app/server/l05_server.py`、`ui/testing.{html,js}`、`agenthub_devops/{cli,ui}.py` | `test_closure_context_testing_devops_security`、E2E **A6** | **FIXED_VERIFIED** |
| **AH-011** | P1 | S03 授权没有贯穿 S02/S06/S09/N02 | `agenthub_projects/grants.py`、`src/n02/cli.py`、`agenthub_integration/project_bridge.py`、`agenthub_task_center/drafts.py`、`agenthub_ux/panel_api.py` | `test_closure_projection_grants_writeback`、E2E **A2 / A4** | **FIXED_VERIFIED** |
| **AH-012** | P1 | `/api/v040/model` 每次全量复制，性能线性恶化 | `agenthub_integration/project_bridge.py`（`.view_manifest.json` 增量缓存）、`agenthub_integration/model.py`（10s `_PROBE_CACHE`） | `test_closure_projection_grants_writeback`、E2E **A9**（200 文件二次 GET `264.79 ms`、0 写盘） | **FIXED_VERIFIED** |
| **AH-013** | P2 | 文档/验收/版本严重滞后，构建不可复现 | `README.md`、`README.en.md`、`START_HERE.md`、`QUICKSTART.md`、`CHANGELOG.md`、`RELEASE_NOTES_v0.4.2-preview.md`、`docs/FINAL_ACCEPTANCE_REPORT_v0.4.2.md`、`VERSION.json` | `release_guard --mode package`、`portability_scan` | **FIXED_VERIFIED** |
| **AH-014** | P2 | 项目元数据硬编码/真伪标记不一致 | `agenthub_integration/project_bridge.py`、`agenthub_task_center/drafts.py` | `test_closure_projection_grants_writeback`、E2E **A1 / A2** | **FIXED_VERIFIED** |
| **AH-015** | P2 | 真实 S03 页面不可达，主 UI 无导航 | `ui/index.html`、`ui/views.js` | E2E **A1**（`/projects`、`/task_center.html` 等链接可达） | **FIXED_VERIFIED** |
| **AH-016** | P2 | 硬编码机器路径/可移植性 | `ui/app.js`、`docs/QUICKSTART_FRIEND.md`、`docs/INSTALL_AND_USAGE_en.md`、`tools/af05_migration/tests/recovery_tests.py` | `portability_scan --mode package`（`blocking_total: 0`） | **FIXED_VERIFIED** |
| **AH-017** | P2/P3 | 安全加固项（路径穿越、approver 伪造、未知状态映射） | `app/server/l05_server.py`、`agenthub_projects/api.py`、`agenthub_task_center/model.py` | `test_closure_context_testing_devops_security` | **FIXED_VERIFIED** |
| **AH-018** | P3 | 清理/低风险（`testing.js` 死代码、旧版本文案） | `ui/testing.js`、`ui/index.html`、`docs/*` | `test_closure_context_testing_devops_security`、E2E **A6** | **FIXED_VERIFIED** |

---

## 2. 剩余说明（环境与授权边界）

- **Codex 相关 5 项测试**：`tests/test_rc11_budget.py`（3 项）、`tests/test_v141_durability.py`（1 项）、`tests/test_v141_entrypoints.py`（1 项）通过 `@unittest.skipUnless(os.environ.get("AGENTHUB_CODEX_EXE"), ...)` 显式标注外部依赖，未弱化 `RUNTIME_NOT_INSTALLED` fail-closed 行为。
- **许可证边界**：未在无授权情况下生成 `LICENSE`/`NOTICE`，当前发行形态限定为内部候选包（`--edition candidate`）。

---

## 3. AD02 / AD03：独立验收 NO-GO 的定向修复

独立验收报告 `<reviews-dir>\final_v042\FINAL_V042_INDEPENDENT_ACCEPTANCE.md` 判定
v0.4.2-preview 候选 **NO-GO**，根因是安装/启动写入的运行期文件被计入不可变源码摘要。
本轮按 P0 范围修复，并附带修掉一个阻塞安装态测试的既有缺陷。

### 3.1 AD02：运行期状态与源码摘要分离

`agenthub_runtime/version.py` 的排除表补齐（**只加精确路径，不放宽 `config/` 整体**）：

| 类型 | 新增条目 | 写入方 |
|---|---|---|
| 目录 | `.af04_state`、`.af04_backup`、`.ahmig` | `install.cmd`、`agenthub_onboarding/diagnostics.py`、`contracts.py`、`status_card.py` |
| 相对路径 | `config/panel_port.json` | `start.cmd`（每次启动改写 `written_at`） |
| 相对路径 | `config/collab_entry.json`、`config/migration.json` | `agenthub_onboarding/declarations.py` |
| 相对路径 | `antigravity/tests/TEST_RESULTS.json`、`client_integration/tests/TEST_RESULTS.json` | 两个 `run_tests.py` |
| 相对路径 | `tools/local_bridge/config/demo.json`、`projects.json` | `node tools/init-demo.mjs` / local bridge 首次使用 |
| 文件名 | `.git` | `git worktree` 里 `.git` 是文件不是目录 |

仍然受保护、仍会被判定的（改动必须使摘要变化）：
`config/authority_policy.json`、`config/quota_policy.json`、`config/worker_policy.json`、
`config/clients.n03.json`、`tools/local_bridge/config/projects.example.json`、全部源码。

### 3.2 runtime_switch：结构化 fail-closed

`agenthub_runtime/cli.py` 在 CLI 边界捕获 `ValueError`，输出
`schema=agenthub.runtime.switch-error/1` 的结构化文档（`action` / `profile` /
`error.code=SWITCH_REFUSED` / `error.type` / `error.message` / `hint`），退出码 **2**。

拒绝后立即返回：不写 selector、不激活。原始异常类型与消息完整保留供诊断。
不再出现 `ValueError: 基线 dev 源码已漂移 ...` 的裸 traceback。

### 3.3 AD03：MCP stdio 的 UTF-8 编码缺陷（既有，阻塞安装态测试）

`personal/controller/mcp_server.py` 的响应体用 `json.dumps(..., ensure_ascii=False)`，
中文 Windows 上子进程 `sys.stdout` 默认编码是 **cp936**，中文被编码成 GBK 字节。
按 UTF-8 解码的客户端（MCP 协议要求 UTF-8，官方测试也用 `encoding="utf-8"`）
当场 `UnicodeDecodeError`，`subprocess` 读线程崩溃后 `stdout` 变成 `None`，
`test_controller_end_to_end_local_cli_and_mcp` 报
`'NoneType' object has no attribute 'splitlines'`。

该缺陷在**原始开发树上同样复现**，不是本轮引入；但它让安装态 `run_tests` 无法 EXIT 0。
修复：写第一行响应前把 `stdout`/`stderr` 固定为 UTF-8。

### 3.4 发行清单可追踪

`scripts/release_guard.py` 新增 `DENY_REASONS`（16 条，`path -> (category, reason)`），
`guard()` 入口强制 `DENY_PATHS` 与 `DENY_REASONS` 完全一致，否则 `SystemExit` 拒绝构建。
`MANIFEST.json` 增加 `excluded_detail`（逐文件分类与原因）与
`digest_excluded_dirs` / `digest_excluded_rel`（摘要侧排除表快照）。

开发树与包内摘要集合的差额 **11 个文件**，全部是 `DENY_PATHS` 里的内部报告与过期文档，
逐项原因见 `<reviews-dir>\v042_digest_fix\RELEASE_EXCLUSIONS_v0.4.2.md`。

### 3.5 验证结论

| 检查 | 结果 |
|---|---|
| 安装后 `source_digest` == `VERSION.json` 记录值 | PASS（1399 文件一致） |
| 首次启动 → 再次启动 → doctor → runtime_switch → run_tests → antigravity 后摘要恒定 | PASS |
| `runtime_doctor` 报 `SOURCE_MODIFIED` | 无（`status: OK`） |
| 漂移时 `runtime_switch activate` | 退出码 2 + `SWITCH_REFUSED` + 无 traceback |
| 安装态 `run_tests.cmd` | EXIT 0，personal 380 项 OK / 5 skip，antigravity 19/19，af05 三套全绿 |
| 策略文件被改动仍可检出 | PASS（authority / quota / worker policy） |

### 3.6 仍未完成（如实记录）

- 许可证由业主决策前，只能交付 `--edition candidate`；
- 真实在线模型调用、真实 TTY 审批、真实浏览器/VM 隔离：NOT_RUN；
- v0.5 / v0.6 / v0.7 未继承；
- A1–A10 原始脚本未纳入产品树，本轮用 `verify_install.py` 覆盖同等断言的安装态子集，
  性能基准（A9 的 200 文件 GET 计时）未重测。

---

## 4. AD04：独立复核 4 项残留的关闭记录

独立复核（`<reviews-dir>\..\AgentHub_Review_AD02`）判定 `PASS_WITH_RESIDUALS`，
提出 2 项 MEDIUM + 4 项 LOW。本轮关闭全部 MEDIUM 与 2 项 LOW 中的 F-03/F-04。

| 编号 | 严重度 | 状态 | 关闭依据 |
|---|---|---|---|
| F-02 source_digest 空值绕过 | MEDIUM | **CLOSED** | `version.digest_problem()` 单一事实源；switch/doctor 双端 fail-closed；test_ad04 前 16 项 |
| F-01 probe-c 污染程序根 | MEDIUM | **CLOSED** | 默认落数据根；程序根内显式 target 拒绝；test_ad04 test_17/18/19 + 安装态 E2E |
| F-03 synthetic 死引用 | LOW | **CLOSED** | core.js 明确报错、app.js 移除按钮；node --check + 安装态页面渲染 |
| F-04 E2E API 误报 | LOW | **CLOSED** | verify_install.py 带 session 的真实断言；401/403/404 判失败 |
| F-05 config.json 全局排除 | LOW | **OPEN** | 未修，保留在 RESULT.known_issues |
| F-06 .github/workflows 语义 | LOW | **OPEN** | 未修，保留在 RESULT.known_issues |

### 4.1 F-02 的修复形状

「没有记录值」不再等于「没有漂移」。三种身份问题（缺失/空/格式非法）与真实源码漂移
走同一条拒绝路径，但报错文案区分，便于诊断：

- `基线 dev 身份不可校验（source_digest 为空或缺失）；修复 VERSION.json 后重新 register…`
- `基线 dev 源码已漂移（记录 sha256:xxx / 实际 sha256:yyy）；确认后加 --allow-drift`

`register` 也拒绝登记不可校验的**强身份**基线，避免把无法验证的记录写进 selector。
弱身份（无 `VERSION.json`）仍可由 `--allow-weak-identity` 显式登记，但 `drift=True`，
`activate` 需要 `--allow-drift` 才继续——这与原有语义一致。

### 4.2 F-01 的修复形状

诊断工具的产物不属于程序根。默认落 `<data_root>/probe/af04_cprobe`；
数据根不可解析时退到 `%TEMP%`。显式 `--target` 在程序根内直接返回
`PROGRAM_ROOT_WRITE`（退出码 2），**在调用 probe 之前**就拒绝，所以不会留下任何文件。

没有用「扩大摘要排除表」的方式规避——那会把「程序根只读」变成「程序根可写但不算数」。

### 4.3 回归

- `tests/test_ad04_identity_and_probe.py`：19 项
- Personal 套件：399 项 OK / 5 skip
- Antigravity 19/19、AF05 recovery 21/21、integ 10/10、bypass 10/10
- 安装态 E2E：见 `<release-dir>\_e2e_final\e2e_report.json`
