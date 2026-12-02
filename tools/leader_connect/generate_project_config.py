# -*- coding: utf-8 -*-
"""Generate an isolated project-level Controller MCP configuration.

Default behaviour is conservative:
  * writes only inside the target project;
  * never edits global MCP configuration (~/.codex, ~/.gemini, ...);
  * if the project already binds the retired ``agenthub-leader`` gateway,
    reports the conflict and leaves the file untouched unless
    ``--replace-legacy`` is supplied explicitly.

Generated files
---------------
  .agents/mcp_config.json        Antigravity / generic MCP
  .mcp.json                      generic MCP clients
  .codex/config.toml             Codex project config (merged, reversible)
  codex_mcp_snippet.toml         always emitted for manual paste/review
  .agenthub_personal/worker_policy.json   local-only worker policy
  cli/agenthub-controller.cmd    CLI entry for MCP-less clients
  cli/agenthub_cli.py            Controller API wrapper (no fake capability)
  LEADER_ADAPTER.md              client-specific reload instructions
  project_profile.json           root/python/tool-contract record
  CONFIG_REPORT.json             hashes, conflicts, untouched globals
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h05_common import (  # noqa: E402
    CONTRACTS_DIR, DEFAULT_ROOT, EXPECTED_TOOL_NAMES, H05Error, mcp_config_for,
    read_json, select_python, sha256_file, validate_root, write_json,
)

SERVER_KEY = "agenthub-controller"
LEGACY_KEY = "agenthub-leader"


def _json_merge(path: Path, key: str, value: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = {}
    servers = existing.setdefault("mcpServers", {})
    changed = servers.get(key) != value
    servers[key] = value
    return existing, changed


def _toml_quote(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def render_codex_block(config: dict[str, Any]) -> str:
    lines = [
        "[mcp_servers.%s]" % SERVER_KEY,
        "command = %s" % _toml_quote(config["command"]),
        "args = [%s]" % ", ".join(_toml_quote(item) for item in config["args"]),
        "startup_timeout_sec = 20",
        "tool_timeout_sec = 900",
        "enabled = true",
        "",
        "[mcp_servers.%s.env]" % SERVER_KEY,
    ]
    for key in sorted(config.get("env") or {}):
        lines.append("%s = %s" % (key, _toml_quote(str(config["env"][key]))))
    return "\n".join(lines).rstrip() + "\n"


def _codex_block_span(text: str, key: str) -> tuple[int, int] | None:
    """Return [start,end) line indices for a [mcp_servers.<key>] block."""
    lines = text.splitlines()
    header = "[mcp_servers.%s]" % key
    start = None
    for index, line in enumerate(lines):
        if line.strip() == header:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            end = index
            break
    return start, end


def _replace_codex_block(text: str, key: str, block: str) -> str:
    span = _codex_block_span(text, key)
    if span is None:
        separator = "" if not text.strip() else ("\n\n" if not text.endswith("\n\n") else "")
        return text.rstrip() + separator + "\n" + block
    start, end = span
    lines = text.splitlines()
    replacement = block.rstrip("\n").splitlines()
    new_lines = lines[:start] + replacement + ([""] if end < len(lines) else []) + lines[end:]
    return "\n".join(new_lines).rstrip() + "\n"


def _comment_out_block(text: str, key: str) -> str:
    span = _codex_block_span(text, key)
    if span is None:
        return text
    start, end = span
    lines = text.splitlines()
    for index in range(start, end):
        if lines[index].strip():
            lines[index] = "# RETIRED-BY-H05 " + lines[index]
    return "\n".join(lines).rstrip() + "\n"


def _project_policy(project: Path, leader_client: str) -> dict[str, Any]:
    seed = hashlib.sha1(str(project).lower().encode("utf-8")).hexdigest()[:10]
    project_key = "project-" + seed
    return {
        "schema": "agenthub.external-workers.config/1",
        "updated_at": time.strftime("%Y-%m-%d"),
        "default_project": project_key,
        "defaults": {
            "codex": {"enabled": False, "subscription_status": "unknown",
                      "sandbox": "workspace-write", "timeout_seconds": 300},
            "local": {"enabled": True, "enabled_by": "H05 local-only leader policy"},
            "fallback_order": [],
        },
        "projects": {
            project_key: {
                "project_id": str(project),
                "leader_client": leader_client,
                "preferred_clients": ["local"],
                "automatic_fallback": False,
                "recursive_worker_policy": {
                    "allow_codex_worker_when_leader_is_codex": False,
                    "allow_sub_planning": False,
                    "planning_depth": 1,
                },
                "codex": {
                    "enabled": False,
                    "enabled_by": "disabled by H05: Codex leader must not spawn Codex workers",
                    "subscription_status": "unknown",
                    "sandbox": "workspace-write",
                    "timeout_seconds": 300,
                },
                "local": {"enabled": True, "enabled_by": "built-in deterministic adapter"},
                "computer_use": {"prefer_local_api": True, "allow_clients": [],
                                 "exclusive_desktop": True},
            }
        },
    }


def _adapter_markdown(profile: dict[str, Any], leader_client: str) -> str:
    root = profile["root"]
    python = profile["python"]
    server = profile["server"]
    client_block = {
        "codex": """### Codex（项目级）

