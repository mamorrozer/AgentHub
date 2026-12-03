# -*- coding: utf-8 -*-
"""Four reusable N04 workflow templates.

They are ordinary L04 workflow documents:

* A ``quick_fix``        -> ``single_worker`` (1 Worker + Local test + summary)
* B ``parallel_dev``     -> ``parallel_dag`` (Leader + 2 parallel tracks + Local
                            regression + ONE integrator/reviewer + summary)
* C ``software_testing`` -> explicit plan (requirement analysis -> cases ->
                            real run -> defect evidence -> report)
* D ``release``          -> explicit plan (freeze -> targeted tests -> privacy
                            -> package -> independent review -> release draft)

No template invents a scheduler: A/B compile through
``l04_collab.planning`` and C/D submit an explicit step list to the same
``BoundedDagExecutor``.  All Workers are ``virtual`` fake workers; Local steps
are real subprocesses.
"""
from __future__ import annotations

from pathlib import Path

from n04_workflows import payloads

SCHEMA = "l04.collaboration.workflow/1"
LOCAL_CLIENT = "local"

TEMPLATES = {
    "A_quick_fix": {
        "title": "快速修复",
        "stages": ["单 Worker", "Local 测试", "结果"],
        "summary": "单文件缺陷修复，一个 Worker + 一次真实本地回归，不强制独立审查。",
    },
    "B_parallel_dev": {
        "title": "并行开发",
        "stages": ["统一需求", "独立模块", "并行 Worker", "Local 回归", "单一集成者"],
        "summary": "两个互不写对方文件的模块并行开发，Local 回归后由单一集成者绑定哈希整合。",
    },
    "C_software_testing": {
        "title": "软件测试",
        "stages": ["需求分析", "用例设计", "实际测试", "缺陷证据", "报告"],
        "summary": "需求与用例遵循 N02 产物协议，真实执行 unittest 并记录缺陷证据。",
    },
    "D_release": {
        "title": "版本发行",
        "stages": ["源码冻结", "针对性测试", "隐私检查", "打包", "发布草稿"],
        "summary": "冻结源码摘要，门控测试与隐私检查，打包后由独立 Reviewer 绑定哈希，仅生成 GitHub 草稿。",
    },
}


def _local_spec() -> dict:
    return {
        "client": LOCAL_CLIENT, "kind": "local", "billing": "none",
        "vendor": "builtin",
        "roles": ["verify", "summarize", "deterministic"],
        "capabilities": ["test_run", "file_write", "text"],
        "model": "local/deterministic", "cost_tier": "none",
    }


def _virtual(name: str, vendor: str, roles: list, capabilities: list,
             model: str) -> dict:
    return {
        "client": name, "kind": "virtual", "billing": "virtual",
        "vendor": vendor, "roles": roles, "capabilities": capabilities,
        "model": model, "cost_tier": "economy", "parallel_capable": True,
    }


def _base(name: str, goal: str, task: dict, clients: list,
          launch_budget: int, mode: str = "balanced") -> dict:
    return {
        "schema": SCHEMA,
        "name": name,
        "execution": "lab",
        "mode": mode,
        "goal": goal,
        "constraints": ["python 3", "standard library only", "no network",
                        "virtual workers only"],
        "inputs": ["inputs/interface.md"],
        "task": task,
        "launch_budget": launch_budget,
        "reuse_plan": {"enabled": True},
        "clients": clients,
    }


def quick_fix(goal: str | None = None, name: str = "A_quick_fix") -> dict:
    goal = goal or ("修复定价模块的折扣顺序缺陷：先扣折扣再计税，并用真实 unittest 回归")
    workflow = _base(
        name, goal,
        {"kind": "fix", "modules": 1, "independent_tracks": 1,
         "dependency_depth": 2, "risk": "low", "needs_review": False},
        [_local_spec(),
         _virtual("vw-fix", "fix", ["implement"], ["text", "file_write"],
                  "virtual/fix-1")],
        launch_budget=3, mode="saver")
    workflow["tracks"] = [{
        "track_id": "T1",
        "title": "修复定价模块并保留原有测试",
        "role": "implement",
        "candidates": ["vw-fix"],
        "artifacts": ["src/pricing.py", "tests/test_pricing.py"],
        "actions": [
            {"op": "copy",
             "from": "inputs/payloads/A_quick_fix/src_pricing.py",
             "path": "src/pricing.py"},
            {"op": "copy",
             "from": "inputs/payloads/A_quick_fix/tests_test_pricing.py",
             "path": "tests/test_pricing.py"},
            {"op": "sleep", "seconds": 0.15},
        ],
    }]
    workflow["verify"] = {
        "command": ["@PYTHON@", "tools/run_tests_record.py", "--label", "quick_fix",
                    "--gate"],
        "timeout": 60,
        "log_artifacts": ["results/test_outcome.json", "results/test_run.log"],
    }
    workflow["review"] = {"required": False}
    return workflow


