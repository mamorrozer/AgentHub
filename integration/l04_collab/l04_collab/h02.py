# -*- coding: utf-8 -*-
"""H02 result classification, loaded by file path from the installed tree.

Token-Saver owns the ``consumed / not_started / uncertain`` vocabulary but it
ships as ``token_saver/budget_bridge.py`` inside a non-package directory
(``token_saver`` contains ``token-saver.py``, whose name is not importable).
Loading the file directly avoids both a ``PYTHONPATH`` shim and a copy of the
mapping rules.  If the module is missing the conservative answer is
``uncertain``: never auto-release, never auto-replay.
"""
from __future__ import annotations

import importlib.util
import sys

from l04_collab import paths

_MODULE_NAME = "agenthub_l04_h02_budget_bridge"


def _load():
    if _MODULE_NAME in sys.modules:
        return sys.modules[_MODULE_NAME]
    path = paths.root() / "token_saver" / "budget_bridge.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def classify_result(status, reason_code="", *, launched=False, evidence="",
                    artifacts=None) -> dict:
    module = _load()
    if module is None:
        return {"schema": "l04.h02.fallback/1", "status": str(status or "").upper(),
                "outcome": "uncertain", "release_allowed": False,
                "requires_manual_reconcile": True,
                "reason_code": str(reason_code or "H02_MODULE_MISSING"),
                "evidence": evidence or "H02 bridge unavailable; fail closed",
                "note": "conservative fallback"}
    return module.classify_result(status, reason_code, launched=launched,
                                  evidence=evidence, artifacts=artifacts)
