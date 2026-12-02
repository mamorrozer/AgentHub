# AgentHub V1.4 · 项目记忆与上下文模块（memory）

本目录是一个**可直接集成**的独立 Python 模块：给长时间开发、换模型、新会话、重启恢复提供确定性的项目索引、项目记忆、最小必要上下文、交接包与多项目隔离。

设计边界：

- 热路径**不调用任何大模型**。索引、摘要、打包、更新全部是本地确定性操作，同样的输入永远得到同样的输出和哈希。
- **只写 store 目录**，不写项目源码目录，更不写冻结发布目录。导入 V1.3 证据走只读适配器。
- Token **只在拿到真实计量时记录**；否则一律 `UNKNOWN`，只记录字符与字节。

## 1. 目录

```
memory/
  __init__.py         公开入口（ProjectMemory / Registry）
  api.py              ProjectMemory 门面：index / task / context / handoff / edit / history / backup
  integration.py      MemoryHook：宿主只需 4 个调用点（开工前、完工后、换模型、重启）
  config.py           schema、排除规则、各类任务的 section 优先级与预算
  util.py             哈希、原子写、JSONL、文件锁、路径包含判断
  classify.py         src / test / docs / requirement / artifact / config / secret 分类
  redact.py           密钥、Cookie、JWT、私钥、邮箱、手机号脱敏（只留规则名与计数）
  summarize.py        Python AST 符号、Markdown 标题、JSON 形状、CSV/日志摘要
  fsindex.py          增量索引（size+mtime 指纹，content hash 身份，摘要按内容寻址）
  store.py            每项目独立存储、原子写、版本快照、备份/恢复、锁
  model.py            记忆模型与任务合并（目标/进度/决策/问题/关键路径/下一步）
  updater.py          任务收尾：增量索引 → 证据哈希 → 合并 → 版本 → 追加日志
  context.py          最小上下文打包器（按任务类型选 section，按字符预算截断）
  handoff.py          模型切换交接包、会话恢复包、交接包自校验
  registry.py         多项目注册表与跨项目泄漏检测
  search.py           记忆+索引检索（问题/决策/下一步/关键路径/文件/任务）
  edit.py             人工编辑（10 种显式操作，带作者与原因）
  tokens.py           体积口径；拒绝未实测的 Token
  adapters.py         V1.3 `.agenthub_personal/state.json` 只读导入
  cli.py              命令行
  eval/               真实验收：9 轮、4 模型、双项目、需求变更、重启
  tests/              51 个 unittest（stdlib，无第三方依赖）
  examples/           真实验收产出的示例记忆/交接包/上下文/评估摘要
```

## 2. 存储布局（每个项目一个 key，永不共享）

```
<store>/projects/<key>/
  project.json              项目身份（name / root / 创建时间）
  memory.json               记忆正文（人可读，~10–15 KB）
  index/index.json          文件索引（path / kind / size / sha256 / digest / changed_in）
  index/cache.json          指纹缓存（未变化文件不重读）
  index/summaries/<xx>/*.json  按内容哈希寻址的摘要（同内容跨文件复用）
  tasks/tasks.jsonl         追加式任务日志（证据源头，可重建 memory）
  versions/memory/000001.json + manifest.jsonl   每次写入的版本与作者/原因
  backups/*.zip             快照（保留最近 12 份）
  context/metrics.jsonl     每次打包的原始/压缩字符数与 Token 口径
```

`key = slug(项目名) + "-" + sha256(规范化根路径)[:10]`。同一个 key 不能绑定到另一个根路径（`ProjectConflict`），两个项目即使同名也不会串。

## 3. 快速开始

```bash
# 命令行（在 agenthub_v14_parallel 下）
python -X utf8 -m memory.cli init --root D:\work\projA --name projA --goal "实现导出"
python -X utf8 -m memory.cli --root D:\work\projA index
python -X utf8 -m memory.cli --root D:\work\projA context --kind develop --task "实现导出" --budget 4000
python -X utf8 -m memory.cli --root D:\work\projA task --title "实现导出" --model claude --file src/export.py
python -X utf8 -m memory.cli --root D:\work\projA handoff --to gpt --out .\handoff
python -X utf8 -m memory.cli --store <store> --project projA search 除零
python -X utf8 -m memory.cli --store <store> list
```

