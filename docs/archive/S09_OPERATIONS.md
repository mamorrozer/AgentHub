# S09 操作手册

所有命令都在 S09 工作根执行，统一用同一解释器：

```powershell
$py = "<AGENTHUB_LAB>\v020_integration\tree\.venv\Scripts\python.exe"
Set-Location "<AGENTHUB_LAB>\s030_parallel\S09_self_development"
```

CLI 每个命令只打印一个 JSON；失败时 `ok=false` 且 exit code 3。

## 1. 开一个新目标

```powershell
Copy-Item templates\goal.template.json goals\G_MY_GOAL.json
notepad goals\G_MY_GOAL.json          # 改 goal_id / modules / owned_files
& $py -m agenthub_devops.cli split --goal G_MY_GOAL
& $py -m agenthub_devops.cli prepare --goal G_MY_GOAL
```

`split` 输出 `drafts/G_MY_GOAL.json`、`task_briefs/*.md`、`drafts/G_MY_GOAL.contract.md`。
`prepare` 输出每个任务的 `workspace`、`mode`、`status`（首次 `PREPARED`）。

## 2. 开发者循环

```powershell
& $py -m agenthub_devops.cli dev-start    --goal G_MY_GOAL --task T_M01
# 在工作区里改文件（只能改 owned_files）
& $py -m agenthub_devops.cli patch-create --goal G_MY_GOAL --task T_M01 --patch-id P_M01_v1
& $py -m agenthub_devops.cli verify-patch --goal G_MY_GOAL --patch P_M01_v1 --run-tests
```

测试日志落在 `evidence/module_tests/<patch_id>.log`，状态写回 registry。

失败时：

```powershell
& $py -m agenthub_devops.cli repair-draft --goal G_MY_GOAL --task T_M01
# 输出 next_patch_id（例如 P_M01_v2）与 repair/<repair_id>.md
# 按草稿改完后用同一个 task 再 patch-create，旧补丁自动 SUPERSEDED
```

## 3. 集成者循环

```powershell
& $py -m agenthub_devops.cli check      --goal G_MY_GOAL          # 冲突报告
& $py -m agenthub_devops.cli merge-plan --goal G_MY_GOAL --integrator integrator-01
& $py -m agenthub_devops.cli merge-commit --goal G_MY_GOAL --integrator integrator-01
```

- `merge-plan` 默认带 dry-run：真实应用补丁、逐文件哈希比对、跑 gate、接口检查。
- 第二个集成者写入会被 `WriterConflict` 拒绝；`release/.writer.json` 是唯一凭据。
- 需要重来：`merge-plan` 再跑一次会生成新 plan id；旧 plan 保留可审计。

## 4. 生命周期

```powershell
& $py -m agenthub_devops.cli freeze   --stage development --reason "等待集成"
& $py -m agenthub_devops.cli unfreeze --stage development
& $py -m agenthub_devops.cli cancel   --goal G_MY_GOAL --task T_M04 --reason "需求取消"
& $py -m agenthub_devops.cli status   --goal G_MY_GOAL
```

`status` 同时给 `dispatch`：`dispatchable`（待派发）、`repairs`（需修复）、`done`（已完成）。
已完成任务不会再次出现在 `dispatchable`；已取消任务出现在 `SKIP_CANCELLED`。

## 5. 发行前检查与交付

```powershell
& $py -m agenthub_devops.cli preflight --dirs release,demo/synthetic_project
& $py -m agenthub_devops.cli finalize  --goal G_MY_GOAL --out .
& $py -m agenthub_devops.cli ui-export --goal G_MY_GOAL
& $py -m agenthub_devops.cli serve     --goal G_MY_GOAL --port 8765
```

`finalize` 写 `RESULT.json`、`REPORT.md`、`DELIVERY_BRIEF.md`、`TASK_BOOK.md`、
`START_HERE.md`、`SHA256SUMS.txt`。

## 6. 补丁自检（可脱离 S09 单独跑）

```powershell
& $py tools\patch_check.py --root demo --all
& $py tools\patch_check.py --root demo --patch P_M05_v2 --json
```

检查：diff 哈希、工作区 after 哈希（漂移记 warning）、把 diff 应用到**全新基线副本**
后逐文件比对、冻结基线摘要漂移、`owned_files` 越界。退出码 `0` 通过、`1` 有 finding、`2` 用法错。

## 7. 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `BASELINE_DRIFT` | 工作区被外部改过，或 worktree 检出改了行尾 | 删工作区重 `prepare`；确认镜像 `core.autocrlf=false` |
| `PATCH_HASH_MISMATCH` | diff 文件被编辑/重生成但未重新登记 | 用工作区重新 `patch-create` |
| `FILE_OVERLAP` | 两模块改同一文件但没声明共享 | 合并成一个模块，或双方加 `allow_overlap` 并约定顺序 |
| `INTERFACE_DUPLICATE_PROVIDER` | 两个已合并模块提供同一符号 | 让其中一个改为 `consumes`，或排除其中一个补丁 |
| `TEST_FAILED` | 模块测试红 | `repair-draft` → 改 → 新补丁（旧补丁 `SUPERSEDED`） |
| `WriterConflict` | 非 claim 持有者写发行目录 | 由当前集成者先 `merge-commit` 或显式移交 claim |
| gate `fallback_subprocess` | L04 运行时不可用 | 正常降级；要真实编排需有完整 L04 安装树 |
