# AgentHub Agent 接入指南（v0.5.2 Ergonomics）

本指南面向希望让主 AI Agent（Antigravity / Claude Code / Cursor / Codex 等）低门槛调用 AgentHub 发起跨模型代码审查或受控任务执行的开发者。

---

## 1. 一次性的本机 Owner 准备（0 次模型调用）

在 `<AGENTHUB_ROOT>` 下使用交互式本地终端执行一次：

```powershell
# 1. 初始化 Host Trust、SHA-256 二进制钉扎与 runtime probe
.\provider-setup.cmd quickstart --provider antigravity-cli

# 2A. 推荐（一次配置长期有效）：添加常驻信任根目录（其下所有子项目自动继承 Tier 0/1 免重复 TTY 授权）
.\provider-setup.cmd trust-root add "<TRUST_ROOT>" --provider antigravity-cli --daily-limit 50 --json

# 2B. 或为单个工程签发 8 小时 Ed25519 签名租约（向后兼容）
.\provider-setup.cmd authorize --project "<PROJECT_DIR>" --provider antigravity-cli --model claude-sonnet-5-5-medium --grant-launches 10 --hours 8 --json
```

> **三级风险与成本分层授权**：
> - **Tier 0（免授权自动放行）**：所有只读/状态/报告工具，以及位于 `trust-root` 内、使用 `auto_allow_models` 且仅输出审查报告的跨模型审查（每日默认软上限 `50`）。
> - **Tier 1（信任根内常规编码）**：位于 `trust-root` 内且不涉及外部网络/远端推送的常规执行，免弹窗授权并写入审计日志。
> - **Tier 2（强制交互式 TTY 审批）**：越出 `trust-root`（含路径穿越/符号链接逃逸）、重型/未放行模型、超每日预算、或涉及敏感文件/凭据/远端推送/危险命令的操作仍严格 fail-closed 拦截。

---

## 2. CLI 自动上下文推导：`--from-git-diff`

`provider-setup.cmd run` 与 `provider-setup.cmd workflow-run` 新增 `--from-git-diff [base_ref]`，免去手动列十几个 `--input` 路径：

```powershell
.\provider-setup.cmd run `
  --project "<PROJECT_DIR>" `
  --provider antigravity-cli `
  --model claude-sonnet-5-5-medium `
  --from-git-diff `
  --expected-artifact outputs/review_report.md `
  --prompt "Use ONLY built-in read_file and write_to_file. Do NOT call any mcp_* tools, search tools, or run_command. Review the changed files and write High/Medium/Low findings to outputs/review_report.md." `
  --yes --json
```

### 工作机制与受控上限
- **Diff 范围自动选择**：
  - 未传 `base_ref` 时：优先收集工作区变更（`git diff HEAD` + 未跟踪非忽略文件）；若工作区干净，自动回退到最近一次提交 `HEAD~1..HEAD`（单提交仓库回退到 `HEAD`）。
  - 传入 `base_ref`（如 `--from-git-diff main..HEAD`）：精确按指定 ref/range 推导。
- **同项目头文件 / 接口自动关联**（默认开启，可用 `--no-diff-deps` 关闭）：
  - 最多 2 跳（depth-1 直接依赖优先于 depth-2 传递依赖），且接口/头文件（`.h` / `.hpp` / `.pyi` / `.d.ts`）优先入列。
  - 支持 C/C++ `#include`、Python `import` / `from ... import`、JS/TS 相对 `import` / `require`、Rust `mod`。
  - 严格限定在目标工程目录内，自动过滤敏感文件（`.env` / `credentials` / key）、二进制文件、符号链接与超大单文件。
- **数量与体积上限**：
  - `--max-diff-files`（默认 `24`，范围 `1..100`）
  - `--max-diff-bytes`（默认 `524288` 即 512 KiB，范围 `1024..8388608`）
  - 若 diff 与显式 `--input` 均为空，直接返回 `BLOCKED / GIT_DIFF_EMPTY`（消耗 `0` 次模型调用）。

---

## 3. 极薄 stdio MCP Server：`agenthub-mcp`

### 3.1 `mcp_config` 配置示例

模板文件：[config_templates/agenthub_mcp.mcp_config.json](../config_templates/agenthub_mcp.mcp_config.json)

```json
{
  "mcpServers": {
    "agenthub": {
      "command": "<AGENTHUB_ROOT>/agenthub-mcp.cmd",
      "args": [],
      "env": {
        "AGENTHUB_DATA_DIR": "<AGENTHUB_DATA_DIR>"
      }
    }
  }
}
```

也可直接用 Python 启动（适合跨平台或自定义环境）：
- `command`: `"<PYTHON_EXE>"`
- `args`: `["-B", "-X", "utf8", "-m", "agenthub_workers.agenthub_mcp"]`
- `env`: `PYTHONPATH=<AGENTHUB_ROOT>;<AGENTHUB_ROOT>/src;<AGENTHUB_ROOT>/client_integration/src;<AGENTHUB_ROOT>/antigravity/src`、`AGENTHUB_DATA_DIR=<AGENTHUB_DATA_DIR>`

### 3.2 暴露的 4 个高内聚工具

| 工具名 | 作用 | 模型调用 | 权限门控 |
| --- | --- | --- | --- |
| `ah_status` | 只读检查 Host Trust、provider 指纹钉扎、有效租约与可选工程状态 | 0 | 只读 |
| `ah_authorize_check` | 只读核验指定工程/provider/model 是否已满足全部门控，缺失时返回 `owner_action_command` | 0 | 只读，不写任何状态 |
| `ah_review_git_diff` | 自动推导 git diff + 关联头文件，核验租约后执行跨模型独立审查（支持 `dry_run: true`） | 0（拦截/dry_run）或 1 | 复用 `inspect_project_authorization` + `HostLaunchBrokerPort`，无租约即 `BLOCKED` |
| `ah_read_review_report` | 只读读取工程内审查报告（默认 `outputs/review_report.md`），带路径穿越/符号链接拦截与 `max_chars` 截断 | 0 | 仅限目标工程内非敏感常规文本文件 |

---

## 4. 配套 `SKILL.md` 安装

将 [antigravity/configs/skills/agenthub-cross-review/SKILL.md](../antigravity/configs/skills/agenthub-cross-review/SKILL.md) 复制到对应客户端的 skills 目录：
- **Antigravity / Codex**：`<USER_HOME>/.gemini/config/skills/agenthub-cross-review/SKILL.md` 或工程内 `.agents/skills/agenthub-cross-review/SKILL.md`
- **Claude Code / Cursor**：放入对应 `.claude/skills/agenthub-cross-review/SKILL.md` 或 `.cursor/rules/` 目录即可。
