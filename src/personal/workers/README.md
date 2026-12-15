# PERSONAL_LOCAL 真实启动与适配器集成（个人版）

本目录是 AgentHub V1.0 个人版的 **B 组交付**：把一个真实的 Host Launch Broker 接到
TASK 28 的八方法 Worker 契约上，并暴露稳定接口给主线调用。

**定位声明：这是同用户权限下的进程生命周期控制，不是企业级 OS 隔离，不是沙箱。**
本交付没有创建/修改系统账号、ACL、注册表、服务或全局配置，没有读取 token/cookie/密钥，
没有访问正式赛事平台，没有使用 Codex，没有重试。

## 1. 文件

| 文件 | 作用 |
| --- | --- |
| `broker.py` | `PersonalLocalHostBroker`：真实 `subprocess.Popen`、进程树管理、超时、取消、独立工作目录、可实现资源限制、自测量且**未签名**的 fact |
| `worker.py` | `PersonalLocalWorker`：八方法契约 `doctor/prepare/start/poll/cancel/reconcile/collect_artifacts/cleanup`，经 `HostLaunchBrokerPort` 调用同一个 Broker |
| `bridge.py` | `execute_step(request) -> dict`、`cancel_active(run_id) -> dict` |
| `tests_smoke.py` | 6 条真实启动冒烟测试（成功/缺产物/取消/超时/子进程树/外部取消） |
| `evidence/` | 原始 stdout/stderr、launch_fact、outcome_fact、各操作 envelope、`response.json`、测试摘要 |
| `runs/` | 每次 attempt 的状态、请求、事件日志、产物快照 |

复用而未修改 `agenthub_workers/`：`contract.make_envelope`、`broker_port.HostLaunchBrokerPort`
与 `build_launch_request`、`ids`、`manifest`（独立产物校验）、`commands.build_environment`、
`storage`、`status`。没有另造调度器：`start` 直接调用 Broker 的 `start`，由它创建真实进程。

> 为什么没有继承 `BaseWorkerAdapter`：该基类把 argv 固定为适配器内置 CLI 参数、把 cwd 固定为
> `run_root/work`，而个人版必须执行调用方传入的**精确 `command`** 和**绝对 `cwd`**。八方法名、
> envelope 与契约辅助模块保持一致，Broker 边界与契约语义不变。

## 2. 接口

```python
from personal.workers import execute_step, cancel_active

result = execute_step(request: dict) -> dict
stop    = cancel_active(run_id: str) -> dict
```

`request` 必填字段：

```text
leader_task_id, plan_id, step_id, run_id, attempt_id, task_id, client_id,
agent, command(list[str]), cwd(abs str), timeout_seconds(int),
expected_artifacts(list[rel str]), prompt
```

可选字段：`cancel_after_seconds`（正数且小于 timeout，用于内部定时取消，供测试/面板使用）。

`execute_step` 返回至少包含：

| 字段 | 含义 |
| --- | --- |
| `status` | `RESULT_READY` / `REJECTED` / `UNCERTAIN` / `BLOCKED` / `CANCELLED` |
| `reason_code` | 如 `OK`、`ARTIFACT_MISSING`、`TIMEOUT`、`CANCELLED`、`PROCESS_EXITED_NONZERO` |
| `artifacts` | `[{path, sha256, present, verified, reason}]`；缺失产物 `sha256=None` |
| `stdout_sha256` / `stderr_sha256` | 真实输出文件的 SHA-256（64 hex） |
| `launch_fact` | 启动事实：真实 `executor_pid`、测量到的进程创建时间、argv/env 哈希、未签名标记 |
| `outcome_fact` | 结果事实：真实 `exit_code`、`tree_empty`、输出/产物哈希、绑定 `launch_fact_sha256` |
| `evidence` | 各操作状态、证据目录与原始文件路径 |
| `replay_allowed` / `auto_replay_performed` | 恒为 `False`；UNCERTAIN 不自动重放 |

语义保证：

- 进程退出码为 0 但声明产物缺失 → `REJECTED / ARTIFACT_MISSING`，绝不返回 `RESULT_READY`。
- 超时 → `UNCERTAIN / TIMEOUT`（超时不映射为成功），进程树被终止，`replay_allowed=False`。
- 取消 → `CANCELLED`，由 Broker 真实杀树，不是标志位。
- fact 里的 pid 来自 `Popen` 返回的 OS PID；启动时间是 `GetProcessTimes`（Windows）或
  `/proc/<pid>/stat` + `btime`（POSIX）实测；fact 是**未签名 SHA-256 摘要**，`signed=false`，
  `signature=null`，`is_sandbox=false`，不伪造签名或授权 grant。

