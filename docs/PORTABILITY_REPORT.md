# P03 路径可移植性与“朋友电脑”验证报告

生成时间：2026-12-01（本机）。扫描对象：`<repo>`（V1.4.1 产品候选树，未打包 .venv / tools / projects 私有数据）。

## 结论

- 运行时（`.py/.js/.html/.cmd/.ps1`）已 **0 处** 硬编码开发机路径；剩下的 301 处命中全部在历史文档、演示夹具和上游说明里，属于“文档/证据”级，公开 staging 时会按白名单剔除或改写。
- 在 **两个不同目录**（`<dev-root>\product\portable test 中文\AgentHub`、`C:\Users\Public\AgentHub v141`）完成 安装→doctor→离线 demo→start→HTTP→stop，均通过。
- 干净机器/干净 Windows 账号未实测（本机同一用户），故不宣称“完全便携”；只声明：不依赖 `<dev-root>` 开发树、不依赖开发者 `.venv`、不依赖 lab 目录。

## 扫描器

`scripts/portability_scan.py`（标准库、无网络）：

```
python scripts/portability_scan.py --json portability.json
```

- 检查项：`ABS_PATH`（盘符绝对路径）、`USER_PATH`（`C:\Users\<name>`）、`DEV_ROOT`（`<dev-root>` / `D:\CST` / 私有 lab 名）、`PYVENV`（pyvenv.cfg 里的构建机 home）、`BINARY_DIR`（不应发布的二进制目录）。
- 结果分 `runtime` / `docs` 两类作用域；只有 runtime 命中会让退出码为 1，文档命中仅记录在 JSON 里。
- 支持显式豁免标记 `# portability:ignore <原因>`，误报（正则转义 `\d\d`）自动忽略。
- 单元测试：`tests/test_portability.py`（4 例：运行时命中必须 fail、文档命中不 fail、豁免标记、正则误报）。

本次结果：`files=631`，`findings=301`，`runtime=0`，`docs=301`。

## 本轮修掉的真实硬编码

| 位置 | 原值 | 处理 |
| --- | --- | --- |
| `personal/routing.py` | `_DEFAULT_AGY = <dev-root>\tools\agy\bin\agy.exe` | 改为空，按 `ANTIGRAVITY_CLI_PATH` → 自带 `tools/agy` → PATH 顺序解析 |
| `personal/v14/__init__.py` | 上游默认回落 `<dev-root>_parallel` | 默认改为发行包自带的 `upstream/`，缺失时显式 `UPSTREAM_PENDING` |
| `antigravity/src/.../discovery.py` | 默认搜索 `<dev-root>/tools/agy/bin/agy.exe` | 删除开发机默认路径，仅 env / 自带 / PATH |
| `upstream/adaptive_execution/adaptive/paths.py` | 默认 release `<dev-root>\release\AgentHub_V1.3_Personal` | 默认改为本安装根目录 |
| `upstream/planner/agenthub_planner/baseline.py` | 默认主线 `<dev-root>\lab\agenthub_v1_personal` | 默认改为本安装根目录 |
| `personal/core.py`（doctor） | `cryptography`/`engine_cli`/agy/豆包 一律 FAIL/BLOCKED | 改为可选项（WARN/BLOCKED + `optional`），并新增 `panel_modules` 必检项；`personal_ready` 只由必备项决定 |
| `personal/panel/index.html` | 占位符 `D:\资料\需求.md`、`D:\work\my-project` | 改为 `C:\Users\Public\...` 示例 + “项目内相对路径”说明 |
| `personal/clients/CAPABILITY_MATRIX.md` | 证据路径写死 lab 绝对路径 | 改为相对路径 |
| `client_integration/vendor/task27_src/integration/rc1_adapter.py` | 写死 `<dev-root>\lab\ah_next_29_integrated_rc1` | 全仓无引用，删除 |
| `antigravity/tests_legacy_task33/` | 旧测试脚本写死开发机 venv | 删除（历史目录，不属于产品） |
| `engine/make_hashes.py` | 写死 `<dev-root>/handoff/...zip` | 全仓无引用，删除 |
| `scripts/build_release_v1*.py`、`demo_v13.py`、`v13_*_setup.py`、`task45_real_benchmark.py`、`verify_*.py` | 开发机 agy / doubao 路径 | 移出产品候选（仅开发用） |

