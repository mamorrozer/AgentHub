# -*- coding: utf-8 -*-
"""Product version ladder and data epochs.

The epoch is the *data* dimension: one number that only grows.  A product
version maps to exactly one epoch, so "can this version read this root?" is a
single integer comparison instead of a pile of special cases.
"""
from __future__ import annotations

import re

TARGET = "v0.4.2"
FORWARD = "v1.0"

# seq is the data epoch.  Epoch 300 is the oldest root AF05 promises to read.
VERSIONS = {
    "v0.2": {
        "epoch": 200, "label": "v0.2", "release": "legacy",
        "note": "尚未接入 N02，只有 L05 本地记忆；AF05 只做识别，不做升级",
        "supported_source": False,
    },
    "v0.3.0-dev": {
        "epoch": 300, "label": "v0.3.0-dev", "release": "rc",
        "note": "首个 N02 任务账本（无 N04.1 字段）+ S03 工程链路 + quota/1 + 非结构化 registry",
        "supported_source": True,
    },
    "v0.4.0-preview": {
        "epoch": 400, "label": "v0.4.0-preview", "release": "preview",
        "note": "N04.1 任务字段已存在；registry 仍可能缺 project_id；无 AE04 历史表",
        "supported_source": True,
    },
    "v0.4.1-preview": {
        "epoch": 401, "label": "v0.4.1-preview", "release": "preview",
        "note": "统一候选；registry 已分配身份；任务账本仍为 AE04 之前的 v1 布局",
        "supported_source": True,
    },
    "v0.4.2": {
        "epoch": 402, "label": "v0.4.2", "release": "target",
        "note": "本任务目标版本：AE04 执行历史 v2、AD06 允许表刷新、迁移纪元标记",
        "supported_source": True,
    },
    "v1.0": {
        "epoch": 1000, "label": "v1.0", "release": "forward",
        "note": "未来版本；AF05 只保证 v0.4.2 产物对其向前可读（增量、可空、不重命名）",
        "supported_source": False,
    },
}

# Version strings that appear in the wild (data_root.meta.json, ACTIVE_BASELINE,
# VERSION.json, build ids).  Longest prefix wins.
_ALIASES = [
    ("0.4.2", "v0.4.2"),
    ("0.4.1", "v0.4.1-preview"),
    ("0.4.0", "v0.4.0-preview"),
    ("0.3.0", "v0.3.0-dev"),
    ("0.3", "v0.3.0-dev"),
    ("0.2", "v0.2"),
    ("1.0", "v1.0"),
]

_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:-([A-Za-z0-9._-]+))?")

# Product releases may retain the same on-disk migration schema. Keep this
# allowlist exact: v0.5.1 was reviewed as a host-lifecycle-only update with no
# data-schema change. The 0.6.0 candidate adds worker-side routing, trust
# and cache state without changing the AF05 ledger/registry layout.
#
# The 0.6.1 candidate (build v061-r15-785e6d8e) is registered on the same
# evidence as 0.6.0: an installed-tree digest diff against the 0.6.0 candidate
# shows 16 differing entries, all of them agenthub_workers code (agy_quota
# cache, rework circuit breaker, trust-gate ordering) plus the shipped identity
# files (VERSION.json, MANIFEST.json, SHA256SUMS, CHANGELOG, START_HERE, the
# clean config templates).  tools/af05_migration, src/n02, engine and panel are
# byte-identical, so the epoch-402 ledger/registry/history layout is unchanged
# and the only new on-disk artefact is a lazily written cache/agy_usage.json
# outside the set of files AF05 probes.  Only the identity the installer
# actually writes is listed: normalize() strips a leading "v", so
# "v0.6.1-preview-candidate" resolves through the same entry, while the bare
# "0.6.1" and "0.6.1-preview" spellings were never shipped as a product
# identity and stay unknown, keeping this a plain exact-match allowlist rather
# than a 0.6.x wildcard.
COMPATIBLE_PRODUCTS = {
    "0.6.1-preview-candidate": TARGET,
    "0.6.0-preview-candidate": TARGET,
    "0.5.0-preview": TARGET,
    "0.5.0-preview-candidate": TARGET,
    "0.5.1-preview": TARGET,
    "0.5.1-preview-candidate": TARGET,
}


def product_core(raw: str | None) -> tuple[int, int, int] | None:
    match = _VERSION_RE.fullmatch(str(raw or "").strip().lower())
    return tuple(int(value or 0) for value in match.groups()[:3]) if match else None


def epoch(version: str) -> int:
    info = VERSIONS.get(version)
    if not info:
        raise KeyError(version)
    return int(info["epoch"])


def label(version: str) -> str:
    return VERSIONS.get(version, {}).get("label", version)


def normalize(raw: str | None) -> str | None:
    """Map any observed spelling to a ladder id, or None when unknown."""
    if not raw:
        return None
    text = str(raw).strip().lower()
    text = text.replace("_", "-")
    if text.startswith("v"):
        text = text[1:]
    if text in COMPATIBLE_PRODUCTS:
        return COMPATIBLE_PRODUCTS[text]
    if text in VERSIONS:
        return text
    if "v" + text in VERSIONS:
        return "v" + text
    for prefix, target in _ALIASES:
        if text == prefix or text.startswith(prefix + "-") or text.startswith(prefix + "."):
            return target
    match = _VERSION_RE.search(text)
    if not match:
        return None
    major, minor = match.group(1), match.group(2)
    key = "%s.%s" % (major, minor)
    for prefix, target in _ALIASES:
        if key == prefix or key.startswith(prefix + "."):
            return target
    return None


def supported_source(version: str | None) -> bool:
    return bool(version and VERSIONS.get(version, {}).get("supported_source"))


def is_target_or_forward(version: str | None) -> bool:
    return version in (TARGET, FORWARD)


def ladder() -> list[dict]:
    rows = []
    for name, info in sorted(VERSIONS.items(), key=lambda kv: kv[1]["epoch"]):
        rows.append({
            "version": name,
            "epoch": info["epoch"],
            "label": info["label"],
            "release": info["release"],
            "supported_source": info["supported_source"],
            "is_target": name == TARGET,
            "is_forward": name == FORWARD,
            "note": info["note"],
        })
    return rows