def parallel_dev(goal: str | None = None, name: str = "B_parallel_dev") -> dict:
    goal = goal or ("按统一接口契约并行新增 reporting 与 exports 两个独立模块，"
                    "Local 回归后由单一集成者整合")
    workflow = _base(
        name, goal,
        {"kind": "build", "modules": 2, "independent_tracks": 2,
         "dependency_depth": 3, "risk": "medium", "needs_review": False},
        [_local_spec(),
         _virtual("vw-impl", "impl", ["lead", "implement"],
                  ["text", "file_write", "planning"], "virtual/impl-1"),
         _virtual("vw-tests", "tests", ["tests", "implement"],
                  ["text", "file_write"], "virtual/tests-1"),
         _virtual("vw-integ", "integ", ["review", "implement"],
                  ["text", "review", "file_write"], "virtual/integ-1")],
        launch_budget=10, mode="balanced")
    workflow["max_concurrency"] = 2
    workflow["lead_actions"] = [
        {"op": "copy",
         "from": "inputs/payloads/B_parallel_dev/interface_contract.md",
         "path": "inputs/interface_contract.md"},
        {"op": "write_text", "path": "results/plan_summary.json",
         "text": '{"tracks":["T1","T2"],"regression":"unittest discover","integrator":"vw-integ"}\n'},
    ]
    workflow["tracks"] = [
        {
            "track_id": "T1", "title": "实现 reporting 模块与测试",
            "role": "implement", "candidates": ["vw-impl"],
            "artifacts": ["src/reporting.py", "tests/test_reporting.py"],
            "actions": [
                {"op": "copy",
                 "from": "inputs/payloads/B_parallel_dev/src_reporting.py",
                 "path": "src/reporting.py"},
                {"op": "copy",
                 "from": "inputs/payloads/B_parallel_dev/tests_test_reporting.py",
                 "path": "tests/test_reporting.py"},
                {"op": "sleep", "seconds": 0.25},
            ],
        },
        {
            "track_id": "T2", "title": "实现 exports 模块与测试",
            "role": "tests", "candidates": ["vw-tests"],
            "artifacts": ["src/exports.py", "tests/test_exports.py"],
            "actions": [
                {"op": "copy",
                 "from": "inputs/payloads/B_parallel_dev/src_exports.py",
                 "path": "src/exports.py"},
                {"op": "copy",
                 "from": "inputs/payloads/B_parallel_dev/tests_test_exports.py",
                 "path": "tests/test_exports.py"},
                {"op": "sleep", "seconds": 0.25},
            ],
        },
    ]
    workflow["verify"] = {
        "command": ["@PYTHON@", "tools/run_tests_record.py", "--label", "regression",
                    "--gate"],
        "timeout": 90,
        "log_artifacts": ["results/test_outcome.json", "results/test_run.log"],
    }
    workflow["review"] = {
        "required": True,
        "expect": "ACCEPTED",
        "targets": ["src/reporting.py", "src/exports.py"],
        "reviewer_candidates": ["vw-integ"],
        "post_actions": [
            {"op": "copy",
             "from": "inputs/payloads/B_parallel_dev/src_init.py",
             "path": "src/__init__.py"},
            {"op": "copy",
             "from": "inputs/payloads/B_parallel_dev/INTEGRATION.md",
             "path": "results/INTEGRATION.md"},
        ],
    }
    return workflow


def _step(step_id, title, role, agent, *, depends_on=(), command=None,
          actions=None, expected=(), timeout=90) -> dict:
    return {
        "step_id": step_id,
        "title": title,
        "role": role,
        "agent": agent,
        "depends_on": list(depends_on),
        "expected_artifacts": list(expected),
        "command": list(command or []),
        "actions": list(actions or []),
        "timeout": timeout,
    }


