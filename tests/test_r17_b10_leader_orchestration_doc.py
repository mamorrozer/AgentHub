# -*- coding: utf-8 -*-
"""R17-B10 static doc tests for docs/leader/skills/agenthub-orchestration.

 verifies, without any real model call:
  1. SKILL.md frontmatter structure and compactness contract.
  2. Every ah_*/agenthub_* tool name mentioned in the two docs exists in the
     real source (Worker MCP TOOL_DEFINITIONS + Controller MCP definitions).
  3. All 9 hard constraints and all 6 routing classes are present.
  4. examples.md contains the three required complete workflows.
  5. Fabricated model names are never presented as usable IDs; target-only
     B02/B03/B06 interfaces are marked as not-wired.
  6. No existing Leader Skill / public orchestration contract was modified by
     this change set (doc-only diff guard).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "docs" / "leader" / "skills" / "agenthub-orchestration"
SKILL = SKILL_DIR / "SKILL.md"
EXAMPLES = SKILL_DIR / "examples.md"

TOOL_RE = re.compile(r"\b(ah_[a-z][a-z0-9_]*|agenthub_[a-z][a-z0-9_]*)\b")
# Python 模块/包名，不是 MCP 工具名（出现在源码路径引用里）
NON_TOOL_IDENTIFIERS = {
    "agenthub_workers", "agenthub_mcp", "agenthub_controller",
    "agenthub_model_router", "agenthub_orchestration",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _real_worker_tools() -> set[str]:
    names: set[str] = set()
    for rel in ("src/agenthub_workers/agenthub_mcp.py",
                "src/agenthub_workers/parallel_dispatch.py"):
        names.update(TOOL_RE.findall(_read(ROOT / rel)))
    return {n for n in names if n.startswith("ah_")}


def _real_controller_tools() -> set[str]:
    # 源码审计确认：13 个核心 + 8 个 task45 扩展 = 21 个 agenthub_*，
    # 另有 6 个 agenthub_job_* 治理作业，合并共 27 个真实工具。治理作业名由
    # ``PREFIX + op`` 拼出，纯文本扫描看不见，因此以真实 definitions() 为准。
    names: set[str] = set()
    for rel in ("src/personal/controller/mcp_server.py",
                "src/personal/controller/task45_tools.py",
                "src/personal/controller/jobs.py"):
        p = ROOT / rel
        if p.exists():
            names.update(TOOL_RE.findall(_read(p)))
    names -= NON_TOOL_IDENTIFIERS
    try:
        from personal.controller import mcp_server
        names.update(t["name"] for t in mcp_server.TOOL_DEFINITIONS)
    except Exception:  # pragma: no cover - the regex scan above is the fallback
        pass
    return {n for n in names if n.startswith("agenthub_")}


class SkillDocStructure(unittest.TestCase):
    def setUp(self):
        self.skill = _read(SKILL)
        self.examples = _read(EXAMPLES)

    def test_skill_frontmatter(self):
        self.assertTrue(
            self.skill.startswith("---\nname: agenthub-orchestration\n"),
            "SKILL.md must start with required frontmatter name",
        )
        self.assertIn("description: >-", self.skill[:400])
        self.assertTrue(self.skill.split("---", 2)[2].lstrip().startswith("#"),
                        "frontmatter must be followed by a markdown heading")

    def test_skill_is_compact(self):
        # Keep the always-loaded file small; details belong in examples.md.
        self.assertLessEqual(len(self.skill), 14000,
                             "SKILL.md should stay compact (<=14k chars)")
        self.assertIn("examples.md", self.skill)
        self.assertIn("按需读", self.skill)

    def test_sections_present(self):
        for marker in ("工具白名单", "六类路由判断", "模型名映射",
                       "派单后", "硬约束", "上下文纪律"):
            self.assertIn(marker, self.skill, f"missing section: {marker}")

    def test_examples_frontmatter_not_required_but_heading(self):
        self.assertTrue(self.examples.lstrip().startswith("#"),
                        "examples.md should start with a heading")


class ToolNameIntegrity(unittest.TestCase):
    def setUp(self):
        self.skill = _read(SKILL)
        self.examples = _read(EXAMPLES)
        self.real = _real_worker_tools() | _real_controller_tools()

    def test_source_extraction_nonempty(self):
        self.assertGreaterEqual(len(_real_worker_tools()), 9,
                                "expected >=9 real worker tools from source")
        self.assertGreaterEqual(len(_real_controller_tools()), 21,
                                "expected >=21 real controller tools from source")

    def test_docs_only_name_real_tools(self):
        # Known target-interface names are internal functions, not MCP tools;
        # exclude them from the tool-name assertion by checking the whitelist
        # table and dispatch sequences specifically.
        for doc_name, text in (("SKILL.md", self.skill), ("examples.md", self.examples)):
            mentioned = set(TOOL_RE.findall(text)) - NON_TOOL_IDENTIFIERS
            bogus = sorted(t for t in mentioned if t not in self.real)
            self.assertEqual(bogus, [],
                             f"{doc_name} mentions non-existent tools: {bogus}")

    def test_contract_vs_source_gap_documented(self):
        contract = __import__("json").loads(
            _read(ROOT / "docs" / "leader" / "contracts" / "controller_mcp_contract.json"))
        contract_tools = set(contract["tools"].keys())
        source_tools = _real_controller_tools()
        missing_in_contract = sorted(source_tools - contract_tools)
        self.assertIn("agenthub_project_identity", missing_in_contract,
                      "source audit expects 3 tools absent from contract JSON")
        self.assertIn("18", self.skill)
        self.assertIn("21", self.skill)


class RoutingAndConstraints(unittest.TestCase):
    def setUp(self):
        self.skill = _read(SKILL)
        self.examples = _read(EXAMPLES)

    def test_six_routing_classes(self):
        for n in range(1, 7):
            self.assertRegex(self.skill, rf"\|\s*{n}\s*\|",
                             f"routing class {n} missing")

    def test_nine_hard_constraints(self):
        section = self.skill.split("## 6. 硬约束", 1)[1]
        for n in range(1, 10):
            self.assertRegex(section, rf"(?m)^\s*{n}\.\s+\*\*",
                             f"hard constraint {n} missing")
        required = ("Local-first", "Neon", "Carbon", "不盲目追求子 Agent",
                    "不重复派单", "不视为免费", "UNCERTAIN 不自动重试",
                    "权限不足报告阻断", "Worker 不递归创建 Leader", "独立证据")
        for phrase in required:
            self.assertIn(phrase, self.skill, f"constraint phrase missing: {phrase}")

    def test_quota_and_uncertain_semantics(self):
        self.assertIn("QUOTA_UNKNOWN", self.skill)
        self.assertIn("NO_AUTO_RETRY", self.skill)
        self.assertIn("reconcile_required=true", self.skill)
        self.assertIn("replay_allowed=false", self.skill)

    def test_model_id_honesty(self):
        self.assertIn("hy4-flash-free", self.skill)
        self.assertIn("deepseek-v4.1-flash", self.skill)
        self.assertIn("gpt-6.1-sol", self.skill)
        self.assertIn("gemini-4-neon-medium", self.skill)
        self.assertIn("gemini-4-carbon-medium", self.skill)
        #口语名不得作为可用 ID 出现（应仅在“禁止/口语->真实”说明中）
        self.assertNotIn("model_id: GPT Extra", self.skill)
        self.assertNotIn("model_id: gpt-extra", self.skill)


class WorkflowExamples(unittest.TestCase):
    def setUp(self):
        self.skill = _read(SKILL)
        self.examples = _read(EXAMPLES)

    def test_three_workflows(self):
        self.assertIn("示例 1", self.examples)
        self.assertIn("简单文档任务", self.examples)
        self.assertIn("示例 2", self.examples)
        self.assertIn("多 Agent 并行修复", self.examples)
        self.assertIn("示例 3", self.examples)
        self.assertIn("高难度架构", self.examples)
        self.assertIn("独立审查", self.examples)

    def test_low_capability_shaping(self):
        for field in ("file_scope", "input", "output", "steps", "test"):
            self.assertIn(field, self.examples,
                          f"low-capability shaping field missing: {field}")

    def test_high_capability_shaping(self):
        for field in ("goal", "boundaries", "acceptance"):
            self.assertIn(field, self.examples,
                          f"high-capability shaping field missing: {field}")

    def test_target_interfaces_marked_not_wired(self):
        self.assertIn("目标接口", self.skill)
        for target in ("OrchestrationRouter", "Agent Task Contract"):
            self.assertIn(target, self.skill)
        self.assertIn("B02", self.skill)
        self.assertIn("B03", self.skill)
        self.assertIn("B06", self.skill)
        self.assertIn("未合入", self.skill)


class DocOnlyDiffGuard(unittest.TestCase):
    def test_only_allowed_paths_added(self):
        """The B10 change set itself must be docs-only (integrated tree: inspect the adding commit)."""
        import subprocess
        try:
            log = subprocess.run(
                ["git", "log", "--follow", "--diff-filter=A", "--format=%H", "--",
                 "docs/leader/skills/agenthub-orchestration/SKILL.md"],
                cwd=str(ROOT), capture_output=True, text=True, timeout=10,
            )
            if log.returncode != 0 or not log.stdout.strip():
                self.skipTest("B10 commit history unavailable")
            adding = log.stdout.split()[-1]
            out = subprocess.run(
                ["git", "show", "--name-only", "--format=", adding],
                cwd=str(ROOT), capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            self.skipTest("git not available")
        if out.returncode != 0:
            self.skipTest("git diff unavailable")
        changed = [line.strip() for line in out.stdout.splitlines() if line.strip()]
        allowed_prefixes = (
            "leader/skills/agenthub-orchestration/",
            "docs/leader/skills/agenthub-orchestration/",
            "tests/test_r17_b10_leader_orchestration_doc.py",
        )
        illegal = [p for p in changed if not p.startswith(allowed_prefixes)]
        self.assertEqual(illegal, [], f"protected files modified: {illegal}")
        self.assertTrue(any(p.endswith("SKILL.md") for p in changed))


if __name__ == "__main__":
    unittest.main()
