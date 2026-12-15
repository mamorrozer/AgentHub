# v0.6.0 本地候选版 · 多 Worker 合入

通过安装目录中的 `agenthub-mcp.cmd` 启动 stdio，调用 `ah_parallel_dispatch`。首先用 `ah_status` 和 `ah_authorize_check` 核对项目与供应商。此工具只接受已签名 trust-root 覆盖、可自动授权的 Git 项目，保留原项目账本和 Host 检查。单项目人工租约仍可走单任务入口。

## 示例

假设项目已有已提交的 src/calc.py。首次调用默认只预检，不创建工作树，不请求模型。

```json
{
  "project": "D:/Workspace/example",
  "tasks": [
    {"prompt":"为 add 添加类型注解，保持接口", "inputs":["src/calc.py"], "expected_artifacts":["src/calc.py"]},
    {"prompt":"为 add 编写边界测试", "task_kind":"add_tests", "inputs":["src/calc.py"], "expected_artifacts":["test_calc.py"]}
  ],
  "regression_command": ["python","-m","unittest","test_calc"],
  "dry_run": true
}
```

确认模型、预算及测试命令后传入 `dry_run=false`。同步等待全部 Worker 和回归。传入 2 至 4 个独立任务，每个任务显式声明跟踪文件作为输入，输出路径互斥。若有依赖，请分批执行。仅支持 Python unittest 或 pytest，回归默认 120 秒，使用 MCP 的解释器与已安装依赖。项目测试会在本机执行，只在可信项目使用。Git 工作树不提供 OS 隔离。

## 结果

- `DRY_RUN` 返回逐任务选型及授权。预检不预留额度。
- `CANDIDATE_READY` 返回 base、commit、branch、workers、regression 和 report。每个任务有独立运行目录和交付工作树。只合入有 SHA-256 证据的声明文件，在另一份全新检出上回归。原项目 HEAD、索引和源码不自动切换。用 git diff 比较返回的 base 与 commit，经审查后可执行 git merge --ff-only 加返回的本地分支名。
- `BLOCKED` 或 `FAILED` 时检查 reason_code 和各任务结果。失败不创建合入分支。异常中断可能留下临时工作树及已预留额度，先核对 git worktree list、数据根 parallel 目录和项目账本，避免重复派单。

建议使用全新独立数据根。AF05 的旧版本升级仅由合成数据验证。未登记的 0.5.2 数据根仍会被拒绝。预览版验证不代表已获得生产宿主、虚拟机隔离、真实模型或正式发布资格。
