# 模块任务草稿 — {{TITLE}}（{{MODULE_ID}}）

> 这是 split 之前的“草稿模板”。填完交给 `agenthub_devops.split`，会自动生成
> 正式任务书、接口契约、工作区与 assignment key。不要手工改生成后的 task_briefs/*.md。

- 模块 ID: `{{MODULE_ID}}`
- 任务 ID: `{{TASK_ID}}`
- 负责人: `{{OWNER}}`
- 隔离模式: `{{copy|worktree}}`
- 依赖: `{{DEP_TASK_IDS}}`
- 验证等级: `{{L0|L1|L2}}`（由 compat.verification_level 计算，不手填）

## 1. 目标

{{一句话说明交付物与不做什么}}

## 2. 允许修改的文件（所有权）

| 文件 | 说明 | 是否与别的模块共享 |
| --- | --- | --- |
| `{{PATH}}` | {{用途}} | {{否 / 是（allow_overlap + 理由）}} |

> 所有权默认互斥。共享文件必须两方都写 `allow_overlap: true` 与 `overlap_reason`，
> 否则 `schema.verify_ownership_config` 会直接拒绝。

## 3. 接口约定

- 提供: `{{src.mod:symbol}}`
- 依赖: `{{src.mod:symbol}}`

> 只允许依赖契约里声明过的符号；新增符号必须先改目标 JSON 再 split。

## 4. 完成定义

1. {{可验证的验收点 1}}
2. {{可验证的验收点 2}}
3. `{{TEST_COMMAND}}` 全绿

## 5. 交付方式

1. `prepare` 之后你的工作区是 `{{WORKSPACE}}`。
2. 只改上面表格里的文件。
3. `patch-create --task {{TASK_ID}} --patch-id {{PATCH_ID}}` 生成候选补丁。
4. `verify-patch --patch {{PATCH_ID}} --run-tests` 复核哈希并跑测试。
5. 不要合并别人的补丁，不要写发行目录。

## 6. 已知限制

- {{限制 1：例如只支持新增/修改，不支持删除文件}}
- {{限制 2}}
