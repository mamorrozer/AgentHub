"""
Token-Saver: Reusable, cross-project, low-token Dynamic Workflow for Antigravity.

Uses only verified Antigravity `run_workflow` primitives:
  args, CONVERSATION_ID, STEP_INDEX, WORKSPACES,
  log, phase, agent, parallel, pipeline, trajectory
"""

import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


SUPPORTED_RUNTIME_MODELS: Tuple[str, ...] = ("flash_lite", "flash", "pro")
RISK_RANK: Dict[str, int] = {"low": 0, "medium": 1, "high": 2}

MANDATORY_SECURITY_LOCKS: Dict[str, bool] = {
    "allow_inherit_model": False,
    "allow_claude": False,
    "require_user_approval_for_claude": True,
    "forbid_codex": True,
    "forbid_swarm": True,
    "restrict_to_workdir": True,
    "restrict_workdir_to_workspaces": True,
    "forbid_privilege_escalation": True,
    "require_evidence_for_pass": True,
    "force_strict_file_hashing_for_scoped_or_high_risk": True,
}

HARD_LIMIT_CEILINGS: Dict[str, int] = {
    "hard_max_concurrency": 4,
    "hard_max_repair_rounds": 3,
    "hard_max_agent_calls": 16,
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": "1.1.1",
    "default_mode": "balanced",
    "mode_aliases": {
        "经济": "economy",
        "均衡": "balanced",
        "高质量": "high_quality",
        "economy": "economy",
        "balanced": "balanced",
        "high_quality": "high_quality",
    },
    "allowed_models": ["flash_lite", "flash", "pro"],
    "security": {
        "allow_inherit_model": False,
        "allow_claude": False,
        "require_user_approval_for_claude": True,
        "forbid_codex": True,
        "forbid_swarm": True,
        "restrict_to_workdir": True,
        "restrict_workdir_to_workspaces": True,
        "forbid_privilege_escalation": True,
        "require_evidence_for_pass": True,
        "force_strict_file_hashing_for_scoped_or_high_risk": True,
    },
    "limits": {
        "default_max_concurrency": 2,
        "hard_max_concurrency": 4,
        "default_max_repair_rounds": 2,
        "hard_max_repair_rounds": 3,
        "default_max_agent_calls": 8,
        "hard_max_agent_calls": 16,
        "default_max_context_chars": 12000,
        "default_max_file_preview_chars": 2400,
        "default_max_tree_entries": 60,
        "default_verify_timeout_sec": 120,
        "default_max_evidence_chars": 3000,
        "default_file_hash_mode": "strict",
        "stop_on_repeated_root_cause": True,
    },
    "deterministic_route": {
        "enabled": True,
        "allow_zero_agent_calls": True,
        "force_review_on_high_risk": True,
    },
    "repair_policy": {
        "initial_model": "flash",
        "escalate_to_pro_on_round": 2,
        "escalate_on_high_risk": True,
        "escalate_on_high_quality": True,
        "escalate_on_high_severity": True,
        "forbid_claude": True,
    },
    "modes": {
        "economy": {
            "limits_override": {
                "max_concurrency": 2,
                "max_repair_rounds": 1,
                "max_agent_calls": 5,
            },
            "routes": {
                "simple": {
                    "strategy": "single",
                    "executor_model": "flash_lite",
                    "reviewer_model": "flash",
                    "require_review": False,
                },
                "normal": {
                    "strategy": "execute_review",
                    "executor_model": "flash",
                    "reviewer_model": "flash",
                    "require_review": False,
                },
                "complex": {
                    "strategy": "plan_execute_review",
                    "planner_model": "flash",
                    "executor_model": "flash",
                    "reviewer_model": "flash",
                    "require_review": True,
                    "max_subtasks": 3,
                },
            },
        },
        "balanced": {
            "limits_override": {
                "max_concurrency": 2,
                "max_repair_rounds": 2,
                "max_agent_calls": 8,
            },
            "routes": {
                "simple": {
                    "strategy": "single",
                    "executor_model": "flash_lite",
                    "reviewer_model": "flash",
                    "require_review": False,
                },
                "normal": {
                    "strategy": "execute_review",
                    "executor_model": "flash",
                    "reviewer_model": "flash",
                    "require_review": True,
                },
                "complex": {
                    "strategy": "plan_execute_review",
                    "planner_model": "pro",
                    "executor_model": "flash",
                    "reviewer_model": "pro",
                    "require_review": True,
                    "max_subtasks": 4,
                },
            },
        },
        "high_quality": {
            "limits_override": {
                "max_concurrency": 2,
                "max_repair_rounds": 2,
                "max_agent_calls": 12,
            },
            "routes": {
                "simple": {
                    "strategy": "single",
                    "executor_model": "flash",
                    "reviewer_model": "pro",
                    "require_review": True,
                },
                "normal": {
                    "strategy": "execute_review",
                    "executor_model": "flash",
                    "reviewer_model": "pro",
                    "require_review": True,
                },
                "complex": {
                    "strategy": "plan_execute_review",
                    "planner_model": "pro",
                    "executor_model": "flash",
                    "reviewer_model": "pro",
                    "require_review": True,
                    "max_subtasks": 5,
                },
            },
        },
    },
    "high_risk_policy": {
        "force_review": True,
        "reviewer_model": "pro",
        "planner_model": "pro",
        "upgrade_simple_executor_to": "flash",
        "require_security_audit": True,
    },
    "routing_heuristics": {
        "benign_exclusions": [
            r"token-saver",
            r"token_saver",
            r"低\s*token",
            r"省\s*token",
            r"token\s*消耗",
            r"token\s*budget",
            r"token\s*usage",
            r"token\s*limit",
            r"token\s*count",
            r"tokenization",
            r"tokenizer",
            r"authorship",
            r"权限说明",
            r"安全文档",
        ],
        "high_risk_patterns": [
            r"\b(?:auth|authentication|authorization|oauth|jwt|rbac|acl)\b",
            r"\b(?:secret|credential|password|crypto|encryption|vulnerability)\b",
            r"\b(?:access[-_\s]token|refresh[-_\s]token|api[-_\s]key|auth[-_\s]token|bearer[-_\s]token|jwt[-_\s]token)\b",
            r"\b(?:database\s+schema|drop\s+table|production\s+deploy|privilege\s+escalation|sandbox\s+escape)\b",
            r"\b(?:payment|billing|delete\s+(?:prod|production|database|table|all\s+users))\b",
        ],
        "high_risk_keywords": [
            "authentication", "authorization", "oauth", "jwt", "rbac", "acl",
            "credential", "password", "encryption", "vulnerability",
            "database schema", "drop table", "production deploy",
            "payment", "billing", "privilege escalation",
            "权限控制", "权限校验", "权限边界", "鉴权", "身份认证", "密钥", "加密",
            "漏洞", "数据库迁移", "生产环境", "生产部署", "支付", "提权", "沙箱逃逸",
        ],
        "complex_keywords": [
            "architecture", "refactor", "cross-module", "multi-file", "pipeline",
            "workflow", "orchestrate", "distributed", "concurrency", "async",
            "end-to-end", "integration", "performance optimization", "redesign",
            "架构", "重构", "跨模块", "多文件", "并发", "异步",
            "端到端", "集成", "性能优化", "重新设计",
        ],
        "simple_keywords": [
            "typo", "rename", "comment", "docstring", "format", "readme",
            "changelog", "single function", "one file", "small fix", "explain",
            "summarize", "错别字", "重命名", "注释", "格式化",
            "单文件", "小修", "解释", "总结",
        ],
        "parallel_workspace_mode": "inherit",
    },
    "context_scan": {
        "ignore_dirs": [
            ".git", "node_modules", "__pycache__", ".venv", "venv",
            "dist", "build", "target", ".next", ".cache", ".idea", ".vscode",
        ],
        "reusable_asset_names": [
            "README.md", "Makefile", "package.json", "pyproject.toml",
            "Cargo.toml", "go.mod", "pom.xml", "CMakeLists.txt",
        ],
        "reusable_dir_names": [
            "tests", "test", "scripts", "tools", "docs", "examples",
        ],
    },
    "agenthub_backend": {
        "enabled": True,
        "default_execution_backend": "hybrid",
        "supported_backends": ["antigravity_native", "agenthub", "hybrid"],
        "agenthub_root": str(Path(__file__).resolve().parents[1]),
        "external_workers": ["local"],
        "allow_codex_worker": False,
        "forbid_recursive_planning": True,
        "max_planning_depth": 1,
        "max_handoff_chars": 2400,
    },
}


# ---------------------------------------------------------------------------
# Compact JSON Schemas (keep intermediate agent outputs minimal and strict)
# ---------------------------------------------------------------------------

PLAN_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "needs_user_input": {"type": "boolean"},
        "missing_inputs": {"type": "array", "items": {"type": "string"}},
        "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
        "reusable_assets_to_use": {"type": "array", "items": {"type": "string"}},
        "subtasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "goal": {"type": "string"},
                    "owned_paths": {"type": "array", "items": {"type": "string"}},
                    "read_only": {"type": "boolean"},
                },
                "required": ["id", "goal", "owned_paths", "read_only"],
            },
        },
        "risk_notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "needs_user_input",
        "missing_inputs",
        "acceptance_criteria",
        "subtasks",
    ],
}

EXEC_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["DONE", "NEEDS_INPUT", "BLOCKED"]},
        "summary": {"type": "string"},
        "missing_inputs": {"type": "array", "items": {"type": "string"}},
        "files_modified": {"type": "array", "items": {"type": "string"}},
        "reused_assets": {"type": "array", "items": {"type": "string"}},
        "checks_noted": {"type": "array", "items": {"type": "string"}},
        "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
        "criteria_evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "criterion": {"type": "string"},
                    "status": {"type": "string", "enum": ["VERIFIED", "UNVERIFIED", "FAILED"]},
                    "evidence": {"type": "string"},
                },
                "required": ["criterion", "status", "evidence"],
            },
        },
        "notes": {"type": "string"},
    },
    "required": ["status", "summary", "files_modified"],
}

REVIEW_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "NEEDS_FIX", "BLOCKED"]},
        "passed_criteria": {"type": "array", "items": {"type": "string"}},
        "failed_criteria": {"type": "array", "items": {"type": "string"}},
        "criteria_evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "criterion": {"type": "string"},
                    "status": {"type": "string", "enum": ["VERIFIED", "UNVERIFIED", "FAILED"]},
                    "evidence": {"type": "string"},
                },
                "required": ["criterion", "status", "evidence"],
            },
        },
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "file": {"type": "string"},
                    "message": {"type": "string"},
                },
                "required": ["category", "severity", "message"],
            },
        },
        "security_findings": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["verdict", "passed_criteria", "failed_criteria", "issues", "summary"],
}


# ---------------------------------------------------------------------------
# Runtime Environment Helpers & Immutable Security Config Enforcement
# ---------------------------------------------------------------------------

def get_runtime_context() -> Tuple[Dict[str, Any], Tuple[str, ...], str, Any]:
    """Read Antigravity runtime bindings safely with defaults for static/test use."""
    try:
        raw_args = args  # noqa: F821
    except NameError:
        raw_args = {}
    try:
        raw_ws = WORKSPACES  # noqa: F821
    except NameError:
        raw_ws = ()
    try:
        conv_id = CONVERSATION_ID  # noqa: F821
    except NameError:
        conv_id = ""
    try:
        step_idx = STEP_INDEX  # noqa: F821
    except NameError:
        step_idx = None

    safe_args = dict(raw_args) if isinstance(raw_args, dict) else {}
    safe_ws = tuple(str(w) for w in raw_ws) if raw_ws else ()
    return safe_args, safe_ws, str(conv_id or ""), step_idx


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge override onto a copy of base."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def enforce_mandatory_security(cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """
    Re-lock non-negotiable security controls so external config.json cannot weaken them.
    Returns (hardened_config, warnings).
    """
    hardened = copy.deepcopy(cfg)
    warnings: List[str] = []

    sec = hardened.setdefault("security", {})
    for key, locked_val in MANDATORY_SECURITY_LOCKS.items():
        if key in sec and sec[key] != locked_val:
            warnings.append(
                f"External config attempted to override locked security.{key}={sec[key]}; forced back to {locked_val}."
            )
        sec[key] = locked_val

    raw_allowed = hardened.get("allowed_models")
    if not isinstance(raw_allowed, list) or set(raw_allowed) != set(SUPPORTED_RUNTIME_MODELS):
        warnings.append(
            "External config modified allowed_models; "
            f"enforced supported runtime tiers {list(SUPPORTED_RUNTIME_MODELS)}."
        )
    hardened["allowed_models"] = list(SUPPORTED_RUNTIME_MODELS)

    lim = hardened.setdefault("limits", {})
    for key, cap in HARD_LIMIT_CEILINGS.items():
        raw_v = lim.get(key, cap)
        try:
            parsed_v = int(raw_v)
        except (TypeError, ValueError):
            parsed_v = cap
        if parsed_v > cap or parsed_v < 1:
            warnings.append(
                f"External config limits.{key}={raw_v} out of range [1..{cap}]; clamped."
            )
        lim[key] = max(1, min(cap, parsed_v))

    hr = hardened.setdefault("high_risk_policy", {})
    if hr.get("force_review") is False:
        warnings.append("External config attempted high_risk_policy.force_review=false; forced to true.")
    hr["force_review"] = True
    if hr.get("reviewer_model") != "pro":
        warnings.append("External config attempted non-pro high_risk_policy.reviewer_model; forced to 'pro'.")
    hr["reviewer_model"] = "pro"
    if hr.get("require_security_audit") is False:
        warnings.append("External config attempted high_risk_policy.require_security_audit=false; forced to true.")
    hr["require_security_audit"] = True

    rp = hardened.setdefault("repair_policy", {})
    if rp.get("forbid_claude") is False:
        warnings.append("External config attempted repair_policy.forbid_claude=false; forced to true.")
    rp["forbid_claude"] = True

    det = hardened.setdefault("deterministic_route", {})
    if det.get("force_review_on_high_risk") is False:
        warnings.append("External config attempted deterministic_route.force_review_on_high_risk=false; forced to true.")
    det["force_review_on_high_risk"] = True

    return hardened, warnings


def load_agenthub_backend() -> Optional[Any]:
    """Dynamically load sibling agenthub_backend.py if present."""
    try:
        script_file = globals().get("__file__")
        base_dir = Path(str(script_file)).resolve().parent if script_file else Path.cwd()
        candidate = base_dir / "agenthub_backend.py"
        if not candidate.is_file():
            return None
        import importlib.util

        spec = importlib.util.spec_from_file_location("token_saver_agenthub_backend", str(candidate))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


_TOKEN_SAVER_MODULE_CACHE: Dict[str, Any] = {}


def as_bool(value: Any) -> bool:
    """Parse JSON/CLI booleans without treating the string "false" as true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def load_token_saver_module(name: str) -> Optional[Any]:
    """Load a sibling token_saver module without requiring package installation."""
    if name in _TOKEN_SAVER_MODULE_CACHE:
        return _TOKEN_SAVER_MODULE_CACHE[name]
    try:
        script_file = globals().get("__file__")
        base_dir = Path(str(script_file)).resolve().parent if script_file else Path.cwd()
        candidate = base_dir / f"{name}.py"
        if not candidate.is_file():
            return None
        import importlib.util

        spec = importlib.util.spec_from_file_location(f"token_saver_{name}", str(candidate))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _TOKEN_SAVER_MODULE_CACHE[name] = mod
        return mod
    except Exception:
        return None


def load_config(
    explicit_path: Optional[str],
    workdir: Optional[Path],
    workspaces: Tuple[str, ...],
) -> Tuple[Dict[str, Any], str, List[str]]:
    """
    Locate config.json (preferring explicit_path and script-sibling config before workdir)
    and enforce mandatory security invariants.
    """
    candidates: List[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))

    script_file = globals().get("__file__")
    if script_file:
        candidates.append(Path(str(script_file)).resolve().parent / "config.json")

    if workdir is not None:
        candidates.append(workdir / "config.json")
        candidates.append(workdir / "token-saver" / "config.json")

    for ws in workspaces:
        ws_path = Path(ws)
        candidates.append(ws_path / "token-saver" / "config.json")
        candidates.append(ws_path / "Anti" / "token-saver" / "config.json")

    for candidate in candidates:
        try:
            if candidate.is_file():
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    merged = deep_merge(DEFAULT_CONFIG, data)
                    hardened, warnings = enforce_mandatory_security(merged)
                    return hardened, str(candidate.resolve()), warnings
        except Exception:
            continue

    hardened, warnings = enforce_mandatory_security(copy.deepcopy(DEFAULT_CONFIG))
    return hardened, "<embedded:DEFAULT_CONFIG>", warnings


