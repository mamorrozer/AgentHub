# AgentHub v0.4.2 首次使用与诊断（AF04）

这份文档只讲三件事：**装之前看到什么**、**出错时看哪一行**、**怎么把问题交给别人而不泄露隐私**。

## 1. 支持的 Python：只有 3.12 是实测的

当前离线包里的 wheel 是 `cp312` / `cp311-abi3` / `py3-none`，v0.4.2 的每次真实安装都在 **CPython 3.12.x** 上完成。

| 解释器 | 状态 | 行为 |
| --- | --- | --- |
| CPython 3.12 | VERIFIED（实测） | 直接安装 |
| CPython 3.13 | UNVERIFIED（未验证） | 默认拒绝，`install.cmd --allow-unverified-python` 可显式覆盖，结果不作兼容承诺 |
| 其它版本 | UNSUPPORTED | 拒绝，并给出安装 python.org 3.12 的步骤 |

`install.cmd --check` 会打印 `Python 3.13 [UNVERIFIED]`，**不会**把它写成"支持"。

## 2. 首次启动向导：先看事实，再写配置

`wizard.cmd` 现在先打印一张卡，再提问：

```
安装位置 : <install-root>\AgentHub                [中文+空格]
Python   : 3.12.10  C:\...\Python312\python.exe [VERIFIED]
支持矩阵 : 3.12 已实测 / 3.13 未验证（本包不宣称）
数据根   : 未选择 → 建议 %LOCALAPPDATA%\AgentHub\data\v0.4.2-preview
端口     : 8765 (default) FREE
```

之后才会校验并写入 `config.json`。数据根必须：绝对路径、不是盘符根、不在程序目录内部。

**换数据根不迁移数据**：向导只生成 `migration_request.json`（schema `agenthub.migration-request/1`，consumer `AF05`），旧数据原地保留。AF05 未声明支持时，必须显式 `--allow-data-root-change` 才允许绑到新的空目录。

## 3. 安装：有超时、有进度、可续装

每一步都有截止时间（venv 300 s、pip ≥600 s），超时后**只终止本次安装器创建的子进程树**（Job Object，失败时退回 `taskkill /PID <pid> /T`）。不会按镜像名杀 `python.exe`，不会碰端口上的其它进程。

失败后：

```
install.cmd --resume     # 已完成步骤不会重跑
doctor.cmd --explain     # 逐项原因 + code + 修复
diagnose.cmd --copy      # 脱敏诊断，直接粘贴
```

检查点：`.af04_state/install_checkpoint.json`；日志：`.af04_state/logs/`。

## 4. 诊断：说原因，不报数量

`doctor.cmd` 与 `status.cmd` 对每个客户端给出实际原因，而不是 `errors: 2`：

```
local        AVAILABLE      本地 CLI 可执行
codex        NOT_INSTALLED  未找到 codex（PATH/安装目录）
antigravity  DISABLED_BY_USER ...
doubao       NOT_CONFIGURED ...
```

`diagnose.cmd --copy` 生成一段脱敏文本：`%USERPROFILE%`、`%LOCALAPPDATA%`、用户名、`sk-*`、`ghp_*`、`Bearer`、`token=`、cookie 都会替换；机器标识用 `sha256(host|user)[:10]`，不含原始主机名。

## 5. 启动 / 停止：端口归属先说清楚

`start.cmd` 启动前先判定端口属于谁：

| 归属 | 行为 |
| --- | --- |
| FREE | 正常启动 |
| SELF_ROOT（本程序根） | 已健康 → 直接显示状态卡并以 0 退出；不健康 → 提示先 `stop.cmd` |
| ADJACENT_INSTANCE（另一个安装） | 拒绝启动，打印那个安装的根目录，建议换端口或去那边停 |
| FOREIGN_APP（其它程序） | 拒绝启动，打印进程名与 pid，建议 `--port` |

`stop.cmd` 只在命令行指向本根 `app\server\l05_server.py` 时才停；否则报告并**不动**它。

## 6. 中文 / 空格路径

三条路径都做过真实安装：纯 ASCII、带空格、中文+空格。C 探针额外验证：

- `MODE_A_IN_PLACE`：在中文目录直接编译成功；
- `MODE_B_ASCII_STAGE`：编译器不支持中文路径时，在 ASCII 临时目录编译、把中文输出路径作为参数传入，产物在中文目录校验；
- `MODE_C_NO_COMPILER`：没有编译器时用等价 Python 探针，结果标记 `DEGRADED_PYTHON_FALLBACK`，不冒充 C 编译通过。

运行验证：`install.cmd --check` 中的 `c_probe` 行，或 `python -m agenthub_onboarding probe-c --target "<目录>"`。

## 7. 与 AE03 / AF05 的边界

- AE03：只读 `config/collab_entry.json`（schema `agenthub.collab-entry/1`），显示入口 URL 与可达性，不代理其界面。
- AF05：只读 `config/migration.json`（schema `agenthub.migration/1`），只在换数据根时写请求，不执行迁移。

两份声明都不存在时，卡片显示"未接入/未合并"，安装与启动不受影响。

## 8. 命令一览

```
install.cmd --check | --resume | --fresh | --timeout N | --with-deps
wizard.cmd  [--client ...] [--data-root ...] [--port N] [--dry-run] [--yes]
start.cmd   [--port N] [--status] [--version] [--check] [--diagnose] [--no-browser]
stop.cmd    [--status]
doctor.cmd  [--explain] [--copy] [--json]
status.cmd  [--json]
diagnose.cmd [--json]
```

所有 `--help` 都是纯文本，不会创建 venv、不会写配置、不会启动服务。