def software_testing(goal: str | None = None,
                     name: str = "C_software_testing") -> dict:
    goal = goal or ("对冻结的定价模块执行需求分析、用例设计、真实测试，"
                    "输出缺陷证据与测试报告")
    workflow = _base(
        name, goal,
        {"kind": "test", "modules": 1, "independent_tracks": 1,
         "dependency_depth": 5, "risk": "low", "needs_review": False},
        [_local_spec(),
         _virtual("vw-req", "req", ["implement"], ["text", "file_write"],
                  "virtual/req-1"),
         _virtual("vw-case", "case", ["tests"], ["text", "file_write"],
                  "virtual/case-1")],
        launch_budget=4, mode="saver")
    workflow["steps"] = [
        _step("C-REQ", "需求分析（N02 requirement_analysis/v1）", "implement",
              "vw-req",
              actions=[{"op": "copy",
                        "from": "inputs/payloads/C_software_testing/requirement_analysis.json",
                        "path": "results/requirement_analysis.json"}],
              expected=["results/requirement_analysis.json"]),
        _step("C-CASE", "用例设计（N02 test_case_design/v1）", "tests",
              "vw-case", depends_on=["C-REQ"],
              actions=[{"op": "copy",
                        "from": "inputs/payloads/C_software_testing/test_cases.json",
                        "path": "results/test_cases.json"}],
              expected=["results/test_cases.json"]),
        _step("C-VALIDATE", "按 N02 协议校验需求与用例", "verify", LOCAL_CLIENT,
              depends_on=["C-REQ", "C-CASE"],
              command=["@PYTHON@", "tools/validate_protocol.py"],
              expected=["results/protocol_validation.json"], timeout=60),
        _step("C-RUN", "真实执行 unittest 并记录结果", "verify", LOCAL_CLIENT,
              depends_on=["C-VALIDATE"],
              command=["@PYTHON@", "tools/run_tests_record.py", "--label", "full"],
              expected=["results/test_outcome.json", "results/test_run.log"],
              timeout=90),
        _step("C-DEFECT", "从真实日志提取缺陷证据", "verify", LOCAL_CLIENT,
              depends_on=["C-RUN"],
              command=["@PYTHON@", "tools/defect_evidence.py"],
              expected=["results/defect_evidence.json"], timeout=60),
        _step("C-REPORT", "生成测试报告", "summarize", LOCAL_CLIENT,
              depends_on=["C-DEFECT"],
              command=["@PYTHON@", "tools/test_report.py"],
              expected=["results/TEST_REPORT.md"], timeout=60),
    ]
    workflow["review"] = {"required": False}
    return workflow


def release(goal: str | None = None, name: str = "D_release") -> dict:
    goal = goal or ("冻结源码摘要，完成针对性测试、隐私检查和可复现打包，"
                    "独立审查后只生成 GitHub 发布草稿，不 push")
    workflow = _base(
        name, goal,
        {"kind": "release", "modules": 1, "independent_tracks": 1,
         "dependency_depth": 6, "risk": "high", "needs_review": True},
        [_local_spec(),
         _virtual("vw-pkg", "pkg", ["implement"], ["text", "file_write"],
                  "virtual/pkg-1"),
         _virtual("vw-review", "review", ["review"], ["text", "review"],
                  "virtual/review-1")],
        launch_budget=8, mode="balanced")
    workflow["steps"] = [
        _step("D-FREEZE", "源码冻结与摘要", "verify", LOCAL_CLIENT,
              command=["@PYTHON@", "tools/freeze_source.py"],
              expected=["results/source_freeze.json"], timeout=60),
        _step("D-TESTS", "针对性测试", "verify", LOCAL_CLIENT,
              depends_on=["D-FREEZE"],
              command=["@PYTHON@", "tools/run_tests_record.py", "--label", "targeted",
                       "--gate"],
              expected=["results/test_outcome.json", "results/test_run.log"],
              timeout=90),
        _step("D-PRIVACY", "隐私与凭据检查", "verify", LOCAL_CLIENT,
              depends_on=["D-TESTS"],
              command=["@PYTHON@", "tools/privacy_scan.py"],
              expected=["results/privacy_report.json"], timeout=60),
        _step("D-PACK", "可复现打包", "verify", LOCAL_CLIENT,
              depends_on=["D-PRIVACY"],
              command=["@PYTHON@", "tools/pack_release.py"],
              expected=["release/package_manifest.json",
                        "release/agenthub_n04_demo_0.3.0.zip"], timeout=90),
        _step("D-MANIFEST", "发布清单落盘（虚拟打包 Worker）", "implement",
              "vw-pkg", depends_on=["D-PACK"],
              actions=[{"op": "copy",
                        "from": "release/package_manifest.json",
                        "path": "release/RELEASE_MANIFEST.json"}],
              expected=["release/RELEASE_MANIFEST.json"]),
        _step("D-REVIEW", "独立 Reviewer 绑定哈希审查", "review",
              "vw-review", depends_on=["D-MANIFEST"],
              actions=[{"op": "review_evidence",
                        "path": "results/review.json",
                        "evidence_path": "results/review_evidence.json",
                        "conclusion": "ACCEPTED",
                        "targets": ["release/RELEASE_MANIFEST.json"]}],
              expected=["results/review.json", "results/review_evidence.json"]),
        _step("D-DRAFT", "生成 GitHub 发布草稿（不 push）", "summarize",
              LOCAL_CLIENT, depends_on=["D-REVIEW"],
              command=["@PYTHON@", "tools/release_draft.py"],
              expected=["release/GITHUB_RELEASE_DRAFT.md",
                        "release/release_draft.json"], timeout=60),
        _step("D-SUM", "汇总交付", "summarize", LOCAL_CLIENT,
              depends_on=["D-DRAFT"],
              actions=[{"op": "compose_summary"}],
              expected=["results/FINAL_DELIVERY.md"]),
    ]
    workflow["review"] = {
        "required": True,
        "expect": "ACCEPTED",
        "targets": ["release/RELEASE_MANIFEST.json"],
        "reviewer_candidates": ["vw-review"],
    }
    return workflow


