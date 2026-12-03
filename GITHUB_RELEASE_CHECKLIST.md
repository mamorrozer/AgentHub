# GitHub Release checklist — v0.2.0-preview

本任务不 push GitHub。以下是 owner 在确认权属后可执行的最小步骤；Codex 不需要重新审查整个工程。

## 资产

- `AgentHub_v0.2.0-preview.zip`
- `AgentHub_v0.2.0-preview.zip.sha256`
- `MANIFEST.json`（可从 ZIP 根目录取，或单独作为资产上传）
- `SHA256SUMS`（可从 ZIP 根目录取）
- `REPORT_v0.2.0-preview.md`
- `RELEASE_NOTES_v0.2.0-preview.md`

## 发布前检查

1. 确认 `LICENSE` / 权属结论；当前仓库未选择许可证，公开发布前不得默认按开源许可分发。
2. 用 `SHA256SUMS` 校验 ZIP 解压内容；用 `.zip.sha256` 校验 ZIP 文件本身。
3. 确认 ZIP 中不含 `.venv`、`data`、`projects`、`workers`、`.agenthub_personal`、SQLite、预算覆盖、审计日志、索引或证据目录。
4. 确认 `config/worker_policy.json` 的在线客户端默认禁用，`config/quota_policy.json` 的在线预算为 0，`tools/local_bridge/config/projects.json` 的 `projects` 为空。
5. 确认 `THIRD_PARTY_NOTICES.md` 与 `licenses/playwright-core-LICENSE` / `NOTICE` 存在。
6. 用 `install.cmd`、`install-browser.cmd`、`start.cmd` 在干净目录复跑一次；不要在有运行数据的目录直接打 Release。

## Tag / Release

- Tag：`v0.2.0-preview`
- Release title：`AgentHub v0.2.0-preview`
- Prerelease：`true`
- 正文：粘贴 `RELEASE_NOTES_v0.2.0-preview.md`
- 不覆盖 `v0.1.0-preview` tag 或资产。

## 明确不做

- 不 push 本任务产生的提交。
- 不使用 Gemini，不新增真实在线模型请求。
- 不创建或启动真实 Windows VM。
- 不把合成 L02/L03 证据写成真实 VM / 生产 Browser 验收。
