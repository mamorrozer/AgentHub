"""Minimal context delivery for one Codex turn.

The historical cost problem was not the per-turn token price; it was that each
simple repair re-loaded global skills, long conversation history and unrelated
tool schemas.  This module makes the delivered context an explicit, small,
closed set:

* exactly one prompt,
* exactly the declared input files (hash + size), nothing else,
* a hard character/byte budget that fails loudly instead of silently trimming,
* a key allowlist: ``skills``, ``history``, ``messages``, ``memory`` and
  ``system_prompt`` cannot be smuggled into the payload at all.

The prompt itself is the caller's responsibility; this module only guarantees
that nothing else rides along.
"""

from __future__ import annotations

import hashlib

from .errors import ContextRefused

LIMITS = {
    "max_prompt_chars": 8192,
    "max_inputs": 64,
    "max_input_bytes": 64 * 1024 * 1024,
}

ALLOWED_KEYS = {
    "schema", "prompt", "prompt_sha256", "prompt_chars", "estimate_tokens",
    "inputs", "input_bytes", "limits", "minimal", "task_kind", "language",
}

FORBIDDEN_KEYS = {
    "skills", "global_skills", "skill_index", "history", "messages", "transcript",
    "memory", "memories", "system_prompt", "conversation", "tool_schemas",
    "tool_catalog", "global_context", "repo_map", "codebase_summary",
}


def estimate_tokens(text):
    """Cheap, conservative estimate: ~4 characters per token."""
    if not isinstance(text, str):
        return 0
    return max(1, (len(text) + 3) // 4) if text.strip() else 0


def _check_relative(path):
    value = str(path or "").replace("\\", "/")
    if not value:
        return None
    if value.startswith("/") or (len(value) > 1 and value[1] == ":"):
        return None
    if ".." in value.split("/"):
        return None
    return value


def build(prompt, inputs=None, *, limits=None, task_kind=None, language=None):
    """Build the payload handed to the client over stdin/argv.

    ``inputs`` entries are ``{"path": relative, "sha256": hex, "bytes": int}``
    as produced by the worker's input staging.  Absolute paths are refused.
    """
    merged_limits = dict(LIMITS)
    merged_limits.update(limits or {})

    if not isinstance(prompt, str) or not prompt.strip():
        raise ContextRefused("CONTEXT_PROMPT_EMPTY", "prompt must be non-empty text")
    prompt = prompt.strip()
    if len(prompt) > merged_limits["max_prompt_chars"]:
        raise ContextRefused(
            "CONTEXT_PROMPT_TOO_LARGE",
            "prompt is %d characters, limit is %d"
            % (len(prompt), merged_limits["max_prompt_chars"]),
            evidence={"chars": len(prompt), "limit": merged_limits["max_prompt_chars"]},
        )

    staged = []
    total_bytes = 0
    for entry in inputs or []:
        if not isinstance(entry, dict):
            raise ContextRefused("CONTEXT_INPUT_INVALID", "input entry must be an object")
        relative = _check_relative(entry.get("path"))
        if relative is None:
            raise ContextRefused("CONTEXT_INPUT_PATH_REFUSED",
                                 "input path must be relative and stay inside the run")
        sha = entry.get("sha256")
        if sha is not None and (not isinstance(sha, str) or len(sha) != 64):
            raise ContextRefused("CONTEXT_INPUT_HASH_INVALID", "input sha256 must be 64 hex chars")
        size = entry.get("bytes")
        if size is not None and (not isinstance(size, int) or size < 0):
            raise ContextRefused("CONTEXT_INPUT_SIZE_INVALID", "input bytes must be a non-negative int")
        total_bytes += int(size or 0)
        staged.append({"path": relative, "sha256": sha, "bytes": size})
    if len(staged) > merged_limits["max_inputs"]:
        raise ContextRefused("CONTEXT_INPUT_COUNT_EXCEEDED",
                             "%d inputs, limit %d" % (len(staged), merged_limits["max_inputs"]))
    if total_bytes > merged_limits["max_input_bytes"]:
        raise ContextRefused("CONTEXT_INPUT_BYTES_EXCEEDED",
                             "%d input bytes, limit %d"
                             % (total_bytes, merged_limits["max_input_bytes"]))

    payload = {
        "schema": "agenthub.codex.context/1",
        "prompt": prompt,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "prompt_chars": len(prompt),
        "estimate_tokens": estimate_tokens(prompt),
        "inputs": staged,
        "input_bytes": total_bytes,
        "limits": merged_limits,
        "minimal": True,
        "task_kind": task_kind,
        "language": language,
    }
    assert_minimal(payload)
    return payload


def assert_minimal(payload):
    """Refuse any payload carrying extra context channels."""
    if not isinstance(payload, dict):
        raise ContextRefused("CONTEXT_INVALID", "context payload must be an object")
    extra = sorted(set(payload) - ALLOWED_KEYS)
    if extra:
        raise ContextRefused("CONTEXT_NOT_MINIMAL",
                             "payload carries unexpected fields: %s" % ", ".join(extra),
                             evidence={"extra_keys": extra})
    forbidden = sorted(key for key in payload if key in FORBIDDEN_KEYS and payload.get(key))
    if forbidden:
        raise ContextRefused("CONTEXT_NOT_MINIMAL",
                             "payload carries forbidden context: %s" % ", ".join(forbidden))
    if payload.get("minimal") is not True:
        raise ContextRefused("CONTEXT_NOT_MINIMAL", "payload must assert minimal=True")
    return True


def argv_prompt(limit_check=True, *, limits=None):
    """Doc helper: returns a callable that validates a prompt length.

    Kept small so adapters can reuse the same budget without duplicating the
    numeric limits in three places.
    """
    merged = dict(LIMITS)
    merged.update(limits or {})

    def _validate(prompt):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ContextRefused("CONTEXT_PROMPT_EMPTY", "prompt must be non-empty text")
        if limit_check and len(prompt) > merged["max_prompt_chars"]:
            raise ContextRefused("CONTEXT_PROMPT_TOO_LARGE",
                                 "prompt exceeds %d characters" % merged["max_prompt_chars"])
        return True

    return _validate
