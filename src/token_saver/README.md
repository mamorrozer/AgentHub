# Token-Saver Dynamic Workflow (v1.1.1)

一套可长期复用、跨项目、不绑定具体语言或业务场景的 Antigravity 低 Token 消耗动态工作流（基于官方 `run_workflow` 原语构建）。

## 交付文件

- `token-saver.py`：核心动态工作流脚本（单文件自包含，兼容 Python 3.8+，仅使用 `run_workflow` 官方原语与标准库）。
- `config.json`：运行模式、确定性路由、修复升级策略、文件哈希审计、额度上限与安全规则配置。
- `SKILL.md`：符合 Antigravity 官方 Skill 规范的快捷调用入口。
- `README.md`：安装、调用、参数、安全边界与测试说明。
- `CHANGELOG.md`：版本变更记录。
- `tests/test_token_saver.py`：基于隔离临时目录与 Mock 原语的确定性单元测试与负向测试集。

## 安装方式

- **直接调用**：保持 `token_saver/` 位于 AgentHub 发行根，在调用 `run_workflow` 时传入 `<发行根>\token_saver\token-saver.py` 的绝对路径 `ScriptPath`。
- **项目/全局 Skill**：将 `token-saver/` 复制到 `.agents/skills/token-saver/` 或 `~/.gemini/config/skills/token-saver/`。

## 如何调用

### 示例 1：确定性零子 Agent 路线（非高风险时 0 次子 Agent 调用）

```python
run_workflow(
    ScriptPath=r"<发行根>\token_saver\token-saver.py",
    Cwd="D:\\path\\to\\project",
    Description="Token-Saver: 确定性验证脚本",
    Args={
        "task": "运行已有测试与静态校验脚本",
        "workdir": "D:\\path\\to\\project",
        "deterministic_only": True,
        "deterministic_commands": ["pytest -q"],
        "acceptance_criteria": ["现有单元测试全部通过"],
        "criteria_checks": {
            "现有单元测试全部通过": ["pytest -q"]
        }
    }
)
```

### 示例 2：常规开发任务（`balanced` 默认模式）

```python
run_workflow(
    ScriptPath=r"<发行根>\token_saver\token-saver.py",
    Cwd="D:\\path\\to\\project",
    Description="Token-Saver: 修复配置解析边界问题",
    Args={
        "task": "修复 config parser 空输入时的边界异常并补充测试",
        "workdir": "D:\\path\\to\\project",
        "mode": "balanced",
        "acceptance_criteria": [
            "空输入时返回明确错误而不崩溃",
            "现有及新增单元测试全部通过"
        ],
        "criteria_checks": {
            "空输入时返回明确错误而不崩溃": ["pytest -q"],
            "现有及新增单元测试全部通过": ["pytest -q"]
        },
        "verify_commands": ["pytest -q"],
        "focus_files": ["src/config_parser.py"],
        "allowed_paths": ["src/config_parser.py", "tests/"]
    }
)
```

### 示例 3：通过 AgentHub Controller 派发叶任务

当上层 Leader 已决定使用 TASK45 时，显式选择 `execution_backend="agenthub"` 或 `"hybrid"`。普通实现/修复默认由 Local 执行；Codex Worker 默认关闭。`security.forbid_codex=true` 阻止 Token-Saver 自己执行 Codex 命令或隐式选择该 Worker；只有把 `allow_codex_worker` 和 `external_workers` 显式配置为允许，并在本次运行提供 `codex_approved=true`、通过精确项目/模型 H01 授权及预算检查后，代码叶子任务才可交给 Controller。配置名单本身不会授权。所有 DAG 与状态都进入 TASK43 Controller/Dispatcher。不要在 Token-Saver 内直接启动 Codex。

