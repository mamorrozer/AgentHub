# G06 安装体验报告（模拟干净环境）

状态：**PASS_SIMULATED**（6/6 persona，66/66 检查通过）
生成时间：2026-12-02
证据：`evidence/acceptance_report.json`、`evidence/release_guard.json`、`evidence/config_lint_p6.json`

## 先看结论

- 在“临时目录 + 清理过的进程环境”下，候选产品可以完成：独立 venv 安装 → 首次配置 → doctor 通过 → 离线演示运行；6 类朋友画像全部通过。
- **本次不是真实新机器验证**：测试机没有 python.org 官方安装、没有 `py` 启动器，只能用现有 3.13 解释器并显式传 `--allow-bundled-python`。报告因此固定标记 `PASS_SIMULATED` / `not_equal_to_real_new_machine=true`。
- 候选包仍有两处发布前必须处理的卫生问题：`panel/state/*.json` 带有开发机历史注册表（约 174 KB），原 `install.cmd` 也还没有换成 G06 的干净安装入口。详见“发布前阻断项”。

## 验证方法

每个 persona 独立执行以下流程，目录互不复用：

1. 复制 `<repo>` 到 `G06\clean_env\<persona>\...\AgentHub`，排除 `.venv`、`.git`、`projects`、`runs`、`.deps`、`results`、`panel/state`、`.agenthub_personal`。
2. 覆盖 G06 安装入口：`install.cmd`、`doctor_clean.cmd`、`wizard.cmd`、`scripts/install_bootstrap.py`、`src/agenthub_install`。
3. 构造“朋友环境”：PATH 只保留目标解释器目录、`C:\Windows\System32`、假客户端目录；清空 `AGENTHUB_*`、`PYTHON*`、`VIRTUAL_ENV`、`WORKBUDDY*`；设置 `PYTHONNOUSERSITE=1`；不注入开发者用户目录、不复制登录态。
4. 执行 `install.cmd --python <base> --allow-bundled-python` → CLI 首次配置（`--mode offline`）→ `doctor_clean.cmd` → `scripts/demo_v14.py --no-browser`。
5. 检查 11 项：install rc、venv 存在、doctor PASS、wizard rc、demo rc、配置为本地离线、首选客户端已记录、`pyvenv.cfg` 无 WorkBuddy、无凭据文件、无开发机路径泄漏、venv provenance PASS。

测试底座：3.13.18（沙箱运行时解释器），不是官方 python.org 安装。每台 persona 的 venv 都从该底座新建，未复制任何开发机 venv。

## 结果矩阵

| Persona | 场景 | 安装 | doctor | 离线演示 | 结果 |
|---|---|---|---|---:|---:|---|
| P1_python_codex | 只有 Python + Codex | 独立 venv | PASS | 0 | PASS |
| P2_python_antigravity | 只有 Python + Antigravity | 独立 venv | PASS | 0 | PASS |
| P3_local_only | 只有本地工具，无在线 AI | 独立 venv | PASS | 0 | PASS |
| P4_multi_client | Codex + agy + 豆包多客户端 | 独立 venv | PASS | 0 | PASS |
| P5_codex_expired | Codex 订阅已过期（假客户端返回 exit 3） | 独立 venv | PASS | 0 | PASS |
| P6_chinese_path | 非默认盘符 + 中文路径（`中文 路径`） | 独立 venv | PASS | 0 | PASS |

六轮总耗时约 136 秒；单次安装约 8.5–9.1 秒。P5 的过期状态只影响在线客户端调用，不会拖垮本地安装、doctor 或离线演示。

首次配置生成的 `config.json` 另外用 F04 配置 lint 复核：`valid=true`、`blocked=false`、`dispatch_allowed=true`（P6 中文路径样本，证据 `evidence/config_lint_p6.json`）。

## 已验证的四件事

