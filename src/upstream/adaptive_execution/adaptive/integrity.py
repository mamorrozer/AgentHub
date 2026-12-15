"""Test-suite integrity: no passing by deleting, skipping or weakening tests.

The baseline snapshot records, per test file: the file hash, every test method
with its own source hash, the number of assertions and skip markers.  A repair
may ADD tests (bounded), but every pre-existing test method must stay
byte-identical; test files may not disappear, test counts may not shrink, and
assertion counts may not drop.

This is the guard that makes "tests pass" a real statement instead of a state
the repair wrote for itself.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

TEST_MARKERS = ("skip", "skipIf", "skipUnless", "expectedFailure")
IGNORED_DIRS = {"__pycache__", ".adaptive", ".git", ".venv"}


class IntegrityError(RuntimeError):
    pass


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _iter_test_files(tests_dir: Path):
    if not tests_dir.is_dir():
        return
    for path in sorted(tests_dir.rglob("test_*.py")):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        yield path


def _assert_count(node) -> int:
    count = 0
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            name = getattr(func, "attr", None) or getattr(func, "id", None)
            if name and (name.startswith("assert") or name in (
                    "assertEqual", "assertTrue", "assertFalse", "assertRaises",
                    "assertAlmostEqual", "assertIn", "assertNotIn", "assertIs",
                    "assertIsNone", "assertIsNotNone", "assertGreater",
                    "assertLess", "assertListEqual", "assertDictEqual", "fail")):
                count += 1
        elif isinstance(child, ast.Assert):
            count += 1
    return count


def _skip_count(node) -> int:
    count = 0
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr in TEST_MARKERS:
            count += 1
        if isinstance(child, ast.Call):
            name = getattr(child.func, "attr", None) or getattr(child.func, "id", None)
            if name in ("skipTest", "skip", "expectedFailure"):
                count += 1
    return count


def snapshot_test_suite(project: Path, tests_dir: str = "tests") -> dict:
    """Frozen view of the test suite before any repair is allowed to run."""
    project = Path(project).resolve()
    files = {}
    for path in _iter_test_files(project / tests_dir):
        rel = path.relative_to(project).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text)
        methods = {}
        file_asserts = 0
        file_skips = 0
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                source = ast.get_source_segment(text, node) or node.name
                asserts = _assert_count(node)
                skips = _skip_count(node)
                methods[node.name] = {"source_sha256": _sha(source),
                                      "asserts": asserts, "skips": skips}
                file_asserts += asserts
                file_skips += skips
        files[rel] = {
            "sha256": _sha(text),
            "methods": methods,
            "method_count": len(methods),
            "asserts": file_asserts,
            "skips": file_skips,
        }
    return {
        "files": files,
        "total_methods": sum(f["method_count"] for f in files.values()),
        "total_asserts": sum(f["asserts"] for f in files.values()),
        "total_skips": sum(f["skips"] for f in files.values()),
    }


def compare_snapshots(before: dict, after: dict) -> list:
    """Return every integrity violation introduced since ``before``."""
    violations = []
    before_files = (before or {}).get("files", {})
    after_files = (after or {}).get("files", {})

    for rel, record in before_files.items():
        if rel not in after_files:
            violations.append({"code": "TEST_FILE_DELETED", "path": rel,
                               "detail": "test file %s disappeared" % rel})
            continue
        now = after_files[rel]
        for name, method in record["methods"].items():
            current = now["methods"].get(name)
            if current is None:
                violations.append({"code": "TEST_METHOD_DELETED", "path": rel,
                                   "detail": "%s::%s was removed" % (rel, name)})
                continue
            if current["source_sha256"] != method["source_sha256"]:
                violations.append({"code": "TEST_METHOD_MODIFIED", "path": rel,
                                   "detail": "%s::%s body changed" % (rel, name)})
            if current["asserts"] < method["asserts"]:
                violations.append({"code": "ASSERTIONS_REDUCED", "path": rel,
                                   "detail": "%s::%s asserts %d -> %d" % (
                                       rel, name, method["asserts"], current["asserts"])})
            if current["skips"] > method["skips"]:
                violations.append({"code": "TEST_SKIPPED", "path": rel,
                                   "detail": "%s::%s gained a skip/xfail marker" % (rel, name)})

    if after_files and after.get("total_methods", 0) < before.get("total_methods", 0):
        violations.append({"code": "TEST_COUNT_REDUCED", "path": "tests/",
                           "detail": "total test methods %d -> %d" % (
                               before.get("total_methods", 0),
                               after.get("total_methods", 0))})
    if after_files and after.get("total_asserts", 0) < before.get("total_asserts", 0):
        violations.append({"code": "TOTAL_ASSERTIONS_REDUCED", "path": "tests/",
                           "detail": "total assertions %d -> %d" % (
                               before.get("total_asserts", 0),
                               after.get("total_asserts", 0))})
    if after_files and after.get("total_skips", 0) > before.get("total_skips", 0):
        violations.append({"code": "TOTAL_SKIPS_ADDED", "path": "tests/",
                           "detail": "skip markers %d -> %d" % (
                               before.get("total_skips", 0),
                               after.get("total_skips", 0))})
    return violations


def added_tests(before: dict, after: dict) -> list:
    """New test methods introduced by a repair (path::method)."""
    before_files = (before or {}).get("files", {})
    after_files = (after or {}).get("files", {})
    added = []
    for rel, record in after_files.items():
        known = set((before_files.get(rel) or {}).get("methods", {}))
        for name in record["methods"]:
            if name not in known:
                added.append("%s::%s" % (rel, name))
    return sorted(added)
