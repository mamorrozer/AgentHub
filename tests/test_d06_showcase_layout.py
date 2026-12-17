# -*- coding: utf-8 -*-
"""R17-D06：展示站必须留在 docs/website/，且 Pages 组装与状态源路径一致。

这些断言防的是「目录又搬回根目录 / 路径改一半」这类漂移：站点挪动本身不影响
产品运行，所以单元测试很难从功能上发现，只能直接盯住布局契约。
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "docs" / "website"


class ShowcaseLayoutTests(unittest.TestCase):
    def test_site_lives_under_docs(self):
        self.assertTrue((WEB / "index.html").is_file(), "docs/website/index.html 缺失")
        self.assertTrue((WEB / "status.json").is_file(), "docs/website/status.json 缺失")
        self.assertFalse((ROOT / "website").exists(),
                         "仓库根的 website/ 应已迁走；根目录只留 10 目录 + 16 文件")

    @unittest.skipIf(
        os.environ.get("AGENTHUB_TEST_LAYER") == "installed",
        "Pages workflow is a source-repository assertion; .github is excluded from the release ZIP")
    def test_pages_workflow_assembles_from_docs(self):
        workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
        self.assertIn("cp -R docs/website/. _site/", workflow)
        self.assertNotIn("cp -R website/.", workflow)
        self.assertIn("python3 docs/website/scripts/showcase_sync.py --check", workflow)
        self.assertIn("https://mamorrozer.github.io/AgentHub/", workflow)

    def test_site_uses_relative_subpath_paths(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('data-fallback="../docs/assets/', html,
                         "站点深了一层，图片兜底路径应改成 ../assets/")
        self.assertTrue('data-fallback="../assets/' in html, "缺少 ../assets/ 兜底路径")
        self.assertTrue("https://mamorrozer.github.io/AgentHub/" in html, "canonical 必须指向项目子路径")
        self.assertNotIn("blob/main/website/", html, "页脚状态源链接应指向 docs/website/")

    def test_repo_root_is_discovered_not_assumed(self):
        script = (WEB / "scripts" / "showcase_sync.py").read_text(encoding="utf-8")
        self.assertIn("VERSION.json", script)
        self.assertNotIn("REPO_ROOT = WEB_ROOT.parent", script,
                         "showcase_sync.py 不能假设站点父目录就是仓库根")

    def test_status_single_source_is_in_sync(self):
        result = subprocess.run(
            [sys.executable, str(WEB / "scripts" / "showcase_sync.py"), "--check"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()