# J05 最终验收报告

> GitHub 私有候选说明：本报告记录清理前的 J05 发行包证据。当前候选移除本机客户端认证快照及真实运行编号，改用未验证的默认状态，并将工作流改为手动触发；这些修改未完成完整业务复测。F05 仍为 BLOCKED。

日期：2026-12-02（Asia/Hong_Kong）  
发行候选：`AgentHub_v0.1.0-preview.zip`  
源码基线：H09 `final_worktree` 冻结副本；SHA-256 聚合 `190a9cbbb798d8a061a4b85e8b8a74538f94ed204cec545e35651a2a4e0f7bef`（775 文件）。J05 唯一权威工作树为 `J05_integration/tree`；没有将 J03/J04 ZIP 直接当作源码基线。

## 状态

| 状态 | 结果 | 依据 |
|---|---|---|
| `PERSONAL_PREVIEW_READY` | **个人预览可用** | 按调整后的最小个人预览标准，复用原 592 文件 ZIP 的独立安装与 Local 主流程证据；候选包更新了文档与中性默认项目配置。F05 仍为 BLOCKED。 |
| `AI_LEADER_READY` | **就绪（既有真实证据 + 最终包本地回归）** | J01 已有 Claude Code + DeepSeek V4 Pro 真实 MCP Leader 证据：18/18 工具、4/4 Local 步骤、6 项 unittest、7/7 产物哈希；本轮不重复高档模型调用。最终 ZIP 重新验证 MCP 18 工具，并完成 stdio Local 业务 dispatch。 |
| `ONLINE_WORKER_READY` | **实验性且默认关闭** | `allow_codex_worker=false`、在线预算为 0；本轮在线模型请求 0。在线 Worker 未做最新版真实验收。 |
| `PUBLIC_RELEASE_READY` | **未就绪：权属/许可证未确认** | 未选许可证，未 push，未创建 Release。该 ZIP 是本地个人 Preview 候选，不能据此公开再分发。 |

## 既有验证证据

以下运行证据针对本轮修改前的 592 文件 ZIP；本轮更新了文档与中性默认项目配置，没有重新运行大规模测试。

| 测试 | 结果 |
|---|---|
| 完整核心 unittest | **209 passed**，Python 3.12.10，离线 |
| Token-Saver | **79 passed** |
| Antigravity adapter | **19 passed** |
| H01 授权回归 | **31 passed** |
| F05 | **BLOCKED**；最终树复核结果：`tree_unchanged=true`；历史 F05 基线匹配为 false（源码树已超出旧基线），14 类 BLOCKED，17 历史项 NOT_VERIFIED，真实模型请求 0。3 个假环境自检为 MOCK_PASS；控制故障用例按设计 exit 7 并报告 FAIL，不代表产品测试失败，也不将其伪报 PASS。完整结果见集成 evidence 下 `f05-final-5/RESULTS.json`。 |
| 最终发行树隐私扫描 | **0 findings**；排除 `client_integration/vendor/task27_src` |
| ZIP 解压完整性 | **592/592 文件逐项 SHA-256 一致** |
| 独立安装 | 中文+空格目录，全新解压后使用官方 CPython 3.12.10 建立独立 `.venv`；`install.cmd`、`wizard.cmd --client local --mode offline`、`doctor.cmd` PASS。未 pip 联网；可选 `cryptography`/`engine_cli` 缺失被标记，不影响 doctor/Local。 |
| Panel / Local | 从发行包 `start.cmd` 启动；真实 Edge UI 9 项主流程检查通过：发行标题、导航、DAG 默认折叠、首次合成样例、UI 新建项目、Local 任务配置/执行、产物列表/预览、390px 窄屏无横向溢出。 |
| MCP stdio | 最终包 `initialize`、`tools/list` **18 工具**、真实 `agenthub_project_init`、`agenthub_create_task`、`agenthub_dispatch_batch`。Controller 兼容版本 `1.4.2`、协议 `2025-06-18`；`dispatch_batch.ok=true`，1/1 Local step COMPLETED，1 个产物 verified，`model_requests=0`，无 `TASK45_EXTENSION_ERROR`。 |
| 停止/重启 | `stop.cmd` 停止服务后端口关闭；`start.cmd` 重启后 HTTP 200、6 个项目状态可读；再次 stop 成功。 |

## MCP 与发行版本映射

ZIP/产品展示版本为 `0.1.0-preview`；Controller `serverInfo.version` 保持客户端兼容的实现版本 `1.4.2`，MCP 协议协商为 `2025-06-18`。发行清单同时记录二者，避免把产品预览标签作为不兼容的 MCP SemVer 版本。

## 已验证授权/安全边界

- `personal.authorization` 是唯一权威实现；`personal.authority` 仅兼容转发；H01 缺失/异常时 fail-closed。
- 默认在线 Worker 关闭、在线预算 0、项目 allowlist 为空；在线执行必须实际项目授权、明确 origin、模型、有效审批和运行时检查。
- Local 离线任务可运行。Local 不被伪装为通用代码生成器；最终包六步 H05 代码生成脚本在 `role=implement` 场景被权限门拒绝（`CAPABILITY_MISSING: local cannot satisfy code`）。本轮另外通过最终包实际执行合法 Local `requirements` 业务任务，未削弱授权策略。
- Local、通用 Worker、Antigravity 的 staging/校验/冲突/回滚/quarantine 故障回归随 209 项核心测试通过；本轮没有启动真实在线 Worker。
- Token-Saver 保留实验性；`forbid_codex` 与 worker 开关语义分开，默认拒绝，合法项目显式授权才进入 H01。

## 已知阻断与未验证范围

1. F05 的 14 个完整类别仍 BLOCKED，包含安装/卸载全矩阵、并发/取消/预算账本等门禁；按调整后的个人预览标准，它不再是该候选的共同阻断项；相关能力仍未验证。
2. J05 的 Edge 检查是针对当前首发主流程的 9 项测试；J04 广泛浏览器套件历史报告 41/41，不能替代最终 ZIP 全量复验。其 J05 原脚本对空项目空态的断言与首次启动自动生成合成项目不一致，Local 代码生成规划的 apply 也被当前 capability policy 阻断；报告未把该脚本升格为全套 PASS。
3. 在线 Codex/Antigravity Worker 未做最新版真实端到端验收，保持禁用。
4. LICENSE/第三方权属未确认；不得公开 push 或创建 Release。
