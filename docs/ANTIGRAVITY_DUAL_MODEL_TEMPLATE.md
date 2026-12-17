# Antigravity 主力双模型协作模板与日常操作指南（Codex-Free）

适用于 **AgentHub v0.5.1-preview-candidate（Windows + `agy 1.5.29`）**。
通过 R8 签名租约机制，**首次对新工程目录确认一次** 后，8 小时内可在该工程（及子目录）下直接执行真实模型任务，无需每次输入 `RUN ... att-...` 挑战码。

---

## 1. 一条命令启动极简指南

### 1.1 新机器 / 新安装首次就绪（0 次模型调用）

```powershell
cd <AGENTHUB_INSTALL_ROOT>
.\provider-setup.cmd quickstart --provider antigravity-cli
```

会自动完成：
1. 本机 `LOCAL_TRUSTED_OWNER` DPAPI 宿主信任初始化；
2. 探测并钉扎 `%LOCALAPPDATA%\agy\bin\agy.exe`（`1.5.29`）SHA-256 到 `<data_root>\config\providers.local.json`；
3. 记录 0 费用的 `--version` 探针证据到 `<data_root>\evidence\runtime\antigravity.json`。

### 1.2 对目标工程一键开跑（首次按 `y` 签发 8 小时租约与 10 次额度）

```powershell
.\provider-setup.cmd run `
  --project <工程绝对路径> `
  --provider antigravity-cli `
  --model gemini-4-hydrogen-medium `
  --input <相对路径1> --input <相对路径2> `
  --expected-artifact <预期产物相对路径> `
  --prompt "Use ONLY built-in read_file and write_to_file. Do NOT call any mcp_* tools, search tools, or run_command. <你的明确任务要求>" `
  --json
```

> **后续 8 小时内同工程重复调用**：直接附带 `--yes --json`，同一签名租约内免确认、不弹出挑战码。

---

## 2. 无头执行防踩坑硬约束（必读）

> **踩坑记录（`att-ee5161eb4d6ef117` · `ARTIFACT_MISSING`）**：
> `agy.exe` 在无头 `--mode accept-edits` 下会**自动拒绝外部 `mcp_*` 工具**（例如本机全局安装的 `mcp_agy-fast_*` 检索/编辑工具）。如果模型在无头模式下试图调用 `mcp_agy-fast_*`，往往会触发 `ARTIFACT_MISSING` 并白扣 1 次额度。

**默认防踩坑模板前缀（所有 `provider-setup.cmd run --prompt` 建议固定携带）：**

```text
Use ONLY built-in read_file and write_to_file. Do NOT call any mcp_* tools, search tools, or run_command.
```

同时遵守 4 条安全边界：
1. `--expected-artifact` 必须精确声明本次只允许产出的相对路径，完成后会核对非空与 SHA-256。
2. 需要指定思考深度档位的模型（如 `gemini-4-hydrogen-medium`、`claude-sonnet-5-5-medium`）不要强加 `--effort`，`commands.py` 已自动避开冲突。
3. 本机所有者模式使用 Windows Job Object，**不是安全沙箱**；禁止向远端推送或修改非目标工程目录。
4. 失败或中断后若已落盘 `verification_attempt.json`，**禁止直接盲目重放**，先核对额度账本与产物哈希。

---

## 3. 可复用五阶段双模型协作模板（实战验证）

对应模板定义：[antigravity_dual_model.workflow.json](../adapters/antigravity/workflows/antigravity_dual_model.workflow.json)

| 阶段 | 执行者 | 模型 / 入口 | 输入与约束 | 产物 / 验收标准 |
| --- | --- | --- | --- | --- |
| **1. 实现 (`implement`)** | Antigravity | `gemini-4-hydrogen-medium` | 显式传入规格与头文件 `--input`；Prompt 带内置读写约束 | `--expected-artifact`（如 `src/uart.c`）SHA-256 核验通过 |
| **2. 确定性验收 (`verify`)** | Local | 本地构建 / 测试脚本 | 不调用任何模型（如 `make clean test` / `Verify-Uart.ps1`） | 编译器零警告、单元测试全过 |
| **3. 跨家族独立审查 (`independent_review`)** | Antigravity | `claude-sonnet-5-5-medium` | 只传规格、源码与待审文件，不替其下结论 | 审查报告（如 `outputs/review_report.md`） |
| **4. 定点修复 (`repair`)** | Antigravity | `gemini-4-hydrogen-medium` | 传入代码与 `review_report.md`，仅修明确缺陷与边界 | 更新后的代码 SHA-256 变更且核验通过 |
| **5. 最终回归 (`final_verify`)** | Local | 本地构建 / 测试脚本 | 全量重编译 + 回归测试 | `exit code 0` + 冻结证据目录 |

### 可直接复制的 5 步实战命令骨架

```powershell
$INST = "<AGENTHUB_INSTALL_ROOT>"
$PROJ = "<PROJECT_DIR>"
$GUARD = "Use ONLY built-in read_file and write_to_file. Do NOT call any mcp_* tools, search tools, or run_command."

# 1. Gemini 实现
& "$INST\provider-setup.cmd" run --project $PROJ --provider antigravity-cli --model gemini-4-hydrogen-medium `
  --input TASK.md --input include/api.h --input tests/test_api.c `
  --expected-artifact src/impl.c `
  --prompt "$GUARD Read TASK.md, include/api.h, and tests/test_api.c, then implement src/impl.c." --json

# 2. 本地测试验收（按项目实际脚本替换）
# pwsh -NoProfile -File Verify.ps1

# 3. Claude 跨家族独立审查
& "$INST\provider-setup.cmd" run --project $PROJ --provider antigravity-cli --model claude-sonnet-5-5-medium `
  --input TASK.md --input include/api.h --input src/impl.c `
  --expected-artifact outputs/review_report.md `
  --prompt "$GUARD Review src/impl.c rigorously against TASK.md and include/api.h. Write numbered findings to outputs/review_report.md." --yes --json

# 4. Gemini 定点修复
& "$INST\provider-setup.cmd" run --project $PROJ --provider antigravity-cli --model gemini-4-hydrogen-medium `
  --input TASK.md --input src/impl.c --input outputs/review_report.md `
  --expected-artifact src/impl.c `
  --prompt "$GUARD Apply valid high/medium findings from outputs/review_report.md cleanly into src/impl.c without breaking existing tests." --yes --json

# 5. 本地终验
# pwsh -NoProfile -File Verify.ps1
```

---

## 4. 租约与状态速查命令

```powershell
# 1. 体检（主机信任、agy.exe SHA-256 钉扎、runtime probe）
.\provider-setup.cmd doctor --json

# 2. 查看当前有效工程租约
.\provider-setup.cmd lease status --json

# 3. 任务结束后可随时吊销某工程租约
.\provider-setup.cmd lease revoke --project <工程绝对路径> --json

# 4. Web 控制台（只读回看与本地草稿）
.\start.cmd     # 打开 http://127.0.0.1:8765
.\stop.cmd      # 停止控制台
```
