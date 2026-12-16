from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_skills as skills


class SkillSelectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root / ".codex/skills"
        self.enterContext(patch.object(Path, "home", return_value=root))
        for name, (_, _, anchor, _) in skills._RULES.items():
            folder = self.root / ("superpowers-" + name if name.startswith("verification") else name)
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(f"---\nname: {name}\n---\n{anchor}", encoding="utf8")

    def test_explicit_priority_and_cap(self):
        guides = skills.select_skills("调试崩溃，重构并单元测试，使用 $tdd 和 $codebase-design", "complex")
        self.assertEqual(list(guides), ["tdd", "codebase-design"])
        self.assertTrue(all(v.startswith("指定") for v in guides.values()))
        self.assertLessEqual(len(str(guides)), 600)

    def test_questions_only_in_planning(self):
        goal = "先问我问题再梳理需求"
        guide = skills.select_skills(goal, "plan")["grill-me"]
        self.assertIn("自动", guide)
        self.assertIn("先核对", guide)
        self.assertEqual(skills.select_skills(goal, "simple"), {})
        self.assertEqual(list(skills.select_skills("$grill-with-docs 先问", "plan")), ["grill-with-docs"])

    def test_missing_and_mismatched_skill(self):
        path = self.root / "diagnose/SKILL.md"
        path.write_text("name: wrong\ndiagnos", encoding="utf8")
        self.assertEqual(skills.select_skills("修复", "complex"), {})
        path.unlink()
        self.assertEqual(skills.select_skills("修复", "complex"), {})

    def test_no_unnecessary_loads(self):
        with patch.object(skills, "_installed") as read:
            for goal in ["打印 hello", "不用 $tdd 写单元测试", "禁用技能 修复崩溃"]:
                self.assertEqual(skills.select_skills(goal, "simple"), {})
            read.assert_not_called()

    def test_review_and_debug(self):
        self.assertIn("diagnose", skills.select_skills("调试", "complex"))
        self.assertIn("verification-before-completion", skills.select_skills("检查结果", "review"))