```python
run_workflow(
    ScriptPath=r"<发行根>\token_saver\token-saver.py",
    Cwd="D:\\path\\to\\project",
    Description="Token-Saver -> AgentHub Controller",
    Args={
        "task": "修复模块边界并通过现有测试",
        "workdir": "D:\\path\\to\\project",
        "execution_backend": "agenthub",
        "acceptance_criteria": ["实现符合接口约定", "全部测试通过"],
        "verify_commands": ["python -m unittest discover -s tests -v"],
        "focus_files": ["src/module.py", "README_AGENT.md"]
    }
)
```

## `Args` 新增与关键参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `task` | `string` | 是 | - | 任务描述；为空时直接停止并返回 `NEEDS_INPUT` |
| `workdir` | `string` | 否 | `WORKSPACES[0]` 或当前目录 | 目标工作目录；受 `WORKSPACES` 边界约束 |
| `mode` | `string` | 否 | `"balanced"` | 运行模式：`economy`/`经济`、`balanced`/`均衡`、`high_quality`/`高质量` |
| `deterministic_only` | `bool` | 否 | `false` | 启用确定性执行路线；非高风险时 0 子 Agent 调用，**高风险仍强制安全审查** |
| `deterministic_commands` | `list[string]` | 否 | `[]` | 直接由 Python 子进程执行的确定性命令 |
| `acceptance_criteria` | `list[string]` | 否 | `[]` | 明确验收标准 |
| `criteria_checks` | `dict/list` | 否 | `{}` | 显式 `criterion -> commands` 对应关系；无 Reviewer 时用于严格映射校验 |
| `verify_commands` | `list[string]` | 否 | `[]` | 由程序确定性执行的构建/测试命令（保留原始输出与退出码） |
| `focus_files` | `list[string]` | 否 | `[]` | 仅读取的焦点文件列表（按字符上限截断并走内存缓存） |
| `allowed_paths` | `list[string]` | 否 | `null` | 允许修改的相对路径前缀列表（非对称包含校验，不授权父目录） |
| `read_only` | `bool` | 否 | `false` | 只读分析模式；要求逐条 `criteria_evidence`，不可仅靠 `summary` 通过 |
| `file_hash_mode` | `string` | 否 | `"strict"` | `"strict"`（全文件流式 SHA-256）或 `"lightweight"`（>1MB 文件首尾哈希并披露覆盖限制；高风险/受限路径强制 `"strict"`） |
| `dry_run` | `bool` | 否 | `false` | 仅执行参数校验、自适应路由和最小上下文扫描，0 次子 Agent 调用 |
| `reuse_trajectory` | `bool` | 否 | `false` | 是否从当前会话 `trajectory()` 提取最近失败命令输出作为压缩线索 |
| `complexity` / `risk` | `string` | 否 | 自动识别 | 可显式指定，但已识别的高风险不可降级 |
| `execution_backend` | `string` | 否 | `"antigravity_native"` | 执行后端：`antigravity_native`（原生）、`agenthub`（全外部控制器）、`hybrid`（混合：高风险/规划/审查走原生，测试/文档/普通叶子任务走外部 Worker） |
| `agenthub_root` | `string` | 否 | `<发行根>`（自动解析） | 集成版 AgentHub 根目录；Controller、状态与 Dispatcher 均来自同一棵树 |
| `external_workers` | `list[string]` | 否 | `["doubao","local","antigravity"]` | 允许分配的外部 Worker；`codex` 仅在授权通过时保留 |
| `codex_approved` | `bool` | 否 | `false` | 本次运行对 Codex 交接的显式用户批准；仍要求 `allow_codex_worker=true`，且不能写入配置持久化 |
| `planning_depth` | `int` | 否 | `0` | 防多层递归规划深度；`>=1` 时自动禁止子规划器嵌套 |
| `max_handoff_chars` | `int` | 否 | `2400` | 外部 Worker 精简交接包字符预算；同时作为新会话/恢复会话的成本比较基准 |
| `limits` | `object` | 否 | 见 `config.json` | 覆盖并发、修复轮次、总调用上限、超时等（受硬上限约束） |

## RC1.2 收口模块与成本边界

