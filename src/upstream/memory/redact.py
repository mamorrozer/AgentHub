"""Secret and personal-data redaction for anything that may reach model context.

Rules are deterministic regexes.  A finding never stores the matched material;
only the rule name, a count and the masked placeholder are kept, so a redacted
pack can be logged and diffed safely.

Scope: API keys, bearer/JWT tokens, cookies, private-key blocks, credential
assignments, e-mail addresses and mainland mobile numbers.  `.env`, `*.pem`,
`id_rsa` style files are excluded from indexing entirely (see config).
"""
from __future__ import annotations

import re
from typing import Any

PLACEHOLDER = "[REDACTED:{rule}]"

_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "private_key_block",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]{0,4000}?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        PLACEHOLDER.format(rule="PRIVATE_KEY"),
    ),
    (
        "openai_key",
        re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
        PLACEHOLDER.format(rule="API_KEY"),
    ),
    (
        "github_token",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
        PLACEHOLDER.format(rule="GITHUB_TOKEN"),
    ),
    (
        "aws_key",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        PLACEHOLDER.format(rule="AWS_KEY"),
    ),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
        PLACEHOLDER.format(rule="JWT"),
    ),
    (
        "bearer",
        re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._\-]{16,}"),
        r"\1 " + PLACEHOLDER.format(rule="BEARER"),
    ),
    (
        "credential_assignment",
        re.compile(
            r"(?i)\b(api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
            r"auth[_-]?token|secret|password|passwd|pwd)\b(\s*[:=]\s*)([\"']?)([^\"'\s,;]{6,})\3"
        ),
        r"\1\2\3" + "[REDACTED:CREDENTIAL]" + r"\3",
    ),
    (
        "cookie_header",
        re.compile(r"(?i)\b(cookie|set-cookie)\b(\s*[:=]\s*)([^\n]{8,})"),
        r"\1\2[REDACTED:COOKIE]",
    ),
    (
        "authorization_header",
        re.compile(r"(?i)\bauthorization\b(\s*[:=]\s*)([^\n]{8,})"),
        r"authorization\1[REDACTED:AUTHORIZATION]",
    ),
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
        PLACEHOLDER.format(rule="EMAIL"),
    ),
    (
        "mobile_cn",
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
        PLACEHOLDER.format(rule="PHONE"),
    ),
]

_ADMIN_EMAIL_HINT = ("noreply", "example.com", "localhost")


def scan(text: str) -> tuple[str, dict[str, int]]:
    """Return (redacted_text, counts_by_rule)."""
    if not text:
        return text, {}
    counts: dict[str, int] = {}
    out = text
    for name, pattern, replacement in _RULES:
        new, n = pattern.subn(replacement, out)
        if n:
            counts[name] = counts.get(name, 0) + n
            out = new
    return out, counts


def redact(text: str, budget: int = 0) -> tuple[str, dict[str, int]]:
    """Scan and optionally truncate; used for digests, snippets and memory text."""
    out, counts = scan(text)
    if budget and len(out) > budget:
        out = out[: max(1, budget - 12)].rstrip() + " …[cut]"
    return out, counts


def merge_counts(target: dict[str, int], extra: dict[str, int]) -> dict[str, int]:
    for k, v in (extra or {}).items():
        target[k] = int(target.get(k, 0)) + int(v)
    return target


def summary(findings: dict[str, int]) -> dict[str, Any]:
    return {
        "count": int(sum((findings or {}).values())),
        "rules": {k: int(v) for k, v in sorted((findings or {}).items())},
    }


def has_findings(text: str) -> bool:
    return bool(scan(text)[1])


def assertion_ok(text: str, secret: str) -> bool:
    """Test helper: the raw secret must not survive redaction."""
    return secret not in scan(text)[0]
