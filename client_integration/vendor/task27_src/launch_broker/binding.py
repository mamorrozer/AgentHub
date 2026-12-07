"""Pre-spawn binding checks: absolute executable, cwd and environment.

Everything here is deterministic and side-effect free.  The Authority uses the
same functions to construct the signed Grant; the Host recomputes them before
consuming the Grant and again immediately before ``CreateProcess``.  A mismatch
is a hard refusal, never a warning.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .canonical import sha256_hex
from .errors import (BrokerError, CWD_INVALID, ENV_FORBIDDEN_KEY,
                     EXECUTABLE_PATH_INVALID, SCHEMA_INVALID, TIMEOUT_INVALID)

MAX_ARGV_ITEMS = 256
MAX_ARG_CHARS = 4096
MAX_ENV_ITEMS = 256
MAX_ENV_VALUE_CHARS = 4096
MAX_TIMEOUT_SECONDS = 3600
MIN_TIMEOUT_SECONDS = 1

FORBIDDEN_ENV_EXACT = frozenset({
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE",
    "PYTHONEXECUTABLE", "PYTHONINSPECT", "PYTHONWARNINGS",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "LD_DEBUG",
    "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH",
    "NODE_OPTIONS", "NODE_PATH", "RUBYOPT", "RUBYLIB", "PERL5OPT",
    "PERL5LIB", "BASH_ENV", "ENV", "SHELLOPTS", "PROMPT_COMMAND",
})

FORBIDDEN_ENV_PREFIXES = ("AH_GRANT_", "AH_AUTHORITY_", "AH_HOST_KEY")

_ALLOWED_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def _is_absolute(path: str) -> bool:
    if os.name == "nt":
        return bool(_DRIVE_PATH.match(path)) or path.startswith("\\\\")
    return path.startswith("/")


def normalize_path(path: str) -> str:
    if not isinstance(path, str) or not path or len(path) > MAX_ARG_CHARS:
        raise BrokerError(EXECUTABLE_PATH_INVALID, "path must be a non-empty string")
    if "\x00" in path or "\n" in path or "\r" in path:
        raise BrokerError(EXECUTABLE_PATH_INVALID, "path contains control characters")
    if not _is_absolute(path):
        raise BrokerError(EXECUTABLE_PATH_INVALID,
                          f"path must be absolute: {path!r}")
    normalized = os.path.normpath(os.path.abspath(path))
    if not _is_absolute(normalized):
        raise BrokerError(EXECUTABLE_PATH_INVALID, "normalisation lost absoluteness")
    return normalized


def validate_argv(argv) -> list[str]:
    if not isinstance(argv, (list, tuple)) or not argv:
        raise BrokerError(SCHEMA_INVALID, "argv must be a non-empty list")
    if len(argv) > MAX_ARGV_ITEMS:
        raise BrokerError(SCHEMA_INVALID, "argv has too many items")
    out = []
    for item in argv:
        if not isinstance(item, str) or not item or len(item) > MAX_ARG_CHARS:
            raise BrokerError(SCHEMA_INVALID, "argv items must be non-empty strings")
        if "\x00" in item or "\n" in item or "\r" in item:
            raise BrokerError(SCHEMA_INVALID, "argv item contains control characters")
        out.append(item)
    if not _is_absolute(out[0]):
        raise BrokerError(EXECUTABLE_PATH_INVALID, "argv[0] must be an absolute path")
    return out


def validate_cwd(cwd: str, *, must_exist: bool) -> str:
    normalized = normalize_path(cwd)
    if must_exist:
        try:
            st = os.stat(normalized)
        except OSError as exc:
            raise BrokerError(CWD_INVALID, f"cwd does not exist: {exc}") from exc
        if not stat.S_ISDIR(st.st_mode):
            raise BrokerError(CWD_INVALID, "cwd is not a directory")
    return normalized


def validate_executable_path(path: str, *, must_exist: bool) -> str:
    normalized = normalize_path(path)
    if must_exist:
        try:
            st = os.stat(normalized)
        except OSError as exc:
            raise BrokerError(EXECUTABLE_PATH_INVALID, f"executable missing: {exc}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise BrokerError(EXECUTABLE_PATH_INVALID, "executable is not a regular file")
        if os.name == "nt":
            # Reparse points are refused so a junction/symlink cannot redirect
            # the signed path between Authority and Host.
            try:
                attrs = os.stat(normalized).st_file_attributes
                if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                    raise BrokerError(EXECUTABLE_PATH_INVALID,
                                      "executable is a reparse point")
            except AttributeError:
                pass
    return normalized


def env_pairs(env: dict | Iterable[str]) -> list[str]:
    """Return sorted, duplicate-free ``KEY=VALUE`` pairs (the signed shape)."""
    if isinstance(env, dict):
        items = list(env.items())
    else:
        items = []
        for pair in env:
            if not isinstance(pair, str) or "=" not in pair:
                raise BrokerError(SCHEMA_INVALID, "env item must be KEY=VALUE")
            key, value = pair.split("=", 1)
            items.append((key, value))
    if len(items) > MAX_ENV_ITEMS:
        raise BrokerError(SCHEMA_INVALID, "environment has too many entries")
    seen = {}
    for key, value in items:
        if not isinstance(key, str) or not isinstance(value, str):
            raise BrokerError(SCHEMA_INVALID, "env keys and values must be strings")
        if not key or key.startswith("=") or "=" in key:
            raise BrokerError(SCHEMA_INVALID, f"illegal environment key {key!r}")
        if len(key) > 128 or len(value) > MAX_ENV_VALUE_CHARS:
            raise BrokerError(SCHEMA_INVALID, "environment entry is too long")
        if "\x00" in key or "\x00" in value:
            raise BrokerError(SCHEMA_INVALID, "environment contains NUL")
        if not _ALLOWED_ENV_NAME.match(key):
            raise BrokerError(SCHEMA_INVALID, f"illegal environment key {key!r}")
        upper = key.upper()
        if upper in FORBIDDEN_ENV_EXACT:
            raise BrokerError(ENV_FORBIDDEN_KEY, f"forbidden environment key {key!r}")
        if any(upper.startswith(prefix) for prefix in FORBIDDEN_ENV_PREFIXES):
            raise BrokerError(ENV_FORBIDDEN_KEY, f"reserved environment key {key!r}")
        if upper in seen and seen[upper][1] != value:
            raise BrokerError(SCHEMA_INVALID, f"duplicate environment key {key!r}")
        seen[upper] = (key, value)
    return [f"{key}={value}" for key, value in sorted(
        (entry for entry in seen.values()), key=lambda kv: kv[0].lower())]


def env_dict(pairs: Iterable[str]) -> dict[str, str]:
    out = {}
    for pair in pairs:
        key, value = pair.split("=", 1)
        out[key] = value
    return out


def validate_timeout(seconds: int) -> int:
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        raise BrokerError(TIMEOUT_INVALID, "timeout must be an integer")
    if not MIN_TIMEOUT_SECONDS <= seconds <= MAX_TIMEOUT_SECONDS:
        raise BrokerError(TIMEOUT_INVALID,
                          f"timeout must be in [{MIN_TIMEOUT_SECONDS},{MAX_TIMEOUT_SECONDS}]")
    return seconds


def sha256_file(path: str) -> tuple[str, int]:
    """Read the file once and return (sha256, size)."""
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            h.update(chunk)
    return h.hexdigest(), size


def check_executable_hash(path: str, expected_sha256: str) -> str:
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise BrokerError(EXECUTABLE_PATH_INVALID, "executable_sha256 is not a SHA-256")
    actual, _ = sha256_file(path)
    if actual != expected_sha256:
        raise BrokerError("EXECUTABLE_HASH_MISMATCH",
                          "executable bytes changed after Grant issuance")
    return actual


@dataclass(frozen=True)
class Binding:
    argv: tuple[str, ...]
    env: tuple[str, ...]
    cwd: str
    executable_path: str
    executable_sha256: str
    executor_identity: str
    executor_sid: str
    timeout_seconds: int

    @classmethod
    def create(cls, *, argv, env, cwd, executable_path, executable_sha256,
               executor_identity, executor_sid, timeout_seconds,
               check_exists: bool = True) -> "Binding":
        argv = tuple(validate_argv(argv))
        exe = validate_executable_path(executable_path or argv[0], must_exist=check_exists)
        if normalize_path(argv[0]) != exe:
            raise BrokerError(EXECUTABLE_PATH_INVALID, "argv[0] does not equal executable_path")
        pairs = tuple(env_pairs(env))
        cwd_norm = validate_cwd(cwd, must_exist=check_exists)
        timeout = validate_timeout(timeout_seconds)
        if not isinstance(executor_identity, str) or not executor_identity:
            raise BrokerError(SCHEMA_INVALID, "executor_identity is required")
        if not isinstance(executor_sid, str) or not executor_sid:
            raise BrokerError(SCHEMA_INVALID, "executor_sid is required")
        if len(executable_sha256) != 64:
            raise BrokerError(EXECUTABLE_PATH_INVALID, "executable_sha256 is required")
        return cls(argv, pairs, cwd_norm, exe, executable_sha256,
                   executor_identity, executor_sid, timeout)

    @property
    def argv_sha256(self) -> str:
        from .canonical import canonical_json_bytes
        return sha256_hex(canonical_json_bytes(list(self.argv)))

    @property
    def env_sha256(self) -> str:
        from .canonical import canonical_json_bytes
        return sha256_hex(canonical_json_bytes(list(self.env)))

    def as_dict(self) -> dict:
        return {
            "argv": list(self.argv),
            "env": list(self.env),
            "cwd": self.cwd,
            "executable_path": self.executable_path,
            "executable_sha256": self.executable_sha256,
            "executor_identity": self.executor_identity,
            "executor_sid": self.executor_sid,
            "timeout_seconds": self.timeout_seconds,
        }
