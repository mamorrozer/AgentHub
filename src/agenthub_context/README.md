# agenthub_context · 工程上下文服务（S06）

给任意新 AI 对话一份可复核的项目现状：不是聊天记录，不是模型写的总结，而是
从结构化证据（RESULT.json、任务事件、产物清单、既有 memory store、Session Index）
推导出来的 claim 账本、五份摘要、按任务类型压缩的上下文包和一页任务书。

## 1. 设计边界

- **确定性优先**：同样的输入文件得到同样的 claim id、同样的摘要、同样的 `input_digest`。
  摘要不调用模型（`ai_summary.py` 只是默认关闭的可选接口）。
- **只写自己的 store**：`<store>/projects/<key>/`；项目树只读。
- **不重建第二套任务状态权威**：任务账本仍以 `tasks.jsonl` / `state.json` 为准，
  memory store 与 Session Index 只作为输入读取。
- **事实分级**：`VERIFIED`（本机重算/可复核）≠ `EXECUTOR_REPORT`（执行者报告）
  ≠ `INFERRED`（推导）≠ `PENDING`（待验证）。四类在摘要、上下文包、任务书里始终分开。
- **旧版不覆盖新版**：同一主题按 source version 排序，旧结论标 `SUPERSEDED`/`STALE`，
  保留引用，不删除、不当现状。
- **Token 诚实**：只测字符；`estimated_tokens_range` 是明确标注的粗区间；
  实际 Token 只有收到 tokenizer/计费回执才写入，否则 `UNKNOWN`。

## 2. 目录

```
agenthub_context/
  config.py         schema、事实分级、预算、来源白名单、Token 口径
  util.py           哈希、原子写、JSONL、路径、行号定位
  versions.py       版本标签→可比较序列；当前版本选择
  claims.py         claim 生成、状态计算（ACTIVE/SUPERSEDED/STALE）
  sources.py        有界摄取：RESULT / state / manifest / checksums / memory / sessions / log
  conflicts.py      矛盾、旧版不一致、产物哈希、失效路径、证据行号越界
  summarizer.py     CURRENT_STATUS / DECISIONS / KNOWN_ISSUES / NEXT_ACTIONS / EVIDENCE_INDEX
  packer.py         按任务类型 + full/compact/minimal 的最小上下文包
  taskbook.py       新对话可直接使用的任务书 + 引用自检
  store.py          增量刷新、版本历史、pack/metrics 持久化
  panel.py          控制台 JSON / HTML / TXT（只读）
  retrieval.py      按路径+关键词取命中行；按行号读片段
  redact.py         渲染期脱敏（密钥/Token/Cookie/邮箱/手机号）
  ai_summary.py     可选模型摘要接口，默认 Disabled
  cli.py            命令行
```

## 3. 快速开始

```bash
python -X utf8 -m agenthub_context refresh \
  --root D:\work\proj --name proj \
  --store .context_store \
  --memory-store D:\work\.memory_store\projects\proj-xxxxxxxxxx

python -X utf8 -m agenthub_context pack \
  --root D:\work\proj --store .context_store --kind fix --mode compact \
  --task "修复导出崩溃" --out pack.md

python -X utf8 -m agenthub_context taskbook --root D:\work\proj --store .context_store --out TASKBOOK.md
python -X utf8 -m agenthub_context retrieve --root D:\work\proj --store .context_store \
  --query ENOSPC --paths logs/run.log
python -X utf8 -m agenthub_context panel --root D:\work\proj --store .context_store --write out\panel
```

Python：

```python
from agenthub_context import ContextService

svc = ContextService.open(r"D:\work\proj", store_root=r"D:\work\.context_store")
snapshot = svc.refresh()                     # 增量：未变化文件不重解析
pack = svc.pack(kind="fix", mode="compact", task_text="修复导出崩溃")
book = svc.taskbook()
payload = svc.panel()
```

## 4. 存储布局

```
<store>/projects/<slug>-<sha10(root)>/
  project.json               身份与策略
  sources.json              每路径 size/mtime/sha 指纹
  claims/<sha>.json         按内容哈希缓存的原始 claims
  claims.json               本次注解后的 claims（ACTIVE/SUPERSEDED/STALE）
  snapshot.json             摘要 + 冲突 + 版本 + 计数
  summaries/*.md            五份摘要
  revisions/NNNN.json       追加式版本历史（同 input_digest 不新增）
  packs/<pack_id>.json/.md  上下文包
  metrics.jsonl             每次打包的字符与 Token 口径
```

`key = slug(name) + "-" + sha256(normcase(realpath(root)))[:10]`，同名不同路径不会串。

## 5. 增量刷新

- 指纹命中（size+mtime 未变）→ 不重算哈希；
- 哈希命中有解析缓存 → 不重读正文、不重建 claim；
- 只有新增/修改的来源进入解析；
- `scan.reused_sources` / `scan.parsed_sources` 明确记录本次复用了多少、解析了多少；
- `input_digest` 是全部 (path, sha256) 的规范化哈希，摘要与包都绑定它。

验收：第二次刷新 `parsed_sources=0`，`reused_sources=11`；改动 1 个文件只重解析 1 个。

## 6. 上下文包

| mode | 预算系数 | 默认 7000 时 | 用途 |
|---|---|---|---|
| full | 3.0 | 21000 | 完整交接：更多行、更多引用 |
| compact | 1.0 | 7000 | 日常接手（默认） |
| minimal | 0.45 | 3150 | 单点修复、快速问答 |

- `kind` 决定 section 顺序：`develop / fix / test / review / docs / handoff / resume / plan / verify`；
- 每行结论都带 `path#Lx-Ly`，包尾 `need[]` 列出应打开的行区间；
- 大日志、大文件不整段注入，用 `retrieve` 按需取；
- `sizes.raw_chars` 的口径写在 `sizes.basis.definition` 里：全部已摄入源文件字符 +
  全部 claims 的规范化 JSON；不含未索引的仓库全文。

## 7. 冲突检测

| code | 含义 | 级别 |
|---|---|---|
| CONTRADICTION | 同一版本、同主题、不同值 | high |
| STALE_VERSION | 旧版本结论与新版本不一致 | medium |
| ARTIFACT_HASH_MISMATCH | 声明哈希 ≠ 实际哈希 | high |
| ARTIFACT_MISSING | 声明产物不存在 | medium |
| PATH_MISSING | 引用路径失效 | medium |
| EVIDENCE_OUT_OF_RANGE | 行号超出文件 | low |

每条冲突都带 `claims[]` 与 `evidence[]`，可直接跳原文。

## 8. 安全

- 来源白名单 + 深度限制；不扫描用户主目录，不读其它客户端聊天记录；
- 凭据类文件只记 path/size/hash，内容不解析；渲染前再做一次脱敏；
- `retrieval` 拒绝项目外路径、凭据文件和超大文件；
- 面板只读，没有审批/预算/授权入口；
- 可选 AI 摘要默认关闭，且必须由宿主显式传入 callable，本包不持有凭据。

## 9. 限制

- 摘要基于结构与首段，不做语义推理；跨文件推断仍由读者完成。
- 行号定位是“首次出现 + 邻近范围”，不是解析器级精确位置。
- 只支持 UTF-8 文本；二进制只记录大小与哈希。
- 没有并发合并：store 写入原子但不做多进程增量合并。
- 没有真实 tokenizer，因此只有字符与粗估区间，没有 Token 级成本结论。
