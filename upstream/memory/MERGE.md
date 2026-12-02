# 合并说明（MERGE）· memory → AgentHub V1.4

本文件说明如何把 `agenthub_v14_parallel/memory` 合入 V1.4 主线，以及哪些东西**不要动**。

## 0. 边界

- **不修改** `<dev-root>\release\AgentHub_V1.3_Personal`（冻结发布）。本模块所有写入都落在 `AGENTHUB_MEMORY_HOME`（默认 `agenthub_v14_parallel/.memory_store`）或调用方传入的 store。
- 不依赖 Codex、不联网、不调用大模型、不产生费用。
- 仅使用 Python 3.13 标准库；无第三方依赖。

> 注意：本机当前有 V1.3 panel（PID 51836/54544）与 acceptance（PID 45972/55732）在运行，会持续写 release 下的 `panel.log`、`__pycache__`、`projects/v13_cst_softtest_demo` 状态文件。`eval/verify_release.py` 若发现 `SHA256SUMS.txt` 与实际不一致，先确认是否为这些常驻进程所致；memory 模块自身从不打开 release 写句柄。

## 1. 合并步骤

1. **复制模块目录**到 V1.4 主线（保持包名 `memory`）：

   ```
   <target>/memory/          ← 本目录整体复制
   ```

2. **选存储位置**：设置 `AGENTHUB_MEMORY_HOME`，或构造 `ProjectMemory` / `Registry` 时显式传 `store_root`。建议放在用户目录（如 `%LOCALAPPDATA%\AgentHub\memory`），不要放进项目源码目录，避免被索引。

3. **接入宿主四个调用点**（`memory/integration.py` 的 `MemoryHook`）：

   | 时机 | 调用 | 作用 |
   |---|---|---|
   | 会话/进程启动 | `hook.start_session(model)` | 返回恢复包文本，含未收尾任务与下一步 |
   | 调模型前 | `hook.context_for(kind, task_text, budget)` | 返回最小上下文（路径+哈希+问题+下一步） |
   | 任务完成后 | `hook.finish_task(...)` | 增量索引 + 证据哈希 + 记忆合并 + 版本快照 |
   | 换模型前 | `hook.switch_model(to, from, out_dir)` | 生成 `HANDOFF.md` 并自校验 |

   `personal/core.py` 的接入点（示意，按现有函数位置落地）：

   ```python
   # 1) 顶部：进程级单例
   from memory.integration import MemoryHook
   _MEMORY = None
   def memory_hook(project_dir, model="UNKNOWN"):
       global _MEMORY
       if _MEMORY is None:
           _MEMORY = MemoryHook(project_dir, store_root=os.environ.get("AGENTHUB_MEMORY_HOME"))
       return _MEMORY

   # 2) run_step 开始前
   hook = memory_hook(project_dir, model=requested_model)
   prompt = hook.context_for(resolve_kind(step.role), step.custom_prompt, budget_chars=4000)["text"]

   # 3) step 状态落盘为 COMPLETED/FAILED 之后（只调用一次，幂等由 task_id 保证）
   hook.finish_task(
       title=step.role or step.custom_prompt,
       kind=resolve_kind(step.role),
       model=metrics.get("model_requested", "UNKNOWN"),
       status=step.status,
       summary=step.error or "",
       files=[a["path"] for a in step.artifacts],
       tests={"command": test_cmd, "passed": n_pass, "failed": n_fail} if ran_tests else None,
       next_steps=[...],
   )
   ```

   `resolve_kind(role)` 建议：`requirements/contract → docs`，`implement → develop`，`test → test`，`review → review`，其余 `plan`。

4. **导出现有证据（可选）**：对历史项目运行一次只读导入，把已有 step 变成记忆任务：

   ```python
   from memory import adapters
   adapters.ingest_personal_state(pm, project_dir)   # 读取 .agenthub_personal/state.json
   ```

   导入只读源文件，`tasks.jsonl` 中记录 `IMPORT-<run_id>`，证据哈希按**当前**索引重算，源记录哈希保留在 `source_sha256`。

5. **CLI 暴露**（可选）：把 `python -m memory.cli` 包装成 `ah_memory.cmd`，或在 `personal/cli.py` 增加 `memory` 子命令转发到 `memory.cli.main`。命令清单见 `README.md` §3。

