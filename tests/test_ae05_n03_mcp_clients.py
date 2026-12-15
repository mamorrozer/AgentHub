# -*- coding: utf-8 -*-
"""AE05 unit tests: one generator, many clients, no global writes.

Run from the app root with:
    python -m unittest tests.test_ae05_n03_mcp_clients -v
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agenthub_n03 import mcp


class Base(unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in ("AGENTHUB_DATA_DIR", "AGENTHUB_ROOT", "USERPROFILE")}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        os.environ["AGENTHUB_DATA_DIR"] = str(self.data)
        os.environ["AGENTHUB_ROOT"] = str(APP_ROOT)
        # keep the global-path guard away from the real home
        os.environ["USERPROFILE"] = str(self.root / "home")
        (self.root / "home").mkdir(exist_ok=True)

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()


APP_ROOT = Path(os.environ.get("AE05_APP_ROOT") or Path(__file__).resolve().parents[1])


class TemplateTests(Base):
    def test_templates_use_placeholders_only(self):
        for key in ("claude-code", "gemini", "antigravity", "opencode", "workbuddy"):
            text = json.dumps(mcp.template_document(key), ensure_ascii=False)
            self.assertIn("<APP_ROOT>", text, key)
            self.assertIn("<DATA_ROOT>", text, key)
            self.assertNotIn("D:" + chr(92) + "AgentHub", text, key)
            self.assertNotIn("sk-", text.lower(), key)

    def test_registry_marks_kinds(self):
        doc = mcp.registry_document()
        by = {c["client"]: c for c in doc["clients"]}
        self.assertEqual(by["deepseek"]["generator"], "RECLASSIFIED_NOT_A_HOST")
        self.assertEqual(by["workbuddy"]["generator"], "MANUAL_TEMPLATE_ONLY")
        self.assertEqual(by["codex"]["generator"], "DISABLED_BY_POLICY")
        self.assertTrue(by["gemini"]["project_scoped"])


class GenerateTests(Base):
    def test_claude_and_gemini_and_antigravity_write_project_files(self):
        cases = {
            "claude-code": (".mcp.json", ["mcpServers", mcp.SERVER_NAME]),
            "gemini": (".gemini/settings.json", ["mcpServers", mcp.SERVER_NAME]),
            "antigravity": (".agents/mcp_config.json", ["mcpServers", mcp.SERVER_NAME]),
        }
        for key, (relative, path) in cases.items():
            result = mcp.generate(key, self.project)
            self.assertEqual(result["status"], "WRITTEN", (key, result))
            doc = json.loads((self.project / relative).read_text(encoding="utf-8"))
            node = doc
            for part in path:
                node = node[part]
            self.assertEqual(node["args"][0], "-u")
            self.assertIn("AGENTHUB_DATA_DIR", node["env"])

    def test_opencode_v2_nesting_and_legacy_switch(self):
        result = mcp.generate("opencode", self.project)
        self.assertEqual(result["status"], "WRITTEN", result)
        doc = json.loads((self.project / "opencode.json").read_text(encoding="utf-8"))
        self.assertIn("servers", doc["mcp"])
        entry = doc["mcp"]["servers"][mcp.SERVER_NAME]
        self.assertEqual(entry["type"], "local")
        self.assertEqual(entry["protocol"], "legacy")
        self.assertFalse(entry["codemode"])
        self.assertFalse(entry["disabled"])
        self.assertIsInstance(entry["command"], list)

        legacy_dir = self.project / "legacy"
        legacy_dir.mkdir()
        result = mcp.generate("opencode", legacy_dir, opencode_legacy=True)
        self.assertEqual(result["status"], "WRITTEN", result)
        legacy = json.loads((legacy_dir / "opencode.json").read_text(encoding="utf-8"))
        self.assertIn(mcp.SERVER_NAME, legacy["mcp"])
        self.assertTrue(legacy["mcp"][mcp.SERVER_NAME]["enabled"])

    def test_merge_preserves_other_keys(self):
        target = self.project / ".gemini" / "settings.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}),
                          encoding="utf-8")
        result = mcp.generate("gemini", self.project, merge=True)
        self.assertEqual(result["status"], "WRITTEN", result)
        doc = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(doc["theme"], "dark")
        self.assertIn("other", doc["mcpServers"])
        self.assertIn(mcp.SERVER_NAME, doc["mcpServers"])

    def test_second_generate_without_merge_is_refused(self):
        mcp.generate("claude-code", self.project)
        again = mcp.generate("claude-code", self.project)
        self.assertEqual(again["status"], "REFUSED")
        self.assertEqual(again["reason"], "PROJECT_CONFIG_EXISTS_USE_MERGE")

    def test_codex_is_disabled_by_policy(self):
        result = mcp.generate("codex", self.project)
        self.assertEqual(result["status"], "DISABLED_BY_POLICY")
        self.assertFalse((self.project / "agenthub.codex.mcp.toml").exists())
        allowed = mcp.generate("codex", self.project, allow_codex=True)
        self.assertEqual(allowed["status"], "WRITTEN")
        self.assertIn("[mcp_servers.agenthub-controller]",
                      (self.project / "agenthub.codex.mcp.toml").read_text(encoding="utf-8"))

    def test_deepseek_and_workbuddy_are_not_hosts(self):
        deepseek = mcp.generate("deepseek", self.project)
        self.assertEqual(deepseek["status"], "RECLASSIFIED_NOT_A_HOST")
        self.assertFalse((self.project / ".mcp.json").exists())
        workbuddy = mcp.generate("workbuddy", self.project)
        self.assertEqual(workbuddy["status"], "MANUAL_TEMPLATE_ONLY")
        self.assertIn("mcpServers", workbuddy["template"])
        self.assertFalse((self.project / ".workbuddy" / "mcp.json").exists())

    def test_readonly_profile_is_the_default(self):
        mcp.generate("claude-code", self.project)
        entry = json.loads((self.project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][mcp.SERVER_NAME]
        self.assertEqual(entry["env"]["AGENTHUB_MCP_PROFILE"], "readonly")
        self.assertEqual(len(mcp.READ_ONLY_TOOLS), 13)
        self.assertEqual(len(mcp.WRITE_TOOLS), 8)

    def test_client_native_tool_allowlists(self):
        mcp.generate("gemini", self.project)
        gem = json.loads((self.project / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(gem["mcpServers"][mcp.SERVER_NAME]["includeTools"]),
                         set(mcp.READ_ONLY_TOOLS))

        mcp.generate("antigravity", self.project)
        ag = json.loads((self.project / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(set(ag["mcpServers"][mcp.SERVER_NAME]["disabledTools"]),
                         set(mcp.WRITE_TOOLS))

    def test_data_root_unset_is_refused(self):
        os.environ.pop("AGENTHUB_DATA_DIR")
        self.assertEqual(mcp.generate("claude-code", self.project)["reason"], "DATA_ROOT_UNSET")

    def test_w06_data_root_contract(self):
        os.environ["AGENTHUB_DATA_DIR"] = "relative/data"
        self.assertEqual(mcp.generate("claude-code", self.project)["reason"], "DATA_ROOT_RELATIVE")
        os.environ["AGENTHUB_DATA_DIR"] = str(self.root / "missing")
        self.assertEqual(mcp.generate("claude-code", self.project)["reason"], "DATA_ROOT_MISSING")
        os.environ["AGENTHUB_DATA_DIR"] = str(APP_ROOT / "tests")
        self.assertEqual(mcp.generate("claude-code", self.project)["reason"], "DATA_ROOT_INSIDE_APP")

    def test_global_path_is_refused(self):
        home = Path(os.environ["USERPROFILE"])
        (home / ".claude").mkdir(parents=True, exist_ok=True)
        result = mcp.generate("claude-code", home / ".claude")
        self.assertEqual(result["status"], "REFUSED")
        self.assertEqual(result["reason"], "REFUSED_GLOBAL_CONFIG_PATH")


class ServerProfileTests(Base):
    """The server must not advertise execution tools in the read-only profile."""

    def _list_tools(self, profile: str) -> list:
        env = dict(os.environ)
        env.update({"PYTHONPATH": str(APP_ROOT), "AGENTHUB_DATA_DIR": str(self.data),
                    "AGENTHUB_MCP_PROFILE": profile, "PYTHONUTF8": "1"})
        server = APP_ROOT / "src" / "personal" / "controller" / "mcp_server.py"
        payload = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18", "capabilities": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        ]) + "\n"
        proc = subprocess.run(
            [str(APP_ROOT / ".venv" / "Scripts" / "python.exe"), "-u", str(server)],
            input=payload, capture_output=True, text=True, encoding="utf-8",
            env=env, timeout=60, cwd=str(APP_ROOT),
        )
        for line in (proc.stdout or "").splitlines():
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if doc.get("id") == 2:
                return [t.get("name") for t in (doc.get("result") or {}).get("tools") or []]
        self.fail("tools/list produced no response; stderr=%s" % (proc.stderr or "")[-400:])

    def test_readonly_profile_hides_execution_tools(self):
        names = self._list_tools("readonly")
        self.assertEqual(len(names), 13, names)
        for write_tool in mcp.WRITE_TOOLS:
            self.assertNotIn(write_tool, names)

    def test_full_profile_still_available_for_other_tasks(self):
        names = self._list_tools("all")
        self.assertEqual(len(names), 30, names)
        self.assertEqual(len(set(names)), 30)
        for op in ("list", "disconnect", "rework"):
            self.assertIn("agenthub_job_" + op, names)
        for job_tool in ("agenthub_job_submit", "agenthub_job_status",
                         "agenthub_job_collect", "agenthub_job_verify",
                         "agenthub_job_cancel", "agenthub_job_reconcile"):
            self.assertIn(job_tool, names)


class LifecycleTests(Base):
    def test_remove_is_scoped_and_backed_up(self):
        mcp.generate("claude-code", self.project)
        result = mcp.remove("claude-code", self.project)
        self.assertEqual(result["status"], "REMOVED")
        self.assertTrue(Path(result["backup"]).is_file())
        again = mcp.remove("claude-code", self.project)
        self.assertEqual(again["status"], "NOT_PRESENT")

    def test_remove_keeps_other_servers(self):
        target = self.project / ".mcp.json"
        target.write_text(json.dumps({"mcpServers": {
            mcp.SERVER_NAME: {"type": "stdio", "command": "x", "args": []},
            "other": {"type": "stdio", "command": "y"},
        }}), encoding="utf-8")
        mcp.remove("claude-code", self.project)
        doc = json.loads(target.read_text(encoding="utf-8"))
        self.assertNotIn(mcp.SERVER_NAME, doc["mcpServers"])
        self.assertIn("other", doc["mcpServers"])

    def test_remove_refuses_toml(self):
        self.assertEqual(mcp.remove("codex", self.project)["reason"], "NON_JSON_FORMAT_MANUAL_REMOVE")

    def test_diagnose_reports_missing_config(self):
        doc = mcp.diagnose("claude-code", self.project)
        self.assertEqual(doc["verdict"], "BROKEN")
        self.assertIn("CONFIG_MISSING", [f["code"] for f in doc["findings"]])

    def test_diagnose_ok_after_generate(self):
        mcp.generate("antigravity", self.project)
        doc = mcp.diagnose("antigravity", self.project)
        self.assertEqual(doc["verdict"], "OK", doc["findings"])
        self.assertEqual(doc["server_entry"]["command"], str(APP_ROOT / ".venv" / "Scripts" / "python.exe"))


if __name__ == "__main__":
    unittest.main()
