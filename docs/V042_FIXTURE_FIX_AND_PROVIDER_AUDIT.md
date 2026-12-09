# V0.4.2 验收夹具修复与多供应商适配审计

日期：2026-12-09（分支 `codex/agenthub-final-acceptance-20261208`）

## 1. 根因

r16 验收报告里 `task_run` 以 `WORKFLOW_FAKE_WORKERS_NOT_DECLARED` 失败，直接原因是
N04 桥接守卫（`n041_bridge/guard.py`）在合成验收工程上放行工作流前，要求工程标记
`project.json` 的 `workflow` 块同时诚实声明：

- `synthetic: true`（工程是合成夹具），以及
- `fake_workers_only: true`（只允许虚拟假 Worker）。

上一提交（`47f41a6`）只在验收夹具里补了 `fake_workers_only=True`，漏掉了
`synthetic=True`。同时验收脚本把“快修是否写入了声明文件”的断言落在了被导入的源工程
路径上，而工作流实际在隔离的 N04 任务工作区运行、并把改动文件导出到 outbox，源工程从不被
回写——该断言即使 `task_run` 成功也会失败。

## 2. 改动文件

| 文件 | 改动 |
| --- | --- |
| `scripts/accept_candidate.py` | `_declare_synthetic_project` 同时声明 `synthetic=True` 与 `fake_workers_only=True`；业务流断言从源工程路径改为 outbox 导出的 `files/` 目录 |
| `tests/test_accept_candidate_backup.py` | 回归测试改为断言两个标记都被置真、且工程身份不被改动 |
| `tests/test_closure_projection_grants_writeback.py` | 新增 `test_ordinary_import_workflow_flags_default_false`：普通导入工程两个标记默认都为 false |
| `tests/test_model_router_safety.py` | 新增：模型路由器安全不变量回归（未验证供应商永不自动路由、密钥拒绝、执行证据必需、Codex 仅显式、禁止自动重试） |

## 3. 测试运行与精确结果

本环境唯一可用解释器为系统 Python 3.8.10；仓库目标为 Python 3.12（`AGENTS.md`），
且大量源码/夹具使用 Python 3.10+ 的 `Path.write_text(newline=...)` 等运行时特性，
因此完整套件在 3.8 下无法运行。

| 命令 | 结果 |
| --- | --- |
| `python -m unittest tests.test_model_router_safety -v` | **12/12 PASS** |
| `python -m unittest tests.test_accept_candidate_backup -v` | 4 PASS / 1 ERROR（`write_text(newline=...)` 3.8 不支持，属环境限制，非本改动的缺陷） |
| `python -m unittest tests.test_closure_projection_grants_writeback....test_ordinary_import_workflow_flags_default_false -v` | ERROR（`setUp` 中 bootstrap 使用 `newline=`，同上） |
| 全量 `python -m unittest discover -s tests -t .` | **NOT_RUN**（需 Python 3.10+ / `.venv` 3.12，本环境无） |

`python -m py_compile` 对四个改动文件全部通过。

## 4. 验收子进程命令与期望输出审计

- `install.cmd` / `wizard.cmd` / `start.cmd` / `stop.cmd` / `run_tests.cmd` /
  `runtime_doctor.cmd` / `runtime_switch.cmd`：沿用，未改动。
- `agenthub-admin.cmd task-{scan,show,approve,run,status,result,export}`：
  参数与退出码语义与 `src/n02/cli.py` 一致，未改动。
- 工作流期望输出：`A_quick_fix` 的 payload `src_pricing.py` 含
  `base = subtotal(items) - float(discount)`、`tests_test_pricing.py` 含
  `test_total_with_discount`，与 `n04_workflows/payloads.py` 及
  `payloads/A_quick_fix/` 落盘一致；`task_tools/run_tests_record.py` 支持 `--label/--gate`。
- **修正**：业务流断言原先读 `项目/src/pricing.py` 与 `项目/tests/test_pricing.py`
  （源工程，从不被回写），已改为读
  `data_dir/n02/outbox/results/<task_id>/files/{src,tests}/...`（工作流导出目录）。

