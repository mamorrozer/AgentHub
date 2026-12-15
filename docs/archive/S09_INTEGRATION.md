# S09 集成说明 — 把 agenthub_devops 应用到候选发行树

## 1. 原则

- 候选发行树 `AgentHub_v0.3.0-dev` **只读**：本轮所有操作只读它、复制它，不写它。
- 增量补丁只 **新增** 文件，不修改既有文件，因此 `git apply --check` 在干净树上是可判定
  的，也不会与其它 AI 的改动产生上下文冲突。
- 应用动作由发行负责人在自己的分支执行；S09 只提供补丁与自检证据。

## 2. 补丁内容

`patches/agenthub_devops.patch` 由 `scripts/build_patch.py` 生成，包含：

| 目标路径 | 来源 | 说明 |
| --- | --- | --- |
| `agenthub_devops/**` | 本工作区同名目录 | 集成模块（16 个模块文件） |
| `agenthub_devops_ui/**` | 本工作区同名目录 | 只读静态 UI |
| `tools/patch_check.py` | `tools/patch_check.py` | 独立补丁检查工具 |
| `tools/build_patch.py` | `scripts/build_patch.py` | 补丁生成器（可复现） |
| `templates/s09_goal.template.json` | `templates/goal.template.json` | 目标模板 |
| `templates/s09_module_task.template.md` | `templates/module_task.template.md` | 模块草稿模板 |
| `templates/s09_task_book.template.md` | `templates/task_book.template.md` | 任务书模板 |
| `docs/S09_DESIGN.md` | `docs/S09_DESIGN.md` | 设计说明 |
| `docs/S09_OPERATIONS.md` | `docs/S09_OPERATIONS.md` | 操作手册 |

不改 `n04_workflows/`、`l04_collab/`、`release/`、`VERSION.json`、`SHA256SUMS`。

## 3. 生成与自检

```powershell
$py = "<AGENTHUB_LAB>\v020_integration\tree\.venv\Scripts\python.exe"
Set-Location "<AGENTHUB_LAB>\s030_parallel\S09_self_development"

& $py scripts\build_patch.py --target "<AGENTHUB_LAB>\v030_deployment\R01_frozen_deployment\release_candidate\AgentHub_v0.3.0-dev" --out patches\agenthub_devops.patch
```

生成器做三件事：

1. 逐个文件与目标树比对：目标已存在同名文件则**报错退出**（补丁必须只新增）；
2. 用 `a/` `b/` 前缀生成 unified diff，新文件带 `new file mode 100644`；
3. 在 `var/preview` 建一个最小 git 仓库，`git apply --check` + 真实 apply，再逐文件
   比对源文件 sha256，结果写 `evidence/patch_selfcheck.json`。

## 4. 在候选树应用

```powershell
Set-Location "<候选树副本>"
git apply --check "<AGENTHUB_LAB>\s030_parallel\S09_self_development\patches\agenthub_devops.patch"
git apply         "<AGENTHUB_LAB>\s030_parallel\S09_self_development\patches\agenthub_devops.patch"
& $py -m unittest tests.test_agenthub_devops -v     # 若已随补丁带上测试
& $py -m agenthub_devops.cli init --root demo
```

应用后：

- `agenthub_devops` 依赖 `n04_workflows`（同树已存在），`compat` 自动定位；
- L04 编排器位于 `integration/l04_collab/`，gate 会尝试 import，失败则降级并标注；
- UI 用 `python -m agenthub_devops.cli serve --goal <id>` 起，只读 `/api/snapshot`。

## 5. 回滚

补丁只新增文件，回滚 = 删除新增路径：

```powershell
Remove-Item -Recurse -Force agenthub_devops, agenthub_devops_ui
Remove-Item tools\patch_check.py, tools\build_patch.py
```

不要用 `git checkout` 回滚整树：其它 AI 的改动可能在同一分支上。

## 6. 与其它 AI 并行的约定

- 每个 AI 只在自己的工作区改文件，产出候选补丁，不直接写发行目录。
- 发行目录单一写入者：`release/.writer.json` 的 claim 所有者。
- 同一文件多 AI 修改必须显式 `allow_overlap` 并由集成者按 `merge order` 处理。
- 任何新增/修改都要能在 `checks/<goal_id>.conflicts.md` 里被解释。
