# Changelog

本文件记录 AgentHub 对外版本。格式参考 Keep a Changelog；版本号遵循 SemVer 的预览语义。

## [0.4.0-preview] - 2026-12-03

V02 最终产品集成：把 T01 的 S02–S09 与 T02 的统一界面接到真实后端契约 `agenthub.v040.model/1`，并合入 U07 的 GitHub Issue #1 修复。

### Added

- `agenthub_integration/model.py`：真实契约构建器，统一输出 `source/truth/generated_at/current_project/projects/home/tasks/ai/workspace/testing/dev/settings/services/sections`。
- `agenthub_project_identity`：统一项目身份包（init/resolve/status/list），MCP、Panel、CLI 共用同一 project_id。
- T02 统一界面 `ui/index.html|app.js|core.js|views.js|styles.css|assets/*`：8 个一级导航与 34 个子视图。

### Changed

- `/api/v040/model` 由真实数据根、S03 项目目录、N02 任务账本、S07 运行结果、S09 快照和运行时探针构建；开发 Harness 与 `ui/data/synthetic-model.json` 不作为正式后端，也不随包发行。
- `start.cmd` / `agenthub-admin.cmd` 对 `AGENTHUB_DATA_DIR` fail-closed；首启自动生成 `taskcenter/config/task_center.json`。
- `l05_ctl` 健康检查改为识别 T02 新首页的 `AgentHub` 标记，不再因旧 `L05` 字样缺失而误报启动失败。
- S07 `run_unittest` 在发行包未携带 `tests/` 时记 `SKIPPED`，不再把“无自测目录”误判为任务失败。

### Fixed

- `/api/taskcenter/overview` 500：`project_bridge` 把 projects map 写成 str、配置加载未归一化；现写 Path 并强制 `Path(root)`。
- `/api/l05/testing/*` 双层 envelope，前端读不到真实字段。
- 设置页硬编码“T01 未接入/未挂载”，改为读取 `settings.integration` 真实状态。
- 项目授权 scope 由字符串改为数组，项目页不再显示空白。
- 开发协作页 `[object Object]`、`undefined` 渲染，以及 `conflict_errors` 缺失导致的 `READ_FAILED`。


## [0.3.0-dev] - 2026-12-03

开发版收口包：在 0.2.0-preview 之上合并 P02（客户端真实入口发现 + Controller-only 验收）与 P03（使用层：启动器、使用首页、界面增量），并统一程序版本、运行身份、模块加载路径与外部数据目录。

### Added

- **P03 使用层 `agenthub_ux`**：`/start.html` 使用首页（四步引导：选工作流 → 写目标 → 生成计划 → 本地试跑）、启动/停止/重启/打开、体检清单、项目创建与导入、交付报告；控制台新增「使用首页」入口与 `/api/l05/ux/*` 只读接口。
- `scripts/gen_project_mcp.py` 与 `config_templates/project.mcp.v0.3.0.json`：只写项目级 `.mcp.json` 的 v0.3.0 MCP 模板（带外部数据根，不碰全局配置）。
- `docs/DEPLOY_GUIDE_v0.3.0.md`、`RESULT.json`：本轮部署实测与交付清单。

### Changed

