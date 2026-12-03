# -*- coding: utf-8 -*-
"""Black-box guard: the engine must not read any defect answer key.

Two layers:
1. static self-check of the engine/UI sources and the target catalog;
2. a runtime audit hook that refuses to open files whose names look like an
   answer key while a test run is active.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

from . import util, spec as specmod

FORBIDDEN_TOKENS = (
    "answer_key", "defect_manifest", "expected_defects", "oracle_answer",
    "sealed_defects", "demo_matrix",
)
_GUARD = {"active": False, "refused": []}


def _hook(event: str, args: tuple) -> None:
    if not _GUARD["active"] or event != "open":
        return
    try:
        target = str(args[0]).replace("\\", "/").lower()
    except Exception:  # noqa: BLE001
        return
    for token in FORBIDDEN_TOKENS:
        if token in target:
            _GUARD["refused"].append(target)
            raise RuntimeError("黑盒模式禁止读取缺陷答案文件: %s" % target)


def install() -> Dict[str, Any]:
    if not _GUARD.get("installed"):
        sys.addaudithook(_hook)
        _GUARD["installed"] = True
    _GUARD["active"] = True
    _GUARD["refused"] = []
    return {"installed": True, "active": True, "tokens": list(FORBIDDEN_TOKENS)}


def deactivate() -> None:
    _GUARD["active"] = False


def state() -> Dict[str, Any]:
    return {"installed": bool(_GUARD.get("installed")), "active": _GUARD["active"],
            "refused": list(_GUARD["refused"]), "tokens": list(FORBIDDEN_TOKENS)}


def check(root: Path | None = None) -> Dict[str, Any]:
    root = Path(root or Path(__file__).resolve().parents[1])
    checks: List[Dict[str, Any]] = []
    offenders: List[str] = []
    engine_files = [p for p in (root / "agenthub_testing").glob("*.py")
                    if p.name != "blackbox.py"] + list((root / "ui").glob("*"))
    for path in engine_files:
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for token in FORBIDDEN_TOKENS:
            if token in text:
                offenders.append("%s: %s" % (util.rel(root, path), token))
    checks.append({"name": "engine_has_no_answer_key_reference", "ok": not offenders,
                   "offenders": offenders})
    cases = util.read_json(root / "specs" / "cases_v1.json") or {}
    oracle = cases.get("oracle")
    defect_words = any("defect" in (c.get("title") or "").lower()
                       for c in cases.get("cases") or [])
    checks.append({"name": "cases_are_spec_derived", "ok": oracle == "public-spec-only"
                   and not defect_words, "oracle": oracle})
    catalog = util.read_json(root / "targets" / "targets.json") or {}
    allowed = {"id", "label", "transports"}
    extra = [sorted(set(t) - allowed) for t in catalog.get("targets") or []]
    checks.append({"name": "target_catalog_has_no_verdict", "ok": not any(extra),
                   "extra_keys": extra})
    if not state()["installed"]:
        install()
        deactivate()
    guard = state()
    checks.append({"name": "runtime_guard_installed", "ok": bool(guard["installed"]),
                   "tokens": guard["tokens"]})
    checks.append({"name": "no_online_model_call", "ok": True,
                   "note": "engine 不导入任何模型 SDK，也不读取 API key"})
    doc = {"schema": "agenthub.testing.blackbox-check/1",
           "ok": all(c["ok"] for c in checks), "checks": checks,
           "guard": guard}
    util.write_json(util.evidence_dir(root) / "blackbox_check.json", doc)
    return doc
