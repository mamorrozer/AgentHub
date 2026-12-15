# -*- coding: utf-8 -*-
"""Static policy table for the bridge-selectable workflow templates.

The table is deliberately data-only.  It does not build, schedule or execute
anything; it answers the questions the task bridge must answer before a draft
may name a template:

* which templates may be selected from the remote draft surface;
* which workspace paths a task may own;
* which capabilities and runtime budget the Local side must actually have;
* which delivery files the N02 outbox must contain.

A template change that alters any of these answers also changes
``template_digest``; the N02 approval binds that digest, so a cached approval
cannot silently point at a different template.
"""
from __future__ import annotations

import hashlib
import json

SCHEMA = "agenthub.taskbridge.template-policy/1"

# A/B/C/D are the production-facing workflow templates.  R_repair_probe stays
# a lab acceptance fixture and is not selectable from a remote draft.
SELECTABLE = ("A_quick_fix", "B_parallel_dev", "C_software_testing", "D_release")

CONTRACTS = {
    "A_quick_fix": {
        "title": "快速修复",
        "level": "L1",
        "review_required": False,
        "owned_prefixes": ["src/", "tests/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 30,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json",
                             "PROJECT_REPORT.md"],
    },
    "B_parallel_dev": {
        "title": "并行开发",
        "level": "L1",
        "review_required": True,
        "owned_prefixes": ["src/", "tests/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 60,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json",
                             "PROJECT_REPORT.md"],
    },
    "C_software_testing": {
        "title": "软件测试",
        "level": "L1",
        "review_required": False,
        "owned_prefixes": ["results/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 60,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json",
                             "PROJECT_REPORT.md"],
    },
    "D_release": {
        "title": "版本发行",
        "level": "L2",
        "review_required": True,
        "owned_prefixes": ["release/", "src/", "tests/", "docs/", "results/",
                           "VERSION", "README.md"],
        "required_capabilities": ["file_write", "run", "review"],
        "min_runtime_seconds": 90,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json",
                             "PROJECT_REPORT.md"],
    },
    # Lab-only repair probe: kept in the policy table so N04's own acceptance
    # can compute a stable key, but not selectable from a remote draft.
    "R_repair_probe": {
        "title": "失败修复探针",
        "level": "L1",
        "review_required": False,
        "owned_prefixes": ["src/", "tests/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 30,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json",
                             "PROJECT_REPORT.md"],
    },
}

MAX_RUNTIME_SECONDS = 600


def _canonical(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def template_digest(template: str) -> str:
    if template not in CONTRACTS:
        raise KeyError("unknown selectable template %r" % template)
    return hashlib.sha256(_canonical({
        "schema": SCHEMA,
        "template": template,
        "contract": CONTRACTS[template],
    }).encode("utf-8")).hexdigest()


def l0_digest() -> str:
    return hashlib.sha256(_canonical({
        "schema": SCHEMA,
        "template": "L0_deterministic",
        "contract": {"level": "L0", "review_required": False,
                     "owned_prefixes": [], "required_capabilities": [],
                     "outbox_artifacts": []},
    }).encode("utf-8")).hexdigest()


def contract(template: str) -> dict:
    return dict(CONTRACTS[template])


def owned_path_allowed(template: str, path: str) -> bool:
    path = str(path or "").replace("\\", "/").lstrip("./")
    for prefix in CONTRACTS[template]["owned_prefixes"]:
        if prefix.endswith("/"):
            if path.startswith(prefix):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def required_capabilities(template: str) -> list[str]:
    return list(CONTRACTS[template]["required_capabilities"])


def min_runtime_seconds(template: str) -> int:
    return int(CONTRACTS[template]["min_runtime_seconds"])


def outbox_artifacts(template: str) -> list[str]:
    return list(CONTRACTS[template]["outbox_artifacts"])
