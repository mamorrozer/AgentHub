"""Schema identifiers, exclusion rules and budgets for the memory module.

The defaults keep every artefact inside the lab tree.  Point AGENTHUB_MEMORY_HOME
elsewhere to keep a long-lived store outside the checkout.
"""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
LAB_ROOT = PACKAGE_ROOT.parent
DEFAULT_STORE_ROOT = Path(os.environ.get("AGENTHUB_MEMORY_HOME") or (LAB_ROOT / ".memory_store"))


def store_root(explicit: str | Path | None = None) -> Path:
    return Path(explicit) if explicit else DEFAULT_STORE_ROOT


# --------------------------------------------------------------------------- schemas
SCHEMA_PROJECT = "agenthub.memory.project/1"
SCHEMA_REGISTRY = "agenthub.memory.registry/1"
SCHEMA_MEMORY = "agenthub.memory/1"
SCHEMA_INDEX = "agenthub.memory.index/1"
SCHEMA_CACHE = "agenthub.memory.index-cache/1"
SCHEMA_SUMMARY = "agenthub.memory.summary/1"
SCHEMA_TASK = "agenthub.memory.task/1"
SCHEMA_CONTEXT = "agenthub.memory.context/1"
SCHEMA_HANDOFF = "agenthub.memory.handoff/1"
SCHEMA_TASK_EVENTS = "agenthub.memory.task-events/1"

# --------------------------------------------------------------------------- indexing
EXCLUDED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    ".tox",
    ".idea",
    ".vscode",
    "site-packages",
    "dist-info",
    # AgentHub runtime evidence is ingested through adapters, not raw-indexed:
    # it contains per-run prompts/stdout and must not be dumped into context.
    ".agenthub_personal",
    ".memory_store",
}

EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".pyd", ".so", ".dll", ".exe", ".zip", ".7z", ".tar", ".gz", ".whl")

# Filenames (lower-case) whose *content* must never enter the index or a context
# pack.  They are still recorded as present, with a size and a hash only.
SECRET_NAME_PATTERNS = (
    ".env",
    ".env.local",
    ".env.production",
    "credentials",
    "credentials.json",
    "secrets.json",
    "secret.json",
    "id_rsa",
    "id_ed25519",
    ".netrc",
    "auth.json",
    "token.json",
    "cookies.txt",
    ".npmrc",
    ".pypirc",
)
SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".crt", ".jks", ".ppk")

MAX_INDEX_FILE_BYTES = 2 * 1024 * 1024          # larger files: digest by head only
MAX_INDEX_HARD_BYTES = 64 * 1024 * 1024          # larger files: hash only, never read
MAX_SUMMARY_CHARS = 900                          # per-file deterministic digest
MAX_SNIPPET_LINES = 40                           # optional raw excerpt in a pack
MAX_KEY_PATHS = 80                               # memory key-path table cap
MAX_RECENT_TASKS = 12

# --------------------------------------------------------------------------- context
DEFAULT_BUDGET_CHARS = 6000
MIN_BUDGET_CHARS = 600
MAX_BUDGET_CHARS = 60000

TOKEN_UNKNOWN = "UNKNOWN"
TOKEN_NOTE = "仅记录字符数与字节约；未提供可测 Token 计量时 Token 记为 UNKNOWN"

# Section priorities per task kind (lower number = packed first).
KIND_PROFILES: dict[str, list[str]] = {
    "develop": ["task", "goal", "state", "constraints", "next_steps", "key_paths", "open_issues",
                "decisions", "file_digests", "recent_changes", "verify", "evidence", "snippets"],
    "fix": ["task", "state", "goal", "constraints", "open_issues", "recent_changes", "key_paths",
            "file_digests", "decisions", "verify", "next_steps", "evidence", "snippets"],
    "test": ["task", "state", "goal", "constraints", "key_paths", "verify", "open_issues",
             "file_digests", "next_steps", "decisions", "evidence", "snippets"],
    "review": ["task", "goal", "state", "constraints", "decisions", "open_issues", "evidence",
               "key_paths", "recent_changes", "verify", "next_steps"],
    "docs": ["task", "goal", "state", "constraints", "key_paths", "file_digests", "decisions",
             "next_steps", "verify", "open_issues", "snippets", "evidence"],
    "handoff": ["task", "goal", "state", "constraints", "open_issues", "next_steps", "decisions",
                "key_paths", "recent_changes", "verify", "evidence", "file_digests"],
    "resume": ["task", "state", "goal", "next_steps", "verify", "constraints", "open_issues",
               "key_paths", "decisions", "recent_changes", "evidence"],
    "plan": ["goal", "state", "constraints", "open_issues", "decisions", "next_steps", "key_paths"],
}
DEFAULT_PROFILE = "plan"

KIND_ALIASES = {
    "implement": "develop",
    "implementation": "develop",
    "coding": "develop",
    "bugfix": "fix",
    "bug": "fix",
    "testing": "test",
    "qa": "test",
    "documentation": "docs",
    "doc": "docs",
    "switch": "handoff",
    "restart": "resume",
}

# Key-path kinds that are useful for a given task kind.
KIND_PATH_FILTER: dict[str, tuple[str, ...]] = {
    "develop": ("src", "test", "requirement", "config"),
    "fix": ("src", "test", "artifact"),
    "test": ("test", "src", "artifact"),
    "review": ("src", "test", "docs", "requirement", "artifact"),
    "docs": ("docs", "requirement", "src"),
    "handoff": ("src", "test", "docs", "requirement", "config", "artifact"),
    "resume": ("src", "test", "docs", "requirement", "config", "artifact"),
    "plan": ("requirement", "docs", "src"),
}
PATH_KIND_ORDER = {"src": 0, "test": 1, "requirement": 2, "config": 3, "docs": 4, "artifact": 5, "other": 6}
