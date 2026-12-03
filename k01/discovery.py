"""Read-only capability discovery for the real client binary.

Discovery runs only ``--version`` and ``--help``.  It never sends a model
request, never reads a credential file and never trusts a cached result whose
executable hash changed.  The result is evidence, not a promise: the adapter
still refuses flags that discovery did not actually observe.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .config import compute_file_sha256

SCHEMA = "agenthub.k01.cli-discovery/1"

REQUIRED_FLAGS = (
    "--print",
    "--output-format",
    "--verbose",
    "--model",
    "--resume",
    "--session-id",
    "--permission-mode",
    "--allowedTools",
    "--disallowedTools",
    "--json-schema",
    "--append-system-prompt",
    "--settings",
    "--strict-mcp-config",
    "--mcp-config",
    "--tools",
)

OPTIONAL_FLAGS = (
    "--include-partial-messages",
    "--setting-sources",
    "--no-session-persistence",
    "--fork-session",
    "--max-budget-usd",
    "--effort",
    "--fallback-model",
    "--max-turns",
    "--add-dir",
    "--bare",
)

_LONG_FLAG = re.compile(r"--[A-Za-z][A-Za-z0-9-]+")
_SAFE_ENV_KEYS = ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "HOME",
                  "USERPROFILE", "LOCALAPPDATA", "APPDATA")


def _subprocess_env(extra=None):
    env = {key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ}
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    for key, value in (extra or {}).items():
        env[str(key)] = str(value)
    return env


def _run(argv, timeout=30, extra_env=None):
    kwargs = dict(args=list(argv), stdin=subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                  env=_subprocess_env(extra_env), timeout=timeout,
                  close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(**kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "exit_code": None, "stdout": "", "stderr": str(exc)}
    return {
        "ok": True,
        "exit_code": completed.returncode,
        "stdout": completed.stdout.decode("utf-8", "replace"),
        "stderr": completed.stderr.decode("utf-8", "replace"),
    }


def parse_flags(help_text):
    flags = set(_LONG_FLAG.findall(help_text or ""))
    return {name: (name in flags) for name in REQUIRED_FLAGS + OPTIONAL_FLAGS}


def parse_choices(help_text):
    text = help_text or ""
    choices = {}
    for key in ("--output-format", "--permission-mode", "--input-format"):
        window = ""
        index = text.find(key)
        if index >= 0:
            window = text[index:index + 700]
        quoted = re.findall(r'"([a-zA-Z0-9_-]+)"', window)
        if quoted:
            choices[key] = sorted(set(quoted))
    return choices


def probe(executable, argv_prefix=None, *, timeout=30, extra_env=None):
    path = Path(str(executable))
    if not path.is_absolute() or not path.is_file():
        return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE",
                "detail": "executable is not an absolute regular file"}
    argv = [str(path)] + [str(item) for item in (argv_prefix or [])]
    version = _run(argv + ["--version"], timeout=timeout, extra_env=extra_env)
    help_result = _run(argv + ["--help"], timeout=timeout, extra_env=extra_env)
    if not version["ok"] or version["exit_code"] != 0:
        return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE",
                "detail": "--version failed: %s" % (version["stderr"] or version["exit_code"]),
                "probe": {"version": version}}
    if not help_result["ok"] or help_result["exit_code"] != 0:
        return {"ok": False, "reason_code": "CLI_DISCOVERY_FAILED",
                "detail": "--help failed: %s" % (help_result["stderr"] or help_result["exit_code"]),
                "probe": {"help": help_result}}
    try:
        executable_sha256 = compute_file_sha256(path)
    except OSError as exc:
        return {"ok": False, "reason_code": "CLIENT_NOT_AVAILABLE",
                "detail": "cannot hash executable: %s" % exc}
    flags = parse_flags(help_result["stdout"])
    missing = [name for name in REQUIRED_FLAGS if not flags.get(name)]
    return {
        "ok": not missing,
        "schema": SCHEMA,
        "reason_code": "OK" if not missing else "CLI_CAPABILITY_MISMATCH",
        "detail": None if not missing else "missing flags: %s" % ", ".join(missing),
        "client_family": "Claude Code CLI",
        "executable": str(path),
        "executable_sha256": executable_sha256,
        "version": version["stdout"].strip().splitlines()[0] if version["stdout"].strip() else "UNKNOWN",
        "flags": flags,
        "missing_required": missing,
        "choices": parse_choices(help_result["stdout"]),
        "help_sha256": __import__("hashlib").sha256(
            help_result["stdout"].encode("utf-8")).hexdigest(),
        "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "probe": {"version_exit": version["exit_code"], "help_exit": help_result["exit_code"]},
        "model_request": "NONE",
    }


def supports(document, name):
    flag = "--" + name.lstrip("-")
    return bool((document or {}).get("flags", {}).get(flag))


def cache_path(state_root):
    return Path(state_root) / "discovery" / "claude-code-discovery.json"


def load_cached(state_root, executable_sha256, *, max_age_seconds=86400):
    path = cache_path(state_root)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if document.get("executable_sha256") != executable_sha256:
        return None
    try:
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(str(document.get("probed_at")))).total_seconds()
    except ValueError:
        return None
    if max_age_seconds is not None and age > int(max_age_seconds):
        return None
    return document


def save_cache(state_root, document):
    path = cache_path(state_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    os.replace(temp, path)
    return path


def discover(config, *, state_root, force=False, runner=None):
    """Discover and cache; never raises for an expected probe failure."""
    executable = config.get("executable")
    prefix = config.get("argv_prefix") or []
    discovery_cfg = config.get("discovery") or {}
    max_age = discovery_cfg.get("max_age_seconds", 86400)
    allow_cache = not force and discovery_cfg.get("use_cache", True) is not False
    if allow_cache and isinstance(executable, str) and executable:
        try:
            sha = compute_file_sha256(Path(executable))
        except OSError:
            sha = None
        if sha:
            cached = load_cached(state_root, sha, max_age_seconds=max_age)
            if cached:
                cached["cache_hit"] = True
                return cached
    document = (runner or probe)(executable, prefix)
    document["cache_hit"] = False
    if document.get("executable_sha256"):
        save_cache(state_root, {k: v for k, v in document.items() if k != "cache_hit"})
    return document
