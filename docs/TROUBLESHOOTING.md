# G06 故障诊断指南（新用户 / 干净环境）

先跑这两条，拿到结构化状态：

```bat
doctor_clean.cmd
python -m agenthub_install.cli deps --root . --json
```

`doctor_clean.cmd` 在产品根目录执行；`doctor_clean.cmd`、`src\agenthub_install` 与 `.venv` 必须位于同一发行根。

## 1. 解释器问题

| 现象 / 错误码 | 原因 | 处理 |
|---|---|---|
| `NO_USABLE_PYTHON` | PATH 没有 Python，也没有 `py` | 安装 python.org 3.13，勾选 Add python.exe to PATH；或 `install.cmd --python "C:\Program Files\Python313\python.exe"` |
| `WORKBUDDY_REJECTED` | 选中了 WorkBuddy 自带解释器 | 不要用 WorkBuddy 的 Python；安装官方 Python。模拟/CI 才允许 `--allow-bundled-python` |
| `AGENT_RUNTIME_BUNDLED_REJECTED` | 选中了 Agent 沙箱运行时 | 同上；换官方 Python |
| `DEVELOPER_WORKSPACE_REJECTED` | 选中了开发机工作区里的解释器 | 换本机官方 Python，不要复制开发环境 |
| `VERSION_TOO_OLD:3.x` | 低于 3.10 | 升级到 3.10+，推荐 3.13 |
| `BASE_NOT_FOUND` | `--python` 路径不存在 | 用 `where python` 或绝对路径确认 |

官方 Python 推荐路径：`C:\Program Files\Python313\python.exe`；不要指向 `.workbuddy`、`sandbox_runtime`、`<dev-root>\lab`。

## 2. venv 问题

| 现象 / 错误码 | 原因 | 处理 |
|---|---|---|
| `.venv` 建不出来，`VENV_CREATE_FAILED` | 目录不可写、磁盘满、被安全软件拦截 | 换到本地可写盘；打开 Windows 安全中心 →「保护历史记录」核对拦截项，确认是本发行文件后，从官方来源重新下载并按 `SHA256SUMS` 校验完整性，再把产品目录加入允许列表；**不要关闭实时防护** |
| `VENV_BUSY` | 旧 venv 被进程占用 | 关闭面板/终端，确认没有 `python.exe` 占用后重跑 |
| `VENV_PYTHON_MISSING` | venv 创建不完整 | 删除/隔离 `.venv` 后重跑安装；安装脚本会自动把旧 venv 改名为 `.venv.previous-*` |
| `VENV_PROVENANCE_MISSING` | venv 是复制来的，没有 `.agenthub-venv.json` | 不要复制别人的 venv；重新运行安装，从本机解释器重建 |
| `PYVENV_REFERENCES_DEV_OR_WORKBUDDY` | `pyvenv.cfg` 仍有开发机/WorkBuddy 路径 | 重跑安装；`venv_build.sanitize_venv_cfg()` 会清洗 `home/executable/command` |
| doctor 的 `venv_provenance` FAIL | marker family 不受支持或缺失 | 查看 `.venv\.agenthub-venv.json` 的 `base_family`；用官方 Python 重建 |

原则：**旧 venv 只隔离、不直接删除；新 venv 必须从本机解释器创建。**

## 3. 依赖与锁

| 现象 / 错误码 | 原因 | 处理 |
|---|---|---|
| `E_DEP_SPLIT_BRAIN` | `.deps` 与 `.venv` 同时存在且同包版本不同 | 删除/移走 `.deps`，只保留 venv；发布包不应带 `.deps` |
| `W_DUPLICATE_VENDORED_DEPS` | 两边版本一致但重复 | 可运行，但建议移除 `.deps`，减少体积和导入歧义 |
| `W_LEGACY_DEPS_ONLY` | 只有 `.deps`，没有 venv 包 | 重跑安装建 venv；不要依赖历史内嵌副本 |
| `E_LOCK_VERSION_MISMATCH` | `requirements.lock` 的 pin 与运行时版本不一致 | 对齐 lock 或重装锁定版本；不要改 lock 迁就旧包 |
| `W_LOCK_PACKAGE_MISSING` | 离线安装未装可选依赖 | 离线面板仍可跑；需要引擎签名时用 `install.cmd --with-deps` |
| pip 安装失败 | 无网络/代理/私有源 | 保持离线模式即可运行演示；需要依赖时换可用网络，不要把私有 index 写进 lock |

