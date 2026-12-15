# -*- coding: utf-8 -*-
"""Minimal render-time redaction.

The service never reads credential files, but executor reports can still quote a
key, a cookie or a phone number.  Anything rendered for a model passes through
here first.  Only the rule name and count survive; the matched text is replaced.
"""
from __future__ import annotations

import re

RULES = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b")),
    ("bearer", re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{16,}")),
    ("assignment", re.compile(r"(?i)\b(api[_-]?key|password|secret|access[_-]?token|token)\b\s*[:=]\s*['\"]?[^\s'\"]{6,}")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("cn_phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
)


def scan(text: str) -> tuple[str, dict]:
    counts: dict[str, int] = {}
    out = text or ""
    for name, pattern in RULES:
        def _sub(match: re.Match) -> str:
            counts[name] = counts.get(name, 0) + 1
            prefix = match.group(1) if match.groups() else ""
            return f"{prefix}[REDACTED:{name}]"
        out = pattern.sub(_sub, out)
    return out, counts


def summary(counts: dict) -> dict:
    return {"count": int(sum(counts.values())), "rules": dict(sorted(counts.items()))}
