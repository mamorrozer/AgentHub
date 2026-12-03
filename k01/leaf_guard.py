"""Leaf-worker guardrails.

A K01 Worker is a *leaf*: it executes exactly one prepared step.  It may not
plan, decompose, delegate, spawn another agent or call an orchestration MCP
server.  The guard is enforced twice:

* before launch, through the system prompt and ``--tools`` /
  ``--disallowedTools`` / ``--strict-mcp-config``;
* after the stream is complete, by inspecting every tool call the client
  actually emitted.  A violation rejects the result even if artifacts exist.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

LEAF_SYSTEM_PROMPT = """你是 AgentHub 的叶子 Worker（leaf worker），不是 Leader，也不是规划器。

硬性约束：
1. 只执行本条任务说明中的一个已定义步骤，不拆解计划、不新增阶段、不写计划文档。
2. 禁止创建或调用任何子 Agent、Task/Agent 工具、工作流、Skill 或 AgentHub Controller/MCP 工具。
3. 禁止请求人工审批、禁止修改任务说明以外的目标、禁止扩大范围。
4. 只允许在指定工作目录内创建或修改文件；声明产物必须写到该目录下的确切相对路径。
5. 不读取或输出任何凭据、令牌、Cookie、私钥或账号文件。
6. 完成后直接给出结果摘要：修改的文件、执行的检查、未完成事项。
"""

_RECURSION_TOOLS = {"Task", "Agent", "Subagent", "Workflow", "Skill", "TeamCreate", "SendMessage"}
_RECURSION_PREFIXES = ("mcp__", "mcp_")
_RECURSION_TEXT = re.compile(
    r"(?i)(调用\s*agenthub|create_task\s*\(|dispatch_batch\s*\(|"
    r"启动(一个)?(新的)?(子)?agent|spawn\s+(a\s+)?subagent)"
)


def is_recursive_tool(name):
    text = str(name or "")
    if text in _RECURSION_TOOLS:
        return True
    return any(text.startswith(prefix) for prefix in _RECURSION_PREFIXES)


def forbidden_tool_names(config):
    configured = set((config.get("disallowed_tools") or []))
    return sorted(configured | _RECURSION_TOOLS)


def build_system_prompt(config, *, work_dir, expected_artifacts):
    """Deterministic prompt additions; no task content is inferred here."""
    artifacts = ", ".join(
        entry.get("path") if isinstance(entry, dict) else str(entry)
        for entry in (expected_artifacts or [])
    ) or "(none declared)"
    tools = ", ".join(str(name) for name in (config.get("allowed_tools") or []))
    extra = [
        "",
        "本次派发的边界：",
        "- 工作目录（唯一可写根）：%s" % work_dir,
        "- 允许使用的工具：%s" % tools,
        "- 必须交付的产物：%s" % artifacts,
        "- 允许追加目录：%s" % (", ".join(config.get("write_policy", {}).get("allow_add_dirs") or [])
                              or "无"),
    ]
    return LEAF_SYSTEM_PROMPT + "\n".join(extra) + "\n"


def _normalized(path):
    return str(path or "").replace("\\", "/")


def tool_paths(event):
    """Yield (tool_name, raw_path) from one tool_use event."""
    if not isinstance(event, dict) or event.get("type") != "tool_use":
        return
    name = str(event.get("name") or "")
    payload = event.get("input") if isinstance(event.get("input"), dict) else {}
    for key in ("file_path", "notebook_path", "path"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            yield name, value


def path_within(root, value):
    """Resolve a client-reported path against ``root`` without touching disk."""
    root_posix = _normalized(root).rstrip("/")
    candidate = _normalized(value)
    if not candidate:
        return False
    if re.match(r"^[A-Za-z]:/", candidate) or candidate.startswith("/"):
        absolute = candidate
    else:
        absolute = root_posix + "/" + candidate
    parts = []
    for part in absolute.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return False
            parts.pop()
            continue
        parts.append(part)
    normalized = "/".join(parts)
    lower_root = "/".join(p.lower() for p in root_posix.split("/") if p)
    lower_norm = normalized.lower()
    return lower_norm == lower_root or lower_norm.startswith(lower_root + "/")


def inspect_tool_events(events, *, work_dir, config):
    """Return violations found in emitted tool calls."""
    violations = []
    allow_add = config.get("write_policy", {}).get("allow_add_dirs") or []
    roots = [work_dir] + list(allow_add)
    for event in events or []:
        if not isinstance(event, dict) or event.get("type") != "tool_use":
            continue
        name = str(event.get("name") or "")
        if is_recursive_tool(name):
            violations.append({"code": "LEAF_RECURSION_REFUSED", "tool": name,
                               "detail": "leaf worker called a recursive/orchestration tool"})
            continue
        payload = event.get("input") if isinstance(event.get("input"), dict) else {}
        command = payload.get("command")
        if isinstance(command, str) and _RECURSION_TEXT.search(command):
            violations.append({"code": "LEAF_RECURSION_REFUSED", "tool": name,
                               "detail": "leaf worker tried to invoke AgentHub orchestration"})
            continue
        if name in {"Write", "Edit", "NotebookEdit", "MultiEdit"}:
            raw = next((p for _, p in tool_paths(event)), None)
            if raw is None:
                violations.append({"code": "WRITE_PATH_UNKNOWN", "tool": name,
                                   "detail": "write tool emitted no path"})
                continue
            if not any(path_within(root, raw) for root in roots):
                violations.append({"code": "PATH_ESCAPE_REFUSED", "tool": name,
                                   "path": raw, "detail": "write outside the declared work roots"})
                continue
            relative = _normalized(raw)
            if re.match(r"^[A-Za-z]:/", relative) or relative.startswith("/"):
                for root in roots:
                    root_posix = _normalized(root).rstrip("/")
                    if relative.lower().startswith(root_posix.lower() + "/"):
                        relative = relative[len(root_posix) + 1:]
                        break
            if not _allowed_relative(relative, config):
                violations.append({"code": "WRITE_POLICY_REFUSED", "tool": name,
                                   "path": raw, "detail": "path is denied by write_policy"})
    return violations


def _allowed_relative(relative, config):
    policy = config.get("write_policy") or {}
    import fnmatch
    rel = str(relative).lstrip("/")
    if any(fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(rel, pattern.rstrip("/"))
           for pattern in (policy.get("deny") or [])):
        return False
    allow = policy.get("allow") or ["**"]
    return any(fnmatch.fnmatch(rel, pattern) for pattern in allow)


def artifact_relative(path):
    return PurePosixPath(_normalized(path)).as_posix()
