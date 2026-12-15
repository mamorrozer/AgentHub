# -*- coding: utf-8 -*-
"""Constants for the AgentHub engineering context service (S06).

Design rules encoded here:

* deterministic by default: every summary is computed from structured evidence,
  never from a model call;
* facts are *classified*, never flattened: VERIFIED / EXECUTOR_REPORT /
  INFERRED / PENDING are different things and stay different in every output;
* newer source versions win on the same subject, old conclusions are kept but
  demoted (SUPERSEDED / STALE), never silently deleted;
* characters are measured, Tokens are only recorded when a real measurement is
  supplied.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
LAB_ROOT = PACKAGE_ROOT.parent


def default_store_root() -> Path:
    """Resolve writable context store root outside the program directory."""
    env = str(os.environ.get("AGENTHUB_CONTEXT_HOME") or "").strip().strip('"')
    if env:
        return Path(env).expanduser().resolve()
    if str(LAB_ROOT) not in sys.path:
        sys.path.insert(0, str(LAB_ROOT))
    from agenthub_data_root import resolve
    return (resolve("context") / "context").resolve()


DEFAULT_STORE_ROOT: Path | None = None

# --------------------------------------------------------------------------- schemas
SCHEMA_PROJECT = "agenthub.context.project/1"
SCHEMA_SOURCES = "agenthub.context.sources/1"
SCHEMA_CLAIMS = "agenthub.context.claims/1"
SCHEMA_SUMMARY = "agenthub.context.summary/1"
SCHEMA_PACK = "agenthub.context.pack/1"
SCHEMA_TASKBOOK = "agenthub.context.taskbook/1"
SCHEMA_HANDOFF = "agenthub.context.handoff/1"
SCHEMA_PANEL = "agenthub.context.panel/1"
SCHEMA_ACCEPTANCE = "agenthub.context.acceptance/1"

# --------------------------------------------------------------------------- fact classes
VERIFIED = "VERIFIED"
EXECUTOR_REPORT = "EXECUTOR_REPORT"
INFERRED = "INFERRED"
PENDING = "PENDING"
FACT_CLASSES = (VERIFIED, EXECUTOR_REPORT, INFERRED, PENDING)

CLASS_RANK = {VERIFIED: 0, EXECUTOR_REPORT: 1, INFERRED: 2, PENDING: 3}
CLASS_LABEL_ZH = {
    VERIFIED: "已验证（本机重算/可复核）",
    EXECUTOR_REPORT: "执行者报告（未独立复核）",
    INFERRED: "推测（由结构化数据推导）",
    PENDING: "待验证",
}

# --------------------------------------------------------------------------- claim status
ACTIVE = "ACTIVE"
SUPERSEDED = "SUPERSEDED"
STALE = "STALE"
RETRACTED = "RETRACTED"

# --------------------------------------------------------------------------- conflict codes
CONTRADICTION = "CONTRADICTION"
VERSION_CONTRADICTION = "VERSION_CONTRADICTION"
STALE_VERSION = "STALE_VERSION"
PATH_MISSING = "PATH_MISSING"
ARTIFACT_HASH_MISMATCH = "ARTIFACT_HASH_MISMATCH"
ARTIFACT_MISSING = "ARTIFACT_MISSING"
TASK_STATUS_CONFLICT = "TASK_STATUS_CONFLICT"
EVIDENCE_OUT_OF_RANGE = "EVIDENCE_OUT_OF_RANGE"
DUPLICATE_PROJECT_ID = "DUPLICATE_PROJECT_ID"

SEVERITY = {
    CONTRADICTION: "high",
    VERSION_CONTRADICTION: "medium",
    ARTIFACT_HASH_MISMATCH: "high",
    TASK_STATUS_CONFLICT: "high",
    ARTIFACT_MISSING: "medium",
    STALE_VERSION: "medium",
    PATH_MISSING: "medium",
    EVIDENCE_OUT_OF_RANGE: "low",
    DUPLICATE_PROJECT_ID: "low",
}

# --------------------------------------------------------------------------- source discovery
# Only explicit, bounded locations are read.  No home-directory walk, no
# recursive scan of an unauthorized profile.
SOURCE_FILE_NAMES = (
    "RESULT.json",
    "RESULT_v1.json",
    "RESULT_v2.json",
    "RESULT_v3.json",
    "MANIFEST.json",
    "SHA256SUMS",
    "VERSION.json",
    "CHANGELOG.md",
    "PROJECT_REPORT.json",
    "state.json",
)
SOURCE_DIR_NAMES = ("results", "tasks", "evidence", "reports", "drafts")

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".venv", "venv", ".tox", ".idea",
    ".vscode", "site-packages", "dist-info", ".agenthub_context",
    ".context_store",
}
EXCLUDED_SUFFIXES = (
    ".pyc", ".pyo", ".pyd", ".so", ".dll", ".exe", ".zip", ".7z", ".tar",
    ".gz", ".whl", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".ttf", ".otf",
)

# Credential-looking files: path + size + hash only, content never parsed.
SECRET_NAME_PATTERNS = (
    ".env", ".env.local", ".env.production", "credentials", "credentials.json",
    "secrets.json", "secret.json", "id_rsa", "id_ed25519", ".netrc",
    "auth.json", "token.json", "cookies.txt", ".npmrc", ".pypirc",
)
SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".crt", ".jks", ".ppk")

MAX_SOURCE_BYTES = 8 * 1024 * 1024        # above this: head-only digest
MAX_LOG_PARSE_BYTES = 64 * 1024 * 1024    # above this: hash only
MAX_CLAIMS_PER_SOURCE = 400
MAX_EVIDENCE_REFS = 8

# --------------------------------------------------------------------------- packs
MODES = ("full", "compact", "minimal")
MODE_ALIASES = {
    "handoff": "full", "complete": "full", "low": "compact", "cheap": "compact",
    "lite": "minimal", "tiny": "minimal",
}
DEFAULT_MODE = "compact"

DEFAULT_BUDGET_CHARS = 7000
MIN_BUDGET_CHARS = 800
MAX_BUDGET_CHARS = 60000

MODE_BUDGET_FACTOR = {"full": 3.0, "compact": 1.0, "minimal": 0.45}

KIND_ALIASES = {
    "implement": "develop", "implementation": "develop", "coding": "develop",
    "bugfix": "fix", "bug": "fix", "testing": "test", "qa": "test",
    "documentation": "docs", "doc": "docs", "switch": "handoff",
    "restart": "resume", "acceptance": "verify", "review": "review",
    "plan": "plan",
}

# Section order per task kind.  Lower priority sections are dropped first when
# the character budget is exhausted.
KIND_PROFILES = {
    "develop": ["task", "status", "version", "verified", "decisions", "next",
                "issues", "refs", "retrieval"],
    "fix": ["task", "status", "issues", "version", "verified", "refs",
            "decisions", "next", "retrieval"],
    "test": ["task", "status", "version", "verified", "refs", "issues",
             "decisions", "next", "retrieval"],
    "review": ["task", "status", "version", "verified", "issues", "decisions",
               "refs", "next", "retrieval"],
    "docs": ["task", "status", "decisions", "verified", "refs", "next",
             "issues", "retrieval"],
    "handoff": ["task", "status", "version", "decisions", "issues", "next",
                "verified", "refs", "retrieval"],
    "resume": ["task", "status", "next", "version", "issues", "verified",
               "refs", "decisions", "retrieval"],
    "plan": ["task", "status", "decisions", "issues", "next", "version",
             "verified", "refs"],
    "verify": ["task", "version", "verified", "issues", "refs", "status",
               "decisions", "next", "retrieval"],
}
DEFAULT_PROFILE = "plan"

# --------------------------------------------------------------------------- tokens
TOKEN_UNKNOWN = "UNKNOWN"
TOKEN_NOTE = ("未提供真实 tokenizer/计费回执时只记录字符数；估算值单列为 "
              "estimated_tokens_range，不与实际 Token 混用")

# A deliberately wide, clearly-labelled band.  It is never used to claim a
# saving ratio; it only helps a reader size a budget.
EST_CHARS_PER_TOKEN_LOW = 2.2      # code-heavy / CJK-heavy text
EST_CHARS_PER_TOKEN_HIGH = 4.0     # plain English prose
EST_BAND_LABEL = "HEURISTIC_BAND_NOT_A_MEASUREMENT"

MAX_PACK_HISTORY = 40
MAX_REVISIONS = 60
