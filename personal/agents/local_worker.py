#!/usr/bin/env python3
"""Local deterministic Worker used by the AgentHub personal mainline.

Every role is launched as a real process by the Host Launch Broker through
personal/workers/bridge.py.  This module never marks itself as an independent
human reviewer and never writes an ACCEPTED business verdict.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def role_requirements(project: Path) -> dict:
    goal_path = project / "inputs" / "goal.md"
    goal = goal_path.read_text(encoding="utf-8").strip() if goal_path.is_file() else "未指定目标"
    lines = [line.strip() for line in goal.splitlines() if line.strip()]
    requirements = [
        {
            "id": f"R{i:02d}",
            "text": line.lstrip("#-*0123456789. "),
            "source": "inputs/goal.md",
        }
        for i, line in enumerate(lines[:12], start=1)
    ]
    if not requirements:
        requirements = [{"id": "R01", "text": "实现一个可复用计算器模块", "source": "inputs/goal.md"}]
    payload = {
        "schema": "ah-personal-requirements/1",
        "goal": goal,
        "requirements": requirements,
        "acceptance": [
            "目标中声明的产物真实存在，且与运行状态记录的 SHA-256 一致",
            "本地测试命令真实执行，退出码为 0",
            "审查结论来自对实际产物的检查，不来自生成者自评",
            "不使用预制文件冒充模型产物",
        ],
        "created_at": now(),
    }
    write_json(project / "inputs" / "requirements.json", payload)
    return {"status": "RESULT_READY", "artifacts": ["inputs/requirements.json"]}


CALC_SOURCE = '''"""Deterministic calculator module generated for the AgentHub personal demo."""
from __future__ import annotations


def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def mul(a, b):
    return a * b


def div(a, b):
    if b == 0:
        raise ZeroDivisionError("division by zero")
    return a / b


def clamp(value, low, high):
    if low > high:
        raise ValueError("low must not exceed high")
    return max(low, min(value, high))
'''


def role_implement(project: Path) -> dict:
    req = project / "inputs" / "requirements.json"
    if not req.is_file():
        return {"status": "REJECTED", "reason_code": "REQUIREMENTS_MISSING"}
    path = project / "src" / "calc.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(CALC_SOURCE, encoding="utf-8")
    # Import check is part of the worker, not a claimed business verdict.
    probe = subprocess.run(
        [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, r'%s'); import calc; assert calc.add(2,3)==5" % str(path.parent)],
        capture_output=True, text=True, timeout=30,
    )
    if probe.returncode != 0:
        return {"status": "REJECTED", "reason_code": "IMPORT_CHECK_FAILED", "detail": probe.stderr[-500:]}
    return {"status": "RESULT_READY", "artifacts": ["src/calc.py"]}


TEST_SOURCE = '''import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"))
import calc


class CalcTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_sub(self):
        self.assertEqual(calc.sub(7, 2), 5)

    def test_mul(self):
        self.assertEqual(calc.mul(3, 4), 12)

    def test_div(self):
        self.assertAlmostEqual(calc.div(9, 2), 4.5)

    def test_div_by_zero(self):
        with self.assertRaises(ZeroDivisionError):
            calc.div(1, 0)

    def test_clamp(self):
        self.assertEqual(calc.clamp(15, 0, 10), 10)
        self.assertEqual(calc.clamp(-3, 0, 10), 0)


if __name__ == "__main__":
    unittest.main()
'''


def role_tests(project: Path) -> dict:
    req = project / "inputs" / "requirements.json"
    if not req.is_file():
        return {"status": "REJECTED", "reason_code": "REQUIREMENTS_MISSING"}
    path = project / "tests" / "test_calc.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEST_SOURCE, encoding="utf-8")
    return {"status": "RESULT_READY", "artifacts": ["tests/test_calc.py"]}


def role_verify(project: Path) -> dict:
    out_dir = project / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=str(project), capture_output=True, text=True, timeout=120,
    )
    (out_dir / "test_stdout.log").write_text(proc.stdout, encoding="utf-8")
    (out_dir / "test_stderr.log").write_text(proc.stderr, encoding="utf-8")
    combined = proc.stdout + "\n" + proc.stderr
    passed = proc.returncode == 0 and "OK" in combined
    payload = {
        "schema": "ah-personal-test-results/1",
        "status": "PASSED" if passed else "FAILED",
        "exit_code": proc.returncode,
        "ran_line": next((line.strip() for line in combined.splitlines() if line.startswith("Ran ")), ""),
        "stdout_sha256": sha256_file(out_dir / "test_stdout.log"),
        "stderr_sha256": sha256_file(out_dir / "test_stderr.log"),
        "verified_at": now(),
        "executor": sys.executable,
    }
    write_json(out_dir / "test_results.json", payload)
    return {
        "status": "RESULT_READY" if passed else "REJECTED",
        "reason_code": "TESTS_PASSED" if passed else "TESTS_FAILED",
        "artifacts": ["results/test_results.json", "results/test_stdout.log", "results/test_stderr.log"],
    }


def role_review(project: Path) -> dict:
    """Review actual artifacts; conclusion is derived from checks, never hardcoded ACCEPTED."""
    state_path = project / ".agenthub_personal" / "state.json"
    state = read_json(state_path) if state_path.is_file() else {}
    checks = []
    findings = []

    checked_paths = set()
    for step in state.get("steps", []):
        if step.get("status") != "COMPLETED":
            continue
        for art in step.get("artifacts", []):
            rel = str(art.get("path") or "")
            if not rel or rel in checked_paths:
                continue
            checked_paths.add(rel)
            path = project / rel
            exists = path.is_file()
            recorded = art.get("sha256")
            actual = sha256_file(path) if exists else None
            ok = exists and bool(recorded) and recorded == actual
            checks.append({"name": f"artifact:{rel}", "passed": bool(ok),
                           "recorded_sha256": recorded, "actual_sha256": actual,
                           "step_id": step.get("step_id")})
            if not ok:
                findings.append({"severity": "P1",
                                 "detail": f"{rel} 缺失或与运行状态记录的哈希不一致"})

    test_path = project / "results" / "test_results.json"
    test_result = read_json(test_path) if test_path.is_file() else {}
    tests_ok = test_result.get("status") == "PASSED" and test_result.get("exit_code") == 0
    checks.append({"name": "tests:unittest_exit_zero", "passed": bool(tests_ok),
                   "recorded_status": test_result.get("status")})
    if not tests_ok:
        findings.append({"severity": "P1", "detail": "unittest 未全部通过或结果文件不可读"})

    conclusion = "ACCEPTED" if all(c["passed"] for c in checks) and not findings else "REJECTED"
    review = {
        "schema": "ah-personal-review/1",
        "reviewer": {
            "id": "local-deterministic-reviewer",
            "kind": "deterministic_local",
            "relationship": "LOCAL_DETERMINISTIC_REVIEW",
            "authentication": "NOT_AN_INDEPENDENT_HUMAN_REVIEWER",
        },
        "review": {
            "conclusion": conclusion,
            "notes": "结论由实际文件存在性、SHA-256 绑定与真实 unittest 退出码推导；不是生成者自评，也不是独立人工审查。",
            "findings": findings,
            "checks": checks,
            "reviewed_at": now(),
        },
    }
    write_json(project / "results" / "review.json", review)
    write_json(project / "results" / "review_evidence.json", review)
    return {
        "status": "RESULT_READY" if conclusion == "ACCEPTED" else "REJECTED",
        "reason_code": "REVIEW_ACCEPTED_LOCAL" if conclusion == "ACCEPTED" else "REVIEW_REJECTED_LOCAL",
        "artifacts": ["results/review.json", "results/review_evidence.json"],
    }


def role_summarize(project: Path) -> dict:
    state_path = project / ".agenthub_personal" / "state.json"
    state = read_json(state_path) if state_path.is_file() else {}
    review = read_json(project / "results" / "review.json") if (project / "results" / "review.json").is_file() else {}
    tests = read_json(project / "results" / "test_results.json") if (project / "results" / "test_results.json").is_file() else {}
    independent_path = project / "results" / "independent_review.md"
    independent = ""
    independent_conclusion = "UNKNOWN"
    if independent_path.is_file():
        independent = independent_path.read_text(encoding="utf-8", errors="replace")
        head = independent[:1500].upper()
        if "PASS" in head and "NOT VERIFIED" not in head:
            independent_conclusion = "PASS"
        elif "REJECT" in head or "FAIL" in head:
            independent_conclusion = "FAIL"
        else:
            independent_conclusion = "REVIEWED"
    lines = [
        "# 项目最终交付",
        "",
        f"- 生成时间（UTC）：{now()}",
        f"- 运行模式：{state.get('mode', 'PERSONAL_LOCAL')}",
        f"- 目标：{state.get('goal', '')}",
        f"- 测试：{tests.get('status', 'UNKNOWN')} · {tests.get('ran_line', '无输出')}",
        f"- 本地确定性审查结论：{review.get('review', {}).get('conclusion', 'UNKNOWN')}",
        f"- 独立 AI 审查：{independent_conclusion}（`results/independent_review.md`，"
        f"sha256 `{sha256_file(independent_path) if independent_path.is_file() else 'UNKNOWN'}`）",
        "",
        "## 独立审查要点",
        "",
    ]
    if independent:
        lines += [line for line in independent.splitlines()[:40] if line.strip()]
    else:
        lines.append("- 无独立审查文件；不把缺失写成通过。")
    lines += ["", "## 实际产物", ""]
    for step in state.get("steps", []):
        for art in step.get("artifacts", []):
            lines.append(f"- `{art.get('path')}` · sha256 `{art.get('sha256')}`")
    lines += ["", "## 说明", "", "本文件由真实执行后的状态记录生成，未把 UNKNOWN 或缺失产物写成成功。"]
    path = project / "results" / "FINAL_DELIVERY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"status": "RESULT_READY", "artifacts": ["results/FINAL_DELIVERY.md"]}


def role_asset_verify(project: Path) -> dict:
    """Verify imported model artifacts against a manifest (hash + source), never execute them."""
    import re
    manifest_path = project / "inputs" / "import_manifest.json"
    if not manifest_path.is_file():
        return {"status": "REJECTED", "reason_code": "IMPORT_MANIFEST_MISSING"}
    manifest = read_json(manifest_path)
    checks = []
    for item in manifest.get("files", []):
        rel = str(item.get("path") or "")
        path = project / rel
        exists = path.is_file()
        actual = sha256_file(path) if exists else ""
        expected = str(item.get("expected_sha256") or "")
        ok = bool(exists and expected and actual == expected)
        checks.append({"path": rel, "exists": exists, "expected_sha256": expected,
                       "actual_sha256": actual, "sha_match": ok,
                       "source": item.get("source", ""),
                       "source_state": item.get("source_state", "UNKNOWN")})
    test_files = [c for c in checks if c["path"].endswith(".py") and "/tests/" in "/" + c["path"]]
    test_count = 0
    for c in test_files:
        if c["exists"]:
            body = (project / c["path"]).read_text(encoding="utf-8", errors="replace")
            test_count += len(re.findall(r"^\s+def test_", body, flags=re.MULTILINE))
    payload = {
        "schema": "ah-personal-imported-assets/1",
        "source_project": manifest.get("source_project", "UNKNOWN"),
        "source_outcome": manifest.get("source_outcome", "UNKNOWN"),
        "verified_at": now(),
        "checks": checks,
        "test_count": test_count,
        "all_verified": all(c["sha_match"] for c in checks) and bool(checks),
        "note": "仅核验导入文件的 SHA-256 与来源记录；不执行、不修改模型产物。",
    }
    write_json(project / "results" / "imported_assets.json", payload)
    ok = payload["all_verified"]
    return {
        "status": "RESULT_READY" if ok else "REJECTED",
        "reason_code": "IMPORTED_ASSETS_VERIFIED" if ok else "IMPORTED_ASSETS_MISMATCH",
        "artifacts": ["results/imported_assets.json"],
        "test_count": test_count,
    }


ROLES = {
    "requirements": role_requirements,
    "implement": role_implement,
    "tests": role_tests,
    "verify": role_verify,
    "review": role_review,
    "summarize": role_summarize,
    "asset_verify": role_asset_verify,
}

# V1.4：追加两个纯本地事实清点角色（analyze / import_audit）。
# 它们不生成业务内容，也不声称模型结论，因此可以安全地并入同一张角色表。
try:  # 以包方式导入（personal.agents.local_worker）
    from .local_ops import EXTRA_ROLES
except ImportError:  # 以脚本方式运行（python personal/agents/local_worker.py）
    try:
        from local_ops import EXTRA_ROLES
    except ImportError:
        EXTRA_ROLES = {}
ROLES.update(EXTRA_ROLES)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=sorted(ROLES))
    parser.add_argument("--project", required=True)
    args = parser.parse_args()
    result = ROLES[args.role](Path(args.project).resolve())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("status") == "RESULT_READY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