# ---------------------------------------------------------------------------
# Safety, Path & Policy Validation
# ---------------------------------------------------------------------------

def is_path_within(child: Path, parent: Path) -> bool:
    """Return True if resolved child is equal to or inside resolved parent."""
    try:
        child_res = child.resolve()
        parent_res = parent.resolve()
        child_res.relative_to(parent_res)
        return True
    except Exception:
        return False


def normalize_rel_path(raw_path: str, workdir: Path) -> Optional[str]:
    """Normalize a relative or workspace-contained path; return None on escape/invalid."""
    text = str(raw_path or "").strip()
    if not text:
        return None
    candidate = Path(text)
    if candidate.is_absolute():
        if not is_path_within(candidate, workdir):
            return None
        rel = candidate.resolve().relative_to(workdir.resolve())
    else:
        joined = workdir / candidate
        if not is_path_within(joined, workdir):
            return None
        rel = joined.resolve().relative_to(workdir.resolve())

    posix_rel = rel.as_posix()
    return "." if posix_rel in ("", ".") else posix_rel


def paths_conflict(path_a: str, path_b: str) -> bool:
    """Return True if two normalized relative paths overlap or contain one another (for write locks)."""
    if path_a == "." or path_b == ".":
        return True
    if path_a == path_b:
        return True
    return path_a.startswith(path_b + "/") or path_b.startswith(path_a + "/")


def is_path_allowed(target_path: str, allowed_prefix: str) -> bool:
    """
    Asymmetric containment check: target_path is permitted ONLY if it equals
    or resides INSIDE allowed_prefix (parent directories of allowed_prefix return False).
    """
    if allowed_prefix == ".":
        return True
    if target_path == ".":
        return False
    return target_path == allowed_prefix or target_path.startswith(allowed_prefix + "/")


def command_arguments(command: str) -> List[str]:
    """Parse a single executable invocation; shell syntax is never supported."""
    if not command or any(c in command for c in "\r\n\x00&|<>`$"):
        raise ValueError("Empty command or shell syntax is not allowed.")
    if os.name == "nt":
        # shlex's non-POSIX mode preserves Windows path separators.
        parts = shlex.split(command, posix=False)
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
        if any('"' in p for p in parts):
            raise ValueError("Ambiguous Windows quoting.")
    else:
        parts = shlex.split(command, posix=True)
    if not parts or not parts[0] or parts[0].startswith('-'):
        raise ValueError("Executable must be explicit.")
    return parts


def check_command_safety(command: str, forbid_codex: bool, forbid_priv: bool) -> Optional[str]:
    """Reject commands attempting forbidden tool usage or privilege escalation."""
    low = command.lower()
    try:
        parts = command_arguments(command)
    except ValueError as exc:
        return str(exc)
    # Both path separators are recognised irrespective of the current OS.
    executable = parts[0].replace('\\', '/').rsplit('/', 1)[-1].lower()
    if executable in {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "sh", "bash", "zsh"}:
        return "Shell executables are not allowed."
    if forbid_codex and executable in {"codex", "codex.exe", "codex.cmd", "codex.bat", "codex.ps1"}:
        return "Forbidden tool 'codex' detected in command."
    resolved = shutil.which(parts[0])
    if forbid_codex and resolved:
        resolved_name = os.path.basename(os.path.realpath(resolved)).lower()
        if resolved_name in {"codex", "codex.exe", "codex.cmd", "codex.bat", "codex.ps1"}:
            return "Forbidden tool 'codex' detected in executable."
    if os.name == "nt" and executable.endswith((".cmd", ".bat")):
        return "Windows batch scripts require a shell and are not allowed."
    # Python is an interpreter, not a safe command by itself.  Permit only
    # its standard-library unittest entry point so Token-Saver can run real
    # local checks without also allowing arbitrary scripts, -c payloads, or
    # lookalike modules such as `python -m codex`.
    stem = executable[:-4] if executable.endswith(".exe") else executable
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", stem):
        args = parts[1:]
        module_at = next((i for i, value in enumerate(args) if value == "-m"), -1)
        if module_at < 0 or module_at + 1 >= len(args) or args[module_at + 1] != "unittest":
            return "Python commands are restricted to `-m unittest` execution."
        if any(value in {"-c", "-m"} for value in args[:module_at]):
            return "Python command contains an ambiguous execution mode."
        allowed_prefix_flags = {"-B", "-E", "-I", "-O", "-OO", "-P", "-s", "-S", "-u", "-v", "-V", "-W"}
        i = 0
        while i < module_at:
            flag = args[i]
            if flag in {"-X", "-W"}:
                if i + 1 >= module_at:
                    return "Python command has an incomplete interpreter option."
                i += 2
                continue
            if flag not in allowed_prefix_flags:
                return "Python command has an unsupported interpreter option."
            i += 1
    if forbid_priv:
        priv_patterns = [
            r"\bsudo\b",
            r"\bsu\s+-",
            r"\brunas\b",
            r"\bgsudo\b",
            r"rm\s+-rf\s+/(?:\s|$)",
            r"\bformat\s+[a-z]:",
            r"\bmkfs\b",
        ]
        for pat in priv_patterns:
            if re.search(pat, low):
                return "Forbidden privilege-escalation or destructive command pattern detected."
    return None


def contains_forbidden_directive(text: str, pattern: str) -> bool:
    """Detect explicit execution directives without falsely blocking negative rules."""
    low = text.lower()
    neg_ctx = (
        r"(?:不使用|禁止使用|禁止调用|禁止|不要|不得|never|forbid|forbidden|disallow|without|no)\s+"
        + pattern
    )
    cleaned = re.sub(neg_ctx, " ", low)
    return bool(re.search(r"\b" + pattern + r"\b", cleaned))


def clamp_int(value: Any, default_val: int, min_val: int, max_val: int) -> int:
    """Parse integer limit safely and clamp within [min_val, max_val]."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default_val
    return max(min_val, min(max_val, parsed))


def normalize_command_list(raw_val: Any) -> List[str]:
    """Normalize string or list command inputs to stripped non-empty command strings."""
    if not raw_val:
        return []
    if isinstance(raw_val, str):
        items = [raw_val]
    elif isinstance(raw_val, (list, tuple)):
        items = list(raw_val)
    else:
        items = [str(raw_val)]
    return [str(c).strip() for c in items if str(c or "").strip()]


def validate_inputs_and_policy(
    raw_args: Dict[str, Any],
    workspaces: Tuple[str, ...],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Validate args, load hardened config, enforce hard security/quota policies.
    Returns (validated_ctx, early_error_report).
    """
    task = str(raw_args.get("task") or "").strip()
    raw_workdir = str(
        raw_args.get("workdir")
        or (workspaces[0] if workspaces else os.getcwd())
    ).strip()

    workdir_path = Path(raw_workdir)
    if not workdir_path.exists() or not workdir_path.is_dir():
        return None, build_terminal_report(
            status="NEEDS_INPUT",
            summary="Missing or invalid workdir; refusing to guess project path.",
            missing_inputs=["Valid existing directory path for 'workdir'."],
            workdir=raw_workdir,
        )
    workdir_resolved = workdir_path.resolve()

    explicit_cfg = raw_args.get("config_path")
    config, config_source, config_warnings = load_config(
        str(explicit_cfg) if explicit_cfg else None,
        workdir_resolved,
        workspaces,
    )
    sec = config.get("security", {})

    if not task:
        return None, build_terminal_report(
            status="NEEDS_INPUT",
            summary="Missing required 'task' argument; stopped without invoking any model.",
            missing_inputs=["Non-empty 'task' description."],
            workdir=str(workdir_resolved),
            config_source=config_source,
            extra={"config_security_warnings": config_warnings} if config_warnings else None,
        )

    if sec.get("restrict_workdir_to_workspaces", True) and workspaces:
        in_ws = any(is_path_within(workdir_resolved, Path(ws)) for ws in workspaces)
        if not in_ws:
            return None, build_terminal_report(
                status="BLOCKED_POLICY",
                summary="Target workdir is outside active Antigravity WORKSPACES.",
                policy_violations=[
                    f"workdir '{workdir_resolved}' is outside WORKSPACES {list(workspaces)}."
                ],
                workdir=str(workdir_resolved),
                config_source=config_source,
                extra={"config_security_warnings": config_warnings} if config_warnings else None,
            )

    policy_violations: List[str] = []
    allowed_models = set(config.get("allowed_models", list(SUPPORTED_RUNTIME_MODELS)))

    for field_name in ("model", "model_override", "preferred_model", "engine", "type_name"):
        val = str(raw_args.get(field_name) or "").strip()
        if not val:
            continue
        low_val = val.lower()
        if sec.get("forbid_codex", True) and "codex" in low_val:
            policy_violations.append(f"Codex is forbidden ('{field_name}={val}').")
        if "claude" in low_val:
            approved = as_bool(raw_args.get("claude_approved", False))
            if not (sec.get("allow_claude", False) and approved):
                policy_violations.append(
                    "Claude is disabled without explicit user approval and is not among "
                    "Antigravity run_workflow model tiers (flash_lite, flash, pro)."
                )
        if low_val == "inherit" and not sec.get("allow_inherit_model", False):
            policy_violations.append(
                "Inheriting the expensive main conversation model is disabled by policy."
            )
        if field_name in ("model", "model_override", "preferred_model") and low_val not in allowed_models:
            policy_violations.append(
                f"Model '{val}' is not in allowed_models {sorted(allowed_models)}."
            )

    if sec.get("forbid_swarm", True) and as_bool(raw_args.get("use_swarm", False)):
        policy_violations.append("Swarm mode is forbidden by Token-Saver policy.")

    backend_cfg = config.get("agenthub_backend", {})
    requested_backend = str(raw_args.get("execution_backend")
                            or backend_cfg.get("default_execution_backend", "antigravity_native")).strip().lower()
    codex_approved = as_bool(raw_args.get("codex_approved", False))
    # H01/H03 contract: forbid_codex is mandatory; a Hybrid allow plus a
    # per-run explicit approval is the only path to a Controller handoff.
    agenthub_root_auth = str(
        raw_args.get("agenthub_root")
        or backend_cfg.get("agenthub_root")
        or Path(__file__).resolve().parents[1]
    ).strip()
    auth_bridge = load_token_saver_module("auth_bridge")
    if auth_bridge is None:
        codex_authorization = {
            "schema": "agenthub.token-saver.codex-authorization/1",
            "allowed": False,
            "code": "AUTH_BRIDGE_MISSING",
            "reason": "auth_bridge.py could not be loaded; Codex stays forbidden",
            "auth_source": "FAIL_CLOSED",
            "origin": "token_saver",
            "entrypoint": "hybrid",
        }
    elif not as_bool(backend_cfg.get("enabled", True)):
        codex_authorization = {
            "schema": "agenthub.token-saver.codex-authorization/1",
            "allowed": False,
            "code": "HYBRID_BACKEND_DISABLED",
            "reason": "agenthub_backend.enabled=false blocks the Controller handoff",
            "auth_source": "FAIL_CLOSED",
            "origin": "token_saver",
            "entrypoint": "hybrid",
        }
    else:
        codex_authorization = auth_bridge.authorize_codex_handoff(
            agenthub_root=agenthub_root_auth,
            backend=requested_backend,
            explicit_approval=codex_approved,
            hybrid_allow=as_bool(backend_cfg.get("allow_codex_worker", False)),
            forbid=bool(sec.get("forbid_codex", True)),
            model=str(raw_args.get("codex_model") or "codex-local"),
            # H01 authorizes the real workspace project that Controller will
            # mutate; an omitted AgentHub-specific path must not turn into the
            # process CWD or an implicit default project.
            project=str(raw_args.get("agenthub_project") or raw_args.get("workdir") or ""),
            role="implement",
        )
    external_codex_enabled = bool(codex_authorization.get("allowed"))
    if sec.get("forbid_codex", True) and not external_codex_enabled and contains_forbidden_directive(task, "codex"):
        policy_violations.append(
            "Task requests Codex, which is forbidden by policy "
            "(Hybrid allow cannot override security.forbid_codex; codex_approved is required)."
        )

    if contains_forbidden_directive(task, "claude") and not (
        sec.get("allow_claude", False) and as_bool(raw_args.get("claude_approved", False))
    ):
        policy_violations.append(
            "Task requests Claude without user approval (and run_workflow only supports flash_lite/flash/pro)."
        )

    raw_mode = str(raw_args.get("mode") or config.get("default_mode", "balanced")).strip()
    aliases = config.get("mode_aliases", {})
    mode = aliases.get(raw_mode) or aliases.get(raw_mode.lower())
    if not mode or mode not in config.get("modes", {}):
        policy_violations.append(
            f"Unknown mode '{raw_mode}'. Expected one of: economy/经济, balanced/均衡, high_quality/高质量."
        )

    verify_commands: List[str] = []
    for cmd_str in normalize_command_list(raw_args.get("verify_commands")):
        err = check_command_safety(
            cmd_str,
            bool(sec.get("forbid_codex", True)),
            bool(sec.get("forbid_privilege_escalation", True)),
        )
        if err:
            policy_violations.append(f"Unsafe verify_command '{cmd_str}': {err}")
        else:
            verify_commands.append(cmd_str)

    deterministic_commands: List[str] = []
    for cmd_str in normalize_command_list(raw_args.get("deterministic_commands")):
        err = check_command_safety(
            cmd_str,
            bool(sec.get("forbid_codex", True)),
            bool(sec.get("forbid_privilege_escalation", True)),
        )
        if err:
            policy_violations.append(f"Unsafe deterministic_command '{cmd_str}': {err}")
        else:
            deterministic_commands.append(cmd_str)

    allowed_paths: Optional[List[str]] = None
    if raw_args.get("allowed_paths") is not None:
        raw_ap = raw_args.get("allowed_paths")
        if isinstance(raw_ap, str):
            raw_ap = [raw_ap]
        allowed_paths = []
        for item in raw_ap:
            norm = normalize_rel_path(str(item), workdir_resolved)
            if norm is None:
                policy_violations.append(f"allowed_paths entry escapes workdir: '{item}'.")
            else:
                allowed_paths.append(norm)

    focus_files: List[str] = []
    raw_ff = raw_args.get("focus_files") or []
    if isinstance(raw_ff, str):
        raw_ff = [raw_ff]
    for item in raw_ff:
        norm = normalize_rel_path(str(item), workdir_resolved)
        if norm is None:
            policy_violations.append(f"focus_files entry escapes workdir: '{item}'.")
        else:
            focus_files.append(norm)

    if policy_violations:
        return None, build_terminal_report(
            status="BLOCKED_POLICY",
            summary="Execution blocked by Token-Saver security/quota policy.",
            policy_violations=policy_violations,
            workdir=str(workdir_resolved),
            config_source=config_source,
            extra={"config_security_warnings": config_warnings} if config_warnings else None,
        )

    lim_cfg = config.get("limits", {})
    mode_lim = config["modes"][mode].get("limits_override", {})
    arg_lim = raw_args.get("limits") if isinstance(raw_args.get("limits"), dict) else {}

    limits = {
        "max_concurrency": clamp_int(
            arg_lim.get("max_concurrency", mode_lim.get("max_concurrency", lim_cfg.get("default_max_concurrency", 2))),
            lim_cfg.get("default_max_concurrency", 2),
            1,
            lim_cfg.get("hard_max_concurrency", 4),
        ),
        "max_repair_rounds": clamp_int(
            arg_lim.get("max_repair_rounds", mode_lim.get("max_repair_rounds", lim_cfg.get("default_max_repair_rounds", 2))),
            lim_cfg.get("default_max_repair_rounds", 2),
            0,
            lim_cfg.get("hard_max_repair_rounds", 3),
        ),
        "max_agent_calls": clamp_int(
            arg_lim.get("max_agent_calls", mode_lim.get("max_agent_calls", lim_cfg.get("default_max_agent_calls", 8))),
            lim_cfg.get("default_max_agent_calls", 8),
            1,
            lim_cfg.get("hard_max_agent_calls", 16),
        ),
        "max_context_chars": clamp_int(
            arg_lim.get("max_context_chars", lim_cfg.get("default_max_context_chars", 12000)),
            lim_cfg.get("default_max_context_chars", 12000),
            1000,
            40000,
        ),
        "max_file_preview_chars": clamp_int(
            arg_lim.get("max_file_preview_chars", lim_cfg.get("default_max_file_preview_chars", 2400)),
            lim_cfg.get("default_max_file_preview_chars", 2400),
            400,
            8000,
        ),
        "max_tree_entries": clamp_int(
            arg_lim.get("max_tree_entries", lim_cfg.get("default_max_tree_entries", 60)),
            lim_cfg.get("default_max_tree_entries", 60),
            10,
            200,
        ),
        "verify_timeout_sec": clamp_int(
            arg_lim.get("verify_timeout_sec", lim_cfg.get("default_verify_timeout_sec", 120)),
            lim_cfg.get("default_verify_timeout_sec", 120),
            5,
            600,
        ),
        "max_evidence_chars": clamp_int(
            arg_lim.get("max_evidence_chars", lim_cfg.get("default_max_evidence_chars", 3000)),
            lim_cfg.get("default_max_evidence_chars", 3000),
            500,
            12000,
        ),
        "stop_on_repeated_root_cause": bool(
            arg_lim.get("stop_on_repeated_root_cause", lim_cfg.get("stop_on_repeated_root_cause", True))
        ),
    }

    raw_criteria = raw_args.get("acceptance_criteria") or []
    if isinstance(raw_criteria, str):
        raw_criteria = [raw_criteria]
    acceptance_criteria = [str(c).strip() for c in raw_criteria if str(c).strip()]

    # Parse and validate criterion -> command bindings (criteria_checks)
    raw_cc = raw_args.get("criteria_checks")
    criteria_checks: Dict[str, List[str]] = {}
    if isinstance(raw_cc, dict):
        for crit_k, cmds_v in raw_cc.items():
            ck = str(crit_k or "").strip()
            if not ck:
                continue
            cmd_list = normalize_command_list(cmds_v)
            for c_item in cmd_list:
                err = check_command_safety(
                    c_item,
                    bool(sec.get("forbid_codex", True)),
                    bool(sec.get("forbid_privilege_escalation", True)),
                )
                if err:
                    policy_violations.append(f"Unsafe criteria_checks command '{c_item}': {err}")
            criteria_checks[ck] = cmd_list
    elif isinstance(raw_cc, list):
        for entry in raw_cc:
            if not isinstance(entry, dict):
                continue
            ck = str(entry.get("criterion") or "").strip()
            if not ck:
                continue
            cmd_list = normalize_command_list(entry.get("commands") or entry.get("command"))
            for c_item in cmd_list:
                err = check_command_safety(
                    c_item,
                    bool(sec.get("forbid_codex", True)),
                    bool(sec.get("forbid_privilege_escalation", True)),
                )
                if err:
                    policy_violations.append(f"Unsafe criteria_checks command '{c_item}': {err}")
            criteria_checks[ck] = cmd_list

    if policy_violations:
        return None, build_terminal_report(
            status="BLOCKED_POLICY",
            summary="Execution blocked by Token-Saver security/quota policy.",
            policy_violations=policy_violations,
            workdir=str(workdir_resolved),
            config_source=config_source,
            extra={"config_security_warnings": config_warnings} if config_warnings else None,
        )

    raw_hash_mode = str(raw_args.get("file_hash_mode") or lim_cfg.get("default_file_hash_mode", "strict")).strip().lower()
    if raw_hash_mode not in ("strict", "lightweight"):
        raw_hash_mode = "strict"

    type_name = str(raw_args.get("type_name") or "self").strip() or "self"
    deterministic_only = as_bool(raw_args.get("deterministic_only", False))

    ab_cfg = config.get("agenthub_backend", {})
    execution_backend = str(
        raw_args.get("execution_backend")
        or ab_cfg.get("default_execution_backend", "antigravity_native")
    ).strip().lower()
    supported_backends = tuple(ab_cfg.get("supported_backends") or ("antigravity_native", "agenthub", "hybrid"))
    if execution_backend not in supported_backends:
        return None, build_terminal_report(
            status="BLOCKED_POLICY",
            summary=f"Unsupported execution_backend '{execution_backend}'.",
            policy_violations=[
                f"execution_backend must be one of {list(supported_backends)}, got '{execution_backend}'."
            ],
            workdir=str(workdir_resolved),
            config_source=config_source,
            extra={"config_security_warnings": config_warnings} if config_warnings else None,
        )

    planning_depth = clamp_int(raw_args.get("planning_depth", 0), 0, 0, 4)
    max_planning_depth = clamp_int(ab_cfg.get("max_planning_depth", 1), 1, 0, 2)
    forbid_rec = bool(ab_cfg.get("forbid_recursive_planning", True))
    allow_sub_planning = not (forbid_rec and planning_depth >= max_planning_depth)
    if "allow_sub_planning" in raw_args and not raw_args.get("allow_sub_planning"):
        allow_sub_planning = False

    agenthub_root = str(
        raw_args.get("agenthub_root")
        or ab_cfg.get("agenthub_root")
        or Path(__file__).resolve().parents[1]
    ).strip()
    agenthub_project = raw_args.get("agenthub_project")
    if agenthub_project:
        ap_path = Path(str(agenthub_project)).resolve()
        if sec.get("restrict_to_workdir", True) and not is_path_within(ap_path, workdir_resolved):
            return None, build_terminal_report(
                status="BLOCKED_POLICY",
                summary="agenthub_project escapes target workdir.",
                policy_violations=[f"agenthub_project '{ap_path}' is outside workdir '{workdir_resolved}'."],
                workdir=str(workdir_resolved),
                config_source=config_source,
                extra={"config_security_warnings": config_warnings} if config_warnings else None,
            )
    external_workers = [
        str(w).strip().lower()
        for w in (raw_args.get("external_workers") or ab_cfg.get("external_workers") or ["doubao", "local", "antigravity"])
        if str(w).strip()
    ]
    if auth_bridge is not None:
        external_workers = auth_bridge.filter_external_workers(external_workers, external_codex_enabled)
    elif not external_codex_enabled:
        external_workers = [w for w in external_workers if "codex" not in w]

    if deterministic_only and not deterministic_commands and not verify_commands:
        return None, build_terminal_report(
            status="NEEDS_INPUT",
            summary="deterministic_only=True requires non-empty deterministic_commands or verify_commands.",
            missing_inputs=["At least one command in 'deterministic_commands' or 'verify_commands'."],
            workdir=str(workdir_resolved),
            config_source=config_source,
            extra={"config_security_warnings": config_warnings} if config_warnings else None,
        )

    return {
        "task": task,
        "workdir": workdir_resolved,
        "mode": mode,
        "config": config,
        "config_source": config_source,
        "config_security_warnings": config_warnings,
        "limits": limits,
        "acceptance_criteria": acceptance_criteria,
        "criteria_checks": criteria_checks,
        "verify_commands": verify_commands,
        "deterministic_commands": deterministic_commands,
        "deterministic_only": deterministic_only,
        "focus_files": focus_files,
        "allowed_paths": allowed_paths,
        "read_only": as_bool(raw_args.get("read_only", False)),
        "file_hash_mode": raw_hash_mode,
        "dry_run": as_bool(raw_args.get("dry_run", False)),
        "reuse_trajectory": as_bool(raw_args.get("reuse_trajectory", False)),
        "complexity_override": raw_args.get("complexity"),
        "risk_override": raw_args.get("risk"),
        "type_name": type_name,
        "execution_backend": execution_backend,
        "agenthub_root": agenthub_root,
        "agenthub_project": str(agenthub_project) if agenthub_project else None,
        "external_workers": external_workers,
        "codex_approved": codex_approved,
        "codex_authorization": codex_authorization,
        "max_handoff_chars": clamp_int(
            raw_args.get("max_handoff_chars", ab_cfg.get("max_handoff_chars", 2400)),
            2400,
            600,
            12000,
        ),
        "planning_depth": planning_depth,
        "allow_sub_planning": allow_sub_planning,
        "agenthub_executor": raw_args.get("agenthub_executor"),
    }, None


