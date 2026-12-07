# AgentHub v0.4.2-preview 测试与验收证据汇总

当前候选以 `scripts/accept_candidate.py` 生成的 `acceptance.json` 和安装日志为准。报告记录 ZIP SHA-256、build_id、命令退出码、任务及报告回读结果。通过 `--approval-window` 可由本机操作者审批演示任务。下面的数据属于此前的候选，供历史追溯。

## 1. 全量回归测试（`run_tests.cmd`）

`run_tests.cmd` 已实现全量隔离运行（`AGENTHUB_DATA_ROOT_MODE=test`，临时测试数据根位于 `%TEMP%\agenthub_test_root_*`，日志位于 `%TEMP%\agenthub_test_logs\logs\tests\tests.log`，不污染生产数据根）。

| 子套件 | 命令 | 结果 | 说明 |
|---|---|---|---|
| `personal`（含 `tests/test_closure_*.py`） | `python -B -X utf8 -m unittest discover -s tests -t . -v` | **PASS（exit 0）** | **399** 项运行，**394** 项通过，5 项跳过（均因 `AGENTHUB_CODEX_EXE` 未设置）。399 = 原 369 + `tests/test_ad02_digest_exclusions.py` 11 项 + `tests/test_ad04_identity_and_probe.py` 19 项 |
| `antigravity` | `python -B -X utf8 antigravity\tests\run_tests.py` | **19/19 PASS（exit 0）** | — |
| `af05_recovery` | `python -B -X utf8 tools\af05_migration\tests\recovery_tests.py` | **21/21 PASS（exit 0）** | 含跨版本升级、断点恢复、防篡改与回滚 |
| `af05_integ` | `python -B -X utf8 tools\af05_migration\tests\product_integration.py` | **PASS（exit 0）** | — |
| `af05_bypass` | `python -B -X utf8 tools\af05_migration\tests\bypass_tests.py` | **10/10 PASS（exit 0）** | — |

## 2. 新增收口专项测试

- `tests/test_closure_onboarding_readonly.py`：验证首次引导 `v030-demo` 通过 S03 注册且 S05/S06/S07/S09 均不写入程序安装目录。
- `tests/test_closure_projection_grants_writeback.py`：验证 `_n02_views` 排除 `.env`/`.git`/`node_modules`/symlink、S03 授权校验、200 文件增量缓存 `<500ms` 及 `writeback` 计划/应用/冲突检测/回滚。
- `tests/test_closure_context_testing_devops_security.py`：验证 S06 上下文解析真实项目（`sources > 0`）、`POST /api/l05/testing/run` 挂载、S09 `ui-export` 写入 `<data>/devops`、未知状态映射 `"unknown"` 及路径边界安全。

## 3. 独立干净安装端到端验收（A1–A10）

- **证据文件**：`<reviews-sandbox>\v042_closure_e2e_evidence.json`
- **结果**：A1–A10 全部 `pass: true`（详细指标见 `docs/FINAL_ACCEPTANCE_REPORT_v0.4.2.md`）。
- **关键数据**：程序根 1530 文件 **0 变更**；200 文件二次 `GET /api/v040/model` 耗时 **264.79 ms** 且 `_n02_views` 零磁盘写入；`run_tests.cmd` 期间沙箱数据根 **0 变更**。

## 4. 打包与可移植性检查

- `scripts/release_guard.py --mode package`：`ok: true`、`blocking_total: 0`（`LICENSE_UNRESOLVED` 在 `candidate` 模式下为非阻塞提示，仅阻断 `--edition official`）。
- `SHA256SUMS` 自校验：1529 项，**0 失配**。

## 5. AD02 定向修复证据（2026-12-07）

### 5.1 摘要排除集回归

`tests/test_ad02_digest_exclusions.py`（11 项，全部通过）：

- `test_01` / `test_02`：运行期状态不进摘要、受保护文件不被误排除；
- `test_03`：模拟 install → 首启 → 再启 → 声明/迁移 → 测试产物 → local_bridge 生成，
  六类写入后 `source_digest` 与文件数均恒定；
- `test_04` / `test_05` / `test_06`：`authority_policy.json`、`quota_policy.json`、
  `worker_policy.json`、源码、`projects.example.json` 被改动时摘要**必须**变化；
