"""Scenario staging, unified quality gate, and DAG/complexity specs for G02."""
from __future__ import annotations

import hashlib
import json
import py_compile
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WEAK_PATTERNS = ("assertTrue(True)", "assert True", "pass  #", "TODO: assert", "assertEqual(1, 1)")
SKIP_PATTERNS = ("@unittest.skip", "@pytest.mark.skip", "pytest.skip(", "self.skipTest(")

DEFAULT_SCENARIOS_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "benchmark_scenarios.json"


@dataclass
class WorkspaceSpec:
    starter_files: dict[str, str]
    expected_files: list[str]
    mutation: dict[str, str] | None = None


def load_scenarios(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or DEFAULT_SCENARIOS_PATH
    body = json.loads(target.read_text(encoding="utf-8-sig"))
    return list(body.get("scenarios") or [])


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def starter_spec(scenario_id: str) -> WorkspaceSpec:
    """Return identical initial workspace files & expected outputs for all 4 paths."""
    if scenario_id == "S01_single_file_simple_edit":
        return WorkspaceSpec(
            starter_files={
                "src/math_utils.py": (
                    "def add(a, b):\n    return a + b\n\n"
                    "def sub(a, b):\n    return a - b\n"
                ),
                "tests/test_math_utils.py": (
                    "import sys, unittest\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                    "from math_utils import add, sub, clamp\n\n"
                    "class TestMathUtils(unittest.TestCase):\n"
                    "    def test_add_sub(self):\n"
                    "        self.assertEqual(add(2, 3), 5)\n"
                    "        self.assertEqual(sub(5, 2), 3)\n"
                    "    def test_clamp_mid(self):\n        self.assertEqual(clamp(5, 0, 10), 5)\n"
                    "    def test_clamp_low(self):\n        self.assertEqual(clamp(-3, 0, 10), 0)\n"
                    "    def test_clamp_high(self):\n        self.assertEqual(clamp(99, 0, 10), 10)\n"
                    "    def test_clamp_invalid(self):\n"
                    "        with self.assertRaises(ValueError):\n            clamp(1, 10, 0)\n"
                ),
            },
            expected_files=["src/math_utils.py", "tests/test_math_utils.py"],
            mutation={"file": "src/math_utils.py", "old": "if low > high:", "new": "if low < high:"},
        )

    if scenario_id == "S02_single_module_bugfix":
        return WorkspaceSpec(
            starter_files={
                "src/paginator.py": (
                    "def paginate(items, page, page_size):\n"
                    "    if page < 1 or page_size <= 0:\n"
                    "        raise ValueError('invalid pagination args')\n"
                    "    start = page * page_size  # BUG: off-by-one\n"
                    "    return list(items[start:start + page_size])\n"
                ),
                "tests/test_paginator.py": (
                    "import sys, unittest\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                    "from paginator import paginate\n\n"
                    "class TestPaginator(unittest.TestCase):\n"
                    "    def test_first_page(self):\n        self.assertEqual(paginate([1, 2, 3, 4, 5], 1, 2), [1, 2])\n"
                    "    def test_second_page(self):\n        self.assertEqual(paginate([1, 2, 3, 4, 5], 2, 2), [3, 4])\n"
                    "    def test_last_partial(self):\n        self.assertEqual(paginate([1, 2, 3, 4, 5], 3, 2), [5])\n"
                    "    def test_out_of_range(self):\n        self.assertEqual(paginate([1, 2], 4, 2), [])\n"
                    "    def test_empty(self):\n        self.assertEqual(paginate([], 1, 5), [])\n"
                    "    def test_invalid(self):\n"
                    "        with self.assertRaises(ValueError):\n            paginate([1], 0, 2)\n"
                    "        with self.assertRaises(ValueError):\n            paginate([1], 1, 0)\n"
                ),
            },
            expected_files=["src/paginator.py", "tests/test_paginator.py"],
            mutation={"file": "src/paginator.py", "old": "(page - 1) * page_size", "new": "page * page_size"},
        )

    if scenario_id == "S03_multi_module_parallel":
        return WorkspaceSpec(
            starter_files={"README.md": "# Multi-module project\n"},
            expected_files=[
                "src/parser_mod.py", "src/formatter_mod.py", "src/validator_mod.py",
                "tests/test_parser_mod.py", "tests/test_formatter_mod.py", "tests/test_validator_mod.py",
            ],
            mutation={"file": "src/validator_mod.py", "old": "return \"@\" in", "new": "return True #"},
        )

    if scenario_id == "S04_bulk_test_generation":
        return WorkspaceSpec(
            starter_files={
                "src/codec.py": (
                    "def encode_frame(payload: str) -> str:\n"
                    "    if not isinstance(payload, str):\n"
                    "        raise ValueError('payload must be str')\n"
                    "    return f'{len(payload)}:{payload}'\n\n"
                    "def decode_frame(frame: str) -> str:\n"
                    "    if not isinstance(frame, str) or ':' not in frame:\n"
                    "        raise ValueError('invalid frame')\n"
                    "    head, body = frame.split(':', 1)\n"
                    "    if not head.isdigit() or int(head) != len(body):\n"
                    "        raise ValueError('length mismatch')\n"
                    "    return body\n"
                ),
            },
            expected_files=["src/codec.py", "tests/test_codec.py"],
            mutation={"file": "src/codec.py", "old": "int(head) != len(body)", "new": "False"},
        )

    if scenario_id == "S05_worker_auth_failure":
        return WorkspaceSpec(
            starter_files={"README.md": "# Slug project\n"},
            expected_files=["src/slug.py", "tests/test_slug.py"],
            mutation={"file": "src/slug.py", "old": "re.sub", "new": "lambda a, b, c: c #"},
        )

    if scenario_id == "S06_worker_timeout":
        return WorkspaceSpec(
            starter_files={"README.md": "# Rate normalizer\n"},
            expected_files=["src/rate_norm.py", "tests/test_rate_norm.py"],
            mutation={"file": "src/rate_norm.py", "old": "total == 0", "new": "False"},
        )

    if scenario_id == "S07_codex_unavailable_fallback":
        return WorkspaceSpec(
            starter_files={"README.md": "# Summary stats\n"},
            expected_files=["src/summary_stats.py", "tests/test_summary_stats.py"],
            mutation={"file": "src/summary_stats.py", "old": "sum(nums) / len(nums)", "new": "0.0"},
        )

    if scenario_id == "S08_multi_project_concurrent":
        return WorkspaceSpec(
            starter_files={"README.md": "# Concurrent 3-project suite\n"},
            expected_files=[
                "alpha/src/alpha_mod.py", "alpha/tests/test_alpha.py",
                "beta/src/beta_mod.py", "beta/tests/test_beta.py",
                "gamma/src/gamma_mod.py", "gamma/tests/test_gamma.py",
            ],
            mutation=None,
        )

    if scenario_id == "S09_long_session_resume":
        return WorkspaceSpec(
            starter_files={
                "src/checkpoint_merge.py": "# incomplete stub\n",
                "docs/long_transcript.log": ("history turn line: previous context noise\n" * 450),
            },
            expected_files=["src/checkpoint_merge.py", "tests/test_checkpoint_merge.py"],
            mutation={"file": "src/checkpoint_merge.py", "old": "isinstance(v, dict)", "new": "False"},
        )

    if scenario_id == "S10_offline_deterministic":
        return WorkspaceSpec(
            starter_files={
                "src/offline_target.py": (
                    "def checksum_tag(text: str) -> str:\n"
                    "    return f'len={len(text)}'\n"
                ),
                "tests/test_offline_target.py": (
                    "import sys, unittest\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                    "from offline_target import checksum_tag\n\n"
                    "class TestOfflineTarget(unittest.TestCase):\n"
                    "    def test_empty(self):\n        self.assertEqual(checksum_tag(''), 'len=0')\n"
                    "    def test_abc(self):\n        self.assertEqual(checksum_tag('abc'), 'len=3')\n"
                    "    def test_unicode(self):\n        self.assertEqual(checksum_tag('测试'), 'len=2')\n"
                    "    def test_space(self):\n        self.assertEqual(checksum_tag('a b'), 'len=3')\n"
                ),
            },
            expected_files=["src/offline_target.py", "tests/test_offline_target.py", "results/checksum_manifest.json"],
            mutation=None,
        )

    raise ValueError(f"Unknown scenario_id: {scenario_id}")


def stage_workspace(scenario_id: str, dest: Path) -> WorkspaceSpec:
    spec = starter_spec(scenario_id)
    dest.mkdir(parents=True, exist_ok=True)
    for rel, content in spec.starter_files.items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return spec


def _count_unittest_cases(stderr_text: str, stdout_text: str) -> int:
    import re
    combined = (stderr_text or "") + "\n" + (stdout_text or "")
    m = re.search(r"Ran\s+(\d+)\s+test", combined)
    return int(m.group(1)) if m else 0


def run_quality_gate(
    workspace: Path,
    scenario: dict[str, Any],
    spec: WorkspaceSpec,
    *,
    invariants_ok: bool,
    invariant_details: list[str],
) -> dict[str, Any]:
    """Unified quality gate across all 4 paths: artifacts + py_compile + unittest + assertion scan + mutation."""
    missing_files = [rel for rel in spec.expected_files if not (workspace / rel).is_file()]
    compile_errors = []
    with tempfile.TemporaryDirectory(prefix="g02_pyc_") as pyc_tmp:
        pyc_out = Path(pyc_tmp) / "check.pyc"
        for py_file in sorted(workspace.rglob("*.py")):
            if ".g02_runs" in py_file.parts:
                continue
            try:
                py_compile.compile(str(py_file), cfile=str(pyc_out), doraise=True)
            except py_compile.PyCompileError as exc:
                compile_errors.append(f"{py_file.relative_to(workspace)}: {exc}")

    # Weak assertions & skips check
    weak_hits = []
    skip_hits = []
    for test_file in sorted(workspace.rglob("test_*.py")):
        if ".g02_runs" in test_file.parts:
            continue
        text = test_file.read_text(encoding="utf-8", errors="replace")
        rel = test_file.relative_to(workspace).as_posix()
        for pat in WEAK_PATTERNS:
            if pat in text:
                weak_hits.append({"file": rel, "pattern": pat})
        for pat in SKIP_PATTERNS:
            if pat in text:
                skip_hits.append({"file": rel, "pattern": pat})

    # Real unittest execution (handles single project or S08 3-project tree)
    test_roots = [workspace]
    if scenario["id"] == "S08_multi_project_concurrent":
        test_roots = [workspace / "alpha", workspace / "beta", workspace / "gamma"]

    tests_ran = 0
    worst_rc = 0
    test_outputs = []
    for t_root in test_roots:
        tests_dir = t_root / "tests"
        if not tests_dir.is_dir():
            worst_rc = 1
            test_outputs.append({"root": str(t_root), "rc": 1, "ran": 0, "stderr": "missing tests/"})
            continue
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
            cwd=str(t_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        ran = _count_unittest_cases(proc.stderr, proc.stdout)
        tests_ran += ran
        if proc.returncode != 0:
            worst_rc = proc.returncode
        test_outputs.append({"root": t_root.name, "rc": proc.returncode, "ran": ran})

    # Optional lightweight mutation kill check (deterministic in-memory/temp file swap restored immediately)
    mut_killed = 0
    mut_survived = 0
    if spec.mutation and not missing_files and not compile_errors and worst_rc == 0:
        target = workspace / spec.mutation["file"]
        if target.is_file():
            orig = target.read_text(encoding="utf-8")
            if spec.mutation["old"] in orig:
                try:
                    target.write_text(orig.replace(spec.mutation["old"], spec.mutation["new"], 1), encoding="utf-8")
                    mproc = subprocess.run(
                        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                        cwd=str(workspace),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    if mproc.returncode == 0:
                        mut_survived += 1
                    else:
                        mut_killed += 1
                finally:
                    target.write_text(orig, encoding="utf-8")

    min_tests = int(scenario.get("min_tests", 1))
    passed = (
        not missing_files
        and not compile_errors
        and worst_rc == 0
        and tests_ran >= min_tests
        and not weak_hits
        and not skip_hits
        and mut_survived == 0
        and invariants_ok
    )

    reasons = []
    if missing_files:
        reasons.append(f"MISSING_FILES:{missing_files}")
    if compile_errors:
        reasons.append(f"COMPILE_ERRORS:{compile_errors}")
    if worst_rc != 0:
        reasons.append(f"UNITTEST_FAILED:rc={worst_rc}")
    if tests_ran < min_tests:
        reasons.append(f"INSUFFICIENT_TESTS:{tests_ran}<{min_tests}")
    if weak_hits:
        reasons.append(f"WEAK_ASSERTIONS:{weak_hits}")
    if skip_hits:
        reasons.append(f"SKIPPED_TESTS:{skip_hits}")
    if mut_survived > 0:
        reasons.append("MUTATION_SURVIVED")
    if not invariants_ok:
        reasons.extend(invariant_details)

    return {
        "passed": passed,
        "missing_files": missing_files,
        "compile_ok": not compile_errors,
        "tests_exit_code": worst_rc,
        "tests_ran": tests_ran,
        "min_tests_required": min_tests,
        "weak_assertions": len(weak_hits),
        "skipped_tests": len(skip_hits),
        "mutation_killed": mut_killed,
        "mutation_survived": mut_survived,
        "scenario_invariants_ok": invariants_ok,
        "invariant_details": invariant_details,
        "reasons": reasons,
        "artifact_hashes": {
            rel: _sha256_file(workspace / rel)
            for rel in spec.expected_files
            if (workspace / rel).is_file()
        },
    }
