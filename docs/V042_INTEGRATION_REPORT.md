# AgentHub 0.4.2 集成报告（C3 + 六模块 + R2 + 两项修复）

> 路径约定：`<repo-root>` = 本工程根；`<lab-root>` = 同级 `AgentHub\lab`（只读取证区）；`<release-dir>` = 发布目录。

## 1. 结论

| 维度 | 裁决 |
|---|---|
| 工程完整性 | PASS —— 1417 文件基线 + 6 模块 + 2 项修复，全部按文件级叠加并逐项核对哈希 |
| 本地可运行 | PASS —— 安装 / 向导 / 登记 / 导入 / 刷新 / 迁移 / 备份 / 诊断 / 状态 全链路实测 |
| 安全收口 | PASS（有残留）—— 纪元旁路 10 类负例全拒绝；人工 TTY 审批 NOT_RUN |
| 发布打包 | PASS（不可公开）—— `--mode package --strict` 0 阻塞；`LICENSE UNRESOLVED` |
| 全量回归 | 362 项，剩余失败全部为环境依赖（未安装 codex CLI），已在未改动的 C3 基线复现 |

## 2. 模块集成矩阵

| 模块 | 来源准备包 | 落地文件 | 冲突 | 验证 |
|---|---|---|---|---|
| AE03 协作 UI | `<lab-root>\v042_preparation\AE03_COLLAB_UI` | 37 文件 | 无 | MANIFEST 37/37 sha256；17/17 用例 |
| AE05 客户端接入 | `…\AE05_CLIENT_INTEGRATION` | 5 文件 | 无（C3 增量与 R2 无重叠） | 双哈希一致；20/20 |
| AE04 执行历史 | `…\AE04_EXECUTION_HISTORY` | 7 目标 | 无 | `git apply` 后 7/7 哈希；23/23 |
| AF04 安装向导 | `…\AF04_ONBOARDING` | 23 文件 | 无 | `apply.py --verify` ok；声明回读 |
| AF05 迁移 + R2 | `…\AF05_DATA_MIGRATION`、`…\AF05_R2_MIGRATION_CLOSURE` | `src/n02/*`、`tools/af05_migration` | 与 C3 `personal/authorization.py` 有同名文件，按 R2 版本替换后由 C3 语义复核 | 21/21、10/10、10/10 |
| AG02 统一查询 + R2 | `…\AG02_UNIFIED_QUERY`、`…\AG02_R2_QUERY_CLOSURE` | `agenthub_task_center/unified_query.py` 等 | **口径冲突**（见 §3） | 45/45、26/26、控制器 6/6 |

## 3. 一处语义冲突及裁决

**冲突**：C3 认为"任务账本是唯一登记权威，结果文档额外声明的文件只是 supplementary"；AG02-R2 认为"文档里声明的都算 registered"。同一夹具下报告 3 条、查询 4 条。

**裁决**：采用 C3 口径（更严格，且与 AH05 复审一致）。实现上保留三组数字并显式区分：

- `registered`：账本登记数（权威）
- `verified` / `missing` / `mismatch`：对登记项的存在性与哈希校验
- `supplementary`：文档声明但不在账本的文件，`reason=NOT_IN_N02_LEDGER`

不变量改为"查询数 == 报告数"，并在测试里显式断言，避免再次漂移。

## 4. 修复清单（本轮新增，非搬运）

| # | 缺陷 | 影响 | 修复 | 证据 |
|---|---|---|---|---|
| 1 | 纪元校验可被"不传 token"绕过 | 受管数据根上的强制授权失效 | `TaskStore.begin_execution` 改为"非 UNMANAGED 即强制校验"，并在 commit 前二次比对 | 10 类负例全拒绝 |
| 2 | 迁移后数据根被判为异版本并拒绝 | 升级完成即不可用 | 迁移写真实 version/build + 版本按核心号比较 | 迁移后 `doctor` PASS |
| 3 | 审批可用单一环境变量绕过 TTY | 生产根可无人在场批准 | `_console_kind()` 三重条件 | 5/5（含"flag 单独在生产根仍拒绝"） |
| 4 | 向导不写能力声明文件 | 合并完成仍显示 NOT_MERGED | `declarations.py` | wizard 输出 `migration=DECLARED` |
| 5 | `--data-dir` 未联带 N02 配置 | 四视图永不闭合 | `agenthub_projects/cli.py` | 一致性 `ok=True` |
| 6 | `client_integration/vendor/task27_src` 缺失 | `broker_bridge` 导入失败（3 个用例） | 从 `agenthub_v14_task43_candidate_20261201` 原样引入 27 文件并脱敏 | `tests.test_v141_integration` 10/10 |
| 7 | 2 处测试夹具未登记项目 / 硬编码过期日期 | 假失败 | 夹具改为走 `register_project`、日期改为相对当前时间 | `test_v14_core` 27/27、`test_p03_usability` 20/20 |
| 8 | 打包排除规则不含 `.venv.previous*`/`.af04_state` | 安装后无法打包 | `release_guard` 与 `build_release` 扩排除 | 打包 0 阻塞 |

## 5. 真实 / 合成 / 未运行 三态声明

| 能力 | 状态 | 说明 |
|---|---|---|
| 安装（离线 wheels） | REAL | 在 CPython 3.12.10 上实跑，依赖步 5.5s |
| 向导 / 项目登记 / 导入 / 刷新 | REAL | 真实文件系统与 SQLite |
| 数据迁移 / 快照 / 回滚 | REAL | 真实字节比对 |
| doctor / status / diagnose | REAL | 真实环境检查 |
| MCP 客户端连通性 | SYNTHETIC | 使用合成 MCP server 走真实 stdio 握手 |
| 多客户端协作编排 | PARTIAL | 合成策略 + 合成客户端；真实供应商未调用 |
| codex 客户端执行 | NOT_RUN | 本机未安装 codex CLI，且本阶段指定 DeepSeek |
| 真实 L3/L4、在线 Worker、在线发送 | NOT_RUN | 受约束禁止 |
| K06/K07 Node 桥真实会话 | PARTIAL | 配置与静态校验完成，未做浏览器真实会话 |

## 6. 发布包

- 目录：`<release-dir>\AgentHub_v0.4.2-preview-candidate`
- 版本：`0.4.2-preview-candidate`，build `v042-20261206-FINAL-AF01R3`，channel `preview`
- 校验：包内 `SHA256SUMS` 全量自校验通过；`MANIFEST.json` 文件数一致
- 许可：`LICENSE UNRESOLVED` → 允许内部交付与审查，**不得公开发布**
