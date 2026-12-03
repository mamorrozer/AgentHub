# -*- coding: utf-8 -*-
"""Interface contracts checked against real Python symbols.

A contract entry is written ``src.metrics:summarize``: the module path inside
the project and one top-level symbol.  S09 never trusts a declaration — it parses
the merged sources with :mod:`ast` and asks whether the symbol really exists.
"""
from __future__ import annotations

import ast
from pathlib import Path

from agenthub_devops import util


class InterfaceError(ValueError):
    pass


def parse_ref(ref: str) -> tuple:
    if ":" not in str(ref):
        raise InterfaceError("interface must look like 'src.mod:symbol': %r" % ref)
    module, symbol = str(ref).split(":", 1)
    module = module.strip().replace("/", ".")
    symbol = symbol.strip()
    if not module or not symbol:
        raise InterfaceError("bad interface ref %r" % ref)
    return module, symbol


def module_file(root, module: str) -> Path:
    rel = module.replace(".", "/")
    for candidate in (rel + ".py", rel + "/__init__.py"):
        path = Path(root) / candidate
        if path.is_file():
            return path
    return Path(root) / (rel + ".py")


def top_level_symbols(path) -> set:
    path = Path(path)
    if not path.is_file():
        return set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return set()
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
    return names


def exists(root, ref: str) -> dict:
    module, symbol = parse_ref(ref)
    path = module_file(root, module)
    present = symbol in top_level_symbols(path)
    return {"ref": ref, "module": module, "symbol": symbol,
            "file": util.to_posix(path.relative_to(Path(root))),
            "exists": bool(path.is_file()), "defined": present}


def baseline_symbols(root, items) -> dict:
    """Every callable/constant the frozen baseline already provides."""
    rows = {}
    for rel in util.iter_files(root, items):
        if not rel.endswith(".py"):
            continue
        module = rel[:-3].replace("/", ".")
        for name in top_level_symbols(Path(root) / rel):
            rows["%s:%s" % (module, name)] = True
    return rows


def check(goal: dict, tree, *, merged_task_ids: list, module_patch_map: dict) -> dict:
    """Validate provides/consumes against the actual tree.

    ``module_patch_map`` maps task_id -> patch entry, so an unmerged module's
    declaration is reported as *pending*, not silently assumed.
    """
    merged = set(merged_task_ids)
    findings = []
    providers = {}

    for module in goal["modules"]:
        task_id = module["task_id"]
        for ref in module["interfaces"]["provides"]:
            providers.setdefault(ref, []).append(task_id)

    for ref, owners in sorted(providers.items()):
        merged_owners = [owner for owner in owners if owner in merged]
        if len(merged_owners) > 1:
            findings.append({
                "kind": "INTERFACE_DUPLICATE_PROVIDER", "severity": "error",
                "ref": ref, "modules": merged_owners,
                "detail": "同一接口被多个已合并模块声明提供，集成时必须只保留一个",
            })
        elif owners and not merged_owners:
            findings.append({
                "kind": "INTERFACE_PROVIDER_EXCLUDED", "severity": "warning",
                "ref": ref, "modules": owners,
                "detail": "提供该接口的模块已被排除，依赖它的模块会缺少符号",
            })

    for module in goal["modules"]:
        task_id = module["task_id"]
        if task_id not in merged:
            continue
        for ref in module["interfaces"]["provides"]:
            probe = exists(tree, ref)
            if not probe["defined"]:
                findings.append({
                    "kind": "INTERFACE_PROVIDER_MISSING", "severity": "error",
                    "ref": ref, "task_id": task_id, "file": probe["file"],
                    "detail": "声明的提供接口在合并后的源码中不存在",
                })
        for ref in module["interfaces"]["consumes"]:
            if exists(tree, ref)["defined"]:
                continue
            owner = providers.get(ref) or []
            status = "pending" if any(item not in merged for item in owner) else "missing"
            findings.append({
                "kind": "INTERFACE_CONSUMER_UNSATISFIED",
                "severity": "error" if status == "missing" else "warning",
                "ref": ref, "task_id": task_id, "providers": owner,
                "detail": "依赖接口在合并树中不存在（%s）" % status,
            })

    errors = [row for row in findings if row["severity"] == "error"]
    return {"schema": "s09.interface-check/1", "tree": str(tree),
            "merged": sorted(merged), "findings": findings,
            "errors": len(errors), "ok": not errors, "checked_at": util.now()}


def module_contract(module: dict) -> dict:
    return {"module_id": module["module_id"],
            "provides": module["interfaces"]["provides"],
            "consumes": module["interfaces"]["consumes"]}