- 产品版本统一为 `0.3.0-dev`：`VERSION.json`、L05 控制台、Panel、使用层一致；Controller 的 `serverInfo.version` 仍是 MCP 协议兼容标签 `1.4.2`（leader 契约要求 `[1.4.2, 2.0.0)`），产品版本经 `initialize` 的 `productVersion` 暴露。
- `agenthub_runtime.profile` 修正 L05 入口为 `app/server/l05_server.py`，并把 `agenthub_ux` 登记为受管组件。
- GitHub UI 优化（commit `6ed13bf`）的 `ui/styles.css` 视觉刷新块与前端口视图参数只移植必要部分，不覆盖 N 系列页面。
- 随包捆绑 `playwright-core` 1.64.0 到 `tools/browser/node_modules`，`install-browser.cmd` 可离线使用。
- 随包捆绑 `wheels\`（`cryptography` 50.0.2 / `cffi` 2.1.1 / `pycparser` 3.12，cp312-win_amd64）：`install.cmd` 默认 `pip install --no-index --find-links wheels`，干净机器无需联网即可装齐引擎依赖。

### Fixed

- **P02 豆包发现缺口**：PATH shim 指向缺失包时，从 `%LOCALAPPDATA%\doubao_cli\app\current\doubao.exe` 解析真实入口，报告 `installed=true` / `APP_ENTRY_RESOLVED`，不再误判 `NOT_INSTALLED`。
- **P02 验收路由旁路**：N03 `acceptance.execute` 不再 `subprocess.run` 直连客户端；计划必须声明 `execution_route=CONTROLLER_L01`，否则 fail-closed（`ROUTE_BYPASS_FORBIDDEN` / `CONTROLLER_ROUTE_REQUIRED`，0 次模型请求）。
- `agenthub_n03.mcp.default_agenthub_root()` 去掉 `<AGENTHUB_LAB>\v020_integration\tree` 硬编码回退，改为包自身所在的程序根，安装后不会指向实验源码目录。
- **安装副本 Local 任务链失败**：旧包默认跳过 `pip install`，缺 `cryptography` 时 `engine/agenthub.py` 在导入阶段即 `ModuleNotFoundError`，N02 任务以 `UNCERTAIN`/`artifacts=[]` 结束；改为随包 wheels 离线安装后，安装副本 35/35 PASS。
- N04.1 共享状态锁统一走 `personal.core`（`STATE_SERIALIZATION = core/1`），`n041_bridge.runtime_patch` 只作未打补丁树的兜底。

## [0.2.0-preview] - 2026-12-03

第二版个人预览候选（尚未公开发布）。以 GitHub `v0.1.0-preview`（commit `bba2163`）为基线，把 L01–L05 整合到统一 Controller、授权与配额账本；不覆盖首发包，不 push GitHub。

### Added

- L01 统一 Worker 注册、授权、配额、执行、会话与产物；L04 多 AI 协作、成本路由、跨进程幂等和失败恢复。
- L02 Workspace / Computer Use 与 L03 Browser / LocalBridge MCP 随包捆绑；L05 八页统一控制台。
- 独立人工审批通道：Panel HTTP grant/approve/reject 固定 `410`，审批只走 `agenthub-admin.cmd` 的真实控制台；并发审批原子幂等。
- `install-browser.cmd`：使用随包 `playwright-core` 1.64.0 一键安装 Chromium，不修改全局 npm 配置。
- `scripts/build_release.py`：构建干净 staging，排除运行态、数据库、预算覆盖、审计、索引、证据，生成 `MANIFEST.json` 和 `SHA256SUMS`。
- M03 四个集成修复进入最终候选：K01 嵌套产物父目录、L01 project-relative inputs 解析、Codex `codex-deep` 别名、K03 `permission_mode/output_format` 注入。

### Changed

- 产品版本从 `v0.2.0-dev` 改为 `v0.2.0-preview`；中英文 README、CHANGELOG、START_HERE、Known Limitations 同步。
- 八页控制台移除无效的 Panel 预算“拒绝”按钮；待审批行只提供“查看 CLI 命令”；服务 `ready_manual` / `ready_mcp` 明确标为“已捆绑·待手动 / 已捆绑·实验性”。
- 默认在线 Worker 关闭、在线预算为 0、文件读取授权为空；首次启动只登记合成示例。

### Fixed

- L03 gateway 配置初始化顺序与 `browserHome` 未定义；demo 改为 Local 合法步骤。
- L05 Windows 锁文件并发审批共享冲突；审批请求不再返回可直接使用的审批码。
- L05 撤销同时作用于核心 `worker_policy.json` 和 K07 PolicyStore，恢复不覆盖撤销后新策略。
- L02 `vmrun` 不再硬编码开发机路径，改为环境变量 / PATH / 标准 VMware 安装路径候选。
- `.cmd` 文件统一 CRLF，修复 `install.cmd` 的 label/block 解析错误。

### Known limitations

见 [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)。

## [0.1.0-preview] - 2026-12-02

首个本地个人 Preview 候选（尚未公开发布）。基于内部 V1.4.2 集成树（H09 F05 FINAL4 基线）构建，产品名统一为 AgentHub。

### Added

- **四区首发界面**：首页（输入任务）、客户端（查看/配置 AI）、项目（计划/执行/结果/历史）、设置（授权/预算/高级）。
- 首页三步开始引导；目标支持 `；约束：...` 拆分，带约束目标走完整 DAG。
- **一键改为 Local（首发可用）**：把计划全部步骤切到 Local，并自动去掉需要外部客户端的独立审查步骤。
- 客户端「在线验证」列：只有 Local 标记为已验证，其余明确显示「未在线验证」。
- 客户端配置弹窗：显示安装、认证、预算、项目开关与验证证据。
- 设置页：版本、运行区、授权账本、显式 grant（1–5 次，仅 execute）。
- 高级 DAG / 工具注册 / 运行时诊断默认折叠，收入设置页。
- `APP_VERSION = 0.1.0-preview`；GET `/api/settings` 与 POST `/api/settings`（grant）。
- 产物预览、附件下载、SHA-256 校验；路径越界 403、缺失 404。

### Fixed

- **H06 UI 回归**：最新集成树的 `panel/app.js` 只有 896 行、`server.py` 缺 clients/artifact/tune 端点；已把 H06 验证过的 `app.js`、`server.py`、`workbench.py`、`v14/projects.py` 回植，并保留 `started_at` PID 复用防护。
- **相对/绝对项目路径不一致**：API 返回 data-root 相对路径，而会话层按进程 CWD 解析，导致 tune 报「还没有计划草稿」；面板入口统一归一为绝对路径。
- **暂停后恢复不继续**：resume 只清标志、不重启调度，PENDING 步骤永远不动；现在若无存活进程且有 PENDING/RUNNING 步骤，自动重新启动。
- **计划提示子串误判**：「未应用」也包含「已应用」；测试改用精确 DOM 节点判断。
- `requirements.lock` 中的开发机私有 Python 路径已从源码移除。

### Changed

- 产品从内部个人版叙事改为普通用户叙事：默认只暴露四区，专家功能折叠。
- 客户端状态区分「已安装」「已登录」「在线已验证」，避免把历史登录快照当成在线能力。
- Local 支持确定性任务；代码生成步骤可能被能力检查拒绝。

### Experimental

- **Token-Saver**：可开关，首发不承诺任何实际节省比例，也没有可信对照测量。
- 外部客户端适配（Codex / 豆包 / Antigravity / OpenCode / WorkBuddy）：检测与授权账本在工作树内；首发包排除权属未确认的 `client_integration/vendor/task27_src`，因此不保证外部在线派发可用，本轮也未做真实在线验证。

### Security

- 面板默认只监听 `127.0.0.1`，无账号体系，不是多租户服务。
- Local 执行器以当前用户权限运行，**不是安全沙箱**；只执行可信目标。
- 公共构建使用正白名单，排除运行状态、历史会话、证据、日志与私有路径；自动扫描有覆盖范围限制，具体边界见验收报告。

### Known limitations

见 [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)。

### License

未选择许可证，未附带 `LICENSE`。在权利人确认前按「保留所有权利」处理。第三方来源与分发条件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
