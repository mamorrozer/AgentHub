# -*- coding: utf-8 -*-
"""Migration preview on copies only.  The source file is never overwritten."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

from .lint import STALE_MODELS, detect_schema, lint_document

SENSITIVE_KEY = re.compile(
    r"(?i)(token|secret|password|passwd|api[_-]?key|credential|cookie)")

PERSONAL_DEFAULTS = {"max_parallel": 2, "timeout_seconds": 120,
                     "launch_budget": 4, "panel": {"host": "127.0.0.1", "port": 8765},
                     "agents": ["local", "doubao"]}
PROJECT_DEFAULTS = {"max_remediations": 1}


def _change(changes, path, action):
    changes.append({"field": path, "action": action})


def migrate_document(document, rename_stale=False):
    candidate = copy.deepcopy(document)
    schema = detect_schema(document)
    changes = []
    if schema == "agenthub.personal.config/1":
        if "schema" not in candidate:
            candidate["schema"] = "agenthub.personal.config/1"
            _change(changes, "schema", "filled_schema")
        for key, value in PERSONAL_DEFAULTS.items():
            if key not in candidate:
                candidate[key] = copy.deepcopy(value)
                _change(changes, key, "filled_default")
        if "mode" not in candidate:
            candidate["mode"] = "PERSONAL_LOCAL"
            _change(changes, "mode", "filled_default")
        root = candidate.get("workspace_root")
        if isinstance(root, str) and "\\" in root:
            candidate["workspace_root"] = root.replace("\\", "/")
            _change(changes, "workspace_root", "normalized_separators")
    elif schema == "agenthub.project/1":
        for key, value in PROJECT_DEFAULTS.items():
            if key not in candidate:
                candidate[key] = value
                _change(changes, key, "filled_default")
    elif schema == "agenthub.client-switch.config/1":
        if "schema" not in candidate:
            candidate["schema"] = "agenthub.client-switch.config/1"
            _change(changes, "schema", "filled_schema")
        if "preference" not in candidate and isinstance(candidate.get("clients"), dict):
            candidate["preference"] = sorted(candidate["clients"])
            _change(changes, "preference", "derived_from_clients")
    if rename_stale:
        _rename_models(candidate, changes)
    _drop_sensitive(candidate, changes)
    return {"schema": schema, "migrated": candidate, "changes": changes,
            "unknown_fields_retained": True, "renamed_stale": bool(rename_stale)}


def _drop_sensitive(node, changes, prefix=""):
    """Never carry credential-looking keys into a new config file."""
    if isinstance(node, dict):
        for key in list(node):
            path = "%s.%s" % (prefix, key) if prefix else str(key)
            if SENSITIVE_KEY.search(str(key)):
                del node[key]
                _change(changes, path, "removed_sensitive_field")
            else:
                _drop_sensitive(node[key], changes, path)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _drop_sensitive(value, changes, "%s[%d]" % (prefix, index))


def _rename_models(node, changes, prefix=""):
    if isinstance(node, dict):
        for key, value in node.items():
            path = "%s.%s" % (prefix, key) if prefix else str(key)
            if key in {"model", "models", "model_profile"}:
                if isinstance(value, str):
                    new = STALE_MODELS.get(value.strip().lower())
                    if new:
                        node[key] = new
                        _change(changes, path, "renamed_stale_model")
                elif isinstance(value, list):
                    replacement = []
                    for item in value:
                        if isinstance(item, str) and item.strip().lower() in STALE_MODELS:
                            replacement.append(STALE_MODELS[item.strip().lower()])
                            _change(changes, path, "renamed_stale_model")
                        else:
                            replacement.append(item)
                    node[key] = replacement
            _rename_models(value, changes, path)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _rename_models(value, changes, "%s[%d]" % (prefix, index))


def _sha(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), text


def preview_migration(path, out=None, apply=False, rename_stale=False):
    path = Path(path)
    if not path.is_file():
        return {"ok": False, "blocked": True,
                "error": "E_NO_VALID_CONFIG", "source_name": path.name}
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "blocked": True,
                "error": "E_INVALID_JSON", "detail": type(exc).__name__,
                "source_name": path.name}
    if not isinstance(document, dict) or not document:
        return {"ok": False, "blocked": True,
                "error": "E_NO_VALID_CONFIG", "source_name": path.name}
    lint = lint_document(document, path.name)
    result = migrate_document(document, rename_stale=rename_stale)
    proposed_sha, proposed_text = _sha(result["migrated"])
    original_sha, _ = _sha(document)
    written = None
    if apply:
        if not out:
            return {"ok": False, "error": "REFUSE_OVERWRITE_SOURCE",
                    "detail": "an explicit new --out path is required"}
        out_path = Path(out)
        if out_path.resolve() == path.resolve():
            return {"ok": False, "error": "REFUSE_OVERWRITE_SOURCE",
                    "detail": "source and output are the same file"}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(proposed_text, encoding="utf-8")
        written = str(out_path)
    return {
        "ok": True,
        "schema": result["schema"],
        "source_name": path.name,
        "source_sha256": original_sha,
        "proposed_sha256": proposed_sha,
        "changes": result["changes"],
        "change_count": len(result["changes"]),
        "lint_before": {"valid": lint["valid"], "errors": lint["errors"],
                        "warnings": lint["warnings"]},
        "dry_run": not apply,
        "written_to": written,
        "source_unchanged": path.is_file() and
        _sha(json.loads(path.read_text(encoding="utf-8-sig")))[0] == original_sha,
        "values_printed": False,
    }