6. **回归**：

   ```bash
   python -B -X utf8 -m unittest discover -s memory\tests -t . -v
   python -X utf8 -m memory.eval.context_eval
   ```

## 2. 文件清单

| 文件 | 职责 | 合并注意 |
|---|---|---|
| `__init__.py` | 公开 API | 包名固定 `memory` |
| `api.py` | `ProjectMemory` 门面 | 唯一推荐入口 |
| `integration.py` | `MemoryHook` | 宿主只需这一个类 |
| `config.py` | 规则与预算 | 可调 `DEFAULT_BUDGET_CHARS`、`KIND_PROFILES` |
| `util.py` / `store.py` | 原子写、锁、版本、备份 | 写路径全部经过 `ProjectStore` |
| `classify.py` / `redact.py` / `summarize.py` | 分类、脱敏、摘要 | 纯函数，可单独测试 |
| `fsindex.py` | 增量索引 | 指纹 = size + mtime_ns；身份 = sha256 |
| `model.py` / `updater.py` | 记忆合并 / 任务收尾 | 记忆可从 `tasks.jsonl` 重建 |
| `context.py` / `handoff.py` | 上下文 / 交接 / 恢复 | 预算与 section 顺序在 config |
| `registry.py` | 多项目 | key 绑定根路径 |
| `search.py` / `edit.py` / `tokens.py` | 检索 / 人工编辑 / 体积 | Token 只在实测时记录 |
| `adapters.py` | V1.3 state.json 导入 | 只读，幂等 |
| `cli.py` | 命令行 | 依赖 argparse |
| `tests/` | 51 个用例 | 必须随模块一起合并 |
| `eval/` | 真实验收（`context_eval.py` 主入口；`maintenance_probe.py` 验证搜索/编辑/版本/备份；`restart_probe.py` 新进程恢复） | 可选合并，产出 `eval_run/` |
| `examples/` | 示例记忆文件 | 文档用途，不参与运行 |

## 3. 配置建议

| 配置 | 建议值 | 说明 |
|---|---|---|
| `AGENTHUB_MEMORY_HOME` | `%LOCALAPPDATA%\AgentHub\memory` | 不要放项目根，避免自我索引 |
| `DEFAULT_BUDGET_CHARS` | 4000–6000 | 单次上下文预算；交接包可 6000 |
| `MAX_INDEX_FILE_BYTES` | 2 MiB | 超过只取摘要头；>64 MiB 只记哈希 |
| 备份保留 | 12 份（内置） | `store.py::_prune_backups` |
| 脱敏 | 默认全开 | 新增规则加在 `redact._RULES` |

## 4. 数据与兼容

- 记忆 schema：`agenthub.memory/1`；项目：`agenthub.memory.project/1`；索引：`agenthub.memory.index/1`；任务：`agenthub.memory.task/1`；上下文：`agenthub.memory.context/1`；交接：`agenthub.memory.handoff/1`。
- 升级策略：`model.ensure_memory` 会补齐缺失字段；未知 schema 直接报错，不静默迁移。
- 与 V1.3 的关系：V1.3 的 `state.json` 只作为输入（适配器），不回写；V1.3 的 `.agenthub_personal` 目录默认不进索引（含每轮 prompt/stdout，可能含敏感内容）。
- 多实例：同一 store 可被多个进程打开；写入用 `store.lock` 串行，版本快照保证可回溯。当前不做跨进程合并，后写覆盖先写。

## 5. 验收与回滚

- 验收：`memory/eval/context_eval.py` 会重建 `eval_run/`（两个真实项目的副本），输出 `EVAL_REPORT.md` 与 `eval.json`，并把样例写入 `examples/`。验收不触碰 release。
- 回滚：
  1. 代码回滚：删除 `memory/` 目录或还原上一版本；模块无副作用，不修改宿主文件；
  2. 数据回滚：`memory rollback --rev N`（保留审计）或 `memory restore --file backups/xxx.zip`；
  3. 完全弃用：删除 store 目录即可，项目源码不受影响。

## 6. 不做的事

- 不自动改写 `memory.json` 之外的任何项目文件；
- 不在后台常驻、不定时轮询、不主动调用模型；
- 不把 `.agenthub_personal` 的运行日志、`.env`、私钥、Cookie 读进上下文；
- 不估算或伪造 Token；
- 不修改 `<dev-root>\release` 下的任何内容。