- `auth_bridge.py`：H01 统一授权适配。默认关闭 Codex Worker；只有显式 `codex_approved`、`allow_codex_worker`、具体项目授权和 H01 决策全部通过才允许 Controller 交接。H01 缺失或异常时 fail-closed，不使用本地契约后备。Token-Saver 直连 Codex 命令仍由 `forbid_codex=true` 阻止；Controller handoff 保留真实 `origin="token_saver"`，`select_subtask_executor(codex_allowed=...)` 默认 false。字符串 `"false"` 不会被视为 true。
- `budget_bridge.py`：H02 `RESERVED/LAUNCHING/STARTED/SETTLED` 结果语义。`consumed`、`not_started`、`uncertain` 三态；启动后失败/取消一律 `uncertain`，禁止自动释放或重放；`not_started` 必须有预启动原因与证据。
- `artifact_contract.py`：代码角色必须声明真实代码路径（`.py/.js/.ts/...`），Markdown/文档不能作为唯一交付；完成态若无代码产物则降级为 `BLOCKED/ARTIFACT_CONTRACT_VIOLATION`。
- `session_cost.py`：Session Resume 与精简新会话的字符代理比较（`CHARS_PROXY_NOT_TOKENS`）；仅在恢复上下文不超过新会话预算 1.25 倍时恢复，UNCERTAIN/人工对账会话永不复用。
- `sha256_sync.py`：权威源码与部署副本的 SHA-256 清单/比对/同步 CLI。`sync --apply` 只复制缺失或变化文件，**绝不删除**部署副本中的历史/额外文件。
- 路由形状：`deterministic_local`（0 Worker）、`single_worker`（1 Worker）、`hybrid_dag`（仅复杂任务，最多 `max_subtasks`）；叶子 Worker 强制 `allow_sub_planning=false` 且禁止 Leader/planner 角色。
- 派发后只读取 1 次状态，不再调用 `ctl.summarize()`，默认不自动同步 session index；报告中的 `metrics` 会给出 `state_loads_after_dispatch / summarize_calls / session_sync_calls / log_files_read`。

## 验收门禁与用量统计口径（v1.1.1 强化）

1. **严格 Criterion-to-Check 映射**：任意退出码为 0 的命令不再自动代表全部验收标准通过。无 Reviewer 时，每条自定义 `acceptance_criteria` 必须通过 `criteria_checks` 绑定具体且已通过的命令；有 Reviewer 时，未解决的 `security_findings` 会直接阻止 `PASS`。
2. **只读任务逐条证据**：`read_only=True` 任务不能仅凭借非空 `summary` 通过全部验收标准，必须为每条验收标准提供明确的 `criteria_evidence`（或经由已绑定命令 / Reviewer 逐条核验）。
3. **高风险确定性路线**：即使启用 `deterministic_only=True` / `deterministic_commands`，只要命中高风险，仍强制调用 `pro` Reviewer 执行安全审查（并在 `max_agent_calls` 无法覆盖时安全终止，不静默跳过）。
4. **大文件哈希覆盖**：默认 `strict` 模式对任意大小文件执行全文件流式 SHA-256；若显式启用 `lightweight`，报告的 `snapshot_audit_coverage` 会列出所有 `>1MB` 仅首尾哈希的文件及盲区说明。
5. **Token 用量统计边界（不混用口径）**：
   - `ZERO_AGENT_CALLS`：工作流内 0 次子 Agent 调用（子 Agent Token 为 `0`），**明确不代表整个主会话零 Token 消耗**（`main_session_tokens="UNKNOWN"`）。
   - `AVAILABLE`：所有子 Agent 调用均返回了平台用量（`covered_agent_calls == total_agent_calls`）。
   - `PARTIAL`：仅部分子 Agent 调用返回了用量，报告 `covered_agent_calls` 与 `observed_*_tokens`，**`total_tokens=null`**，禁止把部分用量当成完整总量。
   - `UNKNOWN`：平台未透传用量数据时不估算、不编造。

## 运行确定性单元测试

```powershell
python -m unittest discover -s token_saver\tests -v
```
