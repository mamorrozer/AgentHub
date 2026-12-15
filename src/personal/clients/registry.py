"""AgentHub personal client registry.

Read-only discovery of locally installed clients and pure argv builders for
their documented non-interactive interfaces.

Safety contract
---------------
* No token, cookie, API key, private key or account file is ever read.
* No model task is launched by this module; it only composes argv lists.
* No network request is made here and no PATH / registry / global config is
  modified.
* Permission prompts are preserved: no ``--auto`` or
  ``--dangerously-bypass-approvals-and-sandbox`` is ever emitted.
* Because ``build_command`` must return ``list[str] | None``, the reason for a
  ``None`` result is attached in :data:`LAST_BLOCK_REASON` (keyed by agent) and
  also printed to stderr.  ``probe()['agents'][agent]['block_reason']`` carries
  the same information for callers that prefer a structured source.
* Real-request results are recorded as read-only status/evidence references.
  This module never replays a model request and never purchases quota.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

AGENTS = ("opencode", "doubao", "antigravity", "workbuddy", "codex", "local")

# Real-request status vocabulary. These are recorded facts from separate
# evidence runs; this module only reports them and never executes a request.
REAL_REQUEST_STATUS = {
    "opencode": "QUOTA_BLOCKED",
    "doubao": "VERIFIED",
    "antigravity": "VERIFIED_CLI",  # native agy.exe real request (TASK38 + TASK39)
    "workbuddy": "MANUAL_REQUIRED",
    "codex": "UNVERIFIED",  # 动态探测；未实测前不写成功
    "local": "N/A",
}
VERIFIED_REAL_REQUEST = REAL_REQUEST_STATUS["doubao"]      # VERIFIED
QUOTA_BLOCKED = REAL_REQUEST_STATUS["opencode"]           # QUOTA_BLOCKED
MANUAL_REQUIRED = REAL_REQUEST_STATUS["workbuddy"]        # MANUAL_REQUIRED

# Read-only pointers to evidence produced outside this module.
REAL_REQUEST_EVIDENCE = {
    "opencode": (
        "AI_APICallError: Free usage limit reached (mimo-v2.6-flash-free, "
        "hy4-flash-free); see docs/AGENT_CAPABILITY_MATRIX.md"
    ),
    "doubao": (
        "TASK38 real doubao CLI run; evidence pack is not shipped in this "
        "distribution (see docs/AGENT_CAPABILITY_MATRIX.md)."
    ),
    "workbuddy": "ACP_INITIALIZE_UNPROVEN; MANUAL_REQUIRED handoff only",
    "codex": "No recorded real request yet; capability probed at dispatch time.",
    "antigravity": (
        "TASK38/TASK39 real agy.exe runs; evidence pack is not shipped in this "
        "distribution (see docs/AGENT_CAPABILITY_MATRIX.md)."
    ),
    "local": "N/A (in-process LocalOnlyAdapter, LOCAL_DETERMINISTIC)",
}

HERE = Path(__file__).resolve().parent
from personal import runtime as _runtime
EVIDENCE_DIR = _runtime.data_root() / "clients" / "evidence"
EVIDENCE_FILE = EVIDENCE_DIR / "probe.json"
SANDBOX_DIR = EVIDENCE_DIR / "sandbox"
MATRIX_FILE = HERE / "CAPABILITY_MATRIX.json"

LAST_BLOCK_REASON: dict[str, str] = {}

_HELP_SUMMARY = {
    "opencode": (
        "opencode 1.19.5; official non-interactive interface: "
        "`opencode run [message..]` with --dir/--agent/--model/--format json/"
        "--title/--pure/--print-logs/--log-level. `--help`, `--version` work "
        "without login."
    ),
    "doubao": (
        "doubao 2.38.2; official non-interactive interface: "
        "`doubao -C <dir> -p <prompt> [--model ID] [--effort LEVEL] "
        "[--permission-mode ask_always] [--output-format json]`; "
        "`auth status` reports login state without reading credentials."
    ),
    "workbuddy": (
        "WorkBuddy is an Electron desktop application (WorkBuddy.exe). "
        "`--help` prints Node.js runtime options and `--version` returns the "
        "bundled Node version v22.21.1, NOT a WorkBuddy product version and "
        "NOT a client task interface. No official non-interactive CLI/ACP "
        "launch command is documented; ACP initialize is unproven "
        "(ACP_INITIALIZE_UNPROVEN). No command is inferred from config files. "
        "Its safe-bin shim only exposes rm/rmdir/unlink. Human handoff only."
    ),
    "antigravity": (
        "Antigravity 44.9.1 ConversationService remains an optional fallback; "
        "Current native agy.exe v1.5.27 lives at tools/agy/bin/agy.exe "
        "(SHA-256 pinned) and is the primary "
        "non-interactive interface. No ANTIGRAVITY_* env is required for agy."
    ),
    "codex": (
        "Codex CLI is optional: `codex exec` is used only when the project or "
        "machine explicitly enables it and the executable is found."
    ),
    "local": (
        "In-process LocalOnlyAdapter (LOCAL_DETERMINISTIC). No external CLI "
        "exists by design; no model launch is authorized for this path."
    ),
}

_BLOCK_REASON = {
    "opencode": (
        "QUOTA_BLOCKED: OpenCode free usage limit reached "
        "(AI_APICallError: Free usage limit reached; mimo-v2.6-flash-free and "
        "hy4-flash-free). No further test requests, no purchase, no automatic "
        "replay."
    ),
    "doubao": None,  # VERIFIED (REAL_REQUEST); not blocked.
    "workbuddy": (
        "NO_OFFICIAL_NONINTERACTIVE_INTERFACE / ACP_INITIALIZE_UNPROVEN: "
        "WorkBuddy is a GUI desktop application; no supported headless/ACP "
        "command was confirmed, and a command must not be inferred from config "
        "files. MANUAL_REQUIRED."
    ),
    "antigravity": (
        "NO_SESSION_CONTEXT is no longer a blocker for local execution: the "
        "native agy.exe path is used without ANTIGRAVITY_* environment variables. "
        "Desktop ConversationService stays an optional fallback. Model identity "
        "must be reported by the CLI; otherwise it stays UNKNOWN."
    ),
    "codex": (
        "OPT_IN_NOT_ENABLED: 可选客户端，需在客户端启用配置中显式启用；"
        "未启用时不参与调度，也不构成硬依赖。"
    ),
    "local": (
        "LOCAL_DETERMINISTIC_NO_CLI: 'local' is the in-process "
        "LocalOnlyAdapter, not a client executable; there is no argv to build."
    ),
}


def _block(agent: str, code: str, reason: str) -> None:
    message = f"{code}: {reason}"
    LAST_BLOCK_REASON[agent] = message
    print(f"[registry] {agent}: {message}", file=sys.stderr)
    return None


_ANTIGRAVITY_NO_CONTEXT = "当前会话无合法 Antigravity 桌面会话上下文；原生 agy.exe 路径不受影响"


def _agy_module():
    _repo_root = Path(__file__).resolve().parents[3]
    src = _repo_root / "adapters" / "antigravity" / "src"
    if not src.is_dir():
        src = _repo_root / "antigravity" / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from antigravity_worker import discovery  # noqa: WPS433
    return discovery


def _configured_agy_pin() -> str:
    try:
        _ci_cfg = Path(__file__).resolve().parents[3] / "adapters" / "client_integration" / "configs" / "clients.json"
        if not _ci_cfg.is_file():
            _ci_cfg = Path(__file__).resolve().parents[3] / "client_integration" / "configs" / "clients.json"
        config = json.loads(_ci_cfg.read_text(encoding="utf-8"))
        return str((config.get("antigravity-cli") or {}).get("executable_sha256") or "").strip().lower()
    except Exception:
        return ""


def _antigravity_state() -> dict:
    """Read-only discovery of the native CLI; never reads credentials."""
    required = ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_PROJECT_ID")
    present = {name: bool(os.environ.get(name, "").strip()) for name in required}
    context_ok = all(present.values())
    try:
        discovery = _agy_module()
        report = discovery.discover_antigravity(run_probes=False)
        cli = report["interfaces"]["agy_cli"]
        exe = cli.get("executable")
        actual_sha = (cli.get("executable_sha256") or "").lower()
    except Exception:
        exe, actual_sha = None, ""
    pin = _configured_agy_pin()
    pin_ok = bool(actual_sha) and len(pin) == 64 and actual_sha == pin
    status = "AGY_CLI_READY" if exe and pin_ok else ("AGY_CLI_SHA_MISMATCH" if exe else "AGY_CLI_NOT_INSTALLED")
    return {
        "status": status,
        "context_ok": context_ok,
        "env_presence": present,
        "agy_cli_installed": bool(exe),
        "agy_cli_executable": exe,
        "agy_cli_sha256": actual_sha,
        "agy_cli_sha256_pinned": pin,
        "agy_cli_pin_ok": pin_ok,
        "model": "UNKNOWN",
        "models_source": "`agy models` (read-only discovery)",
        "block_reason": None if exe and pin_ok else (
            "AGY_CLI_NOT_INSTALLED: 未找到 tools/agy/bin/agy.exe、AGENTHUB_AGY_EXE 或 PATH 中的 agy"
            if not exe else "AGY_CLI_SHA_MISMATCH: agy.exe 的 SHA-256 与固定值不一致，fail-closed"
        ),
    }


def _antigravity_probe_entry() -> dict:
    info = _antigravity_state()
    version = None
    models: list[dict] = []
    try:
        report = _agy_module().discover_antigravity(run_probes=True)
        cli = report["interfaces"]["agy_cli"]
        version = cli.get("version")
        models = cli.get("discovered_models") or []
    except Exception:
        pass
    return {
        "status": info["status"],
        "executable": info["agy_cli_executable"],
        "version": version,
        "version_exit_code": 0 if version else None,
        "help_summary": _HELP_SUMMARY["antigravity"],
        "block_reason": info["block_reason"],
        "real_request_status": REAL_REQUEST_STATUS["antigravity"],
        "real_request_evidence": REAL_REQUEST_EVIDENCE["antigravity"],
        "agy_cli_installed": info["agy_cli_installed"],
        "agy_cli_sha256": info["agy_cli_sha256"],
        "agy_cli_sha256_pinned": info["agy_cli_sha256_pinned"],
        "session_context_present": info["context_ok"],
        "env_presence": info["env_presence"],
        "discovered_models": [m.get("model_id") for m in models],
        "model": "UNKNOWN",
        "model_note": "请求模型与实际上报模型严格分开；CLI 未上报时保持 unknown",
    }


def _antigravity_command(prompt: str, workdir: str) -> list[str] | None:
    """Official native CLI argv when installed; otherwise fail closed."""
    info = _antigravity_state()
    if info["agy_cli_installed"] and info["agy_cli_pin_ok"]:
        try:
            from antigravity_worker.broker_integration import build_personal_registry_entry
            entry = build_personal_registry_entry({"model": "gemini-4-hydrogen-medium"})
            command = entry["build_command"](prompt, workdir, None)
            if command:
                return command
        except Exception as exc:
            return _block("antigravity", "AGY_CLI_UNAVAILABLE", str(exc))
    if info["agy_cli_installed"]:
        return _block("antigravity", "AGY_CLI_SHA_MISMATCH", info["block_reason"] or "SHA mismatch")
    return _block("antigravity", "AGY_CLI_NOT_INSTALLED",
                  "未找到原生 agy.exe；桌面 ConversationService 仅作可选回退")


def _which(agent: str) -> str | None:
    """Locate an executable without reading any of its config or credentials."""
    if agent == "opencode":
        found = shutil.which("opencode")
        return str(Path(found).resolve()) if found else None
    if agent == "doubao":
        override = os.environ.get("AGENTHUB_DOUBAO_EXE")
        if override:
            return override if Path(override).exists() else None
        # Prefer the installed desktop CLI over a PATH shim.  The sandbox
        # runtime's doubao.cmd can exist while its @bytedance/doubao-cli
        # package is absent; launching it fails immediately with
        # MODULE_NOT_FOUND.  The real 2.38.2 executable lives here.
        localappdata = os.environ.get("LOCALAPPDATA", "")
        candidate = Path(localappdata) / "doubao_cli" / "app" / "current" / "doubao.exe"
        if candidate.exists():
            return str(candidate)
        found = shutil.which("doubao")
        if found:
            return str(Path(found).resolve())
        return None
    if agent == "workbuddy":
        found = shutil.which("workbuddy")
        if found:
            return str(Path(found).resolve())
        localappdata = os.environ.get("LOCALAPPDATA", "")
        candidate = Path(localappdata) / "Programs" / "WorkBuddy" / "WorkBuddy.exe"
        return str(candidate) if candidate.exists() else None
    if agent == "codex":
        try:
            from personal.clients import client_gate
            return client_gate.locate("codex")
        except Exception:
            found = shutil.which("codex")
            return str(Path(found).resolve()) if found else None
    return None


def _version(exe: str | None) -> tuple[str | None, int | None]:
    """Run only ``--version`` (documented as not requiring login)."""
    if not exe:
        return None, None
    try:
        proc = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    out = (proc.stdout or "").strip()
    version = out.splitlines()[-1].strip() if out else None
    return version, proc.returncode


def probe(include_version: bool = True) -> dict:
    """Read-only probe. Never launches a model task and never reads credentials.

    ``include_version=False`` performs discovery only (used internally by
    ``build_command`` so argv construction stays side-effect free).
    """
    agents: dict[str, dict] = {}
    for agent in AGENTS:
        if agent == "antigravity":
            # Read-only env-presence + PATH check; no --version, no network.
            agents[agent] = _antigravity_probe_entry()
            continue
        exe = _which(agent)
        if agent == "workbuddy":
            # WorkBuddy.exe --version reports the bundled Node runtime, not a
            # WorkBuddy product version; do not present it as client version.
            version, version_exit = None, None
        else:
            version, version_exit = _version(exe) if include_version else (None, None)
        status = {
            "opencode": "INSTALLED" if exe else "NOT_FOUND",
            "doubao": "INSTALLED" if exe else "NOT_FOUND",
            "workbuddy": "INSTALLED_GUI_NO_HEADLESS_INTERFACE" if exe else "NOT_FOUND",
            "codex": "INSTALLED" if exe else "NOT_FOUND",
            "local": "AVAILABLE_IN_PROCESS",
        }[agent]
        agents[agent] = {
            "status": status,
            "executable": exe,
            "version": version,
            "version_exit_code": version_exit,
            "help_summary": _HELP_SUMMARY[agent],
            "block_reason": _BLOCK_REASON[agent],
            "real_request_status": REAL_REQUEST_STATUS[agent],
            "real_request_evidence": REAL_REQUEST_EVIDENCE[agent],
        }

    return {
        "meta": {
            "schema": "agenthub.personal.clients.probe/1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "method": "PATH discovery + --version only; no credential read, "
                      "no model task launched, no network request",
            "evidence_file": str(EVIDENCE_FILE),
            "matrix_file": str(MATRIX_FILE),
        },
        "agents": agents,
    }


def build_command(agent: str, prompt: str, workdir: str, *, model: str = "",
                  effort: str = "") -> list[str] | None:
    """Build an argv list for a documented non-interactive client interface.

    ``model`` / ``effort`` are per-task overrides when the client advertises a
    command-line flag for them (doubao/codex).  Empty values keep the historical
    environment defaults so existing deployments are unchanged.

    Returns ``None`` for BLOCKED / MANUAL_REQUIRED / unknown agents; the reason
    is written to ``LAST_BLOCK_REASON[agent]`` and to stderr.  The caller is
    responsible for execution, timeouts and respecting permission prompts.
    """
    name = (agent or "").strip().lower()
    if name not in AGENTS:
        return _block(name or "<empty>", "UNKNOWN_AGENT",
                      f"supported agents are {', '.join(AGENTS)}")

    # 动态启用闸门：可选客户端（codex/opencode/workbuddy）默认关闭，
    # 只有项目/机器显式启用且能力存在时才进入调度，不做永久硬依赖。
    try:
        from personal.clients import client_gate
        gate_ok, gate_reason = client_gate.enabled(name)
        cap = client_gate.capability(name)
    except Exception:  # noqa: BLE001 - 闸门不可用时按原有硬编码边界 fail-closed
        gate_ok, gate_reason, cap = (name in {"antigravity", "doubao", "local"}), "GATE_UNAVAILABLE", {}
    if not gate_ok:
        return _block(name, "CLIENT_DISABLED",
                      "%s（可选客户端默认关闭；在 panel/client_enable.json 显式启用后才参与调度）"
                      % gate_reason)
    if cap.get("headless_interface") is False and name != "local":
        return _block(name, "NO_HEADLESS_INTERFACE",
                      "该客户端没有已证实的非交互接口，只能人工接管")

    if name == "antigravity":
        return _antigravity_command(prompt, workdir)

    if name == "opencode":
        exe = _which("opencode")
        if not exe:
            return _block(name, "EXECUTABLE_NOT_FOUND", "未找到 opencode 可执行文件")
        workdir_str = str(workdir or "")
        if not workdir_str or not Path(workdir_str).is_dir():
            return _block(name, "WORKDIR_NOT_FOUND", f"workdir does not exist: {workdir_str!r}")
        if not isinstance(prompt, str) or not prompt.strip():
            return _block(name, "EMPTY_PROMPT", "prompt must be a non-empty string")
        cmd = [
            exe, "--pure", "--print-logs", "--log-level", "WARN",
            "run", "--dir", workdir_str,
            "--agent", os.environ.get("AGENTHUB_OPENCODE_AGENT", "ah_synthetic"),
            "--format", "json",
            "--title", os.environ.get("AGENTHUB_OPENCODE_TITLE", "AgentHub personal"),
        ]
        model = os.environ.get("AGENTHUB_OPENCODE_MODEL")
        if model:
            cmd += ["--model", model]
        cmd += ["--", prompt]
        return cmd

    if name == "codex":
        exe = _which("codex")
        if not exe:
            return _block(name, "EXECUTABLE_NOT_FOUND", "未找到 codex 可执行文件")
        workdir_str = str(workdir or "")
        if not workdir_str or not Path(workdir_str).is_dir():
            return _block(name, "WORKDIR_NOT_FOUND", f"workdir does not exist: {workdir_str!r}")
        if not isinstance(prompt, str) or not prompt.strip():
            return _block(name, "EMPTY_PROMPT", "prompt must be a non-empty string")
        cmd = [
            exe, "exec",
            "--skip-git-repo-check",
            "-C", workdir_str,
            "--sandbox", os.environ.get("AGENTHUB_CODEX_SANDBOX", "workspace-write"),
            "--json",
        ]
        model = str(model or "").strip() or os.environ.get("AGENTHUB_CODEX_MODEL")
        if model:
            cmd += ["-m", model]
        cmd += ["--", prompt]
        return cmd

    if name == "workbuddy":
        return _block(name, *_BLOCK_REASON[name].split(": ", 1))

    if name == "local":
        return _block(name, *_BLOCK_REASON[name].split(": ", 1))

    if not isinstance(prompt, str) or not prompt.strip():
        return _block(name, "EMPTY_PROMPT", "prompt must be a non-empty string")

    workdir_str = str(workdir or "")
    if not workdir_str or not Path(workdir_str).is_dir():
        return _block(name, "WORKDIR_NOT_FOUND",
                      f"workdir does not exist: {workdir_str!r}")

    exe = _which(name)
    if not exe:
        return _block(name, "EXECUTABLE_NOT_FOUND",
                      f"no official executable located for {name}")

    if name == "opencode":
        cmd = [
            exe, "--pure", "--print-logs", "--log-level", "WARN",
            "run", "--dir", workdir_str,
            "--agent", os.environ.get("AGENTHUB_OPENCODE_AGENT", "ah_synthetic"),
            "--format", "json",
            "--title", os.environ.get("AGENTHUB_OPENCODE_TITLE", "AgentHub personal"),
        ]
        model = os.environ.get("AGENTHUB_OPENCODE_MODEL")
        if model:
            cmd += ["--model", model]
        cmd += ["--", prompt]
        return cmd

    # doubao: official single-shot interface. Permission prompt is preserved.
    # Explicit per-step values win over the machine-level environment defaults.
    effective_model = str(model or "").strip() or os.environ.get("AGENTHUB_DOUBAO_MODEL", "seed-lite-7b")
    effective_effort = str(effort or "").strip() or os.environ.get("AGENTHUB_DOUBAO_EFFORT", "low")
    return [
        exe,
        "-C", workdir_str,
        "-p", prompt,
        "--model", effective_model,
        "--effort", effective_effort,
        "--permission-mode", "ask_always",
        "--output-format", "json",
    ]


def _main() -> int:
    print(json.dumps(probe(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