1. 确认本项目 `.codex/config.toml` 已包含 `[mcp_servers.agenthub-controller]`。
2. 在项目目录重新打开 Codex 会话；若当前会话已启动，退出并重启 Codex。
3. 在 Codex 中执行 `/mcp`，确认 `agenthub-controller` 已连接并显示 18 个工具。
4. 最短人工重载：关闭当前 Codex 会话 → 在 `""" + profile["project"] + """` 重新运行 `codex` → `/mcp` 检查。
""",
        "antigravity": """### Antigravity（项目级）

1. 确认 `""" + profile["project"] + """\\.agents\\mcp_config.json` 与 `.mcp.json` 已写入。
2. 打开该项目；设置 → MCP → Reload（或退出并重启 Antigravity）。
3. 确认 `agenthub-controller` 的 18 个工具可见。
4. 最短人工重载：关闭项目 → 重新打开该项目 → MCP 面板 Reload。
""",
        "generic": """### 其他支持 MCP 的客户端

使用 `.mcp.json` 或 `.agents/mcp_config.json` 中的 `mcpServers.agenthub-controller`。
重启客户端或执行其 MCP reload 命令；确认工具数为 18。
""",
        "cli": """### 不支持直接 MCP 的客户端（DeepSeek / 豆包等）

这些客户端没有可用的直接 MCP stdio 入口，**不虚构 MCP 能力**。
请使用 `cli/agenthub-controller.cmd`（或 `cli/agenthub_cli.py`）逐条调用 Controller。
""",
    }[leader_client if leader_client in {"codex", "antigravity", "cli"} else "generic"]
    return f"""# Leader Adapter — {profile['project_name']}

本文件由 H05 配置生成器生成，仅作用于本项目，不修改全局 MCP。

## 运行时

| 项 | 值 |
|---|---|
| 发行根 | `{root}` |
| 解释器 | `{python}` |
| MCP 入口 | `{server}` |
| 协议 | 2025-06-18 |
| 工具数 | {profile['tool_count']} |

## 启动命令（真实 stdio）

```text
"{python}" -u "{server}"
```

工作目录不影响启动：服务端由 `__file__` 计算发行根，并要求 `PYTHONPATH` 指向该根。
生成器已写入 `PYTHONPATH={root}`、`AGENTHUB_HOME={root}`。

## 客户端接入

{client_block}
## 安全约束

- 旧 `agenthub-leader` / `lab/ah_mcp_live_poc` Gateway 只能被检测，不能被本生成器启动或改写。
- 全局 `~/.codex/config.toml`、`~/.gemini/settings.json` 只读扫描，不写入。
- Leader 为 Codex 时，项目 `worker_policy` 固定 `preferred_clients=["local"]`、`codex.enabled=false`；
  任务 specs 必须显式写 `agent: "local"`（见 `leader_task_template.json`），避免 TASK45 在缺省
  implement 角色时回落为 `codex`。