## 5. 真实供应商适配 / 模型路由器审计

### 现状（REAL）

- 适配器注册表 `agenthub_workers/adapters/__init__.py` 已有：`codex`、
  `deepseek`（`k01.adapter.DeepSeekWorkerAdapter`，Claude Code CLI 传输）、
  `codex-deep`（`agenthub_codex`）、`opencode-cli`、`doubao-cli`、`workbuddy-*`、
  `antigravity-*`。
- `personal/clients/registry.py` 诚实记录真实请求状态：`opencode=QUOTA_BLOCKED`
  （免费额度耗尽）、`doubao=VERIFIED`（TASK38 历史真实运行）、
  `antigravity=VERIFIED_CLI`、`codex=UNVERIFIED`、`workbuddy=MANUAL_REQUIRED`。
- `agenthub_model_router` 已实现：目录合并与密钥拒绝（`catalog.py`）、
  自动/显式双层门（`gate.py`）、策略不变量（`policy.py`：`no_auto_retry=True`、
  `execution_verified_required=True`、FREE-first 成本序、Codex 仅显式）、
  启动上限（`max_launches_per_task=2`、`max_launches_per_service_per_task=1`、
  `max_project_launches_per_hour=20`、`hard_cap_per_request=4`）。
- 缺口：仓库内未随附 `config/model_resources.json`，模型路由器目录为空——即没有任何
  供应商事实被登记（好于“把未验证供应商写成已验证”）。

### 就绪度（按供应商）

| 供应商 | 适配器 | 认证/额度状态 | 本发行就绪 | 判定 |
| --- | --- | --- | --- | --- |
| Claude | 经 `antigravity` 的 `claude-*` 模型（无独立适配器） | UNVERIFIED | 否 | NOT_RUN |
| OpenCode | `opencode-cli` | QUOTA_BLOCKED（免费额度耗尽） | 否 | NOT_RUN |
| DeepSeek | `deepseek`（Claude Code CLI 传输） | UNVERIFIED | 否 | NOT_RUN |
| Doubao | `doubao-cli` | 历史 VERIFIED / 本发行适配器自述 NOT_VERIFIED | 否 | NOT_RUN |

（真实链路一律 **NOT_RUN**：本环境无凭据、无真实供应商调用、且明确禁止读取凭据。）

### 最小安全路径（提案，未实施真实链路）

1. 为每个供应商新增 `config/model_resources.json` 条目，`auth.state=UNVERIFIED`、
   `execution.verified=false`（诚实默认，fail-closed）。
2. 每个供应商**分别**完成一次受控真实登录/运行，由 owner 用
   `intake.record_auth` / `record_quota` 手工登记已验证事实（引用证据，不复制凭据）。
3. 适配器启动沿用现有 `work_dir` 作用域 + 任务级文件授权（`agenthub_workers`），
   受 `policy.limits` 启动上限约束。
4. `no_auto_retry=True` + `gate` 的 `NO_AUTO_RETRY` 阻断，禁止隐式重试。

## 6. 剩余阻塞

- 完整测试套件需 Python 3.10+（`.venv` 3.12），本环境不可用。
- 真实供应商链路（Claude/OpenCode/DeepSeek/Doubao）需各自独立授权与实测，均 NOT_RUN。
- 正式开源许可证仍为 `UNRESOLVED_PENDING_OWNER_DECISION`（发布层面，非本任务范围）。

## 7. 下一次实机验证命令

```powershell
# 在候选包安装环境（.venv 3.12）内：
$py = "<repo-root>\.venv\Scripts\python.exe"
$env:PYTHONPATH = "<repo-root>"
$env:AGENTHUB_DATA_DIR = "<独立空数据根>"

# 关键子集
& $py -m unittest tests.test_accept_candidate_backup tests.test_model_router_safety `
    tests.test_closure_projection_grants_writeback -v

# 全量
& $py -m unittest discover -s tests -t .

# 候选验收（含 TTY 审批窗口，人在场）
& $py scripts\accept_candidate.py <candidate.zip> --work <work-dir> `
    --full-tests --approval-window 300
```
