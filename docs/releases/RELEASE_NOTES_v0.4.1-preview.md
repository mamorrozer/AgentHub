# AgentHub v0.4.1-preview 发行说明（技术候选）

本版是 v0.4.0-preview 之后的技术候选，基线为 `AgentHub_v0.4.0-preview.zip`（SHA256 `2280163d…ab19`，commit `b6afd57c`）。
身份：version `0.4.1-preview` / channel `preview` / build_id `v041-20261204-PREVIEW-C1`。

## 修复

- **启动链与数据根**（AD01）：`scripts/data_root_env.cmd` 改用临时文件捕获，不再被 `for /f` 的引号吞掉命令；`agenthub-admin.cmd` 从已解析数据根派生 N02 / 工程根 / L05 / selector；`scripts/agenthub_admin.py` 拒绝时输出单行 JSON 并 exit 9。
- **源码摘要**（AD01）：摘要精确排除 `config/data_root.json`，并覆盖 `.venv.*` 隔离目录；向导前后摘要一致，篡改仍能检出。
- **启动引导与选择器**（AD01）：`start.cmd` 调 `scripts/v040_bootstrap.py --data-root`；`start.cmd` / `agenthub.cmd` / `runtime_doctor.cmd` / `scripts/v030_bootstrap.py` 的 selector 统一指向 `<data>\runtime` 目录，不再生成同名嵌套目录。
- **停止链**（AD01）：`scripts/l05_ctl.py` 把端口写入 `port.txt`，仅在本程序根 `l05_server.py` 且端口匹配、PID 与创建时间/实例令牌匹配时才终止；外来监听退出 6，端口未释放退出 7；`stop.cmd` 只在用户显式固定端口时才传 `--port`。
- **Registry 并发**（AD02）：读者参与跨进程字节锁；写者唯一临时名 + fsync + 有界重试；per-state-root 锁与死锁顺序约定；并发首次注册收敛到同一 id；可重试冲突返回 `E_REGISTRY_BUSY` / `E_IDENTITY_BUSY`（retryable），不再出现 `E_INIT_FAILED`。
- **报告与禁用状态**（AD03）：产物数区分登记/存在/校验/缺失/哈希不一致，Markdown、索引、CLI、Panel 共用同一判定；报告版本取自 `VERSION.json`，baseline 单列；在线步骤在未验证客户端时置 `BLOCKED` 且 attempt 保持 0。

## 发行卫生

- `release_guard` / `portability_scan` / `build_release` 收紧：机器路径 0 blocking，CI 不再对 `docs/` 走路径豁免。
- 排除 `testing_studio/tools/snap1_probe.exe`、`personal/controller/cli.py.l04.bak`、`engine/contrib/workbuddy-openapi/`；`run_c_probe()` 改为从 `targets/c_probe/probe.c` 现场编译。
- `LICENSE_OPTIONS.md`、运行态 `panel/n03_panel_config.json` 不再随包；新增 `panel/n03_panel_config.template.json`。
- 保留原样：`tools/browser/node_modules`（playwright-core 1.64.0）、`wheels/`、`licenses/`。

## 未包含 / 未解决

- **许可证**：目标 Apache-2.0，但版权署名与 `upstream/`、`engine/` 权属未确认，本包不含 `LICENSE` / `NOTICE`，不声明任何权属。`LICENSE_STATUS=LICENSE_BLOCKED`、`RELEASE_ELIGIBILITY=NOT_ELIGIBLE`。
- **未修**：导入后自动投影 N02（`agenthub_projects/api.py`）、MCP `get_status` 的 schema 未标 required。两项无任务认领，保持已知未闭合。
- **未验证**：WorkBuddy 项目级 MCP 格式；真实第三方客户端消费（仅配置就绪 + 握手成功）。
- **安装前置**：`install.cmd` 需要官方 CPython 3.12（包内 cffi wheel 为 cp312）。

## 发布

不发布。本候选仅供本地测试；不覆盖 v0.4.0-preview 的 Tag、附件与资产。