## 安装脚本的便携化改造

- `install.cmd`：离线模式默认不联网（`--with-deps` 才装 `requirements.lock`）；显示 Python 版本并在 <3.10 时非零退出；等待 venv 写入完成；调用 `scripts/install_support.py sanitize-venv` 清理 `pyvenv.cfg` 的构建机路径；对中文/空格路径的尾随反斜杠参数问题做了修正（`%ROOT:~0,-1%`）。
- `scripts/panel_ctl.py`：端口来源 `--port` > `AGENTHUB_PANEL_PORT` > `config.json panel.port` > 8765；进程身份校验改为“必须是本安装目录的 `personal/cli.py panel`”，不再把别的 AgentHub 副本当成自己；`stop` 仍然只在 PID+创建时间+自身路径三者匹配时才结束进程。
- `doctor.cmd`：横幅走 stderr，stdout 保持可解析 JSON。
- `scripts/demo_v14.py`：面板启动失败（端口被其他安装占用）时只告警，离线演示继续；URL 使用实际端口。
- `antigravity/tests/test_adapter_lifecycle.py`：无 `cryptography` 时显式 `skipTest`（离线安装不带该依赖），不伪造通过。

## 实测记录

### 目录 A：`<dev-root>\product\portable test 中文\AgentHub`（中文 + 空格 + 无 pip 依赖）

```
cmd /c install.cmd        → [1/4] Python 3.13.18 → [2/4] 新建 .venv → pyvenv.cfg sanitized → 离线模式跳过 pip → exit 0
cmd /c doctor.cmd         → exit 0, personal_ready=true；optional_blocked=cryptography,engine_cli,antigravity_native_cli
cmd /c run_demo.cmd       → 8 段输出（模式表/草稿/改计划/首页七要素/记忆/上游 UPSTREAM_AVAILABLE/项目概览）→ exit 0
cmd /c start.cmd          → [OK] Panel started PID=… URL http://127.0.0.1:8781
GET /api/v14/modes        → 200
GET /api/v14/home?project=projects/V14词频统计 → 200
GET /                     → 200
cmd /c stop.cmd           → 端口 8781 释放（Test-NetConnection=False）；再 start → 200 → stop 正常
端口冲突：占用 8783 后 start.cmd → exit 3，拒绝启动且未结束占用进程
cmd /c run_tests.cmd      → tests 62 OK(skip 1)、antigravity 19 OK(skip 5) → exit 0
```

### 目录 B：`C:\Users\Public\AgentHub v141`（另一个盘符 + 空格）

```
cmd /c install.cmd        → exit 0
cmd /c doctor.cmd > json  → exit 0, personal_ready=true（optional_blocked=cryptography,engine_cli,antigravity_native_cli）
python scripts/demo_v14.py --no-browser → 完整 8 段，exit 0
```

理由：`C:\Users\Public` 不含开发者用户名，验证“路径不依赖 `<user-profile>`”。

## 剩余问题（诚实列出）

1. 干净 Windows 账号 / 干净虚拟机未实测；本机始终是同一登录用户，`C:\Users\Public` 只是路径不同。
2. `pyvenv.cfg` 会记录**本机**基础解释器路径（这是 venv 机制本身），不是构建机路径；分发时随包不该带 `.venv`，由 `install.cmd` 现建。
3. 历史文档（`antigravity/docs`、`engine/docs`、`upstream/*/README`、`demo/` 夹具）仍有 301 处旧路径引用，仅作历史证据；公开 staging 按 P04 白名单剔除或改写，不影响运行。
4. `agy`（Antigravity CLI）不随包分发：需要用户按官方方式安装并登录，或设置 `AGENTHUB_AGY_EXE` / 自带 `tools/agy`；未安装时 doctor 显示 `antigravity_native_cli=BLOCKED(optional)`，本地/Local 流程不受影响。
