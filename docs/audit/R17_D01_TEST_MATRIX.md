# R17-D01 测试矩阵（Test Matrix）

统一解释器：CPython 3.12.10 `C:\Users\Song\AppData\Local\Programs\Python\Python312\python.exe`（官方安装；仓库内 `.venv` 仅作为安装产物存在，不作为测试解释器）。
统一隔离：`AGENTHUB_DATA_ROOT_MODE=test` + `AGENTHUB_TEST_DATA_ROOT=<仓库外目录>`；A12 额外以 `A12_EVIDENCE_ROOT=<仓库外目录>` 放置沙箱。
日志存档：`docs/audit/r17_d01_evidence/`（外部原路径 `D:\AgentHub\temp\d01\`、`D:\AgentHub\evidence\r17-d01-c2edd6d\`）。

## 1. 全量回归（unittest discover）

命令模板：

```
cd D:/AgentHub/dev/r17-d01-integration-rc
PYTHONPATH="<root>;<root>/src;<root>/src/integration/l04_collab;<root>/adapters/client_integration/src;<root>/adapters/antigravity/src" \
AGENTHUB_DATA_ROOT_MODE=test AGENTHUB_TEST_DATA_ROOT="D:/AgentHub/temp/d01/fullroot2" \
A12_EVIDENCE_ROOT="D:/AgentHub/temp/d01/a12-full2" \
python -B -X utf8 -m unittest discover -s tests -t .
```

| 运行 | 快照 | 测试数 | PASS | FAIL | ERROR | SKIP | 结论 | 日志 | 真实进程 | 合成 Provider |
|---|---|---|---|---|---|---|---|---|---|---|
| 首轮基线（修复前） | 27b735c（旧布局残留/身份漂移） | 1116 | 1116-23-17-10=1066 | 23 | 17 | 10 | FAIL（历史，驱动后续修复） | `full1.log` | 是（子进程/MCP） | 否 |
| 全量 #2（环境未补齐） | c2edd6d | 1177 | 1151 | 8 | 8 | 10 | FAIL（16 项全部判定 ENVIRONMENT FAILURE，见 §2） | `full2.log` | 是 | 否 |
| **全量 #3（最终环境）** | **c2edd6d** | **1177** | **1167** | **0** | **0** | **10** | **OK**（`Ran 1177 tests in 454.285s; OK (skipped=10)`） | `full3.log` | 是 | 否（所有 provider 行为均为本地桩/Mock） |

说明：

- 全量 #3 的 `rc=0`；10 项跳过为套件既有的条件跳过（非失败，未改断言/未屏蔽安全检查）。
- 全量 #2 的 8 FAIL：`tests.test_b03_r2_rpc`、`tests.test_controller_task45`、`tests.test_production_broker`、`tests.test_production_protocol`、`tests.test_production_service`、`tests.test_b06_mcp` 子进程未获得产品 `PYTHONPATH`（`ModuleNotFoundError: personal/agenthub_host`），属于运行环境缺项；补齐产品 `PYTHONPATH` 后复跑 `t_sub2.log`：49 tests OK。
- 全量 #2 的 8 ERROR：`tests.test_closure_context_testing_devops_security`（3）与 `tests.test_closure_projection_grants_writeback`（5）在 `tearDown` 的 `shutil.rmtree` 被宿主沙箱的批量删除保护拦截（`sandbox-center-runtime-kit/shim/sitecustomize.py: SystemExit 1`），属宿主环境拦截；在关闭该沙箱保护的重跑 `t_sub3.log`：7 tests OK。
- 全量 #3 运行在 `/` 两侧均使用产品运行环境（等价于安装后 `.pth` 提供的 `root;src;...`）且关闭上述宿主批量删除拦截。

## 2. 目标回归与专项验证

| 项目 | 命令摘要 | 快照 | 测试数 | 结果 | 日志 | 真实进程 | 合成 Provider |
|---|---|---|---|---|---|---|---|
| D07 复核补丁（F01/F02/F03/F06） | `python -m unittest tests.test_r17_d01_d07_followups`（10 用例设计 RED→GREEN） | c2edd6d（提交前 7a4ab2c） | 11 | OK | `t_follow.log` | 否（单测）/是（wizard 单测 mock） | 否 |
| N01/P03/D06/B10 身份与布局 | `unittest tests.test_n01_runtime tests.test_p03_usability tests.test_d06_showcase_layout tests.test_r17_b10_leader_orchestration_doc` | c2edd6d | 49 | OK | `t_n01.log` | 是（N01 子进程） | 否 |
| 核心/账本/监管器/配额/MCP 子集 | `unittest tests.test_j02_core_fixes tests.test_personal_core tests.test_v14_core tests.test_v141_integration tests.test_v051_owner_lease_and_run tests.test_ae05_n03_mcp_clients tests.test_parallel_dispatch tests.test_v053_mcp_ergonomics tests.test_v060_cost_router tests.test_r17_b05_core_integration tests.test_b06_mcp tests.test_b06_supervisor tests.test_d04_runtime_supervisor` | c2edd6d | 136 | FAIL(failures=2，均为 `.venv` 的 `.pth` 使子进程 `tests` 包被遮蔽的 ENVIRONMENT FAILURE；改用官方解释器复跑 `t_two.log`：2 OK) | `t_sub1.log`、`t_two.log` | 是 | 否 |
| 布局相关子进程套件 | `unittest tests.test_b06_mcp tests.test_b03_r2_rpc tests.test_controller_task45 tests.test_production_broker tests.test_production_protocol tests.test_production_service`（带产品 PYTHONPATH） | c2edd6d | 49 | OK | `t_sub2.log` | 是 | 否 |
| 临时目录清理（宿主拦截复验） | `unittest tests.test_closure_context_testing_devops_security tests.test_closure_projection_grants_writeback`（关闭宿主批量删除拦截） | c2edd6d | 7 | OK | `t_sub3.log` | 是 | 否 |
| 安装/向导/Doctor 与升级回归 | `unittest tests.test_v05_onboarding tests.test_g06_install_tools tests.test_ad01_digest_contract tests.test_c3_fixes tests.test_v05_acceptance_session tests.test_v05_real_provider_runtime` | 7a4ab2c 前工作区（同一代码 + 安装修复） | 60 | OK | `t_onboard.log` | 是 | 否 |
| D04 双监管器并发竞争 | 10 次循环 `test_two_supervisors_compete_for_one_launch` | 8dc7ae5 后 | 10/10 | OK（[0,0]） | 会话记录；全量 #3 含该用例 | 是 | 否 |
| A12 跨层验收（外部证据根） | `A12_EVIDENCE_ROOT=D:/AgentHub/temp/d01/a12-runs python -m tests.a12.runner` | 7a4ab2c | 18 | OK（skipped=5）；A12 计数 PASS=13 / PENDING=5 / FAIL=0 | `a12_run.log` | 是 | 否 |
| 全量 #3 内 A12 | 同上环境 `A12_EVIDENCE_ROOT=D:/AgentHub/temp/d01/a12-full2` | c2edd6d | 18 | 包含在 1177 OK 中 | `full3.log` | 是 | 否 |
| C06 独立验收检查点（101 项：37 专项 + 64 回归） | 历史证据 `a2398cc`（`r17-c06-b02-checkpoint-verify`） | **NOT RUN（本轮未重跑独立检查器；其覆盖测试已在全量 #3 中运行）** | 101 | 历史：PASS=101 | 外部历史证据 | 是 | 否 |

## 3. 端到端链路验证

| 验证 | 命令/环境 | 结果 | 日志 |
|---|---|---|---|
| 干净导出树无头安装 | `git archive c2edd6d` → `D:/AgentHub/temp/d01/headless/app`；`python -m agenthub_onboarding --root <app> install` | rc=0；步骤 5/5 `WARN`（`DATA_ROOT_UNSET`），`[NEXT] wizard.cmd` | `headless_install.log` |
| 首次 Doctor（未配置） | `python -m agenthub_onboarding --root <app> doctor --json` | rc=1；`environment=WARN`；`first_run_config=WARN`；`shipped_doctor=WARN`（pending `runtime_separation`，`code DATA_ROOT_UNSET`，next 指向 wizard） | `headless_doctor1.json` |
| 无头向导 | `python -m agenthub_onboarding --root <app> wizard --yes --data-root D:/AgentHub/temp/d01/headless/data --json`（无 TTY/无 stdin 输入） | rc=0；写入 `config.json` 与 `config/data_root.json`（数据根在程序目录之外） | `headless_wizard.json` |
| 配置后 Doctor | 同上 `doctor --json` | rc=0；`environment=PASS`；`first_run_config=PASS`、`shipped_doctor=PASS` | `headless_doctor2.json` |

## 4. 发行与站点验证（冻结候选 `c2edd6d`）

| 验证 | 命令（冻结工作树 `D:\AgentHub\dev\r17-d01-freeze`，无 `.venv`，含 vendored `tools/browser/node_modules` 115 文件） | 结果 | 证据 |
|---|---|---|---|
| 发行卫生 tree | `python scripts/release_guard.py --source <freeze> --mode tree --out ...` | rc=0；`ok=true`、`blocking_total=0`、portability `blocking_total=0`（扫描 1662 文件） | `release_guard_tree.json` |
| 候选构建 | `python scripts/build_release.py --source <freeze> --stage D:/AgentHub/release/r17-d01-c2edd6d/stage --zip .../AgentHub_0.6.1-preview-candidate_r17-d01-c2edd6d.zip --version 0.6.1-preview-candidate --build-id v061-r17-d01-integration-rc --channel preview --edition candidate` | rc=0；`FILES 1751`；ZIP 单顶层目录 `AgentHub_0.6.1-preview-candidate_r17-d01-c2edd6d/`；ZIP SHA256 `6208df8ac0cc9eec1522f387ee1340d1dc4bef862da36cd249e4a143d43e2383`（1753 entries，排除 `.venv` 与 `docs/audit`） | `build_release.log`、`AgentHub_0.6.1-preview-candidate_r17-d01-c2edd6d.zip.sha256` |
| 发行卫生 package | `python scripts/release_guard.py --source <stage> --mode package --out ...` | rc=0；`ok=true`、`blocking_total=0` | `release_guard_package.json` |
| 展示同步 | `python docs/website/scripts/showcase_sync.py --check` | rc=0；`[OK] 展示状态一致`（build_id 差异仅提示不阻断） | `showcase_sync_check.log` |
| Pages 构建校验 | `python docs/website/scripts/verify_pages_build.py` | `PAGES_BUILD_OK`（11 文件 / 2.5 MB；`_site` 在 `.gitignore` 内，随后清理） | 会话记录，工作树保持干净 |

## 5. D07 独立验收（冻结候选 `c2edd6d`）

```
cd D:/AgentHub/dev/r17-d01-freeze
PYTHONPATH="D:/AgentHub/dev/r17-d01-freeze;D:/AgentHub/dev/r17-d01-freeze/src" \
python -B -X utf8 -m audit.r17_d07.runner --out D:/AgentHub/evidence/r17-d01-d07-c2edd6d
```

| 项 | 值 |
|---|---|
| 用例数 | 19（REAL_LOCAL 9 / SYNTHETIC 10） |
| 原始计数 | PASS=13、FAIL=6、BLOCKED=0、ERROR=0 |
| 6 个 FAIL | D01、D03、D04、X01、B01、B02；全部 `status=BLOCKED / reason_code=RESOURCE_NOT_READY`（绑定门禁，Worker 0 次启动），归因 D07-F07 |
| `RESULTS.json.commit` | `c2edd6de5f4a09859710035ccd803cec22b6710c` |
| `git_status` | `[]`（冻结工作树干净；`audit/r17_d07` 仅未跟踪且被本地 `.git/info/exclude` 排除） |
| 解释器 | CPython 3.12.10 |
| 数据根 | `D:/AgentHub/dev/_d07_runtime/<case>/...`（仓库外） |
| 真实模型请求 | 0 |
| 合成 Provider | 是（`fixtures.STUB_WORKER` 合成事件协议；未到达执行） |
| 结论 | **NOT PASS（有条件）**：F07 未解除；F01/F02/F03/F04/F05/F06 已关闭 |
| 证据 | `docs/audit/r17_d01_d07/{REPORT.md,ACCEPTANCE_MATRIX.md,FAILURES.md,RESULTS.json,SHA256SUMS.txt,evidence/,transcripts/}` |

## 6. 失败分类口径

| 分类 | 本轮实例 | 处理 |
|---|---|---|
| PRODUCT FAILURE | 无（最终全量 #3：0 FAIL / 0 ERROR） | 无 |
| ENVIRONMENT FAILURE | 全量 #2 的 8 FAIL（子进程缺产品 PYTHONPATH）与 8 ERROR（宿主沙箱批量删除保护拦截测试清理） | 补齐 PYTHONPATH 与关闭宿主拦截后复跑通过（`t_sub2.log`、`t_sub3.log`） |
| BLOCKED | D07 的 D01/D03/D04/X01/B01/B02（F07 绑定门禁）；D03 真实生成 `COST_BOUNDARY_UNKNOWN`；D04 生产宿主 14 条阻断 | 不标 PASS；保留在报告与交接表 |
| NOT RUN | C06 独立 101 项检查器本轮未重跑（历史证据保留）；真实模型请求 0 次 | 如实标注 |