- `test_07`：`release_guard` 与 `version.py` 的运行期策略不得冲突
  （`demo.json` 两侧排除；`projects.json` 只排除摘要，打包必须发行清空版）；
- `test_08` / `test_09` / `test_10` / `test_11`：`runtime_switch` 漂移拒绝为
  非零退出 + 结构化错误 + 不写 selector；非 `ValueError` 控制流不受影响。

### 5.2 安装副本端到端（`<reviews-dir>\v042_digest_fix\verify_install.py`）

在最终 ZIP 解包并 `install.cmd` 后的真实副本上执行：

| 步骤 | 结果 |
|---|---|
| `install.cmd` | rc=0 |
| 安装后摘要 == `VERSION.json` 记录值 | `sha256:426829a2...` / 1399 文件，一致 |
| `start.cmd --port 8899` 首次启动 | 端口就绪 |
| 面板首页 HTTP | 200 |
| `/api/projects`、`/api/context/status`、`/api/testing/status`、`/api/devops/status` | 401（端点存在、鉴权生效，符合安全默认） |
| `agenthub_runtime doctor --json` | `status: OK`，无 `SOURCE_MODIFIED` |
| `switch register` / `switch activate` | rc=0，`drift: false` |
| 人为制造源码漂移后 `switch activate` | rc=2，`error.code=SWITCH_REFUSED`，无 traceback |
| 启动 / doctor / switch 后摘要 | 与安装后一致 |
| `stop.cmd` | rc=0，端口关闭 |
| `run_tests.cmd`（安装态） | **EXIT 0**：personal 380 OK / 5 skip，antigravity 19 OK，af05 三套 0 失败 |
| `run_tests` 后摘要与文件数 | 与安装后一致（1399） |

### 5.3 已知未覆盖

- A1–A10 的原始 E2E 脚本未纳入产品树；上表覆盖同等断言的安装态子集，
  A9 的 200 文件性能基准未重测；
- `v14_task43` 的并发写入用例在整套跑时出现过一次 11/12 的偶发失败，
  单独重跑 3/3 通过，判定为既有时序 flaky，未在本轮修改。

## 6. AD04 Final Hardening 证据（2026-12-07）

### 6.1 F-02 身份可校验性

`tests/test_ad04_identity_and_probe.py` 前 16 项覆盖：

- `digest_problem()` 六态：合法 / 空串 / 纯空白 / 字段缺失 / 类型非法 / 格式非法（缺前缀、
  错长度、非十六进制）/ VERSION.json 缺失；
- `switch.describe` 对空摘要输出 `drift=True` + `identity_problem`；
- `switch.register` 拒绝登记不可校验的强身份基线；
- `switch.activate` 对空摘要与真实漂移分别拒绝，均返回退出码 2 + `SWITCH_REFUSED`，
  且拒绝后 selector 指针字节不变；
- `handshake.hello` 对空/非法摘要报 `SOURCE_DIGEST_INVALID`，对真漂移报 `SOURCE_MODIFIED`。

### 6.2 F-01 探针目录

同一文件的 test_17/18/19：

- 默认 target 落在程序根之外；
- 显式 `--target` 落在程序根内 → 返回 `PROGRAM_ROOT_WRITE`、退出码 2、不调用 probe；
- 显式 `--target` 在程序根外 → 正常执行。

安装态 E2E 另有一步实测：跑 `probe-c` 前后 `source_digest` 不变。

### 6.3 F-04 API 验收

`verify_install.py` 的 API 段改为：

1. 访问 `/` 取 `l05_session` cookie；
2. `/api/l05/bootstrap` 要求 200 + `schema=agenthub.l05.bootstrap/1` + `mode=live` +
   ≥8 个 views + 含 `v030-demo` 项目；
3. `/api/v040/model` 要求 200 + `source=live`；
4. 8 个视图端点逐个要求 200 + `schema=agenthub.l05.view/1` + `view` 名匹配 + `mode=live`；
5. 反向断言：不存在的 `/api/projects` 必须 404（防止再把 401 当成功）。

### 6.4 已知未覆盖

- F-05（`config.json` 全局文件名排除误伤测试夹具）与 F-06（`.github/workflows`
  打包但不进摘要）为 LOW，本轮未改，保留在缺陷清单；
- A1–A10 原始脚本不在产品树内，A9 性能基准未重测。
