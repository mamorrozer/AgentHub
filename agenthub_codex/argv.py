"""Exact argv construction for Codex workers (CLI transport).

Rules encoded here, each with a test:

* an explicit ``model`` and ``reasoning_effort`` are mandatory - no "client
  default" launches, because the model that answers must be knowable before the
  turn is paid for;
* the working directory is explicit and must resolve inside the run root
  (``-C``), so a stale shell cwd can never leak into the task;
* the sandbox is one of ``read-only`` / ``workspace-write``;
* the structural recursion isolation (``-c mcp_servers={}`` ...) is always
  present and then asserted;
* the executable is resolved at runtime (env -> config -> PATH), never a
  hard-coded development path;
* interactive bypass flags are refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import recursion
from .errors import LaunchRefused

EFFORTS = {"minimal", "low", "medium", "high", "xhigh"}
SANDBOXES = {"read-only", "workspace-write"}
FORBIDDEN_FLAGS = {
    "--dangerously-bypass-approvals-and-sandbox",
    "--dangerously-bypass-hook-trust",
    "-y", "--yes", "--full-auto", "--bypass-permissions",
}
SCHEMA = "agenthub.codex.launch-spec/1"


@dataclass
class LaunchSpec:
    argv: list
    cwd: str
    model: str
    reasoning_effort: str
    backend: str = "cli"
    session_id: str | None = None
    sandbox: str = "workspace-write"
    schema_sha256: str | None = None
    auth_mode: str | None = None
    argv_sha256: str = ""

    def to_dict(self):
        return {
            "schema": SCHEMA,
            "backend": self.backend,
            "argv": list(self.argv),
            "argv_sha256": self.argv_sha256,
            "cwd": self.cwd,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "session_id": self.session_id,
            "sandbox": self.sandbox,
            "schema_sha256": self.schema_sha256,
            "auth_mode": self.auth_mode,
        }


def resolve_executable(config=None, env=None):
    """Runtime resolution: CODEX_EXE -> config['executable'] -> PATH lookup."""
    config = dict(config or {})
    env = dict(os.environ if env is None else env)
    candidates = []
    override = env.get("CODEX_EXE")
    if override:
        candidates.append(("env:CODEX_EXE", override))
    configured = config.get("executable")
    if configured:
        candidates.append(("config:executable", configured))
    found = shutil.which("codex", path=env.get("PATH"))
    if found:
        candidates.append(("path:codex", found))
    for source, value in candidates:
        path = Path(str(value))
        try:
            if path.is_absolute() and path.is_file():
                return {"executable": str(path), "source": source,
                        "sha256": _sha256_file(path)}
        except OSError:
            continue
    raise LaunchRefused("CLIENT_NOT_AVAILABLE",
                        "no usable codex executable (env, config, PATH all failed)",
                        evidence={"tried_sources": [c[0] for c in candidates]})


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_explicit(config):
    model = str(config.get("model") or "").strip()
    effort = str(config.get("reasoning_effort") or "").strip().lower()
    problems = []
    if not model:
        problems.append("model")
    if not effort:
        problems.append("reasoning_effort")
    elif effort not in EFFORTS:
        problems.append("reasoning_effort:%s" % effort)
    if problems:
        raise LaunchRefused("CODEX_MODEL_CONFIGURATION_REQUIRED",
                            "explicit model and reasoning_effort are required",
                            evidence={"problems": problems})
    return model, effort


def _check_cwd(work_dir, state_root=None):
    path = Path(str(work_dir))
    if not path.is_absolute():
        raise LaunchRefused("CODEX_WORKDIR_NOT_ABSOLUTE", str(work_dir))
    if not path.is_dir():
        raise LaunchRefused("CODEX_WORKDIR_MISSING", str(work_dir))
    resolved = path.resolve()
    if state_root is not None:
        root = Path(str(state_root)).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise LaunchRefused("CODEX_WORKDIR_OUTSIDE_STATE_ROOT",
                                "%s is outside %s" % (resolved, root)) from exc
    return resolved


def _base_options(config, *, sandbox, work_dir, model, effort, schema_path,
                  session_id):
    pairs = []
    if session_id is None:
        pairs += ["--sandbox", sandbox, "-C", str(work_dir)]
    pairs += ["--skip-git-repo-check", "--json"]
    pairs += ["-o", str(Path(work_dir) / "codex_last_message.json")]
    if schema_path:
        pairs += ["--output-schema", str(schema_path)]
    pairs += ["-m", model]
    pairs += ["-c", "model_reasoning_effort=" + json.dumps(effort)]
    pairs += recursion.isolation_argv_pairs()
    if sandbox == "read-only":
        pairs += ["-c", 'sandbox_workspace_write.network_access=false']
    auth_mode = str(config.get("auth_mode") or "")
    if auth_mode == "third_party_provider" and config.get("provider"):
        pairs += ["-c", "model_provider=" + json.dumps(str(config["provider"]))]
    return pairs


def build_exec_argv(config, prompt, work_dir, *, session_id=None,
                    schema=None, state_root=None, env=None):
    """Build the CLI launch spec for a new turn or a resume of one thread."""
    executable = resolve_executable(config, env)["executable"]
    model, effort = _require_explicit(config)
    sandbox = str(config.get("sandbox") or "workspace-write")
    if sandbox not in SANDBOXES:
        raise LaunchRefused("CODEX_SANDBOX_REFUSED",
                            "sandbox %r is not allowed" % sandbox)
    if not isinstance(prompt, str) or not prompt.strip():
        raise LaunchRefused("CODEX_PROMPT_EMPTY", "prompt must be non-empty text")
    if len(prompt) > 4096 or "\x00" in prompt:
        raise LaunchRefused("CODEX_PROMPT_INVALID", "prompt must be at most 4096 characters without control separators")
    prompt = prompt.replace("\r", " ").replace("\n", " ")
    cwd = _check_cwd(work_dir, state_root)

    schema_path = None
    schema_sha = None
    if isinstance(schema, dict):
        schema_path = Path(cwd) / "output_schema.json"
        text = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True)
        schema_path.write_text(text, encoding="utf-8")
        schema_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()

    prefix = [str(part) for part in (config.get("argv_prefix") or [])]
    options = _base_options(config, sandbox=sandbox, work_dir=cwd, model=model,
                            effort=effort, schema_path=schema_path,
                            session_id=session_id)
    if session_id:
        if not isinstance(session_id, str) or not session_id.strip():
            raise LaunchRefused("CODEX_SESSION_ID_INVALID", "resume needs a thread id")
        argv = [executable] + prefix + ["exec", "resume"] + options + ["--", session_id, prompt]
    else:
        argv = [executable] + prefix + ["exec"] + options + ["--", prompt]

    _assert_no_forbidden_flags(argv)
    recursion.assert_isolated(argv)
    canonical = json.dumps(argv, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return LaunchSpec(
        argv=argv, cwd=str(cwd), model=model, reasoning_effort=effort,
        session_id=session_id, sandbox=sandbox, schema_sha256=schema_sha,
        auth_mode=config.get("auth_mode"),
        argv_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def _assert_no_forbidden_flags(argv):
    for item in argv:
        text = str(item)
        for flag in FORBIDDEN_FLAGS:
            if text == flag or text.startswith(flag + "="):
                raise LaunchRefused("CODEX_INTERACTIVE_FLAG_REFUSED", flag)


def build_appserver_argv(config, work_dir, *, env=None):
    """argv for the long-lived app-server transport.

    Only ``app-server`` plus the same trusted overrides; no prompt, no turn.
    """
    executable = resolve_executable(config, env)["executable"]
    model, effort = _require_explicit(config)
    cwd = _check_cwd(work_dir, config.get("state_root"))
    sandbox = str(config.get("sandbox") or "workspace-write")
    if sandbox not in SANDBOXES:
        raise LaunchRefused("CODEX_SANDBOX_REFUSED", "sandbox %r is not allowed" % sandbox)
    prefix = [str(part) for part in (config.get("argv_prefix") or [])]
    argv = [executable] + prefix + ["app-server"]
    argv += recursion.isolation_argv_pairs()
    argv += ["-c", "sandbox_mode=" + json.dumps(sandbox)]
    argv += ["-c", "approval_policy=\"never\""]
    argv += ["-c", "approvals_reviewer=\"user\""]
    if config.get("auth_mode") == "third_party_provider" and config.get("provider"):
        argv += ["-c", "model_provider=" + json.dumps(str(config["provider"]))]
    _assert_no_forbidden_flags(argv)
    recursion.assert_isolated(argv)
    return {
        "schema": "agenthub.codex.appserver-launch/1",
        "argv": argv,
        "cwd": str(cwd),
        "model": model,
        "reasoning_effort": effort,
        "sandbox": sandbox,
        "argv_sha256": hashlib.sha256(
            json.dumps(argv, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
    }