def fault_probe(goal: str | None = None, name: str = "R_repair_probe") -> dict:
    """Acceptance probe: a failing patch step that can be repaired explicitly."""
    goal = goal or "故意注入补丁锚点缺失，验证只修复失败步骤、不重跑已完成步骤"
    workflow = _base(
        name, goal,
        {"kind": "fix", "modules": 1, "independent_tracks": 1,
         "dependency_depth": 3, "risk": "low", "needs_review": False},
        [_local_spec(),
         _virtual("vw-fix", "fix", ["implement"], ["text", "file_write"],
                  "virtual/fix-1")],
        launch_budget=4, mode="saver")
    workflow["steps"] = [
        _step("F-W1", "写入修复后的定价模块", "implement", "vw-fix",              actions=[{"op": "copy",
                        "from": "inputs/payloads/R_repair_probe/src_pricing.py",
                        "path": "src/pricing.py"}],
              expected=["src/pricing.py"]),
        _step("F-W2", "补丁步骤（第一版锚点缺失，等待显式修复）", "implement",
              "vw-fix", depends_on=["F-W1"],
              actions=[{"op": "patch_replace", "path": "src/pricing.py",
                        "old": "def total(items):",
                        "new": "def total(items, tax_rate=0.1):"}],
              expected=["src/pricing.py", "tests/test_pricing.py"]),
        _step("F-W3", "Local 回归", "verify", LOCAL_CLIENT, depends_on=["F-W2"],
              command=["@PYTHON@", "-m", "unittest", "discover", "-s", "tests", "-v"],
              expected=["results/logs/F-W3.out"], timeout=60),
    ]
    workflow["review"] = {"required": False}
    return workflow


BUILDERS = {
    "A_quick_fix": quick_fix,
    "B_parallel_dev": parallel_dev,
    "C_software_testing": software_testing,
    "D_release": release,
    "R_repair_probe": fault_probe,
}


def build(template: str, goal: str | None = None) -> dict:
    if template not in BUILDERS:
        raise KeyError("unknown workflow template %r" % template)
    return BUILDERS[template](goal)


def write_workflows(root) -> dict:
    root = Path(root)
    written = {}
    for name, builder in BUILDERS.items():
        doc = builder()
        target = root / ("%s.json" % name)
        target.parent.mkdir(parents=True, exist_ok=True)
        import json
        target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8", newline="\n")
        written[name] = str(target)
    return written


def ensure_payloads(root) -> dict:
    root = Path(root) / "payloads"
    written = {}
    for template in ("A_quick_fix", "B_parallel_dev", "C_software_testing",
                     "R_repair_probe"):
        written.update(payloads.write_template_payloads(root, template))
    return written