```python
from memory import ProjectMemory

pm = ProjectMemory.open(r"D:\work\projA", name="projA", goal="实现导出")
pm.refresh_index()

with pm.task("实现导出", kind="develop", model_name="claude", percent=50) as t:
    ...                                  # 改文件
    t.changed("src/export.py")           # 也可省略：索引增量会自动发现
    t.decide("导出走流式写出", "避免大文件内存峰值")
    t.open_issue("未处理磁盘写满", severity="high")
    t.next_step("补磁盘写满用例", priority="P0", done_when="tests 覆盖 ENOSPC")
    t.test("python -X utf8 -m unittest discover -s tests -v", passed=12)

pack = pm.context(kind="develop", task_text="继续导出", budget_chars=4000)
handoff = pm.handoff("gpt", from_model="claude", budget_chars=6000)
print(handoff["verification"])           # 逐项校验路径与哈希
```

宿主集成只需一个类：

```python
from memory.integration import MemoryHook
hook = MemoryHook(project_root, store_root=store)
hook.start_session(model="claude")                  # 重启 → 恢复包
hook.context_for("develop", "实现导出", 4000)        # 开工 → 最小上下文
hook.finish_task("实现导出", model="claude", ...)    # 完工 → 记忆+索引
hook.switch_model("gpt", "claude", out_dir)         # 换模型 → HANDOFF.md
```

## 4. 记忆内容

`memory.json` 覆盖验收要求的全部字段：

| 字段 | 含义 |
|---|---|
| `goal` | 当前目标 + 版本 + 历史（需求变更自动升版） |
| `progress` | 阶段、百分比、完成/失败任务数、最近任务 |
| `decisions` | 架构决策（DEC-###，可 `SUPERSEDED`，按标题去重） |
| `issues_open` | 未解决问题（ISSUE-###，含严重度、来源任务、证据路径） |
| `issues_resolved` | 已解决问题（含解决方式与解决任务） |
| `key_paths` | 关键路径（path / kind / sha256 / 来源任务），按 src→test→requirement 排序 |
| `next_steps` | 下一步（NEXT-###，优先级 + 完成条件）；旧计划进 `next_steps_retired` 不丢失 |
| `constraints` | 硬约束（默认含“不改冻结发布目录”“不写密钥”） |
| `tasks_recent` | 最近 12 个任务（含模型、状态、改动文件） |
| `requirement_changes` | 需求变更记录（版本、任务、摘要） |
| `accounting` / `redactions` | 体积与脱敏计数 |

任务日志 `tasks.jsonl` 是事实来源；`memory rebuild` 可从日志重建记忆（人工编辑的内容除外，故人工编辑同样版本化）。

## 5. 上下文打包规则

- 按 `kind` 选 section：`develop / fix / test / review / docs / plan / handoff / resume`（`implement`、`bugfix` 等别名自动归一）。
- 每个 section 有固定优先级；预算从前往后分配，超出预算的 section 进入 `dropped`，最后一个可截断并标注 `…[省略 N 字符]`。
- 证据一律用 **路径 + sha 短哈希 + 任务 ID** 引用，默认**不塞文件全文**；`include_file_snippets=N` 才附带前 40 行（且先脱敏）。
- 包内自带 `pack_id`（输入确定 → ID 确定）、`sizes.raw_chars`、`sizes.packed_chars`、`sizes.ratio`、`sizes.basis`。
- `raw_chars = memory.json + 全部任务记录 + 全部索引摘要`；`source_file_chars` 单列参考，不计入比值。

## 6. 体积与 Token 口径

- 只记录 `chars` / `bytes` / `lines`。
- `tokens` 默认 `"UNKNOWN"`，`token_note` 说明原因；只有调用方传入 `tokens.measurement(n, method, source)`（如 provider 用量回执）才写入整数。
- 任何“估算 Token”都不会被当作 Token 记录；`measurement(None/负数/非数字)` 返回 `None`。