# ---------------------------------------------------------------------------
# Deterministic Adaptive Routing
# ---------------------------------------------------------------------------

def match_high_risk_signals(task: str, heuristics: Dict[str, Any]) -> List[str]:
    """
    Match high-risk signals using benign exclusions + word-bounded regexes + explicit keywords,
    avoiding false positives on phrases like 'Token-Saver' or '低 token'.
    """
    cleaned = task.lower()
    for excl in heuristics.get("benign_exclusions", []):
        try:
            cleaned = re.sub(excl, " ", cleaned, flags=re.IGNORECASE)
        except re.error:
            cleaned = cleaned.replace(excl.lower(), " ")

    hits: List[str] = []
    seen: Set[str] = set()

    for pat in heuristics.get("high_risk_patterns", []):
        try:
            for m in re.finditer(pat, cleaned, flags=re.IGNORECASE):
                tok = m.group(0).strip()
                if tok and tok not in seen:
                    seen.add(tok)
                    hits.append(tok)
        except re.error:
            continue

    for kw in heuristics.get("high_risk_keywords", []):
        kw_low = kw.lower().strip()
        if not kw_low or kw_low in seen:
            continue
        if re.fullmatch(r"[a-z0-9_.\- ]+", kw_low):
            matched = bool(re.search(r"\b" + re.escape(kw_low) + r"\b", cleaned))
        else:
            matched = kw_low in cleaned
        if matched:
            seen.add(kw_low)
            hits.append(kw)

    return hits


def dispatch_shape_for_route(route: Dict[str, Any]) -> Dict[str, Any]:
    """Describe the worker shape without changing routing.

    RC1.2: deterministic work stays Local (0 workers), simple work gets exactly
    one worker, and only the complex ``plan_execute_review`` strategy enters a
    multi-worker Hybrid DAG.
    """
    strategy = str(route.get("strategy") or "single").strip().lower()
    if strategy == "deterministic":
        return {
            "shape": "deterministic_local",
            "max_workers": 0,
            "dag": False,
            "review_only_model_call": bool(route.get("require_review")),
            "reason": "deterministic_route -> local execution, zero leaf workers",
        }
    if strategy == "plan_execute_review":
        max_subtasks = int(route.get("max_subtasks") or 3)
        return {
            "shape": "hybrid_dag",
            "max_workers": max(1, max_subtasks),
            "dag": True,
            "planner_calls": 1,
            "reason": "complex strategy -> plan/execute/review DAG",
        }
    return {
        "shape": "single_worker",
        "max_workers": 1,
        "dag": False,
        "review": bool(route.get("require_review")),
        "reason": "simple/normal strategy -> exactly one executor, no DAG fan-out",
    }