1. **没有开发者原本路径**：安装脚本只使用 `%~dp0` 和用户传入的解释器路径；`pyvenv.cfg` 被清洗；验收未发现 `<repo>`、`\lab\agenthub`、`agent_mode\workspace` 泄漏。
2. **没有 WorkBuddy Python**：解释器策略默认拒绝 WorkBuddy、Agent 沙箱、开发机工作区；`pyvenv.cfg` 中未出现 workbuddy。显式 `--allow-bundled-python` 只在模拟验收中使用，并在 marker 中记录 `simulated=true`。
3. **没有已有 venv**：每次安装从本机解释器新建 `.venv`；旧 venv 以 `.venv.previous-<random>` 隔离而非删除；venv 内写 `.agenthub-venv.json` 记录 base executable/version/family/source/created_at。
4. **没有私人登录状态**：候选包与验收目录未发现 `auth.json`、`credentials.json`、`token.json`、`.netrc` 等凭据文件；首次配置只写 `config.json` 和 receipt，`credentials_written=false`。

## 已实现的工具链

- `policy.py`：解释器探测、家族分类、优先级与拒绝策略。
- `venv_build.py`：重建 venv、provenance、`pyvenv.cfg` 清洗、依赖策略与 lock 校验。
- `clean_doctor.py`：候选自带 doctor + venv 来源/依赖/首次配置/凭据/随包检查。
- `first_run.py`：CLI 首次配置，默认离线（`agents=["local"]`），在线客户端只记录为 `preferred_client`，不自动启用。
- `acceptance.py`：6 类 persona 的模拟验收与 JSON 报告。
- `scripts/install_clean.cmd`、`doctor_clean.cmd`、`wizard.cmd`、`acceptance.cmd`、`install_bootstrap.py`、`release_guard.py`。

## 发布前阻断项

1. **必须移除 `panel/state/projects.json` 与 `panel/state/session_index.json`**（或至少清空）。当前候选包里保留了开发机历史项目注册表和临时目录会话记录，`release_guard.py` 已将其标为 `SHIPPED_PERSONAL_STATE`。这会让朋友第一次打开面板时看到陌生项目，也可能暴露本机路径。
2. **必须把候选包的 `install.cmd` 替换为 `scripts/install_clean.cmd`**，并同时放入 `doctor_clean.cmd`、`wizard.cmd`、`scripts/install_bootstrap.py`、`src/agenthub_install`。否则朋友拿到的仍是旧入口，首次配置向导不会出现。
3. **发布前做一次真实干净 VM**：安装 python.org 3.13（勾选 Add to PATH），不安装 WorkBuddy，不使用开发者账号。当前报告不能替代该验证。
4. **`.deps` 策略需要集成负责人确认**：本次候选包没有 `.deps`，因此“双份依赖”只在单元测试与 F02 历史证据中覆盖；发布包建议不携带 `.deps`。

## 首次配置行为

`wizard.cmd` 支持交互式和参数式：

```bat
wizard.cmd --client codex --mode offline
```

- 默认 `mode=offline`，生成的 `config.json` 固定 `mode=PERSONAL_LOCAL`、`agents=["local"]`。
- `preferred_client` 写入 `first_run.receipt.json`，不会自动把在线客户端加入 `agents`。
- 需要在线时显式使用 `--mode online`，只启用所选客户端。
- 不写任何凭据；用户自行登录官方客户端。

## 已知限制

- 无真实干净 VM、无官方 python.org，结论是模拟级。
- P5 用批处理假客户端模拟“订阅过期”，未验证真实 Codex 登录/订阅接口。
- P4 多客户端只验证安装与离线运行，未调用任何在线模型。
- 未测试杀毒软件拦截、企业组策略、OneDrive 同步目录等真实桌面因素。

结论：**可以作为“朋友首次使用”的预验收材料；在替换安装入口、清理 panel 状态并完成一次真实干净 VM 后，才可宣称真实新机可用。**

