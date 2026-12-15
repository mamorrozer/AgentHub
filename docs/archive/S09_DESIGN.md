# S09 设计说明 — 自举开发与多 AI 工程协作

## 1. 定位

S09 是 **管理层**，不是第四个调度器。它只做四件事：

1. 把一个开发目标确定性地拆成模块任务（`split`）；
2. 给每个模块一个从同一冻结基线派生的独立工作区（`isolation`）；
3. 把工作区改动变成可核验的候选补丁，并检测冲突（`patches` / `conflicts`）；
4. 让唯一集成者生成唯一合并计划并唯一写入发行目录（`merge` / `lifecycle`）。

复用而非重建：

| 复用对象 | 用途 | 缺失时的行为 |
| --- | --- | --- |
| `n04_workflows.store` | assignment ledger（task_key / claim / mark） | `compat` 用同公式本地回退，结果里标 `degraded` |
| `n04_workflows.ownership` | 私有前缀与所有权校验语义 | 用 `schema.owns` + 显式白名单回退 |
| `n04_workflows.verification` | 验证等级 L0/L1/L2 | `compat.verification_level` 计算 |
| `l04_collab.orchestrator` | 集成门两步工作流（回归 + 汇总） | 降级为单次 subprocess，标 `executor=fallback_subprocess` |

## 2. 数据流

```text
goals/<goal_id>.json
   │ split（校验 + 拓扑排序 + 计算 digest/key/workspace）
   ▼
drafts/<goal_id>.json ──► task_briefs/<task_id>.md
   │                     drafts/<goal_id>.contract.md
   │ prepare（copy / worktree，写 workspace meta）
   ▼
dev_workspaces/<task_id>/  ← 冻结基线的一个副本，基线摘要逐工作区一致
   │ 开发者改文件（只允许 owned_files）
   │ patch-create（diff + 逐文件 before/after sha256 + diff_sha256）
   ▼
patches/registry.json + patches/<patch_id>.diff
   │ verify-patch（哈希复核 + 模块测试）
   │ check（8 类冲突）
   ▼
checks/<goal_id>.conflicts.json|md
   │ merge-plan（选择胜者 + dry-run 真实应用 + 门控）
   ▼
merge/<plan_id>.json + merge/dryrun/<plan_id>/
   │ merge-commit（单一写入者 claim + 归档旧发行 + SHA256SUMS）
   ▼
release/（BUILD_INFO.json、MERGE_PLAN.md、SHA256SUMS）
```

## 3. 关键不变量

- **单基线**：所有任务的 `baseline_digest` 必须等于 draft 的值；工作区 meta 里的
  digest 不一致即 `BASELINE_DRIFT`，补丁登记直接拒绝。
- **单所有权**：默认文件互斥；共享文件必须双方 `allow_overlap: true` +
  `overlap_reason`，否则 schema 拒绝。
- **单补丁来源**：补丁只能由工作区 diff 生成，不接受外部手写 diff 直接入库。
- **单集成者**：`merge-plan` 只允许一个 `integrator`；`merge-commit` 以
  `release/.writer.json` 的 claim 做二次写入拒绝。
- **单写入路径**：所有对 `release/` 的写入都经过 `merge.commit`，先 staging、
  再逐文件哈希比对、再门控、再归档替换。
- **冻结即拒绝**：`freeze` 之后 `patch-create` / `merge` 抛 `FrozenError`。

## 4. 冲突模型

| kind | 含义 | 阻断合并 |
| --- | --- | --- |
| `PATCH_HASH_MISMATCH` | 登记的 diff 哈希与磁盘不一致 | 是 |
| `WORKSPACE_DRIFT` | diff 完整，但工作区在登记后又被改过 | 否（warning） |
| `BASELINE_DRIFT` | 工作区基线摘要与冻结基线不一致 | 是 |
| `STALE_BASE` | 补丁 `base_digest` 不是当前冻结基线 | 是 |
| `FILE_OVERLAP` | 两个补丁改同一文件（未声明共享） | 是（保留最早者） |
| `OWNERSHIP_VIOLATION` | 改动落在任务 `owned_files` 之外 | 是 |
| `INTERFACE_DUPLICATE_PROVIDER` | 两个**已合并**模块提供同一 `src.mod:symbol` | 是（保留最早者） |
| `DEPENDENCY_UNSATISFIED` | 依赖模块没有可合并补丁 | 是 |
| `TEST_FAILED` | 模块测试未通过 | 是（生成修复草稿后重做） |

`INTERFACE_DUPLICATE_PROVIDER` 只在“已进入合并集”的模块之间判定；被排除的模块
不参与，否则排除冲突补丁后接口门会自相矛盾。这一点由 `interfaces.check` 的
`merged_only` 参数保证。

## 5. 隔离模式

- `copy`：把基线 items 复制到 `dev_workspaces/<task_id>/`，附 `.s09/workspace.json`
  记录 `baseline_digest` / 模式 / 创建时间。跨平台、无 git 依赖。
- `worktree`：在本机镜像仓库 `state/git_mirror/<goal_id>` 上
  `git worktree add --detach`。镜像仓库强制 `core.autocrlf=false`、`core.eol=lf`，
  否则 Windows 检出会把 LF 改成 CRLF，基线摘要立刻漂移。**绝不碰用户仓库。**

两种模式都只暴露基线 items 与 `.s09/`，开发者看不到彼此的工作区。

## 6. 合并与发行

`merge.select` 的优先级：

1. 任务已取消 → `CANCELLED`（工作区保留，证据保留）；
2. 没有 live 补丁 → `NO_PATCH`；
3. 有阻断原因 → `TEST_FAILED`（纯测试失败）或 `BLOCKED_CONFLICT`；
4. 依赖未进合并集 → `BLOCKED_DEPENDENCY`；
5. 其余按拓扑序 + draft order 进入 `order`。

`merge.build` 的 dry-run 不是“算一下”：它在 `merge/dryrun/<plan_id>/` 真实应用
每个补丁，逐文件比对 `after_sha256`，然后跑 gate（本地 unittest）与接口 AST 检查。
`merge.commit` 重做一遍同样的校验，再归档旧发行目录到
`release/.history/<stamp>/`，最后写 `BUILD_INFO.json`、`MERGE_PLAN.md`、`SHA256SUMS`。

## 7. 已知限制

见 `RESULT.json.known_limitations`。要点：v1 不支持删除基线文件；接口检查只覆盖
Python 顶层符号；单写入者规则只约束经过 S09 的写路径。
