# AgentHub v0.4.2-preview 最终产品收口交接文档

## 1. 交付概述

本工程（`<repo-root>`）已完成从局部集成原型到可安装、可运行、可维护个人 AI 工程协作平台的最终产品收口：

- **基线冻结标签**：`v0.4.2-pre-closure-freeze`（`0cd37cc`）
- **当前构建**：`0.4.2-preview` / `v042-20261207-DIGEST-FIX`（AD02 定向修复）
- **候选发行包**：`<release-dir>\AgentHub_v0.4.2-preview-candidate.zip`

## 2. 安装与日常使用（Windows 10/11 + Python 3.12）

1. 解压候选包到任意可写目录（程序目录运行期只读）。
2. 初始化环境：`install.cmd`（离线使用包内 `wheels/` 创建 `.venv`）。
3. 绑定外部数据根：`wizard.cmd --client local --mode offline --data-root <外部数据目录> --yes --force`。
4. 环境体检：`doctor.cmd --json`（确认 `"environment": "PASS"`）。
5. 启动控制台：`start.cmd`（或 `start.cmd --port 8781 --no-browser`），浏览器访问统一控制台主页及 `/projects`、`/task_center.html`、`/testing.html`、`/devops.html`、`/integration.html`。
6. 停止服务：`stop.cmd`。

详见：[INSTALL_AND_USAGE_zh.md](docs/INSTALL_AND_USAGE_zh.md)、[INSTALL_AND_USAGE_en.md](docs/INSTALL_AND_USAGE_en.md)、[TUTORIAL.md](docs/TUTORIAL.md)、[KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)。

## 3. 核心收口成果

- **首启与一致性**：首次启动自动通过 S03 注册 `v030-demo`，四视图一致性检查 `ok=true`。
- **程序根只读**：S05、S06、S07、S09 与 L05 探针全部指向外部数据根，实测全流程 1530 个程序文件 0 变更。
- **安全投影与回写**：`_n02_views` 排除 `.env`/`.git`/`node_modules`/symlink 并使用 `.view_manifest.json` 增量缓存；S03 授权贯穿 S02/S06/N02/回写；`agenthub_integration/writeback.py` 提供计划、冲突检测、备份与回滚。
- **测试隔离与门禁**：`run_tests.cmd` 强制隔离在 `%TEMP%` 临时数据根与 `%TEMP%\agenthub_test_logs`，全套件退出码 `0`。

## 4. 验收与缺陷闭环

- 独立验收报告：[FINAL_ACCEPTANCE_REPORT_v0.4.2.md](docs/FINAL_ACCEPTANCE_REPORT_v0.4.2.md)
- 缺陷闭环矩阵：[DEFECT_CLOSURE_MATRIX.md](docs/DEFECT_CLOSURE_MATRIX.md)
- 测试与 E2E 证据：[TEST_EVIDENCE.md](docs/TEST_EVIDENCE.md)
- 发布说明：[RELEASE_NOTES_v0.4.2-preview.md](RELEASE_NOTES_v0.4.2-preview.md)

## 5. 待业主决策事项

- **正式许可证**：`LICENSE` / `NOTICE` 仍保持 `UNRESOLVED_PENDING_OWNER_DECISION`；确认正式开源协议并补齐后方可使用 `--edition official` 公开发布。
