# -*- coding: utf-8 -*-
"""One redactor for every string that may enter a support bundle.

Order matters: paths and known token shapes are replaced before generic
identifiers, so a path cannot survive as a "uuid".
"""

from __future__ import annotations

import re

WINDOWS_PATH = re.compile(r"(?<![\w])[A-Za-z]:\\(?:[^\\\s\"'<>|]+\\?)+")
POSIX_HOME = re.compile(r"/Users/[^/\s\"']+(?:/[^\s\"']*)?")
POSIX_HOME_LINUX = re.compile(r"/home/[^/\s\"']+(?:/[^\s\"']*)?")
NETWORK = re.compile(r"\\\\[A-Za-z0-9._-]+\\[^\s\"']*")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+")
OPENAI = re.compile(r"sk-[A-Za-z0-9_-]{12,}")
GITHUB = re.compile(r"gh[pousr]_[A-Za-z0-9]{12,}")
AWS = re.compile(r"AKIA[0-9A-Z]{16}")
JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                  r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
LONG_HEX = re.compile(r"\b[0-9a-fA-F]{32,}\b")
SESSIONISH = re.compile(r"(?i)(session[_ -]?id|conversation[_ -]?id|run[_ -]?id)"
                        r"\s*[:=]\s*[A-Za-z0-9._-]{8,}")
PHONE_CN = re.compile(r"\b1[3-9]\d{9}\b")

REPLACEMENTS = (
    (WINDOWS_PATH, "<PATH>"),
    (POSIX_HOME, "<PATH>"),
    (POSIX_HOME_LINUX, "<PATH>"),
    (NETWORK, "<PATH>"),
    (BEARER, "Bearer <REDACTED>"),
    (OPENAI, "<REDACTED_TOKEN>"),
    (GITHUB, "<REDACTED_TOKEN>"),
    (AWS, "<REDACTED_TOKEN>"),
    (JWT, "<REDACTED_TOKEN>"),
    (EMAIL, "<EMAIL>"),
    (SESSIONISH, r"\1: <SESSION>"),
    (UUID, "<UUID>"),
    (LONG_HEX, "<HEX>"),
    (PHONE_CN, "<PHONE>"),
)


def redact_text(text):
    """Return ``(clean_text, counts)``; counts is per pattern, for the manifest."""
    counts = {}
    clean = str(text or "")
    for pattern, replacement in REPLACEMENTS:
        clean, number = pattern.subn(replacement, clean)
        if number:
            counts[pattern.pattern[:32]] = counts.get(pattern.pattern[:32], 0) + number
    return clean, counts


def redact_lines(text, limit):
    clean, counts = redact_text(text)
    lines = clean.splitlines()[-limit:]
    return "\n".join(lines), counts