## 7. 脱敏与排除

- 不回读内容：`.env`、`.env.*`、`*.pem`、`*.key`、`id_rsa*`、`credentials*`、`*.pfx` 等，索引只留路径、大小与哈希。
- 回读内容前统一脱敏：私钥块、`sk-*`、`ghp_*`、`AKIA*`、JWT、`Bearer`、`api_key/password/secret/token` 赋值、Cookie、Authorization、邮箱、大陆手机号。
- 结果只保留规则名与计数（`redaction.rules`），不保留原文；上下文打包时再做一次渲染期脱敏，防止模型把密钥写进任务摘要。
- 默认排除目录：`.git`、`node_modules`、`__pycache__`、`.venv`、`.agenthub_personal`（运行证据走适配器）等；不跟随符号链接。

## 8. 多项目隔离

- 物理隔离：每项目独立目录，key 绑定根路径。
- 逻辑隔离：`Registry.assert_isolated(pack, A, B)` 用 B 的独有相对路径检查 A 的包；`handoff.verify` 校验 project key。
- 验收中 Alpha/Beta 双向零泄漏（含伪造文本注入测试）。

## 9. 版本、备份、恢复

| 能力 | 命令 / API |
|---|---|
| 版本历史 | `history` / `pm.history()`（rev、时间、作者、原因、sha256） |
| 回滚（保留审计） | `rollback --rev N`：以旧版本内容生成**新** revision |
| 备份 | `backup` → `backups/<stamp>_r<rev>.zip`，保留 12 份 |
| 恢复 | `restore --file <zip>`：先自动备份当前状态 |
| 重建 | `rebuild`：从 `tasks.jsonl` 重算记忆 |
| 人工编辑 | `edit --json-file ops.json`：set_goal / add_decision / open_issue / resolve_issue / add_next_step / remove_next_step / set_progress / add_constraint / remove_constraint / supersede_decision |

## 10. 测试与验收

```bash
# 单元测试（stdlib unittest，51 个）
run_tests.cmd
# 或
python -B -X utf8 -m unittest discover -s memory\tests -t . -v

# 真实验收（会重建 eval_run/，不会碰 release）
run_eval.cmd
python -X utf8 -m memory.eval.context_eval
```

最近一次运行结果（`eval_run/report/EVAL_REPORT.md`，示例同步到 `examples/`）：

| 指标 | 结果 |
|---|---|
| 场景 | 9 轮、4 模型（doubao-1.5 / claude-sonnet / gpt-4o / gemini-2.5）、2 个真实项目、第 8 轮需求变更、新进程重启 |
| 完整历史 | 38,712 字符（记忆 + 6 条任务 + 11 个文件全文） |
| 交接包 | 3,391 字符（占完整历史 8.8%） |
| 关键事实保留 | 完整历史 12/12 · 交接包 12/12 · 恢复包 12/12 |
| 问答代理 | 三者均 12/12（确定性必要条件代理，非真实 LLM 运行） |
| 找源码/测试/问题/下一步 | 全部通过，16 个文件哈希逐一核对 |
| 双项目隔离 | 双向零泄漏，假密钥零泄漏 |
| 重启 | 新进程仅读 store，恢复包自检 18/18 |
| 增量 | 第二次 refresh：新哈希 0、指纹复用 11、重新摘要 0 |
| 记忆维护 | 搜索命中 5、人工编辑 3 个操作、历史 rev 1→3、回滚、备份 1 份、重建 3 文件（临时副本探针，结果在 `eval_run/maintenance/maintenance.json`） |

## 11. 局限

- 摘要基于结构与首段，不做语义理解；跨文件推理仍靠模型，模块只负责“给对材料”。
- 未做并发写优化：写入用文件锁串行化，但不做多进程合并（后写覆盖先写，版本可回溯）。
- 只支持 UTF-8 文本；二进制只记录大小与哈希。
- Token 不估算，因此没有 Token 级成本预测；需要时由宿主回传真实用量。
- 问答准确率评估是“事实是否出现在上下文中”的代理指标，不等于模型实际作答质量。
