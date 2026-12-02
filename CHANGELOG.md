# Changelog

本文件记录 AgentHub 对外版本。格式参考 Keep a Changelog；版本号遵循 SemVer 的预览语义。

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