`cancel_active(run_id)`：在 `execute_step` 执行期间从另一个线程/面板调用，找到活动条目则调用
**同一个 Broker 的 cancel**（Windows `taskkill /T /F`，POSIX `killpg`），返回真实
`pid / tree_empty / exit_code` 与 `CANCEL_REQUEST.json` 审计路径；找不到返回
`{"status": "NOT_FOUND", "reason_code": "NOT_FOUND", ...}`。进程已自然结束时返回
`NOT_RUNNING`，不谎报取消成功。活动条目只在真实 start 之后注册、在步骤结束时注销。

## 3. 实测能力（本机 Windows 11 / Python 3.13）

| 能力 | 实测结果 |
| --- | --- |
| 真实启动 | `Popen` 创建真实进程；`executor_pid > 0` 且为 OS 返回值 |
| 独立工作目录 | 每次请求使用调用方给定的绝对路径 `cwd`；Broker 校验其为绝对且存在 |
| 输出取证 | stdout/stderr 由 Host 预打开文件继承写入；测试复制到 evidence |
| 产物校验 | 从 `cwd` 快照声明产物到 attempt 的 `outputs/`，按 SHA-256 独立校验 |
| 进程树终止 | 测试启动真实子进程，`taskkill /T /F` 后父子进程均不在；`tree_empty=true` |
| 超时 | 看门狗线程在 `timeout_seconds` 到期后杀树；返回 `UNCERTAIN/TIMEOUT` |
| 取消 | 内部定时取消与外部 `cancel_active` 均真实终止进程 |
| 资源限制 | 墙钟超时、单流输出上限 8 MiB 已实现；POSIX 用 `RLIMIT_CPU`/`RLIMIT_AS` |

测试命令与退出码：

```text
python -B -X utf8 personal/workers/tests_smoke.py
退出码 0；Ran 6 tests ... OK
```

最近一次真实运行的关键结果（命令均为 `sys.executable -c ...`）：

| 用例 | 退出码 | status | reason_code | pid 存活 |
| --- | --- | --- | --- | --- |
| success | 0 | RESULT_READY | OK | 否 |
| missing | 0 | REJECTED | ARTIFACT_MISSING | 否 |
| cancel | 1 | CANCELLED | CANCELLED | 否 |
| timeout | 1 | UNCERTAIN | TIMEOUT | 否 |
| tree | 1 | CANCELLED | CANCELLED | 父子均否 |
| extcancel | 1 | CANCELLED | CANCELLED | 否 |

原始证据见 `evidence/smoke_*.json` 与各 `R-*__A-*__*/` 目录。

## 4. 明确限制

- `is_sandbox=false`，`isolation_claim=PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX`。同 Windows 身份运行，
  **无**主体隔离、无文件系统边界、无网络边界。Job Object/cgroup 即便启用也只算生命周期控制。
- Windows 未实现 CPU/内存硬限制（`NOT_IMPLEMENTED_WINDOWS`）；POSIX 的 `RLIMIT_CPU/RLIMIT_AS`
  是尽力而为，不是安全边界。
- fact 是本机自测量的 SHA-256 摘要，**没有 Ed25519 签名**，不能被 TASK25 的
  `LaunchObservation.from_results` 直接接受（它要求签名验证链与 Authority 的
  `REVIEW_ACCEPTED_TEST_ONLY`）。本交付只提供个人版桥接，不声称已打通 TASK25 验收。
- `grant_id=null`，`grant_source=NO_AUTHORITY_GRANT_PERSONAL_LOCAL`：没有 Authority 签发的一次性
  Grant，不做预算权威扣减，不产生业务接受状态。
- `reconcile` 无内存句柄时只能按 pid + 创建时间做 OS 重附着；若无法证明退出现实状态，返回
  `UNKNOWN_REQUIRES_RECONCILE`，不编造 exit_code。
- 产物按调用方声明的相对路径从 `cwd` 快照；不扫描、不推断其他文件。
- 不删除用户数据；`cleanup` 只释放文件句柄并保留证据。

## 5. 待验证

以下项**待验证**，当前没有在本机证明，不应被当作能力声明：

- **待验证**：Windows Job Object（`CreateJobObject` / `AssignProcessToJobObject` /
  `TerminateJobObject`）的实际进程树与资源记账。当前仅用 `taskkill /T /F` + Toolhelp32 测量。
- **待验证**：Linux/WSL 下以 `start_new_session=True` + `killpg` 的完整四路径回归（代码路径已实现，
  本机只在 Windows 实测）。
- **待验证**：受限令牌 / 独立低权限账号 / 服务 / 防火墙 / ACL 边界；本交付明确不创建这些对象。
- **待验证**：真实模型 CLI、MCP、Codex、正式赛事平台调用；本交付只执行调用方给出了 `command`
  的本地短命进程。
- **待验证**：把本桥接的未签名 fact 接入 TASK25 签名验证链；需要独立的 Authority/签名基础设施。
- **待验证**：跨进程重启后的重附着（本进程内的 `cancel_active`/`reconcile` 已实测，进程重启后
  只能按 pid+创建时间尽力重附着）。
