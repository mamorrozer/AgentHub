"""Offline tests for --from-git-diff context discovery, header resolution, and CLI wiring."""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import git_context, owner_lease, provider_cli as cli


# R17-D05: advisor routes fail closed on an unmeasured quota; pin a measured
# healthy pool so these routing tests do not depend on the build machine.
_HEALTHY_QUOTA = {
    "status": "ok",
    "gemini": {"remaining_pct": 90.0},
    "claude_gpt": {"remaining_pct": 90.0},
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


class GitDiffContextTests(unittest.TestCase):
    def test_working_tree_and_clean_head_fallback_plus_explicit_ref(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            _init_repo(repo)
            (repo / "src").mkdir()
            (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            # Clean single-commit repo -> root_commit fallback
            ctx_root = git_context.collect_git_diff_context(repo, include_deps=False)
            self.assertEqual(ctx_root["mode"], "root_commit")
            self.assertEqual(ctx_root["changed_files"], ["src/a.py"])

            # Second commit -> clean working tree falls back to HEAD~1..HEAD
            (repo / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add b")
            ctx_c2 = git_context.collect_git_diff_context(repo, include_deps=False)
            self.assertEqual(ctx_c2["mode"], "commit_range")
            self.assertEqual(ctx_c2["base_ref"], "HEAD~1")
            self.assertEqual(ctx_c2["changed_files"], ["src/b.py"])

            # Working tree modified + untracked -> working_tree mode
            (repo / "src" / "a.py").write_text("x = 99\n", encoding="utf-8")
            (repo / "src" / "new_file.py").write_text("z = 3\n", encoding="utf-8")
            ctx_wt = git_context.collect_git_diff_context(repo, include_deps=False)
            self.assertEqual(ctx_wt["mode"], "working_tree")
            self.assertEqual(set(ctx_wt["changed_files"]), {"src/a.py", "src/new_file.py"})

            # Explicit range HEAD~1..HEAD
            ctx_range = git_context.collect_git_diff_context(
                repo, base_ref="HEAD~1..HEAD", include_deps=False
            )
            self.assertEqual(ctx_range["mode"], "explicit_ref")
            self.assertEqual(ctx_range["changed_files"], ["src/b.py"])

    def test_c_cpp_python_js_dependency_discovery_and_depth_two_headers(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            _init_repo(repo)
            (repo / "include" / "core").mkdir(parents=True)
            (repo / "src").mkdir()
            (repo / "py_pkg").mkdir()
            (repo / "web").mkdir()

            # C++: src/engine.cpp -> include/core/api.hpp -> include/core/types.hpp
            (repo / "include" / "core" / "types.hpp").write_text("#pragma once\nstruct S {};\n", encoding="utf-8")
            (repo / "include" / "core" / "api.hpp").write_text(
                '#pragma once\n#include "core/types.hpp"\nvoid run();\n', encoding="utf-8"
            )
            (repo / "src" / "engine.cpp").write_text(
                '#include <vector>\n#include "core/api.hpp"\nvoid run() {}\n', encoding="utf-8"
            )

            # Python: py_pkg/worker.py -> py_pkg/helpers.py
            (repo / "py_pkg" / "__init__.py").write_text("", encoding="utf-8")
            (repo / "py_pkg" / "helpers.py").write_text("def helper(): return 1\n", encoding="utf-8")
            (repo / "py_pkg" / "worker.py").write_text("from .helpers import helper\n", encoding="utf-8")

            # JS/TS: web/app.ts -> web/types.d.ts
            (repo / "web" / "types.d.ts").write_text("export interface Cfg { ok: boolean; }\n", encoding="utf-8")
            (repo / "web" / "app.ts").write_text("import type { Cfg } from './types';\n", encoding="utf-8")

            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")

            # Modify only the 3 entry source files
            (repo / "src" / "engine.cpp").write_text(
                '#include <vector>\n#include "core/api.hpp"\nvoid run() { int v = 1; }\n', encoding="utf-8"
            )
            (repo / "py_pkg" / "worker.py").write_text(
                "from .helpers import helper\nVAL = helper()\n", encoding="utf-8"
            )
            (repo / "web" / "app.ts").write_text(
                "import type { Cfg } from './types';\nexport const x = 1;\n", encoding="utf-8"
            )

            ctx = git_context.collect_git_diff_context(repo, include_deps=True)
            self.assertEqual(
                set(ctx["changed_files"]),
                {"src/engine.cpp", "py_pkg/worker.py", "web/app.ts"},
            )
            self.assertIn("include/core/api.hpp", ctx["dependency_files"])
            self.assertIn("include/core/types.hpp", ctx["dependency_files"])
            self.assertIn("py_pkg/helpers.py", ctx["dependency_files"])
            self.assertIn("web/types.d.ts", ctx["dependency_files"])
            # Depth-1 headers must appear before depth-2 transitive header
            self.assertLess(
                ctx["dependency_files"].index("include/core/api.hpp"),
                ctx["dependency_files"].index("include/core/types.hpp"),
            )

    def test_bounds_sensitive_binary_and_flag_injection_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            _init_repo(repo)
            (repo / "src").mkdir()
            (repo / "src" / "ok.py").write_text("a = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            # Untracked sensitive, binary, large, and multiple small files
            (repo / ".env").write_text("SECRET=123\n", encoding="utf-8")
            (repo / "credentials.json").write_text("{}\n", encoding="utf-8")
            (repo / "src" / "auth_token.py").write_text("TOKEN='x'\n", encoding="utf-8")
            (repo / "src" / "blob.bin").write_bytes(b"\x00\x01\x02\x03")
            (repo / "src" / "huge.py").write_text("x = 1\n" * 500, encoding="utf-8")
            for idx in range(5):
                (repo / "src" / f"m{idx}.py").write_text(f"v = {idx}\n" * 20, encoding="utf-8")

            ctx = git_context.collect_git_diff_context(
                repo,
                max_files=3,
                max_total_bytes=4096,
                max_file_bytes=500,
                include_deps=False,
            )
            self.assertLessEqual(len(ctx["inputs"]), 3)
            self.assertTrue(ctx["truncated"])
            self.assertIn(".env", ctx["skipped"]["sensitive"])
            self.assertIn("credentials.json", ctx["skipped"]["sensitive"])
            self.assertIn("src/auth_token.py", ctx["skipped"]["sensitive"])
            self.assertIn("src/blob.bin", ctx["skipped"]["binary"])
            self.assertIn("src/huge.py", ctx["skipped"]["too_large"])
            self.assertTrue(ctx["skipped"]["budget_exceeded"])

            with self.assertRaisesRegex(ValueError, "INVALID_BASE_REF"):
                git_context.collect_git_diff_context(repo, base_ref="--exec=calc")

    def test_cli_run_and_workflow_run_from_git_diff_offline(self):
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "proj"
            proj.mkdir()
            _init_repo(proj)
            (proj / "include").mkdir()
            (proj / "src").mkdir()
            (proj / "include" / "api.hpp").write_text("#pragma once\nint fn();\n", encoding="utf-8")
            (proj / "src" / "impl.cpp").write_text('#include "api.hpp"\nint fn() { return 1; }\n', encoding="utf-8")
            _git(proj, "add", ".")
            _git(proj, "commit", "-m", "init")

            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()
            discover_ok = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}

            recorded_inputs = []

            def fake_execute_step(req):
                recorded_inputs.append((req["step_id"], [i["source_relpath"] for i in req["inputs"]]))
                for rel in req["expected_artifacts"]:
                    out = proj / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("review ok\n", encoding="utf-8")
                return {
                    "status": "RESULT_READY",
                    "reason_code": "OK",
                    "reported_model": req["model"],
                    "model_match": True,
                    "usage": {"total_tokens": 10},
                    "artifacts": [{"path": r, "sha256": "a" * 64, "bytes": 10} for r in req["expected_artifacts"]],
                }

            # Modify src/impl.cpp in working tree
            (proj / "src" / "impl.cpp").write_text('#include "api.hpp"\nint fn() { return 42; }\n', encoding="utf-8")

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "verify_host_trust", return_value={"ok": True, "trust_profile": "LOCAL_TRUSTED_OWNER"}), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch.object(owner_lease, "grant_lease", return_value={"lease_id": "lease-mock", "expires_at": "2099-01-01T00:00:00Z"}), \
                    patch.object(owner_lease, "verify_active_lease", return_value={"lease_id": "lease-mock", "expires_at": "2099-01-01T00:00:00Z"}), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                res = cli.cmd_run(SimpleNamespace(
                    project=str(proj),
                    prompt="Review changes",
                    prompt_file=None,
                    prompt_stdin=False,
                    expected_artifact=["outputs/review_report.md"],
                    input=None,
                    from_git_diff="AUTO",
                    max_diff_files=24,
                    max_diff_bytes=524288,
                    no_diff_deps=False,
                    provider="antigravity-cli",
                    model="gemini-4-hydrogen-medium",
                    effort=None,
                    grant_launches=10,
                    hours=8,
                    timeout=180,
                    yes=True,
                    test_harness=True,
                ))
                self.assertEqual(res["status"], "RESULT_READY")
                self.assertIn("src/impl.cpp", res["git_context"]["changed_files"])
                self.assertIn("include/api.hpp", res["git_context"]["dependency_files"])
                self.assertEqual(recorded_inputs[0][1], ["src/impl.cpp", "include/api.hpp"])

                wf = cli.cmd_workflow_run(SimpleNamespace(
                    project=str(proj),
                    prompt="Update src/impl.cpp",
                    prompt_file=None,
                    prompt_stdin=False,
                    expected_artifact=["src/impl.cpp"],
                    input=None,
                    from_git_diff="HEAD",
                    max_diff_files=24,
                    max_diff_bytes=524288,
                    no_diff_deps=False,
                    review_input=None,
                    review_artifact="outputs/review_report.md",
                    verify_cmd=None,
                    verify_timeout=30,
                    auto_repair=False,
                    provider="antigravity-cli",
                    implement_model="gemini-4-hydrogen-medium",
                    review_model="claude-sonnet-5-5-medium",
                    effort=None,
                    grant_launches=10,
                    hours=8,
                    timeout=180,
                    yes=True,
                    test_harness=True,
                ))
                self.assertEqual(wf["status"], "SUCCEEDED")
                self.assertIn("include/api.hpp", wf["git_context"]["dependency_files"])

            # Empty git diff returns BLOCKED / GIT_DIFF_EMPTY with 0 model requests
            empty_proj = root / "empty_proj"
            empty_proj.mkdir()
            _init_repo(empty_proj)
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "verify_host_trust", return_value={"ok": True}), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True):
                blocked = cli.cmd_run(SimpleNamespace(
                    project=str(empty_proj),
                    prompt="Review",
                    prompt_file=None,
                    prompt_stdin=False,
                    expected_artifact=["outputs/review_report.md"],
                    input=None,
                    from_git_diff="AUTO",
                    provider="antigravity-cli",
                    model="gemini-4-hydrogen-medium",
                    timeout=180,
                ))
                self.assertEqual(blocked["status"], "BLOCKED")
                self.assertEqual(blocked["reason_code"], "GIT_DIFF_EMPTY")
                self.assertEqual(blocked["model_requests"], 0)


if __name__ == "__main__":
    unittest.main()