- 若服务端工具数不是 18 或 schema 哈希变化，客户端必须报 `TOOL_LIST_DRIFT`，不能静默使用。
"""


def _cli_wrapper(profile: dict[str, Any]) -> str:
    python = profile["python"]
    root = profile["root"]
    cli = str(Path(profile["project"]) / "cli" / "agenthub_cli.py")
    return (
        "@echo off\r\n"
        "setlocal\r\n"
        'set "AGENTHUB_HOME=%s"\r\n'
        'set "PYTHONPATH=%s;%%PYTHONPATH%%"\r\n'
        'set "PYTHONUTF8=1"\r\n'
        '"%s" -B -X utf8 "%s" %%*\r\n'
        "exit /b %%ERRORLEVEL%%\r\n"
    ) % (root, root, python, cli)


def _cli_py() -> str:
    return '''# -*- coding: utf-8 -*-
"""Controller API CLI wrapper for clients without direct MCP support.

This is a real Controller entry point, not an MCP emulator.  It calls the same
personal.controller API that the MCP server calls.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("AGENTHUB_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(ROOT))


def _json_arg(value: str):
    if not value:
        return None
    if Path(value).is_file():
        return json.loads(Path(value).read_text(encoding="utf-8-sig"))
    return json.loads(value)


def main(argv=None) -> int:
    from personal.controller import controller as API
    parser = argparse.ArgumentParser(prog="agenthub-controller")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("command", choices=[
        "projects", "read", "init", "create", "dispatch", "status", "artifacts",
        "cancel", "resume", "reconcile", "summarize", "sessions", "handoff",
        "capabilities", "locate", "status-batch", "memory", "evidence",
    ])
    parser.add_argument("--project", default="")
    parser.add_argument("--goal", default="")
    parser.add_argument("--specs", default="")
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--step", default="")
    parser.add_argument("--content", action="store_true")
    parser.add_argument("--max-chars", type=int, default=4000)
    parser.add_argument("--query", default="")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--attempt", type=int, default=0)
    parser.add_argument("--kind", default="summary")
    parser.add_argument("--projects", nargs="*", default=[])
    args = parser.parse_args(argv)
    try:
        if args.command == "projects":
            out = API.list_projects()
        elif args.command == "read":
            out = API.project_read(args.project, with_handoff=True)
        elif args.command == "init":
            out = API.project_init(args.project, args.goal)
        elif args.command == "create":
            specs = _json_arg(args.specs)
            if specs:
                out = API.task_create(args.project, specs, replace=args.replace, goal=args.goal or None)
            else:
                out = API.create_from_goal(args.project, args.goal, replace=True)
        elif args.command == "dispatch":
            out = API.dispatch_batch(args.project, wait=args.wait, timeout=args.timeout,
                                     step_ids=[args.step] if args.step else None)
        elif args.command == "status":
            out = API.status(args.project)
        elif args.command == "artifacts":
            out = API.artifacts(args.project, step_id=args.step or None,
                                include_content=args.content, max_chars=args.max_chars)
        elif args.command == "cancel":
            out = API.cancel(args.project)
        elif args.command == "resume":
            out = API.resume(args.project, reopen_cancelled=True, wait=args.wait)
        elif args.command == "reconcile":
            out = API.reconcile(args.project, args.step, by="leader", reason=args.goal or "manual")
        elif args.command == "summarize":
            out = API.summarize(args.project)
        elif args.command == "sessions":
            out = API.sessions(args.project)
        elif args.command == "handoff":
            from personal.controller import handoff_contract
            p = Path(args.project).resolve()
            state = API.core.load_state(p)
            step = next((s for s in state["steps"] if s["step_id"] == args.step), None)
            out = (handoff_contract.build_worker_handoff(p, step, max_chars=args.max_chars)
                   if step else {"ok": False, "error": "unknown step_id: " + args.step})
        elif args.command == "capabilities":
            out = API.client_capabilities(include_models=False)
        elif args.command == "locate":
            listed = API.list_projects()
            rows = listed.get("projects") if isinstance(listed, dict) else listed
            out = {"count": len(rows or []), "projects": [r for r in (rows or [])
                   if args.query.lower() in json.dumps(r, ensure_ascii=False).lower()][:20]}
        elif args.command == "status-batch":
            out = {"results": [{"project": p, "status": API.status(p, brief=True)}
                               for p in args.projects[:50]]}
        elif args.command == "memory":
            from personal.v14 import memory
            out = memory.hook_for(Path(args.project).resolve()).recall(args.query, limit=max(1, min(30, args.limit)))
        elif args.command == "evidence":
            import personal.controller.task45_tools as T
            out = T._read_evidence({"project": args.project, "step_id": args.step,
                                    "attempt": args.attempt, "kind": args.kind,
                                    "max_chars": args.max_chars})
        else:
            raise SystemExit(2)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if not (isinstance(out, dict) and out.get("ok") is False) else 1
    except Exception as exc:
        payload = {"ok": False, "error": {"code": type(exc).__name__, "message": str(exc)}}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _task_template(project: Path) -> dict[str, Any]:
    return {
        "schema": "agenthub.h05.leader-task-template/1",
        "note": "All specs carry an explicit agent=local. Never omit agent when the Leader is Codex.",
        "specs": [
            {"step_id": "STEP-01", "title": "需求分析", "role": "requirements", "agent": "local",
             "depends_on": [], "expected_artifacts": ["inputs/requirements.json"]},
            {"step_id": "STEP-02", "title": "实现", "role": "implement", "agent": "local",
             "depends_on": ["STEP-01"], "expected_artifacts": ["src/calc.py"]},
            {"step_id": "STEP-03", "title": "测试编写", "role": "tests", "agent": "local",
             "depends_on": ["STEP-01"], "expected_artifacts": ["tests/test_calc.py"]},
            {"step_id": "STEP-04", "title": "真实运行测试", "role": "verify", "agent": "local",
             "depends_on": ["STEP-02", "STEP-03"],
             "expected_artifacts": ["results/test_results.json", "results/test_stdout.log",
                                    "results/test_stderr.log"]},
            {"step_id": "STEP-05", "title": "产物审查", "role": "review", "agent": "local",
             "depends_on": ["STEP-04"],
             "expected_artifacts": ["results/review.json", "results/review_evidence.json"]},
            {"step_id": "STEP-06", "title": "交付汇总", "role": "summarize", "agent": "local",
             "depends_on": ["STEP-05"], "expected_artifacts": ["results/FINAL_DELIVERY.md"]},
        ],
    }


def generate(project: Path, root: Path, python_exe: Path, leader_client: str,
             *, replace_legacy: bool = False, force: bool = False) -> dict[str, Any]:
    project = Path(project).resolve()
    project.mkdir(parents=True, exist_ok=True)
    config = mcp_config_for(root, python_exe, project=project)
    profile = {
        "schema": "agenthub.h05.project-profile/1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "project": str(project),
        "project_name": project.name,
        "leader_client": leader_client,
        "root": str(root),
        "python": str(python_exe),
        "server": str(root / "personal" / "controller" / "mcp_server.py"),
        "protocol": "2025-06-18",
        "tool_count": len(EXPECTED_TOOL_NAMES),
        "tool_names": list(EXPECTED_TOOL_NAMES),
        "contracts_dir": str(CONTRACTS_DIR),
        "global_mcp_modified": False,
    }
    report: dict[str, Any] = {"project": str(project), "conflicts": [], "writes": [],
                              "backups": [], "global_scans": []}
    global_paths = [Path.home() / ".codex" / "config.toml",
                    Path.home() / ".gemini" / "settings.json"]
    for path in global_paths:
        if path.is_file():
            report["global_scans"].append({"path": str(path), "sha256_before": sha256_file(path)})

    # 1) Generic JSON configs (merge, preserve other servers).
    for name, value in ((".agents/mcp_config.json", _json_merge), (".mcp.json", _json_merge)):
        path = project / name
        payload, changed = value(path, SERVER_KEY, config)
        if changed or not path.is_file():
            if path.is_file():
                backup = path.with_suffix(path.suffix + ".h05.bak")
                shutil.copy2(path, backup)
                report["backups"].append(str(backup))
            write_json(path, payload)
            report["writes"].append(str(path))

    # 2) Codex project config.
    codex_path = project / ".codex" / "config.toml"
    snippet_path = project / "codex_mcp_snippet.toml"
    block = render_codex_block(config)
    snippet_path.write_text(
        "# Project-scoped Controller MCP. Paste into .codex/config.toml if you do not\n"
        "# want the generator to touch the file.\n" + block, encoding="utf-8")
    report["writes"].append(str(snippet_path))
    existing_text = codex_path.read_text(encoding="utf-8-sig") if codex_path.is_file() else ""
    legacy_span = _codex_block_span(existing_text, LEGACY_KEY)
    if legacy_span is not None:
        report["conflicts"].append({
            "code": "LEGACY_GATEWAY_BINDING",
            "file": str(codex_path),
            "key": LEGACY_KEY,
            "detail": "project still binds the retired agenthub-leader gateway; file left untouched",
            "fix": "re-run with --replace-legacy (comments out the old block, does not delete it)",
        })
        if replace_legacy:
            codex_path.parent.mkdir(parents=True, exist_ok=True)
            backup = codex_path.with_suffix(".toml.h05.bak")
            shutil.copy2(codex_path, backup)
            report["backups"].append(str(backup))
            new_text = _comment_out_block(existing_text, LEGACY_KEY)
            new_text = _replace_codex_block(new_text, SERVER_KEY, block)
            codex_path.write_text(new_text, encoding="utf-8")
            report["writes"].append(str(codex_path))
    else:
        if existing_text:
            new_text = _replace_codex_block(existing_text, SERVER_KEY, block)
            if new_text != existing_text:
                backup = codex_path.with_suffix(".toml.h05.bak")
                shutil.copy2(codex_path, backup)
                report["backups"].append(str(backup))
                codex_path.write_text(new_text, encoding="utf-8")
                report["writes"].append(str(codex_path))
        else:
            codex_path.parent.mkdir(parents=True, exist_ok=True)
            codex_path.write_text(
                "# Generated by H05; project-scoped only.\n" + block, encoding="utf-8")
            report["writes"].append(str(codex_path))

    # 3) Local-only worker policy.
    policy_path = project / ".agenthub_personal" / "worker_policy.json"
    if policy_path.is_file() and not force:
        report["conflicts"].append({
            "code": "WORKER_POLICY_EXISTS", "file": str(policy_path),
            "detail": "existing project policy kept; use --force to replace with local-only policy",
        })
    else:
        write_json(policy_path, _project_policy(project, leader_client))
        report["writes"].append(str(policy_path))

    # 4) CLI wrapper and adapter docs.
    cli_dir = project / "cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    (cli_dir / "agenthub_cli.py").write_text(_cli_py(), encoding="utf-8")
    (cli_dir / "agenthub-controller.cmd").write_text(_cli_wrapper(profile), encoding="utf-8")
    report["writes"].extend([str(cli_dir / "agenthub_cli.py"),
                             str(cli_dir / "agenthub-controller.cmd")])
    (project / "project_profile.json").write_text(
        json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (project / "leader_task_template.json").write_text(
        json.dumps(_task_template(project), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (project / "LEADER_ADAPTER.md").write_text(_adapter_markdown(profile, leader_client),
                                               encoding="utf-8")
    report["writes"].extend([str(project / "project_profile.json"),
                             str(project / "leader_task_template.json"),
                             str(project / "LEADER_ADAPTER.md")])

    for entry in report["global_scans"]:
        after = sha256_file(Path(entry["path"]))
        entry["sha256_after"] = after
        entry["unchanged"] = after == entry["sha256_before"]
    report["status"] = "CONFIG_GENERATED" if not any(
        item["code"] == "LEGACY_GATEWAY_BINDING" for item in report["conflicts"]) else "CONFIG_CONFLICT"
    report["server_config"] = config
    write_json(project / "CONFIG_REPORT.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--python", default=None)
    parser.add_argument("--client", default="generic",
                        choices=["codex", "antigravity", "generic", "deepseek", "doubao"])
    parser.add_argument("--replace-legacy", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    leader_client = "cli" if args.client in {"deepseek", "doubao"} else args.client
    try:
        root = validate_root(args.root)
        python_exe = select_python(args.python)
        report = generate(Path(args.project), root, python_exe, leader_client,
                          replace_legacy=args.replace_legacy, force=args.force)
    except H05Error as exc:
        print(json.dumps({"status": "CONFIG_BLOCKED", "code": exc.code,
                          "message": str(exc), "detail": exc.detail},
                         ensure_ascii=False, indent=2))
        return 2
    print(json.dumps({"status": report["status"], "project": report["project"],
                      "writes": report["writes"], "conflicts": report["conflicts"],
                      "global_scans": report["global_scans"]},
                     ensure_ascii=False, indent=2))
    return 0 if report["status"] == "CONFIG_GENERATED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