详见 `docs/DEPENDENCY_STRATEGY.md`。

## 4. 首次配置

| 现象 / 错误码 | 原因 | 处理 |
|---|---|---|
| `CONFIG_EXISTS` | `config.json` 已存在 | 保留现有配置，或 `wizard.cmd ... --force` 覆盖 |
| `TEMPLATE_MISSING` | 找不到 `config.example.json` | 确认解压完整，模板必须与产品根目录同级 |
| `UNKNOWN_CLIENT` | 客户端名不是 local/codex/antigravity/doubao/multi | 用这五个之一 |
| `UNKNOWN_MODE` | 模式不是 offline/online/low_cost/efficiency | 默认用 `offline` |
| 配置里出现不需要的在线客户端 | 用了 `--mode online` 且选 multi | 重跑 `--mode offline`，或手工把 `agents` 改回 `["local"]` |

首次配置默认离线，只写 `config.json` 与 `first_run.receipt.json`，不会写 token。

## 5. doctor 失败

| 检查项 | 含义 | 处理 |
|---|---|---|
| `venv` FAIL | 没有 `.venv\Scripts\python.exe` | 重跑安装 |
| `venv_provenance` FAIL | venv 来源不可信 | 用官方 Python 重建 |
| `dependencies` FAIL | split-brain 或 lock 不符 | 看 `E_*` 处理 |
| `first_run_config` WARN | 还没生成 `config.json` | 跑 `wizard.cmd`；这是 WARN，不阻断安装 |
| `credential_leaks` FAIL | 包内出现疑似凭据文件 | 删除该文件；不要把自己或他人的登录态打进包 |
| `shipped_doctor` FAIL | 产品自带 doctor 有必需项失败 | 看它返回的 `checks`；常见是配置缺失或引擎解释器不对 |
| `cryptography` / `engine_cli` 为可选 `WARN` | 离线安装没有装加密依赖 | 需要引擎签名时跑 `install.cmd --with-deps`；不需要时不影响面板和 Local |

## 6. 运行 / 演示

| 现象 | 原因 | 处理 |
|---|---|---|
| `demo_v14.py` 报“还没有计划草稿” | 项目目录被复用但草稿被删，或状态目录被外部改写 | 用 `--keep` 保留演示项目；或删掉 `projects\V14演示项目` 后重跑 |
| 面板打不开 | 端口占用/防火墙 | 先 `set AGENTHUB_PANEL_PORT=8781` 再 `start.cmd`；不要杀不属于本安装的面板 |
| 官方 Python 报 `PermissionError: ...Lib\tokenize.py` | 标准库文件 ACL 被安全软件或迁移工具改成拒绝访问 | 查保护历史记录；核对官方 SHA-256 后用管理员终端执行 `icacls "<Python>\Lib" /reset /T`，**不要关闭实时防护** |
| Codex 返回 `subscription expired` / exit 3 | 订阅过期或未登录 | 安装与离线运行不受影响；自行续费/登录后再用在线能力 |
| Antigravity/豆包不可用 | 未登录或客户端未安装 | 自行安装并登录官方客户端；AgentHub 不复制任何账号 |
| 中文路径异常 | 旧脚本引号/编码问题 | 使用 G06 的 `install_clean.cmd`；路径加引号；保持 UTF-8 |
| 在线模型被意外调用 | 配置里 `agents` 含在线客户端 | 改回 `["local"]`，或 `wizard.cmd --force --mode offline` |

## 7. 收集诊断材料

- `doctor_clean.cmd` 的 JSON 输出。
- `evidence/acceptance_report.json`（模拟验收时）。
- `.venv\.agenthub-venv.json`、`.venv\pyvenv.cfg`。
- `config.json` 的 `mode/agents`（不要附 token）。
- F01 的脱敏诊断包可复用；不要在公开 issue 里贴用户名、token、完整家目录。

## 8. 绝对不要做

- 不要把开发机 `.venv` 整个复制给朋友。
- 不要把 WorkBuddy 的 Python 加进 PATH 当默认。
- 不要把别人的 `auth.json`、token、cookie 打进发布包。
- 不要为了“能跑”而改系统 PATH、注册表、系统服务或权限。