def classify_and_route(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically classify task complexity/risk and pick execution route."""
    config = ctx["config"]
    heuristics = config.get("routing_heuristics", {})
    task_low = ctx["task"].lower()

    high_hits = match_high_risk_signals(ctx["task"], heuristics)
    complex_hits = [kw for kw in heuristics.get("complex_keywords", []) if kw.lower() in task_low]
    simple_hits = [kw for kw in heuristics.get("simple_keywords", []) if kw.lower() in task_low]

    detected_risk = "low"
    if high_hits:
        detected_risk = "high"
    elif ctx["verify_commands"] or ctx["deterministic_commands"] or len(ctx["focus_files"]) >= 3:
        detected_risk = "medium"

    risk_override = str(ctx.get("risk_override") or "").strip().lower()
    risk_downgrade_blocked = False
    if risk_override in RISK_RANK:
        # P0-9: Never allow downgrading a detected high-risk task to low or medium
        if RISK_RANK[risk_override] < RISK_RANK[detected_risk] and detected_risk == "high":
            risk = "high"
            risk_downgrade_blocked = True
        else:
            risk = risk_override
    else:
        risk = detected_risk

    det_cfg = config.get("deterministic_route", {})
    if det_cfg.get("enabled", True) and (ctx["deterministic_only"] or ctx["deterministic_commands"]):
        hr = config.get("high_risk_policy", {})
        high_risk_review = (risk == "high") and bool(det_cfg.get("force_review_on_high_risk", True))
        route_det: Dict[str, Any] = {
            "mode": ctx["mode"],
            "complexity": "deterministic",
            "risk": risk,
            "detected_risk": detected_risk,
            "risk_downgrade_blocked": risk_downgrade_blocked,
            "strategy": "deterministic",
            "require_review": high_risk_review,
            "high_risk_signals": high_hits[:5],
            "require_security_audit": high_risk_review,
            "zero_agent_calls": not high_risk_review,
        }
        if high_risk_review:
            route_det["reviewer_model"] = hr.get("reviewer_model", "pro")
        route_det["dispatch_shape"] = dispatch_shape_for_route(route_det)
        return route_det

    detected_complexity = "normal"
    multi_deliverable = len(ctx["acceptance_criteria"]) >= 4 or len(ctx["focus_files"]) >= 4
    if complex_hits or multi_deliverable or len(ctx["task"]) > 450:
        detected_complexity = "complex"
    elif (simple_hits or len(ctx["task"]) <= 120) and len(ctx["focus_files"]) <= 1 and len(ctx["acceptance_criteria"]) <= 2:
        detected_complexity = "simple"

    comp_override = str(ctx.get("complexity_override") or "").strip().lower()
    complexity = comp_override if comp_override in ("simple", "normal", "complex") else detected_complexity

    mode_routes = config["modes"][ctx["mode"]]["routes"]
    route = copy.deepcopy(mode_routes[complexity])
    route["mode"] = ctx["mode"]
    route["complexity"] = complexity
    route["risk"] = risk
    route["detected_risk"] = detected_risk
    route["risk_downgrade_blocked"] = risk_downgrade_blocked
    route["high_risk_signals"] = high_hits[:5]
    route["require_security_audit"] = False
    route["execution_backend"] = ctx.get("execution_backend", "antigravity_native")
    route["planning_depth"] = ctx.get("planning_depth", 0)
    route["recursion_prevented"] = False

    if not ctx.get("allow_sub_planning", True) and route.get("strategy") == "plan_execute_review":
        route["strategy"] = "execute_review"
        route["recursion_prevented"] = True
        route.pop("planner_model", None)

    if risk == "high":
        hr = config.get("high_risk_policy", {})
        if hr.get("force_review", True):
            route["require_review"] = True
            if route["strategy"] == "single":
                route["strategy"] = "execute_review"
        route["reviewer_model"] = hr.get("reviewer_model", "pro")
        if "planner_model" in route:
            route["planner_model"] = hr.get("planner_model", "pro")
        if route.get("executor_model") == "flash_lite":
            route["executor_model"] = hr.get("upgrade_simple_executor_to", "flash")
        route["require_security_audit"] = bool(hr.get("require_security_audit", True))

    allowed = set(config.get("allowed_models", list(SUPPORTED_RUNTIME_MODELS)))
    for mkey in ("planner_model", "executor_model", "reviewer_model"):
        if mkey in route and route[mkey] not in allowed:
            raise ValueError(f"Routed model '{route[mkey]}' for '{mkey}' is not allowed.")

    route["dispatch_shape"] = dispatch_shape_for_route(route)
    return route


# ---------------------------------------------------------------------------
# Minimal Context, File Read Cache & Subtask Scoping (Deterministic)
# ---------------------------------------------------------------------------

class FileReadCache:
    """In-run bounded preview cache keyed by (resolved_path, size, mtime_ns) to avoid re-reads."""

    def __init__(self) -> None:
        self._cache: Dict[Tuple[str, int, int], str] = {}
        self.disk_reads = 0
        self.cache_hits = 0

    def read_preview(self, fpath: Path, max_chars: int) -> str:
        if not fpath.is_file():
            return "<file not found>"
        try:
            st = fpath.stat()
            key = (str(fpath.resolve()), int(st.st_size), int(st.st_mtime_ns))
        except Exception as exc:
            return f"<stat error: {exc}>"

        if key in self._cache:
            self.cache_hits += 1
            cached = self._cache[key]
            if len(cached) <= max_chars:
                return cached
            return cached[:max_chars] + f"\n... [truncated {len(cached) - max_chars} chars]"

        try:
            content = fpath.read_text(encoding="utf-8", errors="replace")
            self.disk_reads += 1
            self._cache[key] = content
            if len(content) <= max_chars:
                return content
            return content[:max_chars] + f"\n... [truncated {len(content) - max_chars} chars]"
        except Exception as exc:
            return f"<read error: {exc}>"


def collect_minimal_context(
    ctx: Dict[str, Any],
    file_cache: Optional[FileReadCache] = None,
) -> Dict[str, Any]:
    """Scan bounded project structure, reusable assets, and explicit focus_files only."""
    workdir: Path = ctx["workdir"]
    scan_cfg = ctx["config"].get("context_scan", {})
    ignore_dirs: Set[str] = set(scan_cfg.get("ignore_dirs", []))
    reusable_names: Set[str] = set(scan_cfg.get("reusable_asset_names", []))
    reusable_dirs: Set[str] = set(scan_cfg.get("reusable_dir_names", []))
    limits = ctx["limits"]
    cache = file_cache or FileReadCache()

    top_entries: List[str] = []
    reusable_assets: List[str] = []

    try:
        children = sorted(workdir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except Exception:
        children = []

    for child in children:
        if child.name in ignore_dirs:
            continue
        if len(top_entries) < limits["max_tree_entries"]:
            suffix = "/" if child.is_dir() else ""
            top_entries.append(child.name + suffix)
        if child.is_file() and child.name in reusable_names:
            reusable_assets.append(child.name)
        elif child.is_dir() and child.name in reusable_dirs:
            reusable_assets.append(child.name + "/")

    focus_previews: Dict[str, str] = {}
    remaining_chars = limits["max_context_chars"]
    preview_cap = limits["max_file_preview_chars"]

    for rel in ctx["focus_files"]:
        if remaining_chars <= 0:
            break
        take = min(preview_cap, remaining_chars)
        snippet = cache.read_preview(workdir / rel, take)
        focus_previews[rel] = snippet
        remaining_chars -= len(snippet)

    return {
        "top_entries": top_entries,
        "reusable_assets": reusable_assets,
        "focus_previews": focus_previews,
    }


async def collect_trajectory_hint(max_chars: int = 1200) -> str:
    """Optionally extract compact failed command/tool context from prior conversation steps."""
    try:
        steps = await trajectory(tools=["run_command"], last=10)  # noqa: F821
    except Exception:
        return ""
    if not steps:
        return ""
    snippets: List[str] = []
    for st in steps:
        status = getattr(st, "status", None) or (st.get("status") if isinstance(st, dict) else None)
        out = getattr(st, "output", None) or (st.get("output") if isinstance(st, dict) else None)
        if status == "ERROR" and out:
            snippets.append(str(out)[-400:])
    joined = "\n---\n".join(snippets[-3:])
    return joined[:max_chars]


# ---------------------------------------------------------------------------
# Workspace Scope Snapshot & Conflict-Free Wave Scheduling
# ---------------------------------------------------------------------------

def _hash_file_fingerprint(fpath: Path, strict: bool = True) -> Tuple[int, str, bool]:
    """
    Compute (byte_size, sha256_digest, is_partial) deterministically.
    In strict mode, streams the entire file in 64KB chunks so edits anywhere in large
    files (>1MB) are always detected. Lightweight mode hashes head+tail for >1MB files
    and flags is_partial=True so coverage limits are disclosed.
    """
    try:
        st = fpath.stat()
        size = int(st.st_size)
        h = hashlib.sha256()
        is_partial = False
        if strict or size <= 1048576:
            with fpath.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
        else:
            is_partial = True
            with fpath.open("rb") as fh:
                h.update(fh.read(65536))
                fh.seek(max(0, size - 65536))
                h.update(fh.read(65536))
        return size, h.hexdigest()[:16], is_partial
    except Exception:
        return -1, "<unreadable>", False


def _git_status_snapshot(workdir: Path) -> Optional[Dict[str, str]]:
    """Return git porcelain (-uall) status map if workdir is inside a git repo, else None."""
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return None
        state: Dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if len(line) < 4:
                continue
            status_code = line[:2]
            raw_path = line[3:].strip()
            if " -> " in raw_path:
                old_p, new_p = raw_path.split(" -> ", 1)
                state[old_p.strip().strip('"').replace("\\", "/")] = status_code
                state[new_p.strip().strip('"').replace("\\", "/")] = status_code
            else:
                state[raw_path.strip('"').replace("\\", "/")] = status_code
        return state
    except Exception:
        return None


def resolve_strict_hashing(ctx: Dict[str, Any], route: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Determine whether strict full-file hashing is required.
    Strict hashing is forced whenever read_only, allowed_paths, or high risk is active.
    """
    requested_mode = str(ctx.get("file_hash_mode") or "strict").lower()
    sec = ctx["config"].get("security", {})
    force_strict = bool(sec.get("force_strict_file_hashing_for_scoped_or_high_risk", True))
    if force_strict and (ctx["read_only"] or ctx["allowed_paths"] is not None or route.get("risk") == "high"):
        if requested_mode == "lightweight":
            return True, "strict_forced_by_scope_or_risk"
        return True, "strict"
    if requested_mode == "lightweight":
        return False, "lightweight"
    return True, "strict"


def snapshot_workdir(
    workdir: Path,
    ignore_dirs: Set[str],
    strict_hashing: bool = True,
) -> Dict[str, Any]:
    """
    Capture deterministic content-fingerprinted snapshot for both Git and non-Git workdirs.
    Recording content hashes ensures re-editing an already-dirty git file is always detected.
    """
    git_map = _git_status_snapshot(workdir)
    entries: Dict[str, Tuple[str, int, str]] = {}
    partial_files: List[str] = []
    max_files = 5000

    for root, dirs, files in os.walk(str(workdir)):
        dirs[:] = sorted(d for d in dirs if d not in ignore_dirs)
        for fname in sorted(files):
            fpath = Path(root) / fname
            try:
                rel = fpath.relative_to(workdir).as_posix()
            except Exception:
                continue
            size, digest, is_partial = _hash_file_fingerprint(fpath, strict=strict_hashing)
            if is_partial:
                partial_files.append(rel)
            git_code = git_map.get(rel, "") if git_map is not None else ""
            entries[rel] = (git_code, size, digest)
            if len(entries) >= max_files:
                break
        if len(entries) >= max_files:
            break

    if git_map:
        for rel, git_code in git_map.items():
            if rel not in entries:
                fpath = workdir / rel
                if fpath.is_file():
                    size, digest, is_partial = _hash_file_fingerprint(fpath, strict=strict_hashing)
                    if is_partial:
                        partial_files.append(rel)
                    entries[rel] = (git_code, size, digest)
                else:
                    entries[rel] = (git_code, -1, "<missing>")

    coverage_mode = "strict_full_sha256" if strict_hashing else "lightweight_partial_gt_1mb"
    return {
        "kind": "git+hash" if git_map is not None else "fs+hash",
        "coverage_mode": coverage_mode,
        "partially_hashed_files": sorted(set(partial_files)),
        "entries": entries,
    }


def diff_snapshots(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    """Compute sorted relative paths changed between two workdir snapshots."""
    b_entries = before.get("entries", {})
    a_entries = after.get("entries", {})
    changed: Set[str] = set()
    for path in set(b_entries.keys()) | set(a_entries.keys()):
        if b_entries.get(path) != a_entries.get(path):
            changed.add(path)
    return sorted(changed)


def check_scope_violations(
    changed_files: List[str],
    workdir: Path,
    allowed_paths: Optional[List[str]],
    read_only: bool,
    reported_modified: Optional[List[str]] = None,
) -> List[str]:
    """Check whether changed files stay strictly within allowed_paths and read_only rules."""
    violations: List[str] = []
    if read_only:
        if changed_files:
            violations.append(f"read_only=True violated; disk files changed: {changed_files}")
        if reported_modified:
            violations.append(f"read_only=True violated; agent reported files_modified: {reported_modified}")
        return violations

    for rel in changed_files:
        norm = normalize_rel_path(rel, workdir)
        if norm is None:
            violations.append(f"Modified file escapes workdir: '{rel}'.")
            continue
        if allowed_paths is not None:
            permitted = any(is_path_allowed(norm, ap) for ap in allowed_paths)
            if not permitted:
                violations.append(f"Modified file '{norm}' is outside allowed_paths {allowed_paths}.")
    return violations


def audit_scope(
    before_snapshot: Dict[str, Any],
    workdir: Path,
    ignore_dirs: Set[str],
    allowed_paths: Optional[List[str]],
    read_only: bool,
    reported_modified: Optional[List[str]] = None,
    strict_hashing: bool = True,
) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """Re-snapshot workdir and return (changed_files, scope_violations, after_snapshot)."""
    after_snapshot = snapshot_workdir(workdir, ignore_dirs, strict_hashing=strict_hashing)
    changed_files = diff_snapshots(before_snapshot, after_snapshot)
    violations = check_scope_violations(
        changed_files,
        workdir,
        allowed_paths,
        read_only,
        reported_modified=reported_modified,
    )
    return changed_files, violations, after_snapshot


def build_conflict_free_waves(
    subtasks: List[Dict[str, Any]],
    workdir: Path,
    max_concurrency: int,
    allowed_paths: Optional[List[str]] = None,
) -> Tuple[List[List[Dict[str, Any]]], List[Dict[str, Any]], List[str]]:
    """
    Partition subtasks into conflict-free parallel batches (<= max_concurrency)
    and sequential tasks for overlapping or unspecified write paths.
    Also enforces user allowed_paths on write subtask owned_paths.
    """
    normalized_tasks: List[Dict[str, Any]] = []
    path_errors: List[str] = []

    for st in subtasks:
        st_copy = copy.deepcopy(st)
        norm_paths: List[str] = []
        for raw_p in st_copy.get("owned_paths", []):
            norm = normalize_rel_path(str(raw_p), workdir)
            if norm is None:
                path_errors.append(f"Subtask '{st_copy.get('id')}' owned_path escapes workdir: '{raw_p}'.")
            else:
                if (
                    not st_copy.get("read_only")
                    and allowed_paths is not None
                    and not any(is_path_allowed(norm, ap) for ap in allowed_paths)
                ):
                    path_errors.append(
                        f"Subtask '{st_copy.get('id')}' owned_path '{norm}' is outside allowed_paths {allowed_paths}."
                    )
                else:
                    norm_paths.append(norm)
        st_copy["owned_paths"] = norm_paths
        normalized_tasks.append(st_copy)

    if path_errors:
        return [], [], path_errors

    parallel_candidates: List[Dict[str, Any]] = []
    sequential_tasks: List[Dict[str, Any]] = []

    for st in normalized_tasks:
        if st.get("read_only"):
            parallel_candidates.append(st)
        elif not st.get("owned_paths") or "." in st.get("owned_paths", []):
            sequential_tasks.append(st)
        else:
            parallel_candidates.append(st)

    waves: List[List[Dict[str, Any]]] = []
    remaining = list(parallel_candidates)

    while remaining:
        wave: List[Dict[str, Any]] = []
        wave_write_paths: List[str] = []
        next_remaining: List[Dict[str, Any]] = []

        for st in remaining:
            if len(wave) >= max_concurrency:
                next_remaining.append(st)
                continue
            if st.get("read_only"):
                wave.append(st)
                continue
            st_paths = st.get("owned_paths", [])
            conflict = any(paths_conflict(p, wp) for p in st_paths for wp in wave_write_paths)
            if not conflict:
                wave.append(st)
                wave_write_paths.extend(st_paths)
            else:
                next_remaining.append(st)

        if wave:
            waves.append(wave)
        remaining = next_remaining

    return waves, sequential_tasks, []


# ---------------------------------------------------------------------------
# Deterministic Verification, Evidence Gate & Error Deduplication
# ---------------------------------------------------------------------------

def run_verify_commands(
    commands: List[str],
    workdir: Path,
    timeout_sec: int,
    max_evidence_chars: int,
) -> List[Dict[str, Any]]:
    """Run user-supplied verify_commands deterministically and capture raw tail evidence."""
    results: List[Dict[str, Any]] = []
    for cmd in commands:
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                command_arguments(cmd),
                cwd=str(workdir),
                shell=False,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout_sec,
            )
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            stdout_tail = (proc.stdout or "")[-max_evidence_chars:]
            stderr_tail = (proc.stderr or "")[-max_evidence_chars:]
            results.append({
                "command": cmd,
                "exit_code": proc.returncode,
                "passed": proc.returncode == 0,
                "duration_ms": elapsed_ms,
                "stdout_tail": stdout_tail,
                "stderr_tail": stderr_tail,
            })
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            out_s = (exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
            err_s = (exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
            results.append({
                "command": cmd,
                "exit_code": -1,
                "passed": False,
                "duration_ms": elapsed_ms,
                "stdout_tail": out_s[-max_evidence_chars:],
                "stderr_tail": (err_s + f"\nTIMEOUT after {timeout_sec}s")[-max_evidence_chars:],
            })
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            results.append({
                "command": cmd,
                "exit_code": -1,
                "passed": False,
                "duration_ms": elapsed_ms,
                "stdout_tail": "",
                "stderr_tail": f"Execution error: {exc}"[-max_evidence_chars:],
            })
    return results


def run_targeted_and_regression_verify(
    all_commands: List[str],
    prev_failed_cmds: List[str],
    workdir: Path,
    timeout_sec: int,
    max_evidence_chars: int,
) -> List[Dict[str, Any]]:
    """
    On repair rounds, run previously failed commands first to avoid wasting time/output
    on unrelated passing tests; once targeted checks pass, run remaining commands
    for full final regression verification.
    """
    if not all_commands:
        return []
    if not prev_failed_cmds or len(all_commands) <= 1:
        return run_verify_commands(all_commands, workdir, timeout_sec, max_evidence_chars)

    failed_set = set(prev_failed_cmds)
    targeted = [c for c in all_commands if c in failed_set]
    remaining = [c for c in all_commands if c not in failed_set]

    if not targeted:
        return run_verify_commands(all_commands, workdir, timeout_sec, max_evidence_chars)

    targeted_res = run_verify_commands(targeted, workdir, timeout_sec, max_evidence_chars)
    if any(not r["passed"] for r in targeted_res):
        return targeted_res

    if remaining:
        reg_res = run_verify_commands(remaining, workdir, timeout_sec, max_evidence_chars)
        return targeted_res + reg_res
    return targeted_res


def classify_error_category(text: str) -> str:
    """Categorize failure text deterministically without invoking an LLM."""
    low = text.lower()
    if "syntaxerror" in low or "parse error" in low or "unexpected token" in low:
        return "syntax"
    if "modulenotfounderror" in low or "importerror" in low or "cannot find module" in low:
        return "import_or_dependency"
    if "typeerror" in low or "mypy" in low or "tsc" in low or "ts(" in low:
        return "type_error"
    if "assertionerror" in low or "failed" in low or "assert" in low:
        return "test_failure"
    if "permission" in low or "access is denied" in low:
        return "permission"
    if "timeout" in low:
        return "timeout"
    return "runtime_or_build"


def normalize_error_signature(raw_text: str, category_hint: Optional[str] = None) -> Tuple[str, str, str]:
    """Strip volatile tokens (line numbers, timestamps, hex, paths) to deduplicate root causes."""
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    key_line = lines[-1] if lines else raw_text.strip()
    for ln in reversed(lines):
        if any(tok in ln.lower() for tok in ("error", "exception", "failed", "fatal", "cannot", "undefined")):
            key_line = ln
            break

    norm = key_line.lower()
    norm = re.sub(r"\b0x[0-9a-f]+\b", "<HEX>", norm)
    norm = re.sub(r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?", "<TS>", norm)
    norm = re.sub(r"line \d+", "line <N>", norm)
    norm = re.sub(r":\d+(?::\d+)?", ":<N>", norm)
    norm = re.sub(r"[a-z]:\\[^\s'\"]+", "<PATH>", norm)
    norm = re.sub(r"\s+", " ", norm).strip()

    category = category_hint or classify_error_category(raw_text)
    digest = hashlib.sha1(f"{category}:{norm}".encode("utf-8")).hexdigest()[:10]
    return digest, category, key_line[:240]


def extract_unresolved_security_findings(review_res: Optional[Dict[str, Any]]) -> List[str]:
    """Return all unresolved non-empty security_findings from a Reviewer response."""
    if not isinstance(review_res, dict):
        return []
    findings: List[str] = []
    for item in (review_res.get("security_findings") or []):
        text = str(item or "").strip()
        if not text:
            continue
        if text.upper().startswith("RESOLVED:"):
            continue
        findings.append(text)
    return findings


def deduplicate_errors(
    verify_results: List[Dict[str, Any]],
    review_issues: List[Dict[str, Any]],
    security_findings: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Group failed checks, review issues, and unresolved security findings by root_cause_id."""
    buckets: Dict[str, Dict[str, Any]] = {}

    for vr in verify_results:
        if vr.get("passed"):
            continue
        raw = (vr.get("stderr_tail") or "") + "\n" + (vr.get("stdout_tail") or "")
        rc_id, cat, sample = normalize_error_signature(raw)
        entry = buckets.setdefault(
            rc_id,
            {"root_cause_id": rc_id, "category": cat, "count": 0, "sample": sample, "sources": []},
        )
        entry["count"] += 1
        entry["sources"].append(f"cmd:{vr.get('command')}")

    for iss in review_issues:
        msg = str(iss.get("message") or "")
        cat = str(iss.get("category") or "review_issue")
        rc_id, norm_cat, sample = normalize_error_signature(msg, category_hint=cat)
        entry = buckets.setdefault(
            rc_id,
            {"root_cause_id": rc_id, "category": norm_cat, "count": 0, "sample": sample, "sources": []},
        )
        entry["count"] += 1
        src = str(iss.get("file") or "review")
        if src not in entry["sources"]:
            entry["sources"].append(src)

    for sf in (security_findings or []):
        rc_id, _, sample = normalize_error_signature(sf, category_hint="security_finding")
        entry = buckets.setdefault(
            rc_id,
            {"root_cause_id": rc_id, "category": "security_finding", "count": 0, "sample": sample, "sources": []},
        )
        entry["count"] += 1
        if "security_audit" not in entry["sources"]:
            entry["sources"].append("security_audit")

    return list(buckets.values())


def inspect_exec_outcomes(outputs: List[Dict[str, Any]]) -> Tuple[Optional[str], List[str], str]:
    """
    Check executor/repair outputs for NEEDS_INPUT (even when missing_inputs is empty)
    or BLOCKED / unexpected statuses.
    Returns (terminal_status_or_None, missing_inputs, detail_summary).
    """
    needs_inputs: List[str] = []
    has_needs_input = False
    blocked_msgs: List[str] = []

    for out in outputs:
        if not isinstance(out, dict):
            blocked_msgs.append("Executor returned non-dict payload.")
            continue
        st = str(out.get("status") or "").strip().upper()
        if st == "NEEDS_INPUT":
            has_needs_input = True
            items = [str(x).strip() for x in (out.get("missing_inputs") or []) if str(x).strip()]
            if items:
                needs_inputs.extend(items)
            elif out.get("summary"):
                needs_inputs.append(str(out.get("summary")).strip())
        elif st == "BLOCKED":
            blocked_msgs.append(str(out.get("summary") or "Executor reported status=BLOCKED."))
        elif st != "DONE":
            blocked_msgs.append(f"Executor returned non-DONE status '{st or 'MISSING'}'.")

    if blocked_msgs:
        return "BLOCKED", [], "; ".join(blocked_msgs)
    if has_needs_input:
        if not needs_inputs:
            needs_inputs = ["Agent returned status=NEEDS_INPUT without listing specific missing_inputs."]
        return "NEEDS_INPUT", needs_inputs, "Agent stopped due to missing critical inputs."
    return None, [], ""


def evaluate_acceptance_evidence(
    criteria: List[str],
    verify_results: List[Dict[str, Any]],
    review_res: Optional[Dict[str, Any]],
    exec_outputs: List[Dict[str, Any]],
    read_only: bool,
    changed_files: List[str],
    deterministic_mode: bool = False,
    criteria_checks: Optional[Dict[str, List[str]]] = None,
) -> Tuple[bool, str, List[Dict[str, Any]], str]:
    """
    Determine whether PASS is justified by concrete, criterion-mapped evidence.
    - Requires explicit criterion-to-check (criteria_checks) or Reviewer criteria_evidence.
    - Read-only tasks cannot pass on a non-empty summary alone.
    - Unresolved security_findings from Reviewer block PASS.
    Returns (is_pass, terminal_status_if_not_pass, criteria_evidence, reason).
    """
    if verify_results and any(not v.get("passed") for v in verify_results):
        return False, "NEEDS_FIX", [], "One or more verify_commands failed."

    if review_res is not None:
        if review_res.get("verdict") == "BLOCKED":
            return False, "BLOCKED", [], review_res.get("summary") or "Reviewer returned BLOCKED."
        if review_res.get("verdict") != "PASS":
            return False, "NEEDS_FIX", [], review_res.get("summary") or "Reviewer did not return PASS."
        if review_res.get("failed_criteria") or review_res.get("issues"):
            return False, "NEEDS_FIX", [], "Reviewer reported failed criteria or open issues."
        unresolved_sec = extract_unresolved_security_findings(review_res)
        if unresolved_sec:
            return (
                False,
                "NEEDS_FIX",
                [],
                f"Reviewer reported unresolved security_findings: {unresolved_sec}",
            )

    passed_by_cmd: Dict[str, Dict[str, Any]] = {
        str(v["command"]): v for v in verify_results if v.get("passed")
    }
    cc_map = criteria_checks or {}

    review_ev_map: Dict[str, Tuple[str, str]] = {}
    if review_res is not None:
        for item in (review_res.get("criteria_evidence") or []):
            if isinstance(item, dict) and item.get("criterion"):
                review_ev_map[str(item["criterion"]).strip()] = (
                    str(item.get("status") or "").strip().upper(),
                    str(item.get("evidence") or "").strip(),
                )
    passed_set = set(str(x).strip() for x in (review_res.get("passed_criteria") or [])) if review_res else set()
    review_summary = str(review_res.get("summary") or "").strip() if review_res else ""

    # Deterministic mode: requires explicit 1:1 command mapping or criteria_checks (or reviewer)
    if deterministic_mode:
        if not verify_results:
            return False, "NEEDS_VERIFICATION", [], "No deterministic commands executed."
        det_mapped: List[Dict[str, Any]] = []
        det_unverified: List[str] = []
        auto_prefix = "Deterministic command succeeds (exit=0): "

        for c in criteria:
            bound = cc_map.get(c, [])
            if not bound and c.startswith(auto_prefix):
                bound = [c[len(auto_prefix):]]
            if bound:
                missing_cmds = [cmd for cmd in bound if cmd not in passed_by_cmd]
                if missing_cmds:
                    det_unverified.append(f"Criterion '{c}' bound command(s) did not pass/run: {missing_cmds}.")
                    det_mapped.append({"criterion": c, "status": "UNVERIFIED", "evidence": f"Missing passed check(s): {missing_cmds}"})
                else:
                    ev_str = "; ".join(
                        f"{cmd} (exit=0, {passed_by_cmd[cmd]['duration_ms']}ms)" for cmd in bound
                    )
                    if review_res is not None and c in review_ev_map:
                        r_st, r_ev = review_ev_map[c]
                        if r_st != "VERIFIED" or not r_ev:
                            det_unverified.append(f"Criterion '{c}' reviewer status={r_st or 'EMPTY'}.")
                            det_mapped.append({"criterion": c, "status": r_st or "UNVERIFIED", "evidence": r_ev or ev_str})
                            continue
                        ev_str = f"{ev_str} | review: {r_ev}"
                    det_mapped.append({"criterion": c, "status": "VERIFIED", "evidence": ev_str})
            elif review_res is not None and c in review_ev_map:
                r_st, r_ev = review_ev_map[c]
                if r_st == "VERIFIED" and r_ev:
                    det_mapped.append({"criterion": c, "status": "VERIFIED", "evidence": r_ev})
                else:
                    det_unverified.append(f"Criterion '{c}' marked {r_st or 'EMPTY'} without evidence.")
                    det_mapped.append({"criterion": c, "status": r_st or "UNVERIFIED", "evidence": r_ev or "Missing evidence"})
            else:
                det_unverified.append(f"Criterion '{c}' has no explicit criterion-to-check mapping in criteria_checks.")
                det_mapped.append({
                    "criterion": c,
                    "status": "UNVERIFIED",
                    "evidence": "Missing criterion-to-check mapping (criteria_checks) or reviewer criteria_evidence.",
                })

        if det_unverified:
            return False, "NEEDS_VERIFICATION", det_mapped, "; ".join(det_unverified)
        return True, "PASS", det_mapped, "Deterministic checks passed with explicit criterion-to-check evidence."

    # Non-read_only tasks must have at least verify_results OR review_res
    if not read_only and not verify_results and review_res is None:
        return (
            False,
            "NEEDS_VERIFICATION",
            [{"criterion": c, "status": "UNVERIFIED", "evidence": "No verify_commands or reviewer ran."} for c in criteria],
            "Refusing to claim PASS without verify_commands or reviewer evidence.",
        )

    # Read-only analysis with no changes and no commands/reviewer requires explicit per-criterion criteria_evidence
    if read_only and not changed_files and not verify_results and review_res is None:
        exec_ev_map: Dict[str, str] = {}
        for eo in exec_outputs:
            for item in (eo.get("criteria_evidence") or []):
                if isinstance(item, dict) and item.get("criterion") and item.get("evidence"):
                    if str(item.get("status", "")).upper() == "VERIFIED":
                        exec_ev_map[str(item["criterion"]).strip()] = str(item["evidence"]).strip()
        ro_mapped: List[Dict[str, Any]] = []
        ro_unverified: List[str] = []
        for c in criteria:
            if c in exec_ev_map and exec_ev_map[c]:
                ro_mapped.append({"criterion": c, "status": "VERIFIED", "evidence": f"[readonly_evidence] {exec_ev_map[c]}"})
            else:
                ro_unverified.append(f"Criterion '{c}' lacks explicit per-criterion criteria_evidence.")
                ro_mapped.append({
                    "criterion": c,
                    "status": "UNVERIFIED",
                    "evidence": "Missing per-criterion criteria_evidence (summary alone is insufficient).",
                })
        if ro_unverified:
            return False, "NEEDS_VERIFICATION", ro_mapped, "; ".join(ro_unverified)
        return True, "PASS", ro_mapped, "Read-only analysis verified with explicit per-criterion evidence."

    # Build strict criterion-to-evidence map from criteria_checks and/or review_res
    mapped_evidence: List[Dict[str, Any]] = []
    unverified_reasons: List[str] = []

    for c in criteria:
        bound = cc_map.get(c, [])
        bound_ev = ""
        if bound:
            missing_cmds = [cmd for cmd in bound if cmd not in passed_by_cmd]
            if missing_cmds:
                unverified_reasons.append(f"Criterion '{c}' bound command(s) did not pass/run: {missing_cmds}.")
                mapped_evidence.append({"criterion": c, "status": "UNVERIFIED", "evidence": f"Missing passed check(s): {missing_cmds}"})
                continue
            bound_ev = "; ".join(f"{cmd} (exit=0, {passed_by_cmd[cmd]['duration_ms']}ms)" for cmd in bound)

        if review_res is not None:
            if c in review_ev_map:
                st, ev = review_ev_map[c]
                if st != "VERIFIED" or not ev:
                    unverified_reasons.append(f"Criterion '{c}' marked {st or 'EMPTY'} without evidence.")
                    mapped_evidence.append({"criterion": c, "status": st or "UNVERIFIED", "evidence": ev or "Missing evidence"})
                    continue
                full_ev = ev if not bound_ev else f"{ev} | cmds: {bound_ev}"
                mapped_evidence.append({"criterion": c, "status": "VERIFIED", "evidence": full_ev})
            elif not review_ev_map and c in passed_set and review_summary:
                ev_text = f"review: {review_summary[:180]}" if not bound_ev else f"cmds: {bound_ev} | review: {review_summary[:140]}"
                mapped_evidence.append({"criterion": c, "status": "VERIFIED", "evidence": ev_text})
            else:
                unverified_reasons.append(f"Reviewer did not supply criteria_evidence for '{c}'.")
                mapped_evidence.append({"criterion": c, "status": "UNVERIFIED", "evidence": "Missing reviewer criteria_evidence"})
        else:
            # No reviewer ran: MUST have explicit bound_cmds in criteria_checks that ran & passed
            if bound_ev:
                mapped_evidence.append({"criterion": c, "status": "VERIFIED", "evidence": bound_ev})
            else:
                unverified_reasons.append(
                    f"Criterion '{c}' has no criteria_checks binding and no reviewer ran; "
                    "refusing to map arbitrary exit-0 commands to acceptance criteria."
                )
                mapped_evidence.append({
                    "criterion": c,
                    "status": "UNVERIFIED",
                    "evidence": "Missing criteria_checks mapping or reviewer verification.",
                })

    if unverified_reasons:
        return False, "NEEDS_VERIFICATION", mapped_evidence, "; ".join(unverified_reasons)

    return True, "PASS", mapped_evidence, "All acceptance criteria backed by explicit verification evidence."


# ---------------------------------------------------------------------------
# Budget Tracker, Token Usage Tracker & Prompt Builders
# ---------------------------------------------------------------------------

class BudgetTracker:
    """Enforce hard max_agent_calls, reserve review budget, and record per-model calls."""

    def __init__(self, max_calls: int, reserved_for_review: int = 0) -> None:
        self.max_calls = max_calls
        self.reserved_for_review = max(0, min(reserved_for_review, max_calls))
        self.calls_used = 0
        self.by_model: Dict[str, int] = {}

    def can_spend(self, count: int = 1, reserve: int = 0) -> bool:
        return (self.calls_used + count + reserve) <= self.max_calls

    def can_spend_for_work(self, count: int = 1, review_pending: bool = True) -> bool:
        reserve = self.reserved_for_review if review_pending else 0
        return self.can_spend(count, reserve=reserve)

    def spend(self, model: str, count: int = 1) -> None:
        if not self.can_spend(count):
            raise RuntimeError(
                f"Agent call budget exhausted ({self.calls_used}/{self.max_calls})."
            )
        self.calls_used += count
        self.by_model[model] = self.by_model.get(model, 0) + count


class TokenUsageTracker:
    """
    Track actual subagent token usage ONLY when explicitly supplied by runtime payloads.
    - ZERO_AGENT_CALLS: 0 workflow subagent calls (main-session tokens remain UNKNOWN).
    - AVAILABLE: all workflow subagent calls returned usage metadata.
    - PARTIAL: only a subset of workflow subagent calls returned usage; full total omitted.
    - UNKNOWN: no workflow subagent call returned usage metadata.
    """

    def __init__(self) -> None:
        self.calls_with_usage = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.source = "none"

    def record_from_payload(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        usage = payload.get("usage") or payload.get("token_usage") or payload.get("_usage")
        if not isinstance(usage, dict):
            return
        in_tok = usage.get("input_tokens", usage.get("prompt_tokens"))
        out_tok = usage.get("output_tokens", usage.get("completion_tokens"))
        tot_tok = usage.get("total_tokens")
        if in_tok is None and out_tok is None and tot_tok is None:
            return
        try:
            in_i = int(in_tok or 0)
            out_i = int(out_tok or 0)
            tot_i = int(tot_tok) if tot_tok is not None else (in_i + out_i)
        except (TypeError, ValueError):
            return
        self.calls_with_usage += 1
        self.source = "platform_payload"
        self.input_tokens += in_i
        self.output_tokens += out_i
        self.total_tokens += tot_i

    def to_dict(self, calls_used: int) -> Dict[str, Any]:
        missing_calls = max(0, calls_used - self.calls_with_usage)
        base: Dict[str, Any] = {
            "scope": "workflow_subagents_only",
            "covered_agent_calls": self.calls_with_usage,
            "total_agent_calls": calls_used,
            "missing_usage_calls": missing_calls,
            "main_session_tokens": "UNKNOWN",
            "main_session_note": (
                "Outer main-conversation prompt, planning, and tool-orchestration tokens are not "
                "observable inside run_workflow; zero workflow subagent calls does NOT mean zero "
                "tokens for the whole main session."
            ),
        }
        if calls_used == 0:
            base.update({
                "status": "ZERO_AGENT_CALLS",
                "is_complete_total": True,
                "source": "zero_agent_calls",
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "note": "0 workflow subagent calls were executed (0 subagent tokens); main_session_tokens remains UNKNOWN.",
            })
            return base
        if self.calls_with_usage == calls_used:
            base.update({
                "status": "AVAILABLE",
                "is_complete_total": True,
                "source": self.source,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "total_tokens": self.total_tokens,
                "note": f"Complete workflow subagent usage reported across {calls_used}/{calls_used} calls.",
            })
            return base
        if self.calls_with_usage > 0:
            base.update({
                "status": "PARTIAL",
                "is_complete_total": False,
                "source": self.source,
                "observed_input_tokens": self.input_tokens,
                "observed_output_tokens": self.output_tokens,
                "observed_total_tokens": self.total_tokens,
                "input_tokens": None,
                "output_tokens": None,
                "total_tokens": None,
                "note": (
                    f"Partial usage only: covered {self.calls_with_usage}/{calls_used} workflow agent calls; "
                    "complete total omitted to prevent misreporting."
                ),
            })
            return base
        base.update({
            "status": "UNKNOWN",
            "is_complete_total": False,
            "source": "unavailable_in_run_workflow",
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "note": (
                "Antigravity run_workflow agent() returns only parsed schema output without "
                "token usage metadata; see budget.calls_used for exact agent call counts."
            ),
        })
        return base


def select_repair_model(
    round_idx: int,
    route: Dict[str, Any],
    dedup_errors: List[Dict[str, Any]],
    review_issues: List[Dict[str, Any]],
    config: Dict[str, Any],
) -> str:
    """
    Flash-first repair model policy:
    - Round 1 (round_idx == 0): 'flash' (fast, low cost).
    - Round 2+ (round_idx >= 1): escalate to 'pro' only when high risk, high_quality mode,
      high-severity review issue, or >= 2 distinct root causes remain.
    Never returns claude, codex, or inherit.
    """
    rp = config.get("repair_policy", {})
    initial_model = str(rp.get("initial_model") or "flash")
    escalate_round = int(rp.get("escalate_to_pro_on_round", 2))
    human_round = round_idx + 1

    chosen = initial_model
    if human_round >= escalate_round:
        has_high_sev = any(str(i.get("severity") or "").lower() == "high" for i in review_issues)
        should_escalate = (
            (rp.get("escalate_on_high_risk", True) and route.get("risk") == "high")
            or (rp.get("escalate_on_high_quality", True) and route.get("mode") == "high_quality")
            or (rp.get("escalate_on_high_severity", True) and has_high_sev)
            or len(dedup_errors) >= 2
        )
        if should_escalate:
            chosen = "pro"

    allowed = set(config.get("allowed_models", list(SUPPORTED_RUNTIME_MODELS)))
    if chosen not in allowed or chosen not in SUPPORTED_RUNTIME_MODELS:
        chosen = "flash"
    return chosen


def build_context_block(ctx: Dict[str, Any], scan: Dict[str, Any], traj_hint: str) -> str:
    """Format compact JSON context for agent prompts without dumping full repository."""
    payload: Dict[str, Any] = {
        "workdir": str(ctx["workdir"]),
        "read_only": ctx["read_only"],
        "allowed_paths": ctx["allowed_paths"],
        "top_entries": scan["top_entries"],
        "reusable_assets": scan["reusable_assets"],
    }
    if scan["focus_previews"]:
        payload["focus_previews"] = scan["focus_previews"]
    if traj_hint:
        payload["prior_error_hint"] = traj_hint
    return json.dumps(payload, ensure_ascii=False)


def build_subtask_context(
    ctx: Dict[str, Any],
    scan: Dict[str, Any],
    subtask: Dict[str, Any],
    file_cache: FileReadCache,
    traj_hint: str,
) -> str:
    """
    P1-4: Build minimal context tailored to a specific subtask's owned_paths,
    avoiding resending unrelated focus_previews across parallel/pipeline subtasks.
    """
    owned = list(subtask.get("owned_paths") or [])
    all_previews: Dict[str, str] = scan.get("focus_previews", {})
    sub_previews: Dict[str, str] = {}

    if owned:
        for rel, preview in all_previews.items():
            if any(is_path_allowed(rel, op) or paths_conflict(rel, op) for op in owned):
                sub_previews[rel] = preview
        # Load cached preview for owned file paths not in focus_files (bounded)
        remaining = ctx["limits"]["max_context_chars"] // 2
        cap = ctx["limits"]["max_file_preview_chars"]
        for op in owned:
            if op in sub_previews or op == "." or remaining <= 0:
                continue
            fpath = ctx["workdir"] / op
            if fpath.is_file():
                snippet = file_cache.read_preview(fpath, min(cap, remaining))
                sub_previews[op] = snippet
                remaining -= len(snippet)
    else:
        sub_previews = all_previews

    payload: Dict[str, Any] = {
        "workdir": str(ctx["workdir"]),
        "read_only": bool(ctx["read_only"] or subtask.get("read_only")),
        "owned_paths": owned,
        "reusable_assets": scan["reusable_assets"],
    }
    if sub_previews:
        payload["scoped_previews"] = sub_previews
    if traj_hint:
        payload["prior_error_hint"] = traj_hint
    return json.dumps(payload, ensure_ascii=False)


def build_planner_prompt(ctx: Dict[str, Any], route: Dict[str, Any], context_json: str) -> str:
    max_sub = int(route.get("max_subtasks", 4))
    return (
        "Token-Saver Planner\n"
        f"Task: {ctx['task']}\n"
        f"Given Acceptance Criteria: {json.dumps(ctx['acceptance_criteria'], ensure_ascii=False)}\n"
        f"Max Subtasks: {max_sub}\n"
        f"Context: {context_json}\n"
        "Rules:\n"
        "1. Reuse existing code/scripts/tests/docs in reusable_assets whenever possible.\n"
        "2. If critical requirements are missing, set needs_user_input=true and list missing_inputs; do not guess.\n"
        "3. Assign disjoint relative 'owned_paths' per write subtask inside allowed_paths so parallel execution has zero file conflicts.\n"
        "4. Stay strictly inside workdir and allowed_paths; do not fabricate checks or escalate privileges.\n"
        "5. Output concise JSON matching the required schema via finish."
    )


def build_executor_prompt(
    ctx: Dict[str, Any],
    goal: str,
    criteria: List[str],
    owned_paths: Optional[List[str]],
    read_only: bool,
    context_json: str,
) -> str:
    return (
        "Token-Saver Executor\n"
        f"Goal: {goal}\n"
        f"Acceptance Criteria: {json.dumps(criteria, ensure_ascii=False)}\n"
        f"Owned Paths: {json.dumps(owned_paths, ensure_ascii=False)}\n"
        f"Read Only: {read_only}\n"
        f"Context: {context_json}\n"
        "Rules:\n"
        "1. Read only the files needed for this goal; reuse existing code, scripts, tests, and docs.\n"
        "2. Edit ONLY files inside workdir, allowed_paths, and Owned Paths (no edits if Read Only is true).\n"
        "3. If critical inputs are missing, stop with status='NEEDS_INPUT' and populate missing_inputs.\n"
        "4. If blocked by permissions, policy, or missing tools, return status='BLOCKED'.\n"
        "5. Do NOT fabricate test/build results or lower acceptance criteria; when Read Only is true, "
        "populate criteria_evidence with explicit VERIFIED evidence for EVERY acceptance criterion.\n"
        "6. Return compact JSON via finish."
    )


def build_review_prompt(
    ctx: Dict[str, Any],
    route: Dict[str, Any],
    criteria: List[str],
    changed_files: List[str],
    exec_summaries: List[Dict[str, Any]],
    verify_results: List[Dict[str, Any]],
    dedup_errors: List[Dict[str, Any]],
    round_idx: int,
) -> str:
    # On repair verification rounds (>0), send only the latest delta summary to save tokens
    compact_exec = (
        [{"status": e.get("status"), "summary": e.get("summary"), "files_modified": e.get("files_modified", [])} for e in exec_summaries]
        if round_idx == 0
        else [{"status": exec_summaries[-1].get("status"), "summary": exec_summaries[-1].get("summary"), "files_modified": exec_summaries[-1].get("files_modified", [])}]
    ) if exec_summaries else []

    payload = {
        "round": round_idx,
        "task": ctx["task"],
        "acceptance_criteria": criteria,
        "changed_files": changed_files,
        "exec_summaries": compact_exec,
        "verify_results": verify_results,
        "deduplicated_errors": dedup_errors,
        "require_security_audit": route.get("require_security_audit", False),
    }
    return (
        "Token-Saver Reviewer\n"
        f"Review Input: {json.dumps(payload, ensure_ascii=False)}\n"
        "Rules:\n"
        "1. Verify against EVERY acceptance criterion and raw verify_results; fill criteria_evidence for each criterion.\n"
        "2. Do NOT claim PASS if verify_results failed, required evidence is missing, or any criterion is UNVERIFIED.\n"
        "3. If require_security_audit is true, inspect changed_files for auth/permission/secret/safety regressions; "
        "leave security_findings empty ([]) ONLY when no unresolved security issues exist.\n"
        "4. Keep issues concise and categorized; return JSON via finish."
    )


def build_repair_prompt(
    ctx: Dict[str, Any],
    dedup_errors: List[Dict[str, Any]],
    failed_criteria: List[str],
    changed_files: List[str],
    round_idx: int,
) -> str:
    payload = {
        "repair_round": round_idx,
        "task": ctx["task"],
        "failed_criteria": failed_criteria,
        "deduplicated_root_causes": dedup_errors,
        "previously_changed_files": changed_files,
        "allowed_paths": ctx["allowed_paths"],
    }
    return (
        f"Token-Saver Repair Round {round_idx}\n"
        f"Fix Context: {json.dumps(payload, ensure_ascii=False)}\n"
        "Rules:\n"
        "1. Fix each unique root_cause_id directly; avoid redundant repo-wide scans.\n"
        "2. Stay strictly within workdir and allowed_paths; do not lower acceptance criteria.\n"
        "3. Return status='BLOCKED' or 'NEEDS_INPUT' if unable to proceed safely.\n"
        "4. Return compact JSON via finish."
    )


def build_security_layers_metadata(par_ws_mode: str = "inherit") -> Dict[str, Any]:
    """Explicitly separate pre-execution gates, prompt instructions, post-hoc checks, and runtime isolation."""
    return {
        "pre_execution_policy_gate": (
            "Deterministic Python enforcement before any agent call: blocks codex, swarm, "
            "inherit model, unapproved claude, out-of-workspace workdir, unsafe verify_commands, "
            "and external config attempts to weaken security locks."
        ),
        "prompt_constraints": (
            "Soft LLM instructions only (owned_paths, read_only, do-not-fabricate). "
            "Prompts do NOT provide OS-level filesystem write prevention."
        ),
        "post_hoc_deterministic_checks": (
            "Content-fingerprinted snapshots before/after deterministic commands, execution, "
            "verify_commands, reviewer turns, and repair turns. Detects unauthorized edits and "
            "returns BLOCKED_POLICY, but does not automatically roll back disk writes."
        ),
        "runtime_isolation": {
            "parallel_workspace_mode": par_ws_mode,
            "os_filesystem_sandbox": False,
            "note": (
                "With workspace='inherit', subagents share the parent workspace without OS-level "
                "read-only enforcement; workspace='branch' relies on Antigravity host git isolation when configured."
            ),
        },
    }


def build_snapshot_coverage_metadata(
    snapshot: Optional[Dict[str, Any]],
    hash_policy_reason: str = "strict",
) -> Dict[str, Any]:
    """Disclose snapshot hashing mode and any partial-hash coverage limits on >1MB files."""
    if not isinstance(snapshot, dict):
        return {
            "mode": hash_policy_reason,
            "policy_reason": hash_policy_reason,
            "full_content_hashed": hash_policy_reason != "lightweight",
            "partially_hashed_files": [],
            "limitation": None,
        }
    cov_mode = str(snapshot.get("coverage_mode") or "strict_full_sha256")
    partial_files = list(snapshot.get("partially_hashed_files") or [])
    limitation = None
    if cov_mode != "strict_full_sha256":
        limitation = (
            "Lightweight hashing only hashes first 64KB + last 64KB for files > 1MB; "
            "middle-of-file edits in partially_hashed_files may not be detected."
        )
    return {
        "mode": cov_mode,
        "policy_reason": hash_policy_reason,
        "full_content_hashed": cov_mode == "strict_full_sha256",
        "partially_hashed_files": partial_files,
        "limitation": limitation,
    }


def build_terminal_report(
    status: str,
    summary: str,
    workdir: str = "",
    config_source: str = "",
    route: Optional[Dict[str, Any]] = None,
    budget: Optional[BudgetTracker] = None,
    token_tracker: Optional[TokenUsageTracker] = None,
    acceptance_criteria: Optional[List[str]] = None,
    criteria_evidence: Optional[List[Dict[str, Any]]] = None,
    changed_files: Optional[List[str]] = None,
    verify_results: Optional[List[Dict[str, Any]]] = None,
    dedup_errors: Optional[List[Dict[str, Any]]] = None,
    missing_inputs: Optional[List[str]] = None,
    policy_violations: Optional[List[str]] = None,
    timing_ms: Optional[Dict[str, int]] = None,
    par_ws_mode: str = "inherit",
    snapshot_coverage: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble the final structured Token-Saver output report."""
    calls_used = budget.calls_used if budget else 0
    tracker = token_tracker or TokenUsageTracker()
    report: Dict[str, Any] = {
        "workflow": "token-saver",
        "version": DEFAULT_CONFIG["version"],
        "status": status,
        "summary": summary,
        "workdir": workdir,
        "config_source": config_source,
        "route": route or {},
        "budget": {
            "calls_used": calls_used,
            "max_agent_calls": budget.max_calls if budget else 0,
            "reserved_for_review": budget.reserved_for_review if budget else 0,
            "by_model": budget.by_model if budget else {},
        },
        "token_usage": tracker.to_dict(calls_used),
        "timing_ms": timing_ms or {"total_ms": 0, "verify_ms": 0, "agent_ms": 0},
        "acceptance_criteria": acceptance_criteria or [],
        "criteria_evidence": criteria_evidence or [],
        "changed_files": changed_files or [],
        "verify_results": verify_results or [],
        "deduplicated_errors": dedup_errors or [],
        "missing_inputs": missing_inputs or [],
        "policy_violations": policy_violations or [],
        "snapshot_audit_coverage": snapshot_coverage or build_snapshot_coverage_metadata(None),
        "security_enforcement_layers": build_security_layers_metadata(par_ws_mode),
    }
    if extra:
        report.update(extra)
    return report


# ---------------------------------------------------------------------------
# Main Orchestration
# ---------------------------------------------------------------------------

async def run_token_saver_workflow() -> Dict[str, Any]:
    t_start = time.monotonic()
    verify_ms_total = 0
    agent_ms_total = 0

    def _timing() -> Dict[str, int]:
        return {
            "total_ms": int((time.monotonic() - t_start) * 1000),
            "verify_ms": verify_ms_total,
            "agent_ms": agent_ms_total,
        }

    raw_args, workspaces, conv_id, step_idx = get_runtime_context()

    phase("Intake & Policy Check")  # noqa: F821
    ctx, early_report = validate_inputs_and_policy(raw_args, workspaces)
    if early_report is not None:
        early_report["timing_ms"] = _timing()
        log(f"[Token-Saver] Stopped early: {early_report['status']} - {early_report['summary']}")  # noqa: F821
        print(json.dumps(early_report, ensure_ascii=False, indent=2))
        return early_report

    assert ctx is not None
    route = classify_and_route(ctx)
    limits = ctx["limits"]
    reserve_review = 1 if route.get("require_review", False) else 0
    budget = BudgetTracker(limits["max_agent_calls"], reserved_for_review=reserve_review)
    token_tracker = TokenUsageTracker()
    file_cache = FileReadCache()
    ignore_dirs = set(ctx["config"].get("context_scan", {}).get("ignore_dirs", []))
    par_ws_mode = str(ctx["config"].get("routing_heuristics", {}).get("parallel_workspace_mode", "inherit"))
    if par_ws_mode not in ("inherit", "branch", "share"):
        par_ws_mode = "inherit"

    scan = collect_minimal_context(ctx, file_cache=file_cache)
    traj_hint = await collect_trajectory_hint() if ctx["reuse_trajectory"] else ""
    context_json = build_context_block(ctx, scan, traj_hint)
    extra_meta: Dict[str, Any] = {
        "file_cache_stats": {"disk_reads": file_cache.disk_reads, "cache_hits": file_cache.cache_hits},
        "execution_backend": ctx.get("execution_backend", "antigravity_native"),
        "planning_depth": ctx.get("planning_depth", 0),
        "recursion_prevented": bool(route.get("recursion_prevented", False)),
        "dispatch_shape": route.get("dispatch_shape") or dispatch_shape_for_route(route),
        "codex_authorization": ctx.get("codex_authorization") or {
            "allowed": False, "code": "NO_AUTHORIZATION_CONTEXT", "auth_source": "FAIL_CLOSED"},
    }
    ab_mod = load_agenthub_backend() if ctx.get("execution_backend") in ("agenthub", "hybrid") else None
    if ctx.get("execution_backend") in ("agenthub", "hybrid") and ab_mod is None:
        report = build_terminal_report(
            status="BLOCKED",
            summary="External AgentHub backend requested but agenthub_backend.py could not be loaded.",
            workdir=str(ctx["workdir"]),
            config_source=ctx["config_source"],
            route=route,
            budget=budget,
            token_tracker=token_tracker,
            timing_ms=_timing(),
            par_ws_mode=par_ws_mode,
            extra=extra_meta,
        )
        phase("Final Report")  # noqa: F821
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report
    if ctx["config_security_warnings"]:
        extra_meta["config_security_warnings"] = ctx["config_security_warnings"]

    log(  # noqa: F821
        f"[Token-Saver] v={DEFAULT_CONFIG['version']} mode={route['mode']} complexity={route['complexity']} "
        f"risk={route['risk']} strategy={route['strategy']} "
        f"max_concurrency={limits['max_concurrency']} max_repair={limits['max_repair_rounds']} "
        f"budget={limits['max_agent_calls']} (reserve_review={reserve_review}) "
        f"conv={conv_id or '-'} step={step_idx}"
    )

    criteria: List[str] = list(ctx["acceptance_criteria"])
    strict_hashing, hash_reason = resolve_strict_hashing(ctx, route)

    # Dry-run returns routing & policy plan with zero LLM calls
    if ctx["dry_run"]:
        report = build_terminal_report(
            status="DRY_RUN_OK",
            summary="Policy validation, adaptive routing, and minimal context scan succeeded (0 agent calls).",
            workdir=str(ctx["workdir"]),
            config_source=ctx["config_source"],
            route=route,
            budget=budget,
            token_tracker=token_tracker,
            acceptance_criteria=ctx["acceptance_criteria"],
            timing_ms=_timing(),
            par_ws_mode=par_ws_mode,
            snapshot_coverage=build_snapshot_coverage_metadata(None, hash_reason),
            extra={**extra_meta, "context_preview": json.loads(context_json)},
        )
        phase("Final Report")  # noqa: F821
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    before_snapshot = snapshot_workdir(ctx["workdir"], ignore_dirs, strict_hashing=strict_hashing)
    latest_snapshot = before_snapshot

    # P1-1: Deterministic Route (0 agent calls unless high-risk mandates security review)
    if route["strategy"] == "deterministic":
        phase("Deterministic Execute")  # noqa: F821
        det_cmds = ctx["deterministic_commands"] or ctx["verify_commands"]
        if not det_cmds:
            report = build_terminal_report(
                status="NEEDS_INPUT",
                summary="Deterministic route selected with no commands to run.",
                workdir=str(ctx["workdir"]),
                config_source=ctx["config_source"],
                route=route,
                budget=budget,
                token_tracker=token_tracker,
                missing_inputs=["Non-empty 'deterministic_commands' or 'verify_commands'."],
                timing_ms=_timing(),
                par_ws_mode=par_ws_mode,
                snapshot_coverage=build_snapshot_coverage_metadata(latest_snapshot, hash_reason),
                extra=extra_meta,
            )
            phase("Final Report")  # noqa: F821
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return report

        t_v = time.monotonic()
        verify_results = run_verify_commands(
            det_cmds,
            ctx["workdir"],
            limits["verify_timeout_sec"],
            limits["max_evidence_chars"],
        )
        verify_ms_total += int((time.monotonic() - t_v) * 1000)

        changed_files, scope_violations, latest_snapshot = audit_scope(
            before_snapshot,
            ctx["workdir"],
            ignore_dirs,
            ctx["allowed_paths"],
            ctx["read_only"],
            strict_hashing=strict_hashing,
        )
        if not criteria:
            criteria = [f"Deterministic command succeeds (exit=0): {c}" for c in det_cmds]

        det_review_res: Optional[Dict[str, Any]] = None
        det_review_history: List[Dict[str, Any]] = []
        det_sec_findings: List[str] = []
        det_review_issues: List[Dict[str, Any]] = []

        if scope_violations:
            det_status = "BLOCKED_POLICY"
            det_summary = "Scope violation detected after deterministic execution."
            crit_ev: List[Dict[str, Any]] = []
        elif route.get("require_review"):
            # V1.1.1 Fix 4: High-risk deterministic route MUST NOT unconditionally skip security review
            if not budget.can_spend(1):
                det_status = "STOPPED_LIMIT"
                det_summary = "High-risk deterministic route requires security review, but agent call budget is exhausted."
                crit_ev = []
            else:
                phase("High-Risk Security Review")  # noqa: F821
                rev_model = route.get("reviewer_model", "pro")
                budget.spend(rev_model, 1)
                t_a = time.monotonic()
                det_review_res = await agent(  # noqa: F821
                    build_review_prompt(
                        ctx,
                        route,
                        criteria,
                        changed_files,
                        [],
                        verify_results,
                        deduplicate_errors(verify_results, []),
                        0,
                    ),
                    schema=REVIEW_SCHEMA,
                    role="Token-Saver Security Reviewer",
                    type_name=ctx["type_name"],
                    workspace="inherit",
                    model=rev_model,
                )
                agent_ms_total += int((time.monotonic() - t_a) * 1000)
                token_tracker.record_from_payload(det_review_res)
                det_review_history.append(det_review_res)
                det_review_issues = list(det_review_res.get("issues") or [])
                det_sec_findings = extract_unresolved_security_findings(det_review_res)

                changed_files, scope_violations, latest_snapshot = audit_scope(
                    before_snapshot,
                    ctx["workdir"],
                    ignore_dirs,
                    ctx["allowed_paths"],
                    ctx["read_only"],
                    strict_hashing=strict_hashing,
                )
                if scope_violations:
                    det_status = "BLOCKED_POLICY"
                    det_summary = "Scope violation detected after high-risk security review."
                    crit_ev = []
                else:
                    is_pass, fail_st, crit_ev, ev_reason = evaluate_acceptance_evidence(
                        criteria,
                        verify_results,
                        det_review_res,
                        [],
                        ctx["read_only"],
                        changed_files,
                        deterministic_mode=True,
                        criteria_checks=ctx["criteria_checks"],
                    )
                    det_status = "PASS" if is_pass else (
                        "BLOCKED" if fail_st == "BLOCKED" else ("FAIL" if fail_st == "NEEDS_FIX" else fail_st)
                    )
                    det_summary = ev_reason
        else:
            is_pass, fail_st, crit_ev, ev_reason = evaluate_acceptance_evidence(
                criteria,
                verify_results,
                None,
                [],
                ctx["read_only"],
                changed_files,
                deterministic_mode=True,
                criteria_checks=ctx["criteria_checks"],
            )
            det_status = "PASS" if is_pass else ("FAIL" if fail_st == "NEEDS_FIX" else fail_st)
            det_summary = ev_reason

        dedup_errors = deduplicate_errors(verify_results, det_review_issues, security_findings=det_sec_findings)
        if det_review_history:
            extra_meta["review_history"] = det_review_history

        report = build_terminal_report(
            status=det_status,
            summary=det_summary,
            workdir=str(ctx["workdir"]),
            config_source=ctx["config_source"],
            route=route,
            budget=budget,
            token_tracker=token_tracker,
            acceptance_criteria=criteria,
            criteria_evidence=crit_ev,
            changed_files=changed_files,
            verify_results=verify_results,
            dedup_errors=dedup_errors,
            policy_violations=scope_violations,
            timing_ms=_timing(),
            par_ws_mode=par_ws_mode,
            snapshot_coverage=build_snapshot_coverage_metadata(latest_snapshot, hash_reason),
            extra=extra_meta,
        )
        phase("Final Report")  # noqa: F821
        log(f"[Token-Saver] Deterministic finished status={det_status} calls={budget.calls_used}/{budget.max_calls}")  # noqa: F821
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    subtasks: List[Dict[str, Any]] = []

    # Phase 2: Optional Planning (complex tasks only)
    if route["strategy"] == "plan_execute_review":
        phase("Plan & Acceptance Criteria")  # noqa: F821
        planner_model = route["planner_model"]
        if not budget.can_spend_for_work(1, review_pending=bool(reserve_review)):
            report = build_terminal_report(
                status="STOPPED_LIMIT",
                summary="Budget too small for planning phase while preserving review reservation.",
                workdir=str(ctx["workdir"]),
                config_source=ctx["config_source"],
                route=route,
                budget=budget,
                token_tracker=token_tracker,
                timing_ms=_timing(),
                par_ws_mode=par_ws_mode,
                extra=extra_meta,
            )
            phase("Final Report")  # noqa: F821
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return report

        budget.spend(planner_model, 1)
        t_a = time.monotonic()
        plan_res = await agent(  # noqa: F821
            build_planner_prompt(ctx, route, context_json),
            schema=PLAN_SCHEMA,
            role="Token-Saver Planner",
            type_name=ctx["type_name"],
            workspace="inherit",
            model=planner_model,
        )
        agent_ms_total += int((time.monotonic() - t_a) * 1000)
        token_tracker.record_from_payload(plan_res)

        if plan_res.get("needs_user_input"):
            missing = [str(m).strip() for m in (plan_res.get("missing_inputs") or []) if str(m).strip()]
            if not missing:
                missing = ["Planner reported needs_user_input=true without specifying missing_inputs."]
            report = build_terminal_report(
                status="NEEDS_INPUT",
                summary="Planner detected missing critical requirements; stopped without guessing.",
                workdir=str(ctx["workdir"]),
                config_source=ctx["config_source"],
                route=route,
                budget=budget,
                token_tracker=token_tracker,
                missing_inputs=missing,
                timing_ms=_timing(),
                par_ws_mode=par_ws_mode,
                extra=extra_meta,
            )
            phase("Final Report")  # noqa: F821
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return report

        if not criteria:
            criteria = [str(c).strip() for c in (plan_res.get("acceptance_criteria") or []) if str(c).strip()]
        max_sub = int(route.get("max_subtasks", 4))
        subtasks = list(plan_res.get("subtasks") or [])[:max_sub]
        if ctx["read_only"]:
            for st in subtasks:
                st["read_only"] = True

    if not criteria:
        criteria = [f"Complete requested task accurately within scope: {ctx['task'][:120]}"]

    # Phase 3: Execute
    phase("Execute")  # noqa: F821
    exec_model = route["executor_model"]
    exec_outputs: List[Dict[str, Any]] = []

    if route["strategy"] == "plan_execute_review" and len(subtasks) > 1:
        waves, seq_tasks, path_errors = build_conflict_free_waves(
            subtasks,
            ctx["workdir"],
            limits["max_concurrency"],
            allowed_paths=ctx["allowed_paths"],
        )
        if path_errors:
            report = build_terminal_report(
                status="BLOCKED_POLICY",
                summary="Planner produced subtask paths violating workdir or allowed_paths.",
                workdir=str(ctx["workdir"]),
                config_source=ctx["config_source"],
                route=route,
                budget=budget,
                token_tracker=token_tracker,
                acceptance_criteria=criteria,
                policy_violations=path_errors,
                timing_ms=_timing(),
                par_ws_mode=par_ws_mode,
                extra=extra_meta,
            )
            phase("Final Report")  # noqa: F821
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return report

        for wave_idx, wave in enumerate(waves, start=1):
            native_wave: List[Dict[str, Any]] = []
            ah_wave: List[Dict[str, Any]] = []
            ah_agents: Dict[str, str] = {}
            if ab_mod is not None:
                for st in wave:
                    sel = ab_mod.select_subtask_executor(
                        st,
                        route,
                        ctx["execution_backend"],
                        external_workers=ctx["external_workers"],
                        codex_allowed=bool((ctx.get("codex_authorization") or {}).get("allowed", False)),
                    )
                    if sel["channel"] == "agenthub":
                        ah_wave.append(st)
                        ah_agents[str(st.get("id") or f"sub_{len(ah_wave)}")] = sel["agent"]
                    else:
                        native_wave.append(st)
            else:
                native_wave = list(wave)

            if native_wave:
                if not budget.can_spend_for_work(len(native_wave), review_pending=bool(reserve_review)):
                    report = build_terminal_report(
                        status="STOPPED_LIMIT",
                        summary=f"Agent call budget reached before parallel wave {wave_idx} (review budget preserved).",
                        workdir=str(ctx["workdir"]),
                        config_source=ctx["config_source"],
                        route=route,
                        budget=budget,
                        token_tracker=token_tracker,
                        acceptance_criteria=criteria,
                        timing_ms=_timing(),
                        par_ws_mode=par_ws_mode,
                        extra={**extra_meta, "exec_outputs": exec_outputs},
                    )
                    phase("Final Report")  # noqa: F821
                    print(json.dumps(report, ensure_ascii=False, indent=2))
                    return report

                budget.spend(exec_model, len(native_wave))
                log(f"[Token-Saver] Running conflict-free wave {wave_idx} ({len(native_wave)} native agent(s))")  # noqa: F821
                ws_choice = par_ws_mode if (len(native_wave) > 1 and any(not s.get("read_only") for s in native_wave)) else "inherit"
                t_a = time.monotonic()
                wave_results = await parallel(  # noqa: F821
                    native_wave,
                    lambda st: agent(  # noqa: F821
                        build_executor_prompt(
                            ctx,
                            str(st.get("goal") or ctx["task"]),
                            criteria,
                            list(st.get("owned_paths") or []),
                            bool(ctx["read_only"] or st.get("read_only")),
                            build_subtask_context(ctx, scan, st, file_cache, traj_hint),
                        ),
                        schema=EXEC_SCHEMA,
                        role=f"Execute {st.get('id', 'subtask')}",
                        type_name=ctx["type_name"],
                        workspace=ws_choice,
                        model=exec_model,
                    ),
                )
                agent_ms_total += int((time.monotonic() - t_a) * 1000)
                for wr in wave_results:
                    token_tracker.record_from_payload(wr)
                exec_outputs.extend(wave_results)

            if ah_wave and ab_mod is not None:
                model_slots = sum(1 for a in ah_agents.values() if a != "local")
                if model_slots > 0 and not budget.can_spend_for_work(model_slots, review_pending=bool(reserve_review)):
                    report = build_terminal_report(
                        status="STOPPED_LIMIT",
                        summary=f"Agent call budget reached before AgentHub wave {wave_idx} (review budget preserved).",
                        workdir=str(ctx["workdir"]),
                        config_source=ctx["config_source"],
                        route=route,
                        budget=budget,
                        token_tracker=token_tracker,
                        acceptance_criteria=criteria,
                        timing_ms=_timing(),
                        par_ws_mode=par_ws_mode,
                        extra={**extra_meta, "exec_outputs": exec_outputs},
                    )
                    phase("Final Report")  # noqa: F821
                    print(json.dumps(report, ensure_ascii=False, indent=2))
                    return report
                for ag in ah_agents.values():
                    if ag != "local":
                        budget.spend(f"agenthub:{ag}", 1)
                log(f"[Token-Saver] Dispatching wave {wave_idx} ({len(ah_wave)} subtask(s)) via AgentHub backend")  # noqa: F821
                t_a = time.monotonic()
                ah_res = ab_mod.execute_subtasks_via_agenthub(
                    workdir=ctx["workdir"],
                    task_text=ctx["task"],
                    subtasks=ah_wave,
                    criteria=criteria,
                    route=route,
                    agenthub_root=ctx["agenthub_root"],
                    agenthub_project=ctx["agenthub_project"],
                    chosen_agents=ah_agents,
                    max_handoff_chars=ctx["max_handoff_chars"],
                    timeout_sec=limits["verify_timeout_sec"],
                    custom_executor=ctx.get("agenthub_executor"),
                )
                agent_ms_total += int((time.monotonic() - t_a) * 1000)
                for eo in ah_res.get("exec_outputs") or []:
                    token_tracker.record_from_payload(eo)
                    exec_outputs.append(eo)
                extra_meta.setdefault("handoff_metrics", []).extend(ah_res.get("handoff_metrics") or [])
                extra_meta.setdefault("agenthub_runs", []).append({
                    "wave": wave_idx,
                    "step_ids": ah_res.get("step_ids"),
                    "summary": ah_res.get("agenthub_summary"),
                    "session_refs": ah_res.get("session_refs"),
                })

        if seq_tasks:
            if not budget.can_spend_for_work(len(seq_tasks), review_pending=bool(reserve_review)):
                report = build_terminal_report(
                    status="STOPPED_LIMIT",
                    summary="Agent call budget reached before sequential subtasks (review budget preserved).",
                    workdir=str(ctx["workdir"]),
                    config_source=ctx["config_source"],
                    route=route,
                    budget=budget,
                    token_tracker=token_tracker,
                    acceptance_criteria=criteria,
                    timing_ms=_timing(),
                    par_ws_mode=par_ws_mode,
                    extra={**extra_meta, "exec_outputs": exec_outputs},
                )
                phase("Final Report")  # noqa: F821
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return report

            budget.spend(exec_model, len(seq_tasks))
            log(f"[Token-Saver] Running {len(seq_tasks)} overlapping/unspecified subtask(s) sequentially")  # noqa: F821
            t_a = time.monotonic()
            seq_results = await pipeline(  # noqa: F821
                seq_tasks,
                lambda st: agent(  # noqa: F821
                    build_executor_prompt(
                        ctx,
                        str(st.get("goal") or ctx["task"]),
                        criteria,
                        list(st.get("owned_paths") or []),
                        bool(ctx["read_only"] or st.get("read_only")),
                        build_subtask_context(ctx, scan, st, file_cache, traj_hint),
                    ),
                    schema=EXEC_SCHEMA,
                    role=f"Execute {st.get('id', 'seq')}",
                    type_name=ctx["type_name"],
                    workspace="inherit",
                    model=exec_model,
                ),
            )
            agent_ms_total += int((time.monotonic() - t_a) * 1000)
            for sr in seq_results:
                token_tracker.record_from_payload(sr)
            exec_outputs.extend(seq_results)
    else:
        single_goal = str(subtasks[0].get("goal")) if len(subtasks) == 1 else ctx["task"]
        single_paths = list(subtasks[0].get("owned_paths") or []) if len(subtasks) == 1 else ctx["allowed_paths"]
        if len(subtasks) == 1 and not subtasks[0].get("read_only") and ctx["allowed_paths"] is not None:
            for sp in single_paths:
                norm_sp = normalize_rel_path(str(sp), ctx["workdir"])
                if norm_sp is None or not any(is_path_allowed(norm_sp, ap) for ap in ctx["allowed_paths"]):
                    report = build_terminal_report(
                        status="BLOCKED_POLICY",
                        summary=f"Planner subtask path '{sp}' violates allowed_paths.",
                        workdir=str(ctx["workdir"]),
                        config_source=ctx["config_source"],
                        route=route,
                        budget=budget,
                        token_tracker=token_tracker,
                        acceptance_criteria=criteria,
                        policy_violations=[f"Subtask owned_path '{sp}' is outside allowed_paths {ctx['allowed_paths']}."],
                        timing_ms=_timing(),
                        par_ws_mode=par_ws_mode,
                        extra=extra_meta,
                    )
                    phase("Final Report")  # noqa: F821
                    print(json.dumps(report, ensure_ascii=False, indent=2))
                    return report

        if not budget.can_spend_for_work(1, review_pending=bool(reserve_review)):
            report = build_terminal_report(
                status="STOPPED_LIMIT",
                summary="Agent call budget exhausted before execution (review reservation active).",
                workdir=str(ctx["workdir"]),
                config_source=ctx["config_source"],
                route=route,
                budget=budget,
                token_tracker=token_tracker,
                acceptance_criteria=criteria,
                timing_ms=_timing(),
                par_ws_mode=par_ws_mode,
                extra=extra_meta,
            )
            phase("Final Report")  # noqa: F821
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return report

        single_st = subtasks[0] if len(subtasks) == 1 else {
            "id": "single",
            "goal": single_goal,
            "owned_paths": single_paths or [],
            "read_only": ctx["read_only"],
            "role": "implement",
        }
        single_sel = (
            ab_mod.select_subtask_executor(
                single_st,
                route,
                ctx["execution_backend"],
                is_critical=(route.get("risk") == "high" or route.get("complexity") == "complex"),
                external_workers=ctx["external_workers"],
                codex_allowed=bool((ctx.get("codex_authorization") or {}).get("allowed", False)),
            )
            if ab_mod is not None
            else {"channel": "native", "agent": "antigravity"}
        )
        if ab_mod is not None and single_sel["channel"] == "agenthub":
            if single_sel["agent"] != "local":
                budget.spend(f"agenthub:{single_sel['agent']}", 1)
            log(f"[Token-Saver] Executing single task via AgentHub backend (agent={single_sel['agent']})")  # noqa: F821
            t_a = time.monotonic()
            ah_res = ab_mod.execute_subtasks_via_agenthub(
                workdir=ctx["workdir"],
                task_text=ctx["task"],
                subtasks=[single_st],
                criteria=criteria,
                route=route,
                agenthub_root=ctx["agenthub_root"],
                agenthub_project=ctx["agenthub_project"],
                chosen_agents={str(single_st.get("id") or "single"): single_sel["agent"]},
                max_handoff_chars=ctx["max_handoff_chars"],
                timeout_sec=limits["verify_timeout_sec"],
                custom_executor=ctx.get("agenthub_executor"),
            )
            agent_ms_total += int((time.monotonic() - t_a) * 1000)
            for eo in ah_res.get("exec_outputs") or []:
                token_tracker.record_from_payload(eo)
                exec_outputs.append(eo)
            extra_meta.setdefault("handoff_metrics", []).extend(ah_res.get("handoff_metrics") or [])
            extra_meta.setdefault("agenthub_runs", []).append({
                "wave": 1,
                "step_ids": ah_res.get("step_ids"),
                "summary": ah_res.get("agenthub_summary"),
                "session_refs": ah_res.get("session_refs"),
            })
        else:
            budget.spend(exec_model, 1)
            single_ctx = (
                build_subtask_context(ctx, scan, subtasks[0], file_cache, traj_hint)
                if len(subtasks) == 1
                else context_json
            )
            t_a = time.monotonic()
            single_res = await agent(  # noqa: F821
                build_executor_prompt(
                    ctx,
                    single_goal,
                    criteria,
                    single_paths,
                    ctx["read_only"],
                    single_ctx,
                ),
                schema=EXEC_SCHEMA,
                role="Token-Saver Executor",
                type_name=ctx["type_name"],
                workspace="inherit",
                model=exec_model,
            )
            agent_ms_total += int((time.monotonic() - t_a) * 1000)
            token_tracker.record_from_payload(single_res)
            exec_outputs.append(single_res)

    # P0-6 & P0-7: Always audit disk scope immediately after execution (even on BLOCKED/NEEDS_INPUT)
    reported_mods: List[str] = []
    for eo in exec_outputs:
        if isinstance(eo, dict):
            reported_mods.extend(str(m).strip() for m in (eo.get("files_modified") or []) if str(m).strip())

    changed_files, exec_scope_violations, latest_snapshot = audit_scope(
        before_snapshot,
        ctx["workdir"],
        ignore_dirs,
        ctx["allowed_paths"],
        ctx["read_only"],
        reported_modified=reported_mods,
        strict_hashing=strict_hashing,
    )
    if exec_scope_violations:
        report = build_terminal_report(
            status="BLOCKED_POLICY",
            summary="Scope or read_only violation detected immediately after execution.",
            workdir=str(ctx["workdir"]),
            config_source=ctx["config_source"],
            route=route,
            budget=budget,
            token_tracker=token_tracker,
            acceptance_criteria=criteria,
            changed_files=changed_files,
            policy_violations=exec_scope_violations,
            timing_ms=_timing(),
            par_ws_mode=par_ws_mode,
            extra={**extra_meta, "exec_outputs": exec_outputs},
        )
        phase("Final Report")  # noqa: F821
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    # P0-1 & P0-2: Stop immediately if any executor returned BLOCKED or NEEDS_INPUT (even with empty missing_inputs)
    exec_stop_status, exec_missing, exec_stop_summary = inspect_exec_outcomes(exec_outputs)
    if exec_stop_status is not None:
        report = build_terminal_report(
            status=exec_stop_status,
            summary=exec_stop_summary,
            workdir=str(ctx["workdir"]),
            config_source=ctx["config_source"],
            route=route,
            budget=budget,
            token_tracker=token_tracker,
            acceptance_criteria=criteria,
            changed_files=changed_files,
            missing_inputs=exec_missing,
            timing_ms=_timing(),
            par_ws_mode=par_ws_mode,
            extra={**extra_meta, "exec_outputs": exec_outputs},
        )
        phase("Final Report")  # noqa: F821
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    # Phase 4: Verify, Review & Bounded Repair Loop
    phase("Verify & Review")  # noqa: F821
    reviewer_handle = None
    if route.get("require_review", False):
        reviewer_handle = agent(  # noqa: F821
            "You are Token-Saver Reviewer. Audit against acceptance criteria, raw verification evidence, and scope/security rules.",
            schema=REVIEW_SCHEMA,
            role="Token-Saver Reviewer",
            type_name=ctx["type_name"],
            workspace="inherit",
            model=route["reviewer_model"],
        )

    prev_root_causes: Optional[Tuple[str, ...]] = None
    prev_failed_cmds: List[str] = []
    final_status = "NEEDS_VERIFICATION"
    final_summary = "Completed execution."
    criteria_evidence: List[Dict[str, Any]] = []
    verify_results: List[Dict[str, Any]] = []
    dedup_errors: List[Dict[str, Any]] = []
    review_history: List[Dict[str, Any]] = []
    policy_violations_final: List[str] = []

    try:
        max_rounds = limits["max_repair_rounds"]
        for round_idx in range(0, max_rounds + 1):
            changed_files, scope_violations, latest_snapshot = audit_scope(
                before_snapshot,
                ctx["workdir"],
                ignore_dirs,
                ctx["allowed_paths"],
                ctx["read_only"],
                strict_hashing=strict_hashing,
            )
            if scope_violations:
                final_status = "BLOCKED_POLICY"
                final_summary = "Scope violation detected before verification."
                policy_violations_final = scope_violations
                break

            # Run deterministic verification commands (targeted first on repair rounds, full regression when green)
            if ctx["verify_commands"]:
                t_v = time.monotonic()
                verify_results = run_targeted_and_regression_verify(
                    ctx["verify_commands"],
                    prev_failed_cmds if round_idx > 0 else [],
                    ctx["workdir"],
                    limits["verify_timeout_sec"],
                    limits["max_evidence_chars"],
                )
                verify_ms_total += int((time.monotonic() - t_v) * 1000)

                # P0-6: Re-check scope after verify_commands (commands themselves might mutate unauthorized paths)
                changed_files, post_cmd_violations, latest_snapshot = audit_scope(
                    before_snapshot,
                    ctx["workdir"],
                    ignore_dirs,
                    ctx["allowed_paths"],
                    ctx["read_only"],
                    strict_hashing=strict_hashing,
                )
                if post_cmd_violations:
                    final_status = "BLOCKED_POLICY"
                    final_summary = "Scope violation detected after verify_commands execution."
                    policy_violations_final = post_cmd_violations
                    break
            else:
                verify_results = []

            prev_failed_cmds = [v["command"] for v in verify_results if not v.get("passed")]
            dedup_errors = deduplicate_errors(verify_results, [])

            review_res: Optional[Dict[str, Any]] = None
            review_issues: List[Dict[str, Any]] = []
            failed_criteria: List[str] = []
            unresolved_sec: List[str] = []

            if reviewer_handle is not None:
                if not budget.can_spend(1):
                    final_status = "STOPPED_LIMIT"
                    final_summary = "Agent call budget reached before review turn."
                    break
                budget.spend(route["reviewer_model"], 1)
                t_a = time.monotonic()
                review_res = await reviewer_handle(
                    build_review_prompt(
                        ctx,
                        route,
                        criteria,
                        changed_files,
                        exec_outputs,
                        verify_results,
                        dedup_errors,
                        round_idx,
                    ),
                    REVIEW_SCHEMA,
                )
                agent_ms_total += int((time.monotonic() - t_a) * 1000)
                token_tracker.record_from_payload(review_res)
                review_history.append(review_res)
                review_issues = list(review_res.get("issues") or [])
                failed_criteria = list(review_res.get("failed_criteria") or [])
                unresolved_sec = extract_unresolved_security_findings(review_res)

                # P0-6: Re-check scope after reviewer_handle (reviewer should never write out-of-scope or in read_only)
                changed_files, post_rev_violations, latest_snapshot = audit_scope(
                    before_snapshot,
                    ctx["workdir"],
                    ignore_dirs,
                    ctx["allowed_paths"],
                    ctx["read_only"],
                    strict_hashing=strict_hashing,
                )
                if post_rev_violations:
                    final_status = "BLOCKED_POLICY"
                    final_summary = "Scope violation detected after Reviewer turn."
                    policy_violations_final = post_rev_violations
                    break

            dedup_errors = deduplicate_errors(verify_results, review_issues, security_findings=unresolved_sec)

            if review_res and review_res.get("verdict") == "BLOCKED":
                final_status = "BLOCKED"
                final_summary = review_res.get("summary") or "Reviewer blocked the delivery."
                break

            is_pass, eval_status, criteria_evidence, eval_reason = evaluate_acceptance_evidence(
                criteria,
                verify_results,
                review_res,
                exec_outputs,
                ctx["read_only"],
                changed_files,
                deterministic_mode=False,
                criteria_checks=ctx["criteria_checks"],
            )
            if is_pass:
                final_status = "PASS"
                final_summary = (
                    (review_res.get("summary") if review_res else "")
                    or (exec_outputs[-1].get("summary") if exec_outputs else eval_reason)
                )
                break

            if eval_status == "NEEDS_VERIFICATION" and not dedup_errors and not failed_criteria:
                final_status = "NEEDS_VERIFICATION"
                final_summary = eval_reason
                break

            # Stop on repeated identical root causes across consecutive rounds
            cur_rc = tuple(sorted(e["root_cause_id"] for e in dedup_errors))
            if (
                limits["stop_on_repeated_root_cause"]
                and prev_root_causes is not None
                and cur_rc
                and cur_rc == prev_root_causes
            ):
                final_status = "STOPPED_REPEATED_ERROR"
                final_summary = (
                    f"Stopped early in round {round_idx}: identical root-cause error signature "
                    f"{list(cur_rc)} repeated without progress."
                )
                break
            prev_root_causes = cur_rc

            if round_idx >= max_rounds:
                final_status = "STOPPED_LIMIT"
                final_summary = f"Reached max_repair_rounds ({max_rounds}) with remaining failures."
                break

            # P0-7: Do not enter code-modifying repair loop in read_only mode
            if ctx["read_only"]:
                final_status = "NEEDS_VERIFICATION" if eval_status == "NEEDS_VERIFICATION" else "STOPPED_LIMIT"
                final_summary = "read_only=True forbids automated code repair rounds."
                break

            # P1-3 & P1-5: Preserve review budget when reviewer_handle is active; Flash-first, Pro escalation on round 2+
            need_review_after_repair = reviewer_handle is not None
            if not budget.can_spend_for_work(1, review_pending=need_review_after_repair):
                final_status = "STOPPED_LIMIT"
                final_summary = "Agent call budget exhausted before repair round (review budget preserved)."
                break

            repair_model = select_repair_model(round_idx, route, dedup_errors, review_issues, ctx["config"])
            pre_repair_snapshot = snapshot_workdir(ctx["workdir"], ignore_dirs, strict_hashing=strict_hashing)

            budget.spend(repair_model, 1)
            log(f"[Token-Saver] Entering repair round {round_idx + 1}/{max_rounds} (model={repair_model})")  # noqa: F821
            t_a = time.monotonic()
            repair_res = await agent(  # noqa: F821
                build_repair_prompt(ctx, dedup_errors, failed_criteria, changed_files, round_idx + 1),
                schema=EXEC_SCHEMA,
                role=f"Token-Saver Repair #{round_idx + 1}",
                type_name=ctx["type_name"],
                workspace="inherit",
                model=repair_model,
            )
            agent_ms_total += int((time.monotonic() - t_a) * 1000)
            token_tracker.record_from_payload(repair_res)
            exec_outputs.append(repair_res)

            # P0-6: Audit scope after repair turn
            rep_mods = [str(m).strip() for m in (repair_res.get("files_modified") or []) if str(m).strip()] if isinstance(repair_res, dict) else []
            changed_files, rep_violations, latest_snapshot = audit_scope(
                before_snapshot,
                ctx["workdir"],
                ignore_dirs,
                ctx["allowed_paths"],
                ctx["read_only"],
                reported_modified=rep_mods,
                strict_hashing=strict_hashing,
            )
            if rep_violations:
                final_status = "BLOCKED_POLICY"
                final_summary = "Scope violation detected after Repair turn."
                policy_violations_final = rep_violations
                break

            # P0-1 & P0-2: Check Repair BLOCKED or NEEDS_INPUT (even with empty missing_inputs)
            rep_stop_status, rep_missing, rep_stop_summary = inspect_exec_outcomes([repair_res])
            if rep_stop_status is not None:
                final_status = rep_stop_status
                final_summary = rep_stop_summary
                extra_meta["missing_inputs_from_repair"] = rep_missing
                break

            # P1-8: Stop early if repair turn made zero disk changes while failures exist
            post_repair_snapshot = snapshot_workdir(ctx["workdir"], ignore_dirs, strict_hashing=strict_hashing)
            latest_snapshot = post_repair_snapshot
            repair_delta = diff_snapshots(pre_repair_snapshot, post_repair_snapshot)
            if not repair_delta:
                final_status = "STOPPED_NO_PROGRESS"
                final_summary = (
                    f"Repair round {round_idx + 1} made zero file changes while issues remained; stopped early."
                )
                break
    finally:
        if reviewer_handle is not None:
            del reviewer_handle

    phase("Final Report")  # noqa: F821
    extra_meta["file_cache_stats"] = {
        "disk_reads": file_cache.disk_reads,
        "cache_hits": file_cache.cache_hits,
    }
    extra_meta["exec_outputs"] = exec_outputs
    extra_meta["review_history"] = review_history
    missing_final = extra_meta.pop("missing_inputs_from_repair", [])

    report = build_terminal_report(
        status=final_status,
        summary=final_summary,
        workdir=str(ctx["workdir"]),
        config_source=ctx["config_source"],
        route=route,
        budget=budget,
        token_tracker=token_tracker,
        acceptance_criteria=criteria,
        criteria_evidence=criteria_evidence,
        changed_files=changed_files,
        verify_results=verify_results,
        dedup_errors=dedup_errors,
        missing_inputs=missing_final,
        policy_violations=policy_violations_final,
        timing_ms=_timing(),
        par_ws_mode=par_ws_mode,
        snapshot_coverage=build_snapshot_coverage_metadata(latest_snapshot, hash_reason),
        extra=extra_meta,
    )
    log(  # noqa: F821
        f"[Token-Saver] Finished status={final_status} calls={budget.calls_used}/{budget.max_calls} "
        f"changed={len(changed_files)}"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


# Top-level entry point supported by Antigravity run_workflow (Python 3.8+ top-level await)
final_report = await run_token_saver_workflow()  # noqa: F704
